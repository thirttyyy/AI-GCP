"""SAE 报告草拟与研究者电子签名（第 5 步）。

    SAE 待上报 ─▶ AI 草拟（代码预填事实字段 + 模型起草事件描述，编号 / 数字 / 日期 / 原句核对）
        ─▶ CRC 核对事实与叙述（可修改，留痕）─▶ PI 填写医学判断并电子签名 ─▶ 写入安全报告记录，回读核验

字段分工见 workflow.sae：医学判断（严重程度、与研究药物的关系、预期性、对研究药物采取的措施）AI 不预填，
CRC 不能填写，只有主要研究者在签署环节填写。三份快照（AI 原稿 / CRC 核对版 / PI 签署版）都保留。
"""
from __future__ import annotations

import secrets
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent import sae_draft
from app.agent.llm_base import LLMFailure
from app.config import get_settings
from app.db import session_scope
from app.models import AdverseEvent, EmrNote, Exposure, LabResult, Proposal, Study, Subject, User
from app.services import jobs, llm as llm_service, proposals
from app.services.proposals import ExecError, ServiceError
from app.timeutil import UTC, fmt_cn, iso_cn, iso_date, now_utc
from app.workflow import sae as wsae

LIFECYCLE = "AE/SAE 安全"
STEPS = [("read", "读取 AE 页、病程、检验与用药记录（只读）"), ("facts", "代码预填事实字段并标注来源"),
         ("narrative", "模型起草事件描述"), ("verify", "核对编号、数字、日期与病程原句"),
         ("save", "生成 SAE 报告提案：CRC 核对 → PI 判断并签名")]
BLANK_STEPS = STEPS[:2] + [("narrative", "空白模板：事件描述由研究团队填写"), ("save", STEPS[4][1])]
REPORTABLE = ("待上报", "待判定")


def _utc(dt):
    return dt.replace(tzinfo=UTC) if dt is not None and dt.tzinfo is None else dt


def _visible_ae(s: Session, user: User, ae_id: int) -> tuple[AdverseEvent, Subject, Study, str]:
    ae = s.get(AdverseEvent, ae_id)
    subj = s.get(Subject, ae.subject_id) if ae else None
    role = proposals.acting_role(s, user, subj.study_id) if subj else None
    if ae is None or role is None:
        raise ServiceError(404, "没有这个不良事件，或当前身份无权查看")
    return ae, subj, s.get(Study, subj.study_id), role


def _outcome(v: str) -> str:
    opts = wsae.EDITABLE["outcome"][1]
    return next((o for o in sorted(opts, key=len, reverse=True) if (v or "").startswith(o)), "未知")


