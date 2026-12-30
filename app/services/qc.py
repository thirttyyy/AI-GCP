"""访视后智能质控（第 4 步）。

    读取访视数据（只读）→ 规则核查 → 病程 AE 候选抽取（模型）+ 原句核对 → 逐条三段核验与 Query 草稿
        → 提案（CRC 审阅 → DM / CRA 签发）→ 写入 EDC 新 Query → 回读核验

- 结论行由规则引擎生成（workflow/qc.py），模型只写解释和 Query 草稿；模型失败时发现仍成立，
  用规则模板生成草稿并标"模型解释未完成"。
- 已有待回复的 Query 或进行中的提案时只记为提示，不重复生成。
- 同一规则连续被 CRC 判为误报达到上限后熔断：之后只提示、不生成提案，机构办可在设置页恢复。
"""
from __future__ import annotations

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent import steps
from app.agent.ae_extract import run_extract
from app.agent.llm_base import LLMFailure
from app.config import get_settings
from app.db import session_scope
from app.models import (AdverseEvent, DataQuery, EmrNote, LabResult, Proposal, QcRun, RuleState, Study, Subject, User,
                        Visit)
from app.services import jobs, llm as llm_service, proposals
from app.services.proposals import ExecError, ServiceError
from app.timeutil import iso_cn, iso_date, now_utc, today_cn
from app.web import views
from app.workflow import qc as rules

LIFECYCLE = "访视与 eCRF"
STEPS = [("read", "读取访视数据（只读）"), ("rules", "规则核查：窗口、检验、必填"),
         ("extract", "病程 AE 候选抽取（模型）+ 原句核对"), ("review", "逐条三段核验，起草 Query"), ("save", "生成提案，记录质控结果")]
RECENT_DAYS = 10

TASK_HINT = """本次任务：为一条访视后质控发现起草发给研究中心的 Query。
- draft：Query 正文，中文，不超过 120 字。先客观写明发现的问题（事实后标注资料编号），再提出需要研究中心核实、补充或由研究者判定的事项（参考："%s"）。不要替研究者下结论，不要写"建议判定为……"。
- explanation：这条发现依据哪些记录、有没有可能是误报（例如源记录不全、方案另有规定）。
- suggested_action：CRC 下一步要做什么（不超过 40 字）。"""


# ---------------- context ----------------
def _visit_dict(v: Visit, subj: Subject, today) -> dict:
    vs = views.visit_state(v, today)
    return {"id": v.id, "subject": subj.code, "seq": v.seq, "name": v.name, "day": v.day, "planned_on": v.planned_on,
            "window": (date.fromisoformat(vs["window"][0]), date.fromisoformat(vs["window"][1])),
            "actual_on": v.actual_on if vs["state"] in ("已完成", "超窗") else None, "ecrf": v.ecrf or {},
            "ref": f"V#{subj.code}-{v.seq}"}


def _visit_line(v: dict) -> str:
    s, e = v["window"]
    return (f"{v['name']}（方案日 D{v['day']}）计划 {iso_date(v['planned_on'])}，窗口 {iso_date(s)} ~ {iso_date(e)}，实际 "
            f"{iso_date(v['actual_on']) or '未完成'}；eCRF：{json.dumps(v['ecrf'], ensure_ascii=False)}")


