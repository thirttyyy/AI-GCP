"""研究创建与启动（第 3 步）。

    提交立项申请 ─▶ AI 预审（规则核查 + 伦理要点预检）─▶ 受理提案（机构办审阅、签名）─▶ 在 CTMS 创建研究「立项中」
        ─▶ 补正材料 ─▶ AI 复审 ─▶ 科学性审查 / 伦理 / 合同 / 人遗 并行推进 ─▶ 批准立项 ─▶ 启动会 ─▶「实施中」

判断全部在 workflow.startup（纯逻辑）；这里负责读写数据库、调模型、留痕。
AI 只做读取、核查、起草；受理由机构办在提案上签名批准，其余推进动作都由具备角色的人完成并留痕。
"""
from __future__ import annotations

import re
import secrets
from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, files, roles
from app.agent import elements
from app.agent.checklist import ETHICS_ITEMS, run_checklist
from app.agent.llm_base import LLMFailure
from app.config import get_settings
from app.db import session_scope
from app.models import Document, Proposal, Study, StudyMember, User
from app.services import entry, jobs, llm as llm_service, proposals, uploads
from app.services.proposals import ExecError, ServiceError
from app.timeutil import iso_cn, iso_date, now_utc, today_cn
from app.web import views
from app.workflow import startup as su

FLOW_STAGES = ("待受理", "立项中", "已退回")
LIFECYCLE = "研究创建 · 启动与治理"

APPLY_STEPS = [("read", "读取申请材料（只读）"), ("extract", "关键要素抽取：规则优先，缺失的交给模型并核对原句"),
               ("rules", "规则核查：参数、材料、版本、资质、时效"), ("check", "伦理要点预检（模型）"),
               ("verify", "逐字核对原文、引用与数字"), ("save", "生成预审报告，起草形式审查意见")]
RERUN_STEPS = APPLY_STEPS[:5] + [("save", "更新预审报告与门禁")]



# ---------------- ORM → pure inputs ----------------
def team_of(st: Study) -> list[dict]:
    """资质核查用的团队：系统账号里的成员 + 申请表里填写的其他研究者（没有系统账号的人）。"""
    team = [{"name": m.user.name, "role": m.role} for m in st.members if m.user]
    names = {m["name"] for m in team}
    for x in (st.application or {}).get("investigators") or []:
        if x.get("name") and x["name"] not in names and x.get("role") in ("PI", "SUBI"):
            team.append({"name": x["name"], "role": x["role"]})
            names.add(x["name"])
    return team


def inputs(st: Study) -> tuple[dict, list[dict]]:
    team = team_of(st)
    study = {"code": st.code, "stage": st.stage, "study_type": st.study_type or "药物",
             "hgr_required": bool(st.hgr_required), "target": st.target_enrollment,
             "protocol_version": st.protocol_version, "sponsor": st.sponsor,
             "sponsor_protocol_no": st.sponsor_protocol_no, "title": st.title, "phase": st.phase,
             "indication": st.indication, "department": st.department, "pi_name": st.pi_name,
             "accepted_on": st.accepted_on, "target_weeks": st.startup_target_weeks, "team": team,
             "log": st.startup_log or {}, "prereview": st.prereview or None, "short_title": st.short_title}
    docs = [{"id": d.id, "kind": d.kind, "title": d.title, "version": d.version, "status": d.status,
             "effective_on": d.effective_on, "meta": d.meta or {}, "content": d.content or ""} for d in st.documents]
    return study, docs


def _other(x: Study) -> dict:
    return {"code": x.code, "sponsor_protocol_no": x.sponsor_protocol_no, "department": x.department,
            "phase": x.phase, "study_type": x.study_type, "stage": x.stage, "short_title": x.short_title,
            "title": x.title, "sop_versions": x.sop_versions or {}}


def _others(s: Session, st: Study) -> list[dict]:
    return [_other(x) for x in s.scalars(select(Study).where(Study.id != st.id)).all() if x.stage != "已退回"]


def evaluate(s: Session, st: Study, today: date | None = None) -> dict:
    today = today or today_cn()
    study, docs = inputs(st)
    findings = su.review_rules(study, docs, _others(s, st), today)
    gs = su.gates(study, docs, findings)
    return {"findings": findings, "blockers": su.blockers(findings), "gates": gs, "lines": su.lines(study, docs, gs),
            "next_actions": su.next_actions(study, docs, gs), "clock": su.startup_clock(study, today)}