# ---------------- context: facts with sources ----------------
def build_context(s: Session, ae: AdverseEvent) -> dict:
    subj = s.get(Subject, ae.subject_id)
    st = s.get(Study, subj.study_id)
    records: dict[str, str] = {}
    labels: dict[str, str] = {}
    aref = f"A#{ae.code}"
    aware = _utc(ae.aware_at)
    records[aref] = (f"{ae.code} {ae.term}，发生 {iso_date(ae.onset_on)}，严重性标准：{ae.serious_criteria or '—'}，"
                     f"研究团队获知 {fmt_cn(aware, '%Y-%m-%d %H:%M') if aware else '—'}，转归：{ae.outcome or '—'}")
    labels[aref] = f"AE 页 {ae.code}"
    exps = s.scalars(select(Exposure).where(Exposure.subject_id == subj.id)
                     .order_by(Exposure.given_on, Exposure.id)).all()
    drugs = []
    for e in exps:
        ref = f"R#EX-{e.id}"
        dose = f"{e.dose} {e.unit}".strip()
        records[ref] = (f"{iso_date(e.given_on)} {e.cycle} {e.drug} {dose} {e.route}".strip()
                        + (f"，至 {iso_date(e.end_on)}" if e.end_on else ""))
        labels[ref] = f"用药记录 {e.given_on.strftime('%m-%d')}"
        drugs.append({"ref": ref, "drug": e.drug, "dose": dose, "route": e.route, "cycle": e.cycle,
                      "given_on": iso_date(e.given_on), "end_on": iso_date(e.end_on)})
    before = [e for e in exps if e.given_on <= ae.onset_on]
    last = max(before, key=lambda e: (min(e.end_on or e.given_on, ae.onset_on), e.id)) if before else None
    lab_rows = []
    for lab in s.scalars(select(LabResult).where(LabResult.subject_id == subj.id,
                                                 LabResult.collected_on >= ae.onset_on - timedelta(days=14))
                         .order_by(LabResult.collected_on, LabResult.id)).all():
        ref = f"L#{lab.id}"
        rng = f"{lab.ref_low:g}–{lab.ref_high:g}" if lab.ref_low is not None and lab.ref_high is not None else "—"
        abnormal = (lab.ref_high is not None and lab.value > lab.ref_high) or (lab.ref_low is not None and lab.value < lab.ref_low)
        records[ref] = f"{iso_date(lab.collected_on)} {lab.item} {lab.value:g} {lab.unit}（参考 {rng}）"
        labels[ref] = f"检验报告 {lab.collected_on.strftime('%m-%d')}"
        lab_rows.append({"ref": ref, "item": lab.item, "value": f"{lab.value:g} {lab.unit}".strip(), "range": rng,
                         "on": iso_date(lab.collected_on), "abnormal": abnormal})
    notes, note_rows = {}, []
    for n in s.scalars(select(EmrNote).where(EmrNote.subject_id == subj.id,
                                             EmrNote.written_on >= ae.onset_on - timedelta(days=7))
                       .order_by(EmrNote.written_on, EmrNote.id)).all():
        ref = f"N#{n.id}"
        records[ref] = f"{iso_date(n.written_on)} {n.kind}（{n.author}）：{n.text}"
        labels[ref] = f"{n.kind} {n.written_on.strftime('%m-%d')}"
        notes[ref] = n.text
        note_rows.append({"ref": ref, "on": iso_date(n.written_on), "kind": n.kind, "text": n.text})
    clauses = [c for c in (st.protocol or {}).get("clauses", []) if "严重不良事件" in c.get("title", "")]
    for c in clauses:
        ref = f"P#{c['id']}"
        records[ref] = f"方案 §{c['id']} {c['title']}：{c['text']}"
        labels[ref] = f"方案 §{c['id']}"
    due = _utc(ae.report_due_at)
    facts = [
        {"group": "研究", "label": "研究", "value": f"{st.code} · {st.short_title or st.title}"},
        {"group": "研究", "label": "方案编号 / 申办方", "value": f"{st.sponsor_protocol_no or '—'} · {st.sponsor or '—'}"},
        {"group": "研究", "label": "主要研究者", "value": st.pi_name or "—"},
        {"group": "受试者", "label": "受试者", "value": f"{subj.code}（{subj.sex or '—'}，{subj.age if subj.age is not None else '—'} 岁）"},
        {"group": "受试者", "label": "知情同意 / 首次给药",
         "value": f"{iso_date(subj.consented_on) or '—'}（{subj.consent_version or '—'}） / {iso_date(subj.day1) or '—'}"},
        {"group": "事件", "label": "事件名称", "value": ae.term, "ref": aref},
        {"group": "事件", "label": "发生日期", "value": iso_date(ae.onset_on), "ref": aref},
        {"group": "事件", "label": "严重性标准", "value": ae.serious_criteria or "—", "ref": aref},
        {"group": "事件", "label": "研究团队获知", "value": fmt_cn(aware, "%Y-%m-%d %H:%M") if aware else "—", "ref": aref},
        {"group": "事件", "label": "报告时限", "value": fmt_cn(due, "%Y-%m-%d %H:%M") if due else "—"},
        {"group": "研究用药", "label": "末次给药（事件发生前）",
         "value": (f"{iso_date(min(last.end_on or last.given_on, ae.onset_on))} · {last.drug} {last.dose} {last.unit}".strip()
                   if last else "没有用药记录"), "ref": f"R#EX-{last.id}" if last else None},
    ]
    numbers = [subj.age] + list(records.values())
    dates = [subj.consented_on, subj.day1, ae.onset_on, aware, due] + list(records.values())
    model_ctx = {"研究": {"编号": st.code, "名称": st.title, "方案编号": st.sponsor_protocol_no, "申办方": st.sponsor},
                 "受试者": {"编号": subj.code, "性别": subj.sex, "年龄": subj.age, "知情同意日期": iso_date(subj.consented_on),
                         "首次给药日": iso_date(subj.day1)},
                 "事件": {"编号": aref, "名称": ae.term}, "资料": records}
    return {"study": st, "subject": subj, "records": records, "labels": labels, "facts": facts, "drugs": drugs,
            "labs": lab_rows, "notes": note_rows, "quote_sources": notes, "numbers": numbers, "dates": dates,
            "model_ctx": model_ctx, "last": last, "aref": aref}


