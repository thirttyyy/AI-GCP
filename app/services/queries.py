"""Query 与质量：列表、AI 草拟回复（第一个接真实模型的提案）、人工关闭。

草拟回复的流程：
1. 读取源记录（只读，记一条稽查）：Query 本身、所在访视及上一次访视的 eCRF、受试者的病程记录、该访视的检验、受试者的 AE。
2. steps.run_review：证据核验 / 反证核验 / 处置建议 → 综合；编号、数字、日期守卫；病程原句逐字核对。
3. 守卫通过且给出了草稿 → 生成提案，进入 CRC / PI 的待办；否则任务失败并留痕（"AI 草拟未通过核对"）。
写回 EDC 发生在人工批准之后（见 proposals.act），关闭 Query 永远由 DM / CRA 人工完成。
"""
from __future__ import annotations

import json
import secrets

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent import steps
from app.agent.llm_base import LLMFailure
from app.config import get_settings
from app.db import session_scope
from app.models import AdverseEvent, DataQuery, EmrNote, LabResult, Study, Subject, User, Visit
from app.services import jobs, llm as llm_service, proposals
from app.services.proposals import ServiceError, acting_role
from app.timeutil import iso_date, today_cn

JOB_STEPS = [("read", "读取源记录（只读）"), ("evidence", "证据核验"), ("counter", "反证核验"),
             ("disposition", "处置建议"), ("synth", "综合，并核对引用、数字、日期与原句")]

TASK_HINT = """本次任务：为数据管理员 / 监查员提出的 Query 草拟研究中心的回复。
- draft：回复正文，中文，不超过 150 字，以“经核实”开头，说明依据哪份源文件，事实后标注资料编号；
  资料不足以回答时，写明需要研究者补充或确认什么，不要编造。
- explanation：你核对了哪些记录、记录之间是否一致、有没有需要研究者判断的地方。
- suggested_action：CRC 下一步要做什么（不超过 40 字）。"""


def _query_visible(s: Session, user: User, code: str) -> tuple[DataQuery, str]:
    q = s.scalar(select(DataQuery).where(DataQuery.code == code))
    role = acting_role(s, user, q.study_id) if q else None
    if q is None or role is None:
        raise ServiceError(404, "没有这条 Query，或当前身份无权查看")
    return q, role


# ---------------- list ----------------
def study_queries(s: Session, user: User, study: Study, role: str) -> list[dict]:
    today = today_cn()
    rows = s.scalars(select(DataQuery).where(DataQuery.study_id == study.id).order_by(DataQuery.opened_on.desc())).all()
    subjects = {x.id: x.code for x in study.subjects}
    visits = {v.id: v.name for x in study.subjects for v in x.visits}
    out = []
    for q in rows:
        open_p = proposals.open_for_target(s, "query.answer", q.code)
        out.append({
            "code": q.code, "subject": subjects.get(q.subject_id), "visit": visits.get(q.visit_id), "text": q.text,
            "status": q.status, "opened_on": iso_date(q.opened_on), "opened_by": q.opened_by,
            "due_on": iso_date(q.due_on),
            "overdue_days": (today - q.due_on).days if q.status == "待回复" and q.due_on and q.due_on < today else 0,
            "answer": q.answer, "answered_by": q.answered_by, "answered_on": iso_date(q.answered_on),
            "closed_by": q.closed_by, "closed_on": iso_date(q.closed_on),
            "proposal": {"id": open_p.id, "code": open_p.code, "status": open_p.status} if open_p else None,
            "can_draft": q.status == "待回复" and roles.can(role, "query.answer"),
            "can_close": q.status == "已回复" and roles.can(role, "query.close")})
    return out