def refresh(s: Session, st: Study) -> dict:
    """重新计算门禁与多线进度并写回研究（研究列表、待办、研究页都读这两个字段）。"""
    ev = evaluate(s, st)
    st.gates, st.milestones = ev["gates"], ev["lines"]
    st.updated_at = now_utc()
    return ev


def _visible(s: Session, user: User, code: str) -> tuple[Study, str]:
    found = views.study_for(s, user, code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    st, role = found
    return st, role or user.role


# ---------------- apply ----------------
def _next_no(s: Session, prefix: str, values: list[str]) -> str:
    n = 0
    for v in values:
        m = re.fullmatch(re.escape(prefix) + r"(\d+)", v or "")
        if m:
            n = max(n, int(m[1]))
    return f"{prefix}{n + 1:03d}"


def next_study_code(s: Session, year: int) -> str:
    return _next_no(s, f"GCP-{year}-", list(s.scalars(select(Study.code)).all()))


APPLY_FIELDS = (("title", 300), ("short_title", 80), ("sponsor", 120), ("sponsor_protocol_no", 60), ("phase", 20),
                ("study_type", 10), ("indication", 80), ("department", 80), ("pi_name", 40), ("protocol_version", 20))


def start_apply(s: Session, user: User, body: dict) -> dict:
    """提交立项申请：建一个「待受理」的研究，把上传的文件归档进去，然后后台跑 AI 预审并生成受理提案。"""
    if not roles.can(user.role, "study.apply"):
        raise ServiceError(403, "提交立项申请需要 CRC 或 PI 角色")
    if get_settings().permission_mode == "readonly":
        raise ServiceError(409, "只读模式：AI 只读取与提示，不生成受理提案")
    rows = body.get("files") or []
    ups = [(uploads.get_mine(s, user, str(r.get("upload_id") or "")), r) for r in rows]
    if len({u.id for u, _ in ups}) != len(ups):
        raise ServiceError(422, "同一个文件提交了两次")
    val = {k: str(body.get(k) or "").strip()[:n] for k, n in APPLY_FIELDS}
    try:
        target = int(str(body.get("target") or 0).strip() or 0)
        weeks = int(body.get("startup_target_weeks") or 16)
    except ValueError:
        raise ServiceError(422, "目标例数与启动时限应为整数") from None
    team = [m for m in (body.get("team") or []) if isinstance(m, dict) and m.get("role") in ("PI", "SUBI", "CRC")]
    investigators = []
    for x in (body.get("investigators") or [])[:20]:
        name = re.sub(r"\s+", "", str((x or {}).get("name") or ""))[:20]
        if name and x.get("role") in ("PI", "SUBI") and name not in {i["name"] for i in investigators}:
            investigators.append({"name": name, "role": x["role"]})
    case_key = str(body.get("case") or "")[:32]
    today = today_cn()
    app_no = _next_no(s, f"SQ-{today.year}-",
                      [(x.application or {}).get("application_no", "") for x in s.scalars(select(Study)).all()])
    hgr = bool(body.get("hgr_required"))
    st = Study(code=app_no, title=val["title"], short_title=val["short_title"] or val["title"][:30], phase=val["phase"],
               indication=val["indication"], sponsor=val["sponsor"], department=val["department"], stage="待受理",
               pi_name=val["pi_name"], target_enrollment=target, protocol_version=val["protocol_version"],
               protocol={"schedule": [], "clauses": []}, sponsor_protocol_no=val["sponsor_protocol_no"],
               study_type=val["study_type"] or "药物", hgr_required=hgr, startup_target_weeks=max(1, min(weeks, 104)),
               gates=[], milestones=[], sop_versions={"startup-checklist": "v1.0"}, startup_log={}, prereview={},
               application={"application_no": app_no, "applied_on": today.isoformat(), "applied_by": user.short,
                            "hgr_reason": str(body.get("hgr_reason") or "")[:120] if hgr else "", "case": case_key,
                            "case_used": [], "investigators": investigators,
                            "drafted_from": str(body.get("drafted_from") or "")[:24]})
    members = {str(m["user"]): m["role"] for m in team}
    members.setdefault(user.id, user.role if user.role in ("PI", "CRC") else "CRC")
    st.members = [StudyMember(user_id=uid, role=r) for uid, r in members.items() if s.get(User, uid)]
    s.add(st)
    s.flush()
    for up, r in ups:
        uploads.attach(s, st, up, user, kind=str(r.get("kind") or up.guess_kind), version=str(r.get("version") or ""),
                       meta=r.get("meta") or {}, status=r.get("status") or None)
    refresh(s, st)
    audit.record(s, actor=user, action="提交立项申请", target_type="study", target_id=app_no, study_id=st.id,
                 new={"title": st.short_title, "sponsor_protocol_no": st.sponsor_protocol_no, "target": target,
                      "documents": [f"{d.kind} · {d.file_name}" for d in st.documents]},
                 reason=f"提交材料 {len(ups)} 份" + (f"（示例案例 {case_key}）" if case_key else ""))
    sid, uid = st.id, user.id                   # plain values: the job may outlive this request's session
    s.commit()                                  # the background job reads it from its own session
    job = jobs.start("study_apply", uid, APPLY_STEPS, lambda j: _run_prereview(j, sid, uid, submit=True),
                     inline=get_settings().jobs_inline)
    return {"job": job.id, "study": app_no}


# ---------------- prereview (rules + model) ----------------
def start_prereview(s: Session, user: User, code: str) -> dict:
    st, role = _visible(s, user, code)
    if not roles.can(role, "startup.prereview"):
        raise ServiceError(403, "AI 预审需要 CRC、PI、机构办或伦理秘书角色")
    if st.stage != "立项中":
        raise ServiceError(409, f"研究当前为「{st.stage}」，受理后才能在研究页重新预审")
    sid, uid = st.id, user.id
    job = jobs.start("study_prereview", uid, RERUN_STEPS, lambda j: _run_prereview(j, sid, uid, submit=False),
                     inline=get_settings().jobs_inline)
    return {"job": job.id}


def _run_prereview(job: jobs.Job, study_id: int, user_id: str, *, submit: bool) -> dict:
    trace = "tr-" + secrets.token_hex(6)
    today = today_cn()
    job.progress("read", "running")
    with session_scope() as s:
        st = s.get(Study, study_id)
        user = s.get(User, user_id)
        study, docs = inputs(st)
        others = _others(s, st)
        icf = su.latest(docs, "知情同意书")
        proto_doc = entry.protocol_doc(st)
        want_schedule = bool(entry.is_self_built(st) and proto_doc and not (st.protocol or {}).get("schedule")
                             and not st.subjects and (submit or not (st.protocol or {}).get("schedule_draft")))
        proto_src = (proto_doc.id, proto_doc.content) if want_schedule else None
        audit.record(s, action="读取申请材料（只读）", actor_type="ai_service", target_type="study", target_id=st.code,
                     study_id=st.id, trace_id=trace, reason=f"为 {user.short} 做立项预审",
                     new={"documents": [f"D#{d['id']}" for d in su.current_docs(docs)]})
        code = st.code
    job.progress("read", "done")

    job.progress("extract", "running")
    extraction = _extract_missing(docs, trace)
    if extraction["updates"]:
        with session_scope() as s:
            for doc_id, meta in extraction["updates"].items():
                d = s.get(Document, doc_id)
                d.meta = meta
                if meta.get("version") and not d.version:
                    d.version = meta["version"]
            audit.record(s, action="关键要素抽取（模型）", actor_type="ai_service", target_type="study", target_id=code,
                         study_id=study_id, trace_id=trace, new={f"D#{k}": sorted(x for x in v if x != "_src")
                                                                  for k, v in extraction["updates"].items()},
                         reason="规则未取到的字段由模型抽取，原句已逐字核对")
            st = s.get(Study, study_id)
            study, docs = inputs(st)
            icf = su.latest(docs, "知情同意书")
    if proto_src:                       # 访视计划草稿：方案"访视安排"→ 模型整理、原句核对，等人确认
        client = llm_service.get_llm()
        try:
            draft = entry.extract_draft(client, proto_src[0], proto_src[1], trace, "AI 预审")
        finally:
            llm_service.close(client)
        with session_scope() as s:
            entry.save_draft(s, s.get(Study, study_id), draft)
        extraction["schedule"] = {"rows": len(draft["rows"]), "visits": len(draft["preview"]), "error": draft["error"]}
    job.progress("extract", "failed" if extraction["error"] else "done")

    job.progress("rules", "running")
    findings = su.review_rules(study, docs, others, today)
    job.progress("rules", "done")

    ethics: dict = {"items": [], "summary": "", "problems": [], "model": "", "error": "", "skipped": ""}
    if icf and icf.get("content"):
        client = llm_service.get_llm()
        try:
            r = run_checklist(client, doc_ref=f"D#{icf['id']}", doc_label=f"知情同意书 {icf.get('version') or ''}".strip(),
                              text=icf["content"],
                              context={"研究": {"名称": study["title"], "方案版本": study["protocol_version"],
                                              "涉及人类遗传资源": "是" if study["hgr_required"] else "否"}},
                              trusted_numbers=[study["target"]], purpose="ethics_precheck", trace_id=trace,
                              on_progress=job.progress)
            ethics |= {"items": r.items, "summary": r.summary, "problems": r.problems, "model": r.model,
                       "rewritten": r.rewritten}
        except LLMFailure as f:
            job.progress("check", "failed")
            ethics["error"] = ("尚未配置模型服务" if f.code == "NOT_CONFIGURED" else f"模型没有完成回答（{f.code}）")
            with session_scope() as s:
                audit.record(s, action="伦理要点预检失败（模型未完成回答）", actor_type="ai_service", target_type="study",
                             target_id=code, study_id=study_id, trace_id=trace, reason=f"{f.code} {f.detail}".strip())
        finally:
            llm_service.close(client)
    else:
        ethics["skipped"] = "没有知情同意书电子正文，跳过伦理要点预检" if icf else "缺少知情同意书，跳过伦理要点预检"
        job.progress("check", "done")
    job.progress("verify", "done")

    job.progress("save", "running")
    with session_scope() as s:
        st = s.get(Study, study_id)
        user = s.get(User, user_id)
        pre = {"at": iso_cn(now_utc()), "on": today.isoformat(), "by": user.short, "trace_id": trace,
               "icf_id": icf["id"] if icf else None, "icf_version": icf.get("version") if icf else None,
               "rules": findings, "ethics": ethics["items"], "summary": ethics["summary"],
               "ethics_problems": ethics["problems"], "ethics_error": ethics["error"], "ethics_skipped": ethics["skipped"],
               "model": ethics["model"], "items_total": len(ETHICS_ITEMS),
               "elements": _elements_report(docs, extraction), "extract_error": extraction["error"],
               "schedule": extraction.get("schedule")}
        st.prereview = pre
        ev = refresh(s, st)
        n_open = sum(1 for it in ethics["items"] if it["status"] in su.ETHICS_OPEN)
        counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in ("阻断", "需补正", "提示")}
        audit.record(s, action="AI 预审完成", actor_type="ai_service", target_type="study", target_id=st.code,
                     study_id=st.id, trace_id=trace, new=counts | {"伦理预检需关注": n_open},
                     reason=ethics["error"] or ethics["skipped"] or f"模型 {ethics['model']}")
        result = {"study": st.code, "findings": counts, "ethics_open": n_open, "ethics_error": ethics["error"]}
        if submit:
            p = _create_acceptance(s, st, user, pre, ev, trace)
            result["proposal_id"] = p.id
    job.progress("save", "done")
    return result