def build_context(s: Session, visit: Visit) -> dict:
    subj = s.get(Subject, visit.subject_id)
    study = s.get(Study, subj.study_id)
    today = today_cn()
    v = _visit_dict(visit, subj, today)
    prev = next((x for x in sorted(subj.visits, key=lambda x: -x.seq) if x.seq < visit.seq), None)
    records: dict[str, str] = {}
    labels: dict[str, str] = {}
    records[v["ref"]] = _visit_line(v)
    labels[v["ref"]] = f"{v['name']} eCRF"
    start = (prev.actual_on + timedelta(days=1)) if prev and prev.actual_on else (v["window"][0] - timedelta(days=7))
    end = (v["actual_on"] or visit.planned_on) + timedelta(days=7)
    if prev:
        pv = _visit_dict(prev, subj, today)
        records[pv["ref"]] = _visit_line(pv)
        labels[pv["ref"]] = f"{pv['name']} eCRF"
    labs = []
    for lab in s.scalars(select(LabResult).where(LabResult.visit_id == visit.id).order_by(LabResult.id)).all():
        ref = f"L#{lab.id}"
        rng = f"{lab.ref_low:g}–{lab.ref_high:g}" if lab.ref_low is not None and lab.ref_high is not None else "—"
        records[ref] = f"{iso_date(lab.collected_on)} {lab.item} {lab.value:g} {lab.unit}（参考 {rng}）"
        labels[ref] = f"检验报告 {lab.collected_on.strftime('%m-%d')}"
        labs.append({"ref": ref, "item": lab.item, "value": lab.value, "unit": lab.unit, "ref_low": lab.ref_low,
                     "ref_high": lab.ref_high, "collected_on": lab.collected_on})
    notes = {}
    for n in s.scalars(select(EmrNote).where(EmrNote.subject_id == subj.id, EmrNote.written_on >= start,
                                             EmrNote.written_on <= end).order_by(EmrNote.written_on)).all():
        ref = f"N#{n.id}"
        records[ref] = f"{iso_date(n.written_on)} {n.kind}（{n.author}）：{n.text}"
        labels[ref] = f"{n.kind} {n.written_on.strftime('%m-%d')}"
        notes[ref] = {"text": n.text, "written_on": n.written_on, "kind": n.kind}
    aes, ae_texts = [], {}
    for ae in s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id == subj.id)).all():
        ref = f"A#{ae.code}"
        records[ref] = f"{ae.code} {ae.term}，发生 {iso_date(ae.onset_on)}，状态 {ae.status}"
        labels[ref] = f"AE 页 {ae.code}"
        aes.append({"ref": ref, "code": ae.code, "term": ae.term})
        ae_texts[ref] = f"{ae.term}（发生 {iso_date(ae.onset_on)}）"
    open_q = []
    for q in s.scalars(select(DataQuery).where(DataQuery.subject_id == subj.id, DataQuery.status != "已关闭")).all():
        qv = s.get(Visit, q.visit_id) if q.visit_id else None
        ref = f"Q#{q.code}"
        records[ref] = f"{q.code}（{q.status}）{q.text}"
        labels[ref] = f"Query {q.code}"
        open_q.append({"code": q.code, "visit_seq": qv.seq if qv else None, "text": q.text})
    for cl in (study.protocol or {}).get("clauses", []):
        ref = f"P#{cl['id']}"
        records[ref] = f"方案 §{cl['id']} p.{cl.get('page', '')} {cl['title']}：{cl['text']}"
        labels[ref] = f"方案 §{cl['id']}"
    return {"study": study, "subject": subj, "visit": v, "records": records, "labels": labels, "labs": labs,
            "notes": notes, "aes": aes, "ae_texts": ae_texts, "open_queries": open_q}


# ---------------- rule states ----------------
def rule_states(s: Session, study_id: int) -> dict[str, dict]:
    return {r.rule: {"rejects": r.rejects, "tripped": r.tripped}
            for r in s.scalars(select(RuleState).where(RuleState.study_id == study_id)).all()}


def _rule_row(s: Session, study_id: int, rule: str) -> RuleState:
    row = s.scalar(select(RuleState).where(RuleState.study_id == study_id, RuleState.rule == rule))
    if row is None:
        row = RuleState(study_id=study_id, rule=rule, rejects=0, tripped=False)
        s.add(row)
    return row


def _record_decision(s: Session, p: Proposal, user: User | None, rejected: bool) -> None:
    rule = (p.rule_id or "").split("@")[0]
    if rule not in rules.RULES:
        return
    row = _rule_row(s, p.study_id, rule)
    before = row.tripped
    st = rules.after_decision({"rejects": row.rejects or 0, "tripped": bool(row.tripped)}, rejected)
    row.rejects, row.tripped, row.updated_at = st["rejects"], st["tripped"], now_utc()
    if rejected:
        audit.record(s, action="质控规则被判为误报" + ("，已熔断" if st["tripped"] and not before else ""),
                     actor_type="system", actor_id="breaker", actor_name="系统", target_type="rule", target_id=rule,
                     study_id=p.study_id, trace_id=p.trace_id, new=st,
                     reason=f"{p.code} 被拒；连续 {st['rejects']} 次"
                            + (f"，达到 {rules.BREAKER_LIMIT} 次，之后该规则只提示、不生成提案" if st["tripped"] else ""))