# ---------------- context ----------------
def build_context(s: Session, q: DataQuery) -> dict:
    """源记录 → 模型资料、可引用编号、可信数字 / 日期、可核对原句、写回 EDC 时的源文件名称。"""
    subj = s.get(Subject, q.subject_id) if q.subject_id else None
    records: dict[str, str] = {}
    labels: dict[str, str] = {}
    qref = f"Q#{q.code}"
    records[qref] = f"{iso_date(q.opened_on)} {q.opened_by} 提出：{q.text}"
    labels[qref] = "本 Query"
    if subj:
        visits = list(subj.visits)
        target = next((v for v in visits if v.id == q.visit_id), None)
        chosen: list[Visit] = []
        if target:
            prev = [v for v in visits if v.seq < target.seq]
            chosen = ([prev[-1]] if prev else []) + [target]
        for v in chosen:
            ref = f"V#{subj.code}-{v.seq}"
            records[ref] = (f"{v.name}（方案日 D{v.day}）计划 {iso_date(v.planned_on)}，实际 "
                            f"{iso_date(v.actual_on) or '未完成'}；eCRF：{json.dumps(v.ecrf or {}, ensure_ascii=False)}")
            labels[ref] = f"{v.name} eCRF"
        for n in s.scalars(select(EmrNote).where(EmrNote.subject_id == subj.id).order_by(EmrNote.written_on)).all():
            ref = f"N#{n.id}"
            records[ref] = f"{iso_date(n.written_on)} {n.kind}（{n.author}）：{n.text}"
            labels[ref] = f"{n.kind} {n.written_on.strftime('%m-%d')}"
        visit_ids = [v.id for v in chosen]
        if visit_ids:
            for lab in s.scalars(select(LabResult).where(LabResult.visit_id.in_(visit_ids))).all():
                ref = f"L#{lab.id}"
                rng = f"{lab.ref_low:g}–{lab.ref_high:g}" if lab.ref_low is not None and lab.ref_high is not None else "—"
                records[ref] = f"{iso_date(lab.collected_on)} {lab.item} {lab.value:g} {lab.unit}（参考 {rng}）"
                labels[ref] = f"检验报告 {lab.collected_on.strftime('%m-%d')}"
        for ae in s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id == subj.id)).all():
            ref = f"A#{ae.code}"
            records[ref] = (f"{ae.code} {ae.term}，发生 {iso_date(ae.onset_on)}，严重程度 {ae.severity or '未判定'}，"
                            f"转归 {ae.outcome or '—'}，状态 {ae.status}")
            labels[ref] = f"AE 页 {ae.code}"
    ctx = {"任务": "为 Query 草拟研究中心回复",
           "query": {"编号": qref, "提出日期": iso_date(q.opened_on), "提出人": q.opened_by, "内容": q.text},
           "受试者": {"编号": subj.code, "性别": subj.sex, "年龄": subj.age} if subj else None,
           "records": records,
           "说明": "records 的键就是资料编号，引用时写成 [编号]，例如 [" + next(iter(records)) + "]。"}
    trusted = list(records.values()) + ([str(subj.age)] if subj and subj.age else [])
    return {"ctx": ctx, "refs": set(records), "numbers": trusted, "dates": list(records.values()),
            "quote_sources": {k: v for k, v in records.items() if k.startswith("N#")}, "labels": labels,
            "evidence": [{"ref": k, "label": labels.get(k, k), "text": v} for k, v in records.items()],
            "subject": subj.code if subj else ""}


# ---------------- draft reply ----------------
def start_draft(s: Session, user: User, code: str) -> dict:
    q, role = _query_visible(s, user, code)
    if not roles.can(role, "query.answer"):
        raise ServiceError(403, "回复 Query 需要 CRC、PI 或 Sub-I 角色")
    if q.status != "待回复":
        raise ServiceError(409, f"这条 Query 当前为「{q.status}」，不需要回复")
    existing = proposals.open_for_target(s, "query.answer", q.code)
    if existing:
        return {"proposal_id": existing.id, "existing": True}
    if get_settings().permission_mode == "readonly":
        raise ServiceError(409, "只读模式：AI 只读取与提示，不生成提案")
    qid, uid = q.id, user.id                    # plain values: the job may outlive this request's session
    job = jobs.start("query_reply", uid, JOB_STEPS, lambda j: _run(j, qid, uid), inline=get_settings().jobs_inline)
    return {"job": job.id}