def _extract_missing(docs: list[dict], trace: str) -> dict:
    """规则没取到的关键要素交给模型；值必须出现在逐字核对通过的原句里，否则不采信。"""
    out: dict = {"updates": {}, "problems": {}, "error": "", "asked": []}
    todo = [d for d in su.current_docs(docs) if d["kind"] in elements.FIELDS and d.get("content")
            and elements.missing(d["kind"], d.get("meta") or {})]
    if not todo:
        return out
    client = llm_service.get_llm()
    try:
        for d in todo[:8]:
            want = elements.missing(d["kind"], d.get("meta") or {})
            out["asked"].append(d["id"])
            try:
                got, problems = elements.model_extract(client, kind=d["kind"], text=d["content"], fields=want,
                                                       doc_ref=f"D#{d['id']}", trace_id=trace)
            except LLMFailure as f:
                out["error"] = "尚未配置模型服务" if f.code == "NOT_CONFIGURED" else f"模型没有完成回答（{f.code}）"
                break
            if problems:
                out["problems"][d["id"]] = problems
            if got:
                meta = dict(d.get("meta") or {})
                src = dict(meta.get("_src") or {})
                for k, v in got.items():
                    meta[k] = v["value"]
                    src[k] = {"quote": v["quote"], "by": "模型"}
                meta["_src"] = src
                out["updates"][d["id"]] = meta
                d["meta"] = meta
    finally:
        llm_service.close(client)
    return out