def reset_rule(s: Session, user: User, study_code: str, rule: str) -> dict:
    found = views.study_for(s, user, study_code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    if not roles.can(user.role, "settings.manage"):
        raise ServiceError(403, "恢复规则需要机构办角色")
    st, _ = found
    row = s.scalar(select(RuleState).where(RuleState.study_id == st.id, RuleState.rule == rule))
    if row is None or not (row.tripped or row.rejects):
        raise ServiceError(409, "这条规则没有熔断")
    old = {"rejects": row.rejects, "tripped": row.tripped}
    row.rejects, row.tripped, row.updated_at = 0, False, now_utc()
    audit.record(s, actor=user, action="恢复质控规则", target_type="rule", target_id=rule, study_id=st.id, old=old,
                 new={"rejects": 0, "tripped": False}, reason="在变更控制下恢复自动生成提案")
    return {"rule": rule, "tripped": False}


def breaker_view(s: Session, user: User) -> list[dict]:
    vis = {st.id: st for st, _ in views.visible_studies(s, user)}
    rows = s.scalars(select(RuleState).where(RuleState.study_id.in_(list(vis) or [-1]))).all()
    return [{"study": vis[r.study_id].code, "rule": r.rule, "title": rules.RULES.get(r.rule, {}).get("title", r.rule),
             "rejects": r.rejects, "tripped": r.tripped, "limit": rules.BREAKER_LIMIT, "updated_at": iso_cn(r.updated_at)}
            for r in rows if r.rejects or r.tripped]


# ---------------- run ----------------
def _visible_visit(s: Session, user: User, visit_id: int) -> tuple[Visit, Subject, Study, str]:
    v = s.get(Visit, visit_id)
    subj = s.get(Subject, v.subject_id) if v else None
    role = proposals.acting_role(s, user, subj.study_id) if subj else None
    if v is None or role is None:
        raise ServiceError(404, "没有这个访视，或当前身份无权查看")
    return v, subj, s.get(Study, subj.study_id), role


def start_visit(s: Session, user: User, visit_id: int) -> dict:
    v, subj, study, role = _visible_visit(s, user, visit_id)
    if not roles.can(role, "visit.qc"):
        raise ServiceError(403, "访视后质控需要 CRC、DM 或 CRA 角色")
    if not v.actual_on:
        raise ServiceError(409, f"{subj.code} {v.name} 还没有完成，不能质控")
    if get_settings().permission_mode == "readonly":
        raise ServiceError(409, "只读模式：AI 只读取与提示，不生成提案")
    ids, uid = [v.id], user.id
    job = jobs.start("visit_qc", uid, STEPS, lambda j: _run(j, ids, uid), inline=get_settings().jobs_inline)
    return {"job": job.id, "visits": 1}


def start_batch(s: Session, user: User, study_code: str) -> dict:
    found = views.study_for(s, user, study_code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    st, role = found
    if not roles.can(role or user.role, "visit.qc"):
        raise ServiceError(403, "访视后质控需要 CRC、DM 或 CRA 角色")
    pending = [v["id"] for v in pending_visits(s, st)]
    if not pending:
        raise ServiceError(409, f"近 {RECENT_DAYS} 天完成的访视都已质控")
    uid = user.id
    job = jobs.start("visit_qc", uid, STEPS, lambda j: _run(j, pending, uid), inline=get_settings().jobs_inline)
    return {"job": job.id, "visits": len(pending)}


def pending_visits(s: Session, st: Study) -> list[dict]:
    today = today_cn()
    checked = set(s.scalars(select(QcRun.visit_id).where(QcRun.study_id == st.id)).all())
    rows = []
    for subj in st.subjects:
        for v in subj.visits:
            vs = views.visit_state(v, today)
            if vs["state"] in ("已完成", "超窗"):
                rows.append({"id": v.id, "actual_on": v.actual_on, "subject": subj.code, "name": v.name})
    return rules.recent_unchecked(rows, checked, today, RECENT_DAYS)


def _fallback_draft(f: dict) -> str:
    refs = "".join(f"[{r}]" for r in f["refs"] if not r.startswith("P#"))
    return f"{f['conclusion']}{refs}。{f['query_hint']}。"


def _review(f: dict, c: dict, client, trace: str) -> dict:
    """一条发现的三段核验；模型失败或草稿没过守卫时用规则模板，发现本身不受影响。"""
    if not getattr(client, "configured", True):
        return {"draft": _fallback_draft(f), "explanation": "", "checks": {}, "quotes": [], "confidence": "低",
                "problems": ["本地规则模式：请核对源记录并审阅模板草稿。"], "model": "本地规则", "action": ""}
    ctx = {"任务": "访视后质控：为这条质控发现写解释与 Query 草稿", "结论行": f["conclusion"],
           "规则": f"{f['rule_id']} {f['title']}", "受试者": f["subject"], "records": c["records"],
           "说明": "records 的键就是资料编号，引用时写成 [编号]。结论行由规则引擎生成，已经成立，不要改写它。"}
    trusted = list(c["records"].values()) + [f["conclusion"]]
    sources = {k: v for k, v in c["records"].items() if k.startswith("N#")}
    try:
        r = steps.run_review(ctx, llm=client, allowed_refs=set(c["records"]), trusted_numbers=trusted,
                             trusted_dates=list(c["records"].values()), purpose="visit_qc", trace_id=trace,
                             task_hint=TASK_HINT % f["query_hint"], quote_sources=sources or None)
    except LLMFailure as e:
        return {"draft": _fallback_draft(f), "explanation": "", "checks": {}, "quotes": [], "confidence": "低",
                "problems": [f"模型解释未完成（{e.code}），Query 草稿按规则模板生成"], "model": "仅规则", "action": ""}
    problems = list(r.problems)
    draft = r.draft
    if not draft:
        draft = _fallback_draft(f)
        problems.append("模型草稿未通过核对，Query 草稿按规则模板生成")
    return {"draft": draft, "explanation": r.explanation, "checks": r.checks, "quotes": [q.as_dict() for q in r.quotes],
            "confidence": r.confidence if r.draft else "低", "problems": problems, "model": r.model,
            "action": r.suggested_action, "rewritten": r.rewritten}


def _run(job: jobs.Job, visit_ids: list[int], user_id: str) -> dict:
    trace = "tr-" + secrets.token_hex(6)
    now = now_utc()
    plans = []
    job.progress("read", "running")
    with session_scope() as s:
        user = s.get(User, user_id)
        for vid in visit_ids:
            v = s.get(Visit, vid)
            c = build_context(s, v)
            st = c["study"]
            c["study_id"], c["study_code"], c["subject_id"] = st.id, st.code, c["subject"].id
            c["states"] = rule_states(s, st.id)
            c["open_props"], c["sent"] = {}, {}
            open_codes = set(s.scalars(select(DataQuery.code).where(DataQuery.study_id == st.id,
                                                                    DataQuery.status != "已关闭")).all())
            for p in s.scalars(select(Proposal).where(Proposal.action_key == "query.send", Proposal.study_id == st.id)).all():
                if p.status in proposals.OPEN:
                    c["open_props"][p.target_id] = p.code
                elif (p.final_payload or {}).get("query_code") in open_codes:
                    c["sent"][p.target_id] = p.final_payload["query_code"]
            audit.record(s, action="读取访视数据（只读）", actor_type="ai_service", target_type="visit",
                         target_id=c["visit"]["ref"], study_id=st.id, trace_id=trace, reason=f"为 {user.short} 做访视后质控",
                         new={"refs": sorted(c["records"])})
            plans.append(c)
        user_short = user.short
    job.label("read", f"读取访视数据（只读）· {len(plans)} 个访视")
    job.progress("read", "done")

    job.progress("rules", "running")
    for c in plans:
        c["findings"] = rules.check_visit(c["visit"], c["labs"], c["open_queries"], now)
    job.label("rules", f"规则核查：窗口、检验、必填 · {sum(len(c['findings']) for c in plans)} 条")
    job.progress("rules", "done")

    job.progress("extract", "running")
    client = llm_service.get_llm()
    extract_error = ""
    try:
        use_model = getattr(client, "configured", True)
        with_notes = [c for c in plans if c["notes"]] if use_model else []
        for c in with_notes:
            c["candidates"], c["rejected"] = [], []
            try:
                r = run_extract(client, notes=c["notes"], aes=c["ae_texts"], trace_id=trace)
                c["candidates"], c["rejected"] = r["candidates"], r["rejected"]
                c["findings"] += rules.ae_findings(c["visit"], c["candidates"], c["aes"])
            except LLMFailure as e:
                c["extract_error"] = extract_error = f"模型没有完成回答（{e.code}）"
        job.label("extract", "病程 AE 候选抽取（模型）+ 原句核对 · " +
                  (f"{sum(len(c.get('candidates', [])) for c in with_notes)} 个候选" if with_notes else "窗口内没有病程记录"))
        if not use_model:
            job.label("extract", "本地规则模式 · 跳过模型抽取")
        job.progress("extract", "failed" if extract_error else "done")

        todo = []
        for c in plans:
            for f in c["findings"]:
                if f["key"] in c["sent"]:
                    f["outcome"], f["reason"] = "hint", f"同一发现已发出 Query {c['sent'][f['key']]}，尚未关闭"
                elif f.get("covered_by"):
                    f["outcome"], f["reason"] = "hint", f"已有 Query {f['covered_by']}，不重复发出"
                elif f["key"] in c["open_props"]:
                    f["outcome"], f["reason"] = "hint", f"已有进行中的提案 {c['open_props'][f['key']]}"
                elif rules.tripped(c["states"], f["rule"]):
                    f["outcome"], f["reason"] = "hint", f"规则 {f['rule']} 已连续 {rules.BREAKER_LIMIT} 次被判为误报，暂停自动生成提案"
                else:
                    f["outcome"] = "proposal"
                    todo.append((f, c))
        job.progress("review", "running")
        job.label("review", f"逐条三段核验，起草 Query · {len(todo)} 条" if use_model else f"按规则模板起草 Query · {len(todo)} 条")
        if todo:
            with ThreadPoolExecutor(max_workers=min(4, len(todo))) as pool:
                results = list(pool.map(lambda fc: _review(fc[0], fc[1], client, trace), todo))
            for (f, _), r in zip(todo, results):
                f["review"] = r
        job.progress("review", "done")
    finally:
        llm_service.close(client)

    job.progress("save", "running")
    created: list[int] = []
    with session_scope() as s:
        user = s.get(User, user_id)
        for c in plans:
            study = s.get(Study, c["study_id"])
            for f in c["findings"]:
                if f["outcome"] != "proposal":
                    continue
                r = f.pop("review")
                quotes = ([f["quote"] | {"source": f["refs"][0]}] if f.get("quote") else []) + r["quotes"]
                ev_refs = list(dict.fromkeys(f["refs"] + [c["visit"]["ref"]]))
                evidence = [{"ref": k, "label": c["labels"].get(k, k), "text": c["records"][k]}
                            for k in ev_refs if k in c["records"]]
                p = proposals.create(
                    s, study=study, action_key="query.send", title=f"{f['subject']} {f['visit']} · {f['short']}",
                    conclusion=f["conclusion"], evidence=evidence, checks=r["checks"], quotes=quotes,
                    problems=r["problems"], confidence=r["confidence"], model=r["model"], target_type="finding",
                    target_id=f["key"], subject_code=f["subject"], lifecycle=LIFECYCLE, created_by=user,
                    trace_id=f"{trace}.{len(created) + 1}",           # own trace per proposal; the run's trace is the prefix
                    review_hours=72, rule_id=f["rule_id"],
                    ai_payload={"draft": r["draft"], "explanation": r["explanation"], "suggested_action": r["action"],
                                "ref_labels": c["labels"], "finding": {k: v for k, v in f.items() if k != "review"},
                                "visit_id": c["visit"]["id"], "rewritten": r.get("rewritten", False)})
                f["proposal_id"], f["proposal_code"] = p.id, p.code
                created.append(p.id)
            run = QcRun(study_id=c["study_id"], subject_id=c["subject_id"], visit_id=c["visit"]["id"], trace_id=trace,
                        run_by=user_short, run_at=now_utc(), findings=_jsonable(c["findings"]),
                        candidates=_jsonable(c.get("candidates", [])), rejected=_jsonable(c.get("rejected", [])),
                        notes=sorted(c["notes"]), model=getattr(client, "default_model", "") if use_model else "本地规则",
                        error=c.get("extract_error", ""))
            s.add(run)
            audit.record(s, action="访视后质控完成", actor_type="ai_service", target_type="visit",
                         target_id=c["visit"]["ref"], study_id=c["study_id"], trace_id=trace,
                         new={"findings": len(c["findings"]), "proposals": sum(f["outcome"] == "proposal" for f in c["findings"]),
                              "hints": sum(f["outcome"] == "hint" for f in c["findings"])},
                         reason=c.get("extract_error", "") or f"规则 {', '.join(sorted({f['rule'] for f in c['findings']})) or '无发现'}")
    job.progress("save", "done")
    first = plans[0]
    return {"study": first["study_code"], "visit_id": first["visit"]["id"], "visits": len(plans),
            "findings": sum(len(c["findings"]) for c in plans), "proposals": created,
            "proposal_id": created[0] if len(created) == 1 else None}


def _jsonable(x):
    return json.loads(json.dumps(x, ensure_ascii=False, default=str))


# ---------------- executor: write the query into the (simulated) EDC ----------------
def next_query_code(s: Session, year: int) -> str:
    n = 0
    for code in s.scalars(select(DataQuery.code).where(DataQuery.code.like(f"Q-{year}-%"))).all():
        try:
            n = max(n, int(code.rsplit("-", 1)[1]))
        except ValueError:
            continue
    return f"Q-{year}-{n + 1:03d}"


def _exec_query_create(s: Session, p: Proposal, user: User) -> None:
    f = (p.ai_payload or {}).get("finding") or {}
    visit = s.get(Visit, (p.ai_payload or {}).get("visit_id") or 0)
    if visit is None:
        raise ExecError("找不到这条发现对应的访视")
    subj = s.get(Subject, visit.subject_id)
    exists = s.scalar(select(func.count()).select_from(DataQuery).where(
        DataQuery.subject_id == subj.id, DataQuery.status != "已关闭", DataQuery.text == p.final_payload["export_text"]))
    if exists:
        raise ExecError("EDC 中已有内容相同的未关闭 Query，没有重复写入")
    today = today_cn()
    code = next_query_code(s, today.year)
    q = DataQuery(study_id=subj.study_id, subject_id=subj.id, visit_id=visit.id, code=code,
                  text=p.final_payload["export_text"], status="待回复", opened_on=today, due_on=today + timedelta(days=7),
                  opened_by=user.short, source="EDC")
    s.add(q)
    s.flush()
    p.final_payload = {**p.final_payload, "query_code": code}
    _record_decision(s, p, user, rejected=False)
    audit.record(s, actor=user, action="写入 EDC：发出 Query", target_type="query", target_id=code, study_id=subj.study_id,
                 trace_id=p.trace_id, new={"status": "待回复", "text": q.text, "rule": f.get("rule_id")},
                 reason="最后一个环节批准后，由系统以批准人的名义写入（适配器 edc.query_create）")


def _verify_query_create(s: Session, p: Proposal) -> tuple[bool, str]:
    code = (p.final_payload or {}).get("query_code")
    row = s.execute(select(DataQuery.status, DataQuery.text).where(DataQuery.code == code)).first() if code else None
    if row is None:
        return False, "回读不到这条 Query"
    ok = row.status == "待回复" and row.text == p.final_payload["export_text"]
    return ok, (f"EDC 中 {code} 状态为待回复，内容与批准版本一致" if ok else f"EDC 中 {code} 为「{row.status}」，内容不一致")


def _on_reject(s: Session, p: Proposal, user: User, reason: str) -> None:
    _record_decision(s, p, user, rejected=True)


def _detail(s: Session, p: Proposal) -> dict:
    ai = p.ai_payload or {}
    return {"finding": ai.get("finding") or {}, "visit_id": ai.get("visit_id"),
            "query_code": (p.final_payload or {}).get("query_code")}


proposals.EXECUTORS["edc.query_create"] = _exec_query_create
proposals.VERIFIERS["edc.query_create"] = _verify_query_create
proposals.ON_REJECT["query.send"] = _on_reject
proposals.DETAIL_EXTRAS["query.send"] = _detail


# ---------------- read ----------------
def study_visits(s: Session, user: User, code: str) -> dict:
    found = views.study_for(s, user, code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    st, role = found
    role = role or user.role
    today = today_cn()
    runs: dict[int, QcRun] = {}
    for r in s.scalars(select(QcRun).where(QcRun.study_id == st.id).order_by(QcRun.id)).all():
        runs[r.visit_id] = r
    props = {p.id: p for p in s.scalars(select(Proposal).where(Proposal.study_id == st.id,
                                                              Proposal.action_key == "query.send")).all()}
    lab_counts: dict[int, list] = {}
    for lab in s.scalars(select(LabResult).join(Visit, LabResult.visit_id == Visit.id)
                         .join(Subject, Visit.subject_id == Subject.id).where(Subject.study_id == st.id)).all():
        abnormal = (lab.ref_high is not None and lab.value > lab.ref_high) or (lab.ref_low is not None and lab.value < lab.ref_low)
        lab_counts.setdefault(lab.visit_id, []).append(abnormal)
    rows = []
    for subj in st.subjects:
        for v in subj.visits:
            vs = views.visit_state(v, today)
            if vs["state"] in ("不适用",):
                continue
            run = runs.get(v.id)
            qc_info = None
            if run:
                fs = run.findings or []
                qc_info = {"at": iso_cn(run.run_at), "by": run.run_by, "findings": len(fs),
                           "proposals": [{"id": f.get("proposal_id"), "code": f.get("proposal_code"),
                                          "status": props[f["proposal_id"]].status if f.get("proposal_id") in props else None}
                                         for f in fs if f.get("proposal_id")],
                           "hints": sum(1 for f in fs if f.get("outcome") == "hint")}
            labs = lab_counts.get(v.id, [])
            rows.append({"id": v.id, "subject": subj.code, "subject_status": subj.status, "seq": v.seq, "name": v.name,
                         "day": v.day, "planned_on": iso_date(v.planned_on), "window": vs["window"],
                         "actual_on": iso_date(v.actual_on), "state": vs["state"], "has_ecrf": bool(v.ecrf),
                         "labs": len(labs), "abnormal": sum(labs), "qc": qc_info,
                         "can_qc": vs["state"] in ("已完成", "超窗") and roles.can(role, "visit.qc")})
    pending = pending_visits(s, st)
    from app.services import entry
    return {"visits": rows, "pending": len(pending), "recent_days": RECENT_DAYS, "can_qc": roles.can(role, "visit.qc"),
            "entry": entry.entry_info(st, role), "schedule": entry.schedule_view(st, role), "stage": st.stage,
            "subjects": [{"id": x.id, "code": x.code} for x in st.subjects]}


def visit_detail(s: Session, user: User, visit_id: int) -> dict:
    v, subj, study, role = _visible_visit(s, user, visit_id)
    c = build_context(s, v)
    run = s.scalar(select(QcRun).where(QcRun.visit_id == v.id).order_by(QcRun.id.desc()))
    props = {}
    if run:
        ids = [f.get("proposal_id") for f in run.findings or [] if f.get("proposal_id")]
        props = {p.id: p for p in s.scalars(select(Proposal).where(Proposal.id.in_(ids or [-1]))).all()}
    vs = views.visit_state(v, today_cn())
    from app.services import entry
    return {"id": v.id, "study": study.code, "subject": subj.code, "subject_id": subj.id, "name": v.name, "seq": v.seq,
            "day": v.day, "entry": entry.entry_info(study, role),
            "planned_on": iso_date(v.planned_on), "window": vs["window"], "actual_on": iso_date(v.actual_on),
            "state": vs["state"], "ecrf": v.ecrf or {},
            "labs": [{"ref": x["ref"], "item": x["item"], "value": x["value"], "unit": x["unit"], "ref_low": x["ref_low"],
                      "ref_high": x["ref_high"], "collected_on": iso_date(x["collected_on"])} for x in c["labs"]],
            "notes": [{"ref": k, "written_on": iso_date(n["written_on"]), "kind": n["kind"], "text": n["text"]}
                      for k, n in c["notes"].items()],
            "aes": c["aes"], "open_queries": c["open_queries"],
            "qc": {"at": iso_cn(run.run_at), "by": run.run_by, "model": run.model, "error": run.error,
                   "findings": [f | ({"proposal_status": props[f["proposal_id"]].status} if f.get("proposal_id") in props else {})
                                for f in run.findings or []],
                   "candidates": run.candidates or [], "rejected": run.rejected or []} if run else None,
            "can_qc": vs["state"] in ("已完成", "超窗") and roles.can(role, "visit.qc"),
            "rules": {k: v2["title"] for k, v2 in rules.RULES.items()}}


def inbox_rows(s: Session, studies: list[Study]) -> list[dict]:
    out = []
    for st in studies:
        if st.stage != "实施中":
            continue
        pend = pending_visits(s, st)
        if pend:
            out.append({"study": st.code, "short_title": st.short_title, "count": len(pend),
                        "items": [f"{p['subject']} {p['name']}" for p in pend[:6]],
                        "oldest": min(p["actual_on"] for p in pend)})
    return out


__all__ = ["start_visit", "start_batch", "study_visits", "visit_detail", "reset_rule", "breaker_view", "inbox_rows",
           "build_context"]