def _run(job: jobs.Job, query_id: int, user_id: str) -> dict:
    trace = "tr-" + secrets.token_hex(6)
    job.progress("read", "running")
    with session_scope() as s:
        q = s.get(DataQuery, query_id)
        user = s.get(User, user_id)
        c = build_context(s, q)
        audit.record(s, action="读取源记录（只读）", actor_type="ai_service", target_type="query", target_id=q.code,
                     study_id=q.study_id, trace_id=trace, reason=f"为 {user.short} 草拟 Query 回复",
                     new={"refs": sorted(c["refs"])})
        study_id, code = q.study_id, q.code
    job.progress("read", "done")

    client = llm_service.get_llm()
    try:
        r = steps.run_review(c["ctx"], llm=client, allowed_refs=c["refs"], trusted_numbers=c["numbers"],
                             trusted_dates=c["dates"], purpose="query_reply", trace_id=trace, task_hint=TASK_HINT,
                             quote_sources=c["quote_sources"], on_progress=job.progress)
    except LLMFailure as f:
        with session_scope() as s:
            audit.record(s, action="AI 草拟失败（模型未完成回答）", actor_type="ai_service", target_type="query",
                         target_id=code, study_id=study_id, trace_id=trace, reason=f"{f.code} {f.detail}".strip())
        raise jobs.JobError("模型没有完成回答" + ("：尚未配置模型服务" if f.code == "NOT_CONFIGURED" else f"（{f.code}）") +
                            "。可以稍后重试，或直接在 EDC 中人工回复。") from None
    finally:
        llm_service.close(client)

    if not r.draft:
        with session_scope() as s:
            audit.record(s, action="AI 草拟未通过核对", actor_type="ai_service", target_type="query", target_id=code,
                         study_id=study_id, trace_id=trace, reason="；".join(r.problems) or "模型没有给出草稿")
        raise jobs.JobError("AI 草稿没有通过引用 / 数字 / 日期核对" + ("：" + "；".join(r.problems[:3]) if r.problems else "") +
                            "。可以重试，或直接在 EDC 中人工回复。")

    with session_scope() as s:
        q = s.get(DataQuery, query_id)
        existing = proposals.open_for_target(s, "query.answer", q.code)
        if existing:                                    # someone else got there first
            return {"proposal_id": existing.id, "existing": True}
        p = proposals.create(
            s, study=s.get(Study, q.study_id), action_key="query.answer",
            title=f"{q.code} 回复草稿 · {c['subject']}", conclusion=f"{q.code}（{c['subject']}）：{q.text}",
            evidence=[e for e in c["evidence"] if e["ref"] in set(r.cited) or e["ref"].startswith("Q#")] or c["evidence"],
            checks=r.checks, quotes=[x.as_dict() for x in r.quotes], problems=r.problems, confidence=r.confidence,
            model=r.model, target_type="query", target_id=q.code, subject_code=c["subject"], lifecycle="Query 与质量",
            created_by=s.get(User, user_id), trace_id=trace,
            ai_payload={"draft": r.draft, "explanation": r.explanation, "suggested_action": r.suggested_action,
                        "ref_labels": c["labels"], "rewritten": r.rewritten})
        return {"proposal_id": p.id}


# ---------------- close (human only) ----------------
def close(s: Session, user: User, code: str, note: str = "") -> dict:
    q, role = _query_visible(s, user, code)
    if not roles.can(role, "query.close"):
        raise ServiceError(403, "关闭 Query 需要 DM 或 CRA 角色")
    if q.status != "已回复":
        raise ServiceError(409, f"这条 Query 当前为「{q.status}」，只有已回复的 Query 可以关闭")
    old = {"status": q.status}
    q.status, q.closed_by, q.closed_on = "已关闭", user.short, today_cn()
    audit.record(s, actor=user, action="关闭 Query（人工）", target_type="query", target_id=q.code, study_id=q.study_id,
                 old=old, new={"status": q.status}, reason=note.strip()[:200] or "已核对研究中心回复")
    s.flush()
    return {"code": q.code, "status": q.status}