def _elements_report(docs: list[dict], extraction: dict) -> list[dict]:
    rows = []
    for d in su.current_docs(docs):
        if d["kind"] not in elements.FIELDS:
            continue
        meta = d.get("meta") or {}
        src = meta.get("_src") or {}
        rows.append({"doc_id": d["id"], "ref": f"D#{d['id']}", "kind": d["kind"], "title": d["title"],
                     "fields": [{"key": f, "label": label, "value": meta.get(f), "by": (src.get(f) or {}).get("by", ""),
                                 "quote": (src.get(f) or {}).get("quote", "")} for f, label in elements.FIELDS[d["kind"]]],
                     "problems": extraction["problems"].get(d["id"], []), "no_text": not d.get("content")})
    return rows


def _confidence(pre: dict) -> str:
    if pre["ethics_error"] or pre["ethics_skipped"]:
        return "低"
    if pre["ethics_problems"] or any(it["status"] in ("待核对", "未判断") for it in pre["ethics"]):
        return "中"
    return "高"


def draft_opinion(short: str, findings: list[dict], ethics: list[dict], blockers: list[str]) -> str:
    """形式审查意见草稿：代码按规则核查结果生成，伦理预检意见作为参考附在后面。"""
    if blockers:
        bad = [f for f in findings if f["severity"] == "阻断"]
        return (f"经形式审查，「{short}」立项申请存在以下问题，暂不予受理，请补正后重新提交："
                + "；".join(f"{i}. {f['title']}（{f['detail']}）" for i, f in enumerate(bad, 1)) + "。")
    text = f"经形式审查，「{short}」立项申请材料基本齐全，同意受理。"
    fix = [f for f in findings if f["severity"] == "需补正"]
    if fix:
        text += f"请在受理后补正以下 {len(fix)} 项：" + "；".join(
            f"{i}. {f['fix'] or f['title']}（{f['detail']}）" for i, f in enumerate(fix, 1)) + "。"
    hints = [f for f in findings if f["severity"] == "提示"]
    if hints:
        text += "另请注意：" + "；".join(f"{f['title']}，{f['fix']}" for f in hints) + "。"
    issues = [it for it in ethics if it["status"] in ("不充分", "缺失")]
    if issues:
        text += "知情同意书伦理要点预检提示：" + "；".join(
            f"{it['label']}——{it['note'] or it['status']}" for it in issues) + "（供伦理审查参考，以伦理委员会意见为准）。"
    return text