def template_narrative(ae: AdverseEvent, c: dict) -> str:
    """模型不可用或叙述未通过核对时，按结构化数据生成的叙述（只用记录里的事实）。"""
    subj, last = c["subject"], c["last"]
    parts = [f"受试者 {subj.code}（{subj.sex}，{subj.age} 岁）于 {iso_date(subj.consented_on)} 签署知情同意，"
             f"{iso_date(subj.day1)} 首次给药。"]
    if last:
        parts.append(f"事件发生前末次研究用药为 {iso_date(min(last.end_on or last.given_on, ae.onset_on))} "
                     f"{last.drug} {last.dose} {last.unit} [R#EX-{last.id}]。".replace("  ", " "))
    parts.append(f"{iso_date(ae.onset_on)} 发生{ae.term} [{c['aref']}]，严重性标准：{ae.serious_criteria or '—'}。")
    notes = c["notes"]
    if notes:
        parts.append(f"相关病程见 [{notes[-1]['ref']}]。")
    aware = _utc(ae.aware_at)
    if aware:
        parts.append(f"研究团队于 {fmt_cn(aware, '%Y-%m-%d %H:%M')} 获知。")
    parts.append(f"目前转归：{ae.outcome or '未知'}。")
    return "".join(parts)


# ---------------- start ----------------
def start_draft(s: Session, user: User, ae_id: int, *, blank: bool = False) -> dict:
    ae, subj, st, role = _visible_ae(s, user, ae_id)
    if not roles.can(role, "sae.draft"):
        raise ServiceError(403, "整理 SAE 报告需要 CRC、PI 或研究者角色")
    if not ae.serious:
        raise ServiceError(409, f"{ae.code} 不是严重不良事件，不需要 SAE 报告")
    if ae.status not in REPORTABLE:
        raise ServiceError(409, f"{ae.code} 当前为「{ae.status}」，不需要再草拟首次报告")
    existing = proposals.open_for_target(s, "sae.report", str(ae.id))
    if existing:
        return {"proposal_id": existing.id}
    if get_settings().permission_mode == "readonly":
        raise ServiceError(409, "只读模式：AI 只读取与提示，不生成提案")
    aid, uid = ae.id, user.id
    job = jobs.start("sae_draft", uid, BLANK_STEPS if blank else STEPS, lambda j: _run(j, aid, uid, blank),
                     inline=get_settings().jobs_inline)
    return {"job": job.id}