def _rules_text(findings: list[dict]) -> str:
    if not findings:
        return "参数、材料、版本、资质、时效均未发现问题。"
    return "；".join(f"[{f['severity']}] {f['title']}：{f['detail']}" for f in findings)


def _create_acceptance(s: Session, st: Study, user: User, pre: dict, ev: dict, trace: str) -> Proposal:
    findings, ethics = pre["rules"], pre["ethics"]
    counts = {sev: sum(1 for f in findings if f["severity"] == sev) for sev in ("阻断", "需补正", "提示")}
    n_open = sum(1 for it in ethics if it["status"] in su.ETHICS_OPEN)
    eth_line = (pre["ethics_error"] or pre["ethics_skipped"]) or f"伦理要点预检 {len(ethics)} 项，需关注 {n_open} 项"
    conclusion = (f"规则核查：阻断 {counts['阻断']} 项、需补正 {counts['需补正']} 项、提示 {counts['提示']} 项；{eth_line}。"
                  + ("存在阻断项，只能退回。" if ev["blockers"] else ""))
    docs = [d for d in st.documents if d.status not in ("已替代", "缺失")]
    labels = {f"D#{d.id}": f"{d.kind}{(' ' + d.version) if d.version else ''}" for d in docs}
    evidence = [{"ref": f"D#{d.id}", "label": labels[f"D#{d.id}"],
                 "text": f"{d.title}（{iso_date(d.effective_on) or '—'}）"} for d in docs]
    quotes = [it["quote"] | {"source": it["quote"].get("source") or f"D#{pre['icf_id']}", "item": it["label"]}
              for it in ethics if it.get("quote") and it["quote"].get("text")]
    problems = [f"伦理预检：{p}" for p in pre["ethics_problems"]] + \
               ([f"伦理预检：{pre['ethics_error']}，本次只有规则核查结果"] if pre["ethics_error"] else [])
    proposed = next_study_code(s, today_cn().year)
    return proposals.create(
        s, study=st, action_key="study.create", title=f"立项受理 · {st.short_title}", conclusion=conclusion,
        evidence=evidence, checks={"rules": _rules_text(findings), "ethics": pre["summary"] or eth_line},
        quotes=quotes, problems=problems, confidence=_confidence(pre), model=pre["model"] or "仅规则",
        target_type="study", target_id=str(st.id), subject_code="", lifecycle=LIFECYCLE, created_by=user,
        trace_id=trace, review_hours=72, rule_id="R-S01..R-S08",
        ai_payload={"draft": draft_opinion(st.short_title, findings, ethics, ev["blockers"]),
                    "explanation": "形式审查意见由规则核查结果生成；伦理要点为模型预检，原文已逐字核对，供伦理审查参考。",
                    "suggested_action": "退回补正" if ev["blockers"] else "受理并通知补正",
                    "ref_labels": labels, "proposed_code": proposed, "application_no": st.code,
                    "blockers": ev["blockers"]})


# ---------------- acceptance proposal: executor / verifier / blockers / reject ----------------
def _blocked(s: Session, p: Proposal) -> str:
    st = s.get(Study, int(p.target_id))
    return "；".join(evaluate(s, st)["blockers"]) if st else ""


def _exec_create_study(s: Session, p: Proposal, user: User) -> None:
    st = s.get(Study, int(p.target_id))
    if st is None:
        raise ExecError("找不到这份立项申请")
    if st.stage != "待受理":
        raise ExecError(f"申请当前为「{st.stage}」，没有写入")
    blockers = evaluate(s, st)["blockers"]
    if blockers:
        raise ExecError("存在阻断项：" + "；".join(blockers))
    today = today_cn()
    code = next_study_code(s, today.year)
    old = {"code": st.code, "stage": st.stage}
    st.code, st.stage, st.accepted_on = code, "立项中", today
    st.startup_log = {**(st.startup_log or {}),
                      "accepted": {"on": today.isoformat(), "by": user.short, "note": p.final_payload["text"]}}
    s.flush()
    refresh(s, st)
    p.final_payload = {**p.final_payload, "study_code": code}
    audit.record(s, actor=user, action="写入 CTMS：创建研究并受理立项", target_type="study", target_id=code,
                 study_id=st.id, trace_id=p.trace_id, old=old, new={"code": code, "stage": st.stage},
                 reason="最后一个环节批准后，由系统以批准人的名义写入（适配器 ctms.create_study）")


def _verify_create_study(s: Session, p: Proposal) -> tuple[bool, str]:
    row = s.execute(select(Study.code, Study.stage).where(Study.id == int(p.target_id))).first()
    if row is None:
        return False, "回读不到这个研究"
    ok = row.code == p.final_payload.get("study_code") and row.stage == "立项中"
    return ok, (f"CTMS 中研究 {row.code} 已创建，状态为立项中" if ok else f"CTMS 中研究为 {row.code}「{row.stage}」")


def _on_reject(s: Session, p: Proposal, user: User, reason: str) -> None:
    st = s.get(Study, int(p.target_id))
    if st is None or st.stage != "待受理":
        return
    st.stage = "已退回"
    st.startup_log = {**(st.startup_log or {}), "returned": {"on": today_cn().isoformat(), "by": user.short,
                                                             "reason": reason}}
    refresh(s, st)
    audit.record(s, actor=user, action="退回立项申请", target_type="study", target_id=st.code, study_id=st.id,
                 trace_id=p.trace_id, old={"stage": "待受理"}, new={"stage": "已退回"}, reason=reason)


proposals.EXECUTORS["ctms.create_study"] = _exec_create_study
proposals.VERIFIERS["ctms.create_study"] = _verify_create_study
proposals.BLOCKERS["study.create"] = _blocked
proposals.ON_REJECT["study.create"] = _on_reject


def _detail(s: Session, p: Proposal) -> dict:
    st = s.get(Study, int(p.target_id))
    if st is None:
        return {}
    ai = p.ai_payload or {}
    return {"study_stage": st.stage, "application_no": ai.get("application_no"),
            "proposed_code": (p.final_payload or {}).get("study_code") or ai.get("proposed_code"),
            "blockers": evaluate(s, st)["blockers"] if st.stage == "待受理" else ai.get("blockers", []),
            "prereview": st.prereview or None,
            "application": {"title": st.title, "sponsor": st.sponsor, "sponsor_protocol_no": st.sponsor_protocol_no,
                            "phase": st.phase, "indication": st.indication, "department": st.department,
                            "pi_name": st.pi_name, "target": st.target_enrollment,
                            "protocol_version": st.protocol_version, "hgr_required": st.hgr_required,
                            "applied_by": (st.application or {}).get("applied_by"),
                            "applied_on": (st.application or {}).get("applied_on")}}


proposals.DETAIL_EXTRAS["study.create"] = _detail


# ---------------- human start-up actions ----------------
SIDE_DOCS = {   # 推进动作完成时，原系统里会多出的文件（演示用）
    "ethics.record": ("伦理批件", "伦理审查批件", "伦理系统"),
    "hgr.file": ("人遗备案", "人类遗传资源国际合作临床试验备案回执", "CTMS"),
    "kickoff.done": ("启动会记录", "研究启动会会议纪要与培训签到表", "eTMF"),
}