def _run(job: jobs.Job, ae_id: int, user_id: str, blank: bool) -> dict:
    trace = "tr-" + secrets.token_hex(6)
    job.progress("read", "running")
    with session_scope() as s:
        ae = s.get(AdverseEvent, ae_id)
        user = s.get(User, user_id)
        c = build_context(s, ae)
        audit.record(s, action="读取 SAE 相关记录（只读）", actor_type="ai_service", target_type="ae",
                     target_id=c["aref"], study_id=c["study"].id, trace_id=trace, reason=f"为 {user.short} 草拟 SAE 报告",
                     new={"records": sorted(c["records"])})
        template = template_narrative(ae, c)
        ctx = {k: c[k] for k in ("records", "labels", "facts", "drugs", "labs", "notes", "quote_sources", "numbers",
                                 "dates", "model_ctx", "aref")}
    job.progress("read", "done")
    job.progress("facts", "done")

    result = None
    problems: list[str] = []
    model = ""
    if not blank:
        job.progress("narrative", "running")
        client = llm_service.get_llm()
        try:
            result = sae_draft.draft(client, context=ctx["model_ctx"], allowed_refs=set(ctx["records"]),
                                     trusted_numbers=ctx["numbers"], trusted_dates=ctx["dates"],
                                     quote_sources=ctx["quote_sources"], trace_id=trace)
            model = result.model
            problems = result.problems
            job.progress("narrative", "done")
        except LLMFailure as f:
            job.progress("narrative", "failed")
            problems = ["模型没有完成回答（" + ("尚未配置模型服务" if f.code == "NOT_CONFIGURED" else f.code) + "），已改用模板叙述"]
        finally:
            llm_service.close(client)
        job.progress("verify", "done")
    else:
        job.progress("narrative", "done")

    job.progress("save", "running")
    with session_scope() as s:
        ae = s.get(AdverseEvent, ae_id)
        user = s.get(User, user_id)
        st = s.get(Study, s.get(Subject, ae.subject_id).study_id)
        used_template = not blank and not (result and result.ok)
        draft = "" if blank else (result.narrative if result and result.ok else template)
        quotes = [q.as_dict() for q in (result.quotes if result else [])]
        if result and not result.ok and not any(p.startswith("模型") for p in problems):
            problems = problems + ["AI 叙述未通过核对，已改用按结构化数据生成的模板叙述，请补充病程经过"]
        due = _utc(ae.report_due_at)
        clock = wsae.clock(_utc(ae.aware_at), due, now_utc())
        left_h = (due - now_utc()).total_seconds() / 3600 if due else 24
        if blank:
            confidence = "低"
        elif used_template:
            confidence = "低"
        elif problems:
            confidence = "中"
        else:
            confidence = "高"
        conclusion = (f"{s.get(Subject, ae.subject_id).code} {ae.code}「{ae.term}」{ae.serious_criteria or '严重不良事件'}，"
                      f"{clock['text']}。事实字段已由系统预填并标注来源；严重程度、与研究药物的关系、预期性、"
                      f"对研究药物采取的措施由主要研究者在签署环节填写。")
        evidence = [{"ref": ref, "label": ctx["labels"].get(ref, ref), "text": txt} for ref, txt in ctx["records"].items()]
        n_facts = sum(1 for f in ctx["facts"] if f.get("ref"))
        checks = {"facts": f"系统从 AE 页、病程、检验与用药记录预填 {len(ctx['facts'])} 项事实，其中 {n_facts} 项标注了来源编号。",
                  "narrative": ("空白模板：事件描述由研究团队填写。" if blank else
                                "模板叙述（模型叙述未通过核对或模型不可用）。" if used_template else
                                "模型叙述通过编号、数字、日期核对，未出现医学判断" + ("；部分原句未核对上" if problems else "") + "。")}
        p = proposals.create(
            s, study=st, action_key="sae.report", title=f"SAE 报告 · {s.get(Subject, ae.subject_id).code} {ae.term}",
            conclusion=conclusion, evidence=evidence, checks=checks, quotes=quotes, problems=problems,
            confidence=confidence, model=model or ("模板" if not blank else "空白模板"), target_type="ae",
            target_id=str(ae.id), subject_code=s.get(Subject, ae.subject_id).code, lifecycle=LIFECYCLE,
            created_by=user, trace_id=trace, review_hours=max(2, int(left_h)), rule_id="SOP sae-reporting",
            ai_payload={"draft": draft, "fields": {"report_type": "首次报告", "outcome": _outcome(ae.outcome)},
                        "facts": ctx["facts"], "drugs": ctx["drugs"], "labs": ctx["labs"], "notes": ctx["notes"],
                        "ref_labels": ctx["labels"], "template": used_template, "blank": blank,
                        "template_text": template,
                        "explanation": "事实字段由代码从源记录预填；事件描述" + ("留空，由研究团队填写" if blank else
                                       "按结构化数据生成" if used_template else "由模型起草并通过核对") +
                                       "。医学判断由主要研究者完成，AI 不预填。",
                        "suggested_action": "CRC 核对事实与叙述 → PI 填写医学判断并电子签名"})
        out = {"proposal_id": p.id}
    job.progress("save", "done")
    return out


# ---------------- proposal hooks ----------------
def _validate(s: Session, p: Proposal, role: str, stage, fields: dict) -> dict:
    try:
        return wsae.validate(stage.kind if stage else "", fields, proposals.current_fields(p))
    except wsae.FieldError as e:
        raise ServiceError(403 if e.code == "forbidden" else 422, str(e)) from None


def _exec_sae(s: Session, p: Proposal, user: User) -> None:
    ae = s.get(AdverseEvent, int(p.target_id))
    if ae is None:
        raise ExecError("找不到这个不良事件")
    if ae.status not in REPORTABLE:
        raise ExecError(f"该事件当前为「{ae.status}」，没有写入")
    f = p.final_payload.get("fields") or {}
    lack = [wsae.JUDGEMENT[k][0] for k in wsae.JUDGEMENT if not f.get(k)]
    if lack:
        raise ExecError("缺少医学判断：" + "、".join(lack))
    old = {"status": ae.status, "severity": ae.severity, "causality": ae.causality, "expectedness": ae.expectedness,
           "action_taken": ae.action_taken, "outcome": ae.outcome}
    now = now_utc()
    ae.severity, ae.causality, ae.expectedness, ae.action_taken = (f["severity"], f["causality"], f["expectedness"],
                                                                   f["action_taken"])
    if f.get("outcome") and not (ae.outcome or "").startswith(f["outcome"]):
        ae.outcome = f["outcome"]
    ae.status, ae.reported_at = "已上报", now
    sig = p.final_payload.get("signature") or {}
    ae.report = {"proposal": p.code, "report_type": f.get("report_type", "首次报告"), "fields": f,
                 "narrative": p.final_payload.get("export_text", ""), "signed_by": user.name, "signed_role": "PI",
                 "signed_at": iso_cn(now), "content_hash": sig.get("content_hash", ""),
                 "susar": wsae.susar_hint(f)}
    s.flush()
    audit.record(s, actor=user, action="写入安全报告：SAE 报告已签署并提交", target_type="ae", target_id=f"A#{ae.code}",
                 study_id=p.study_id, trace_id=p.trace_id, old=old,
                 new={"status": ae.status} | {k: f[k] for k in wsae.JUDGEMENT} | {"outcome": ae.outcome},
                 reason="最后一个环节批准后，由系统以签署人的名义写入（适配器 safety.sae_report）"
                        + ("；" + wsae.susar_hint(f) if wsae.susar_hint(f) else ""))


def _verify_sae(s: Session, p: Proposal) -> tuple[bool, str]:
    ae = s.get(AdverseEvent, int(p.target_id))
    if ae is None:
        return False, "回读不到这个不良事件"
    s.refresh(ae)
    f = p.final_payload.get("fields") or {}
    same = all(getattr(ae, k) == f.get(k) for k in wsae.JUDGEMENT)
    ok = ae.status == "已上报" and same and ae.reported_at is not None
    return ok, ("安全报告记录中状态为已上报，医学判断与签署版本一致" if ok
                else f"安全报告记录中状态为「{ae.status}」，医学判断与签署版本{'一致' if same else '不一致'}")