def act(s: Session, user: User, code: str, key: str, payload: dict) -> dict:
    st, role = _visible(s, user, code)
    if st.stage != "立项中":
        raise ServiceError(409, f"研究当前为「{st.stage}」，没有可推进的启动动作")
    if key == "prereview.run":
        return start_prereview(s, user, code)
    if key in ("materials.add", "params.update"):
        return add_material(s, user, code, payload)
    study, docs = inputs(st)
    findings = su.review_rules(study, docs, _others(s, st), today_cn())
    gs = su.gates(study, docs, findings)
    try:
        log, stage, text = su.apply_action(key, study, docs, gs, role, user.short, today_cn(), payload)
    except su.ActionError as e:
        raise ServiceError(403 if e.code == "forbidden" else 409, str(e)) from None
    old_stage = st.stage
    st.startup_log = log
    if stage:
        st.stage = stage
    side = SIDE_DOCS.get(key)
    if side and not (key == "ethics.record" and payload.get("decision") != "同意"):
        st.documents.append(Document(kind=side[0], title=side[1], status="生效", effective_on=today_cn(), source=side[2],
                                     uploaded_by=user.short))
    if key == "ethics.record" and payload.get("decision") == "同意":
        for d in st.documents:
            if d.status == "待审" and d.kind in ("方案", "知情同意书"):
                d.status = "生效"
    if key == "contract.sign":
        for d in st.documents:
            if d.kind == "合同" and d.status == "草稿":
                d.status, d.title = "生效", d.title.replace("（草案）", "")
    s.flush()
    ev = refresh(s, st)
    audit.record(s, actor=user, action=f"启动推进：{text}", target_type="study", target_id=st.code, study_id=st.id,
                 old={"stage": old_stage}, new={"stage": st.stage, "step": key} |
                 ({"decision": payload.get("decision")} if key == "ethics.record" else {}),
                 reason=str(payload.get("note") or "").strip()[:200])
    return {"ok": True, "stage": st.stage, "text": text, "next_actions": ev["next_actions"]}


def add_material(s: Session, user: User, code: str, payload: dict) -> dict:
    """补正：归档一份上传的文件（新版知情同意书会替代旧版），或修正立项参数。"""
    st, role = _visible(s, user, code)
    if not roles.can(role, "materials.add"):
        raise ServiceError(403, "补正材料需要 CRC、PI 或机构办角色")
    if st.stage != "立项中":
        raise ServiceError(409, f"研究当前为「{st.stage}」，受理后才能补正材料")
    changes: list[str] = []
    old_params, new_params = {}, {}
    uid = str(payload.get("upload_id") or "")
    if uid:
        up = uploads.get_mine(s, user, uid)
        kind = str(payload.get("kind") or up.guess_kind)
        replaced = []
        if kind in ("知情同意书", "方案"):
            for old in st.documents:
                if old.kind == kind and old.status not in ("已替代", "缺失"):
                    old.status = "已替代"
                    replaced.append(f"{old.kind} {old.version}".strip())
        doc = uploads.attach(s, st, up, user, kind=kind, version=str(payload.get("version") or ""),
                             meta=payload.get("meta") or {}, source="补正材料")
        changes.append(f"{doc.kind}：{doc.file_name}" + (f"（替代 {'、'.join(replaced)}）" if replaced else ""))
    allowed = {"target": "target_enrollment", "protocol_version": "protocol_version",
               "sponsor_protocol_no": "sponsor_protocol_no"}
    for k, v in (payload.get("params") or {}).items():
        if k not in allowed:
            continue
        col = allowed[k]
        if k == "target" and v not in ("", None):
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ServiceError(422, "目标例数应为整数") from None
        elif isinstance(v, str):
            v = v.strip()[:60]
        if getattr(st, col) == v or v in ("", None):
            continue
        old_params[k], new_params[k] = getattr(st, col), v
        setattr(st, col, v)
    label = {"target": "目标例数", "protocol_version": "方案版本", "sponsor_protocol_no": "方案编号"}
    if new_params:
        changes.append("立项参数：" + "、".join(f"{label[k]} {old_params[k]} → {new_params[k]}" for k in new_params))
    if not changes:
        raise ServiceError(422, "没有要补正的内容")
    s.flush()
    ev = refresh(s, st)
    audit.record(s, actor=user, action="补正材料" if uid else "修正立项参数", target_type="study", target_id=st.code,
                 study_id=st.id, old=old_params or None, new={"changes": changes} | new_params,
                 reason=str(payload.get("note") or "")[:200])
    return {"ok": True, "changes": changes, "next_actions": ev["next_actions"]}


def update_meta(s: Session, user: User, doc_id: int, meta: dict, note: str = "") -> dict:
    """人工修正文件关键要素（AI 抽错或没抽到时）。修正值来源记为"人工"，原值留痕。"""
    d = s.get(Document, doc_id)
    role = proposals.acting_role(s, user, d.study_id) if d else None
    if d is None or role is None:
        raise ServiceError(404, "没有这份文件，或当前身份无权查看")
    if not roles.can(role, "materials.add"):
        raise ServiceError(403, "修正文件要素需要 CRC、PI 或机构办角色")
    st = s.get(Study, d.study_id)
    if st.stage != "立项中":
        raise ServiceError(409, f"研究当前为「{st.stage}」，受理后、进入实施前才能修正")
    before = {k: v for k, v in (d.meta or {}).items() if k != "_src"}
    d.meta = uploads.merge_meta(d.kind, d.meta or {}, meta)
    after = {k: v for k, v in d.meta.items() if k != "_src"}
    changed = {k: after[k] for k in after if before.get(k) != after.get(k)}
    if not changed:
        raise ServiceError(422, "没有修改任何要素")
    if changed.get("version"):
        d.version = changed["version"]
    eff = changed.get("version_date") or changed.get("issued_on")
    if eff:
        d.effective_on = date.fromisoformat(eff)
    s.flush()
    refresh(s, st)
    audit.record(s, actor=user, action="修正文件要素", target_type="document", target_id=f"D#{d.id}", study_id=st.id,
                 old={k: before.get(k) for k in changed}, new=changed, reason=note.strip()[:200] or "人工核对原文后修正")
    return document(s, user, d.id)


# ---------------- read ----------------
def flow_view(s: Session, st: Study, role: str) -> dict | None:
    """研究页「研究创建与启动」卡片的数据。"""
    if st.stage not in FLOW_STAGES and not (st.startup_log or {}).get("kickoff"):
        return None
    ev = evaluate(s, st)
    p = s.scalar(select(Proposal).where(Proposal.action_key == "study.create", Proposal.target_id == str(st.id))
                 .order_by(Proposal.id.desc()))
    pre = st.prereview or None
    na = [a | {"mine": role in a["roles"]} for a in ev["next_actions"]]
    log = st.startup_log or {}
    return {"stage": st.stage, "findings": ev["findings"], "blockers": ev["blockers"], "lines": ev["lines"],
            "gates": ev["gates"], "next_actions": na, "clock": ev["clock"], "log": log,
            "application": (st.application or {}) | {"sponsor_protocol_no": st.sponsor_protocol_no,
                                                     "study_type": st.study_type, "hgr_required": st.hgr_required},
            "prereview": pre, "proposal": {"id": p.id, "code": p.code, "status": p.status} if p else None,
            "supplements": uploads.case_supplements(st) if roles.can(role, "materials.add") and st.stage == "立项中" else [],
            "case": (st.application or {}).get("case") or None, "doc_kinds": list(files.DOC_KINDS),
            "team_names": [m["name"] for m in team_of(st)],
            "schedule": entry.schedule_view(st, role),
            "ethics_decisions": list(su.ETHICS_DECISIONS), "can_prereview": roles.can(role, "startup.prereview")}


def document(s: Session, user: User, doc_id: int) -> dict:
    d = s.get(Document, doc_id)
    role = proposals.acting_role(s, user, d.study_id) if d else None
    if d is None or role is None:
        raise ServiceError(404, "没有这份文件，或当前身份无权查看")
    st = s.get(Study, d.study_id)
    return {"id": d.id, "ref": f"D#{d.id}", "kind": d.kind, "title": d.title, "version": d.version, "status": d.status,
            "effective_on": iso_date(d.effective_on), "source": d.source, "content": d.content or "",
            "uploaded_by": d.uploaded_by, "file": {"name": d.file_name, "size": d.file_size, "pages": d.file_pages,
                                                   "sha256": d.file_sha256, "note": d.text_note} if d.file_name else None,
            "elements": uploads.elements_view(d),
            "can_edit": bool(roles.can(role, "materials.add") and st.stage == "立项中" and elements.FIELDS.get(d.kind))}


def document_file(s: Session, user: User, doc_id: int) -> tuple[str, str]:
    d = s.get(Document, doc_id)
    if d is None or proposals.acting_role(s, user, d.study_id) is None or not d.file_path:
        raise ServiceError(404, "这份文件没有原件，或当前身份无权查看")
    return str(uploads.path_of(d.file_path)), d.file_name