def _detail(s: Session, p: Proposal) -> dict:
    ae = s.get(AdverseEvent, int(p.target_id))
    if ae is None:
        return {}
    subj = s.get(Subject, ae.subject_id)
    ai = p.ai_payload or {}
    fields = proposals.current_fields(p)
    return {"ae": {"id": ae.id, "code": ae.code, "term": ae.term, "subject": subj.code, "onset_on": iso_date(ae.onset_on),
                   "serious_criteria": ae.serious_criteria, "status": ae.status, "aware_at": iso_cn(_utc(ae.aware_at)),
                   "report_due_at": iso_cn(_utc(ae.report_due_at)), "reported_at": iso_cn(_utc(ae.reported_at))},
            "facts": ai.get("facts") or [], "drugs": ai.get("drugs") or [], "labs": ai.get("labs") or [],
            "notes": ai.get("notes") or [], "options": wsae.options(), "template": ai.get("template", False),
            "blank": ai.get("blank", False), "template_text": ai.get("template_text", ""),
            "clock": wsae.clock(_utc(ae.aware_at), _utc(ae.report_due_at), now_utc(), _utc(ae.reported_at)),
            "susar": wsae.susar_hint(fields), "report": ae.report or None}


proposals.EXECUTORS["safety.sae_report"] = _exec_sae
proposals.VERIFIERS["safety.sae_report"] = _verify_sae
proposals.VALIDATORS["sae.report"] = _validate
proposals.DETAIL_EXTRAS["sae.report"] = _detail
proposals.CHECK_LABELS |= {"facts": "事实字段", "narrative": "事件描述核对"}


# ---------------- safety tab ----------------
def safety_view(s: Session, user: User, code: str) -> dict:
    from app.services import entry
    from app.web import views
    found = views.study_for(s, user, code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    st, role = found
    role = role or user.role
    subj = {x.id: x for x in st.subjects}
    rows = []
    props = {}
    for p in s.scalars(select(Proposal).where(Proposal.study_id == st.id, Proposal.action_key == "sae.report")
                       .order_by(Proposal.id)).all():
        props[p.target_id] = p
    now = now_utc()
    for ae in s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id.in_(list(subj) or [-1]))
                        .order_by(AdverseEvent.serious.desc(), AdverseEvent.onset_on.desc())).all():
        p = props.get(str(ae.id))
        rows.append({"id": ae.id, "code": ae.code, "subject": subj[ae.subject_id].code, "subject_id": ae.subject_id,
                     "term": ae.term, "onset_on": iso_date(ae.onset_on), "serious": ae.serious,
                     "serious_criteria": ae.serious_criteria, "severity": ae.severity, "causality": ae.causality,
                     "expectedness": ae.expectedness, "action_taken": ae.action_taken, "outcome": ae.outcome,
                     "status": ae.status, "source": ae.source, "aware_at": iso_cn(_utc(ae.aware_at)),
                     "report_due_at": iso_cn(_utc(ae.report_due_at)),
                     "clock": wsae.clock(_utc(ae.aware_at), _utc(ae.report_due_at), now, _utc(ae.reported_at))
                     if ae.serious else None,
                     "proposal": {"id": p.id, "code": p.code, "status": p.status} if p else None,
                     "report": ae.report or None,
                     "can_draft": ae.serious and ae.status in REPORTABLE and roles.can(role, "sae.draft")
                     and not (p and p.status in proposals.OPEN)})
    return {"aes": rows, "can_draft": roles.can(role, "sae.draft"), "entry": entry.entry_info(st, role),
            "subjects": [{"id": x.id, "code": x.code} for x in st.subjects]}


__all__ = ["start_draft", "safety_view", "build_context", "template_narrative"]
