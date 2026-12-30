"""提案服务：创建、审批、执行写入、回读核验、过期升级、序列化。

状态判断全部交给 workflow.machine（纯逻辑）；这里负责落库、留痕和调用写入适配器。
写入只在最后一个环节被批准后发生，以批准人的名义执行，AI 服务账号从不写业务数据。
"""
from __future__ import annotations

import hashlib
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent.steps import STEP_LABELS, export_text
from app.config import get_settings
from app.models import AuditEvent, DataQuery, Proposal, Study, User
from app.timeutil import iso_cn, now_utc, today_cn
from app.web import views
from app.workflow import machine
from app.workflow.machine import Stage

OPEN = machine.PENDING | {machine.DRAFT}


class ServiceError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


class ExecError(Exception):
    pass


def _sha(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def stages_of(p: Proposal) -> tuple[Stage, ...]:
    return tuple(Stage(kind=x["kind"], roles=tuple(x["roles"]), label=x["label"], meaning=x.get("meaning", ""))
                 for x in p.stages or [])


def acting_role(s: Session, user: User, study_id: int) -> str | None:
    """当前身份在这个研究里的角色；看不到这个研究时返回 None。"""
    for st, role in views.visible_studies(s, user):
        if st.id == study_id:
            return role or user.role
    return None


# ---------------- create ----------------
def open_for_target(s: Session, action_key: str, target_id: str) -> Proposal | None:
    return s.scalar(select(Proposal).where(Proposal.action_key == action_key, Proposal.target_id == target_id,
                                           Proposal.status.in_(list(OPEN))).order_by(Proposal.id.desc()))


def create(s: Session, *, study: Study, action_key: str, title: str, conclusion: str, evidence: list, checks: dict,
           quotes: list, problems: list, confidence: str, model: str, ai_payload: dict, target_type: str,
           target_id: str, subject_code: str, lifecycle: str, created_by: User, trace_id: str,
           review_hours: int = 48, rule_id: str = "") -> Proposal:
    pb = machine.PLAYBOOK[action_key]
    status = machine.initial_status(get_settings().permission_mode, pb.stages)
    now = now_utc()
    p = Proposal(study_id=study.id, subject_code=subject_code, action_key=action_key, target_type=target_type,
                 target_id=target_id, lifecycle=lifecycle, kind=pb.tier, title=title, conclusion=conclusion,
                 evidence=evidence, checks=checks, quotes=quotes, problems=problems, confidence=confidence,
                 rule_id=rule_id, model=model, ai_payload=ai_payload, status=status,
                 stages=[st.as_dict() for st in pb.stages], stage_index=0, created_by=created_by.short,
                 due_at=now + timedelta(hours=review_hours),
                 idempotency_key=_sha(f"{action_key}|{target_id}|{trace_id}")[:64], trace_id=trace_id,
                 created_at=now, updated_at=now)
    s.add(p)
    s.flush()
    audit.record(s, action="AI 生成提案", actor_type="ai_service", target_type="proposal", target_id=p.code,
                 study_id=study.id, trace_id=trace_id, reason=f"由 {created_by.short} 发起；模型 {model}",
                 new={"status": status, "confidence": confidence, "action": action_key, "target": target_id,
                      "problems": len(problems)})
    return p


# ---------------- expiry ----------------
def expire_overdue(s: Session) -> int:
    now = now_utc()
    n = 0
    for p in s.scalars(select(Proposal).where(Proposal.status.in_(list(machine.PENDING)))).all():
        due = p.due_at.replace(tzinfo=now.tzinfo) if p.due_at and p.due_at.tzinfo is None else p.due_at
        if machine.is_expired(p.status, due, now):
            st = stages_of(p)[p.stage_index]
            p.escalated_to = machine.escalation_target(st.roles)
            old = p.status
            p.status, p.updated_at = machine.EXPIRED, now
            audit.record(s, action="提案过期并升级", actor_type="system", actor_id="scheduler", actor_name="系统",
                         target_type="proposal", target_id=p.code, study_id=p.study_id, trace_id=p.trace_id,
                         old={"status": old}, new={"status": p.status, "escalated_to": p.escalated_to},
                         reason=f"超过审批截止时间，未经处理不会默认放行；已升级给 {roles.role_label(p.escalated_to)}")
            n += 1
    return n


# ---------------- act ----------------
def current_text(p: Proposal) -> str:
    return (p.human_edit or {}).get("text") or (p.ai_payload or {}).get("draft", "")


def current_fields(p: Proposal) -> dict:
    """结构化字段（如 SAE 报告）：AI 预填值 + 各环节人工填写 / 修正的值。"""
    return {**((p.ai_payload or {}).get("fields") or {}), **((p.human_edit or {}).get("fields") or {})}


def content_hash(p: Proposal) -> str:
    """签名绑定的内容：正文；有结构化字段时连同字段一起。"""
    import json
    fields = current_fields(p)
    raw = current_text(p) + ("\n" + json.dumps(fields, ensure_ascii=False, sort_keys=True) if fields else "")
    return _sha(raw)


def act(s: Session, p: Proposal, user: User, op: str, *, text: str | None = None, reason: str = "",
        ack: bool = False, fields: dict | None = None) -> Proposal:
    expire_overdue(s)
    role = acting_role(s, user, p.study_id)
    if role is None:
        raise ServiceError(404, "没有这个提案，或当前身份无权查看")
    stages = stages_of(p)
    blocked = BLOCKERS[p.action_key](s, p) if op == "accept" and p.action_key in BLOCKERS else ""
    try:
        d = machine.decide(p.status, stages, p.stage_index, op, role, reason=reason, ack=ack,
                           mode=get_settings().permission_mode, blocked=blocked)
    except machine.TransitionError as e:
        raise ServiceError(403 if e.code == "forbidden" else 409, str(e)) from None

    now = now_utc()
    stage = stages[p.stage_index] if stages else None
    if op == "accept" and p.action_key in VALIDATORS:
        cleaned = VALIDATORS[p.action_key](s, p, role, stage, fields or {})       # raises ServiceError
        before_f = current_fields(p)
        changed = {k: v for k, v in cleaned.items() if before_f.get(k) != v}
        if changed:
            he = dict(p.human_edit or {})
            he["fields"] = {**(he.get("fields") or {}), **changed}
            p.human_edit = he
            audit.record(s, actor=user, action="填写 / 修正报告字段", target_type="proposal", target_id=p.code,
                         study_id=p.study_id, trace_id=p.trace_id, old={k: before_f.get(k) for k in changed},
                         new=changed, reason=f"环节：{stage.label}" if stage else "")
    if op == "accept" and text is not None and text.strip() and text.strip() != current_text(p):
        before = current_text(p)
        p.human_edit = {**(p.human_edit or {}), "text": text.strip(), "by": user.short, "at": iso_cn(now)}
        audit.record(s, actor=user, action="修改 AI 草稿", target_type="proposal", target_id=p.code,
                     study_id=p.study_id, trace_id=p.trace_id, old={"text": before}, new={"text": text.strip()})
    final = current_text(p)
    if op == "accept" and stage is not None:                 # one snapshot per approved stage (AI 原稿在 ai_payload)
        he = dict(p.human_edit or {})
        he["versions"] = [*(he.get("versions") or []),
                          {"stage": stage.label, "kind": stage.kind, "by": user.short, "role": role, "at": iso_cn(now),
                           "text": final, "fields": current_fields(p)}]
        p.human_edit = he
    signature = None
    if d.signature_meaning:
        signature = {"meaning": d.signature_meaning, "content_hash": content_hash(p), "signer": user.name,
                     "signer_id": user.id, "role": role, "at": iso_cn(now)}
    audit.record(s, actor=user, action=d.audit_action, target_type="proposal", target_id=p.code, study_id=p.study_id,
                 trace_id=p.trace_id, old={"status": p.status}, new={"status": d.status}, reason=reason,
                 signature=signature)
    p.status, p.stage_index, p.updated_at = d.status, d.stage_index, now
    if d.status == machine.REJECTED and p.action_key in ON_REJECT:
        ON_REJECT[p.action_key](s, p, user, reason)

    if d.execute:
        pb = machine.PLAYBOOK[p.action_key]
        labels = (p.ai_payload or {}).get("ref_labels") or {}
        p.final_payload = {"text": final, "export_text": export_text(final, labels), "approved_by": user.short,
                           "approved_role": role, "signature": signature}
        if current_fields(p):
            p.final_payload = {**p.final_payload, "fields": current_fields(p)}
        try:
            EXECUTORS[pb.executor](s, p, user)
            p.status = machine.EXECUTED
            ok, detail = VERIFIERS[pb.executor](s, p)
            p.status = machine.VERIFIED if ok else machine.FAILED
            audit.record(s, action="回读核验" + ("通过" if ok else "不一致"), actor_type="system", actor_id="verifier",
                         actor_name="系统", target_type="proposal", target_id=p.code, study_id=p.study_id,
                         trace_id=p.trace_id, reason=detail)
        except ExecError as e:
            p.status = machine.FAILED
            audit.record(s, action="执行失败", actor_type="system", actor_id="executor", actor_name="系统",
                         target_type="proposal", target_id=p.code, study_id=p.study_id, trace_id=p.trace_id,
                         reason=str(e))
    s.flush()
    return p


# ---------------- executors (write adapters) ----------------
def _exec_query_answer(s: Session, p: Proposal, user: User) -> None:
    q = s.scalar(select(DataQuery).where(DataQuery.code == p.target_id))
    if q is None:
        raise ExecError(f"找不到 Query {p.target_id}")
    if q.status != "待回复":
        raise ExecError(f"Query 当前为「{q.status}」，没有写入")
    old = {"status": q.status, "answer": q.answer}
    q.answer, q.status = p.final_payload["export_text"], "已回复"
    q.answered_by, q.answered_on = user.short, today_cn()
    s.flush()
    audit.record(s, actor=user, action="写入 EDC：Query 回复", target_type="query", target_id=q.code,
                 study_id=q.study_id, trace_id=p.trace_id, old=old, new={"status": q.status, "answer": q.answer},
                 reason="最后一个环节批准后，由系统以批准人的名义写入（适配器 edc.query_answer）")


def _verify_query_answer(s: Session, p: Proposal) -> tuple[bool, str]:
    row = s.execute(select(DataQuery.status, DataQuery.answer).where(DataQuery.code == p.target_id)).first()
    if row is None:
        return False, "回读不到这条 Query"
    ok = row.status == "已回复" and row.answer == p.final_payload["export_text"]
    return ok, ("EDC 中状态为已回复，回复内容与批准版本一致" if ok
                else f"EDC 中状态为「{row.status}」，回复内容与批准版本{'一致' if row.answer == p.final_payload['export_text'] else '不一致'}")


EXECUTORS = {"edc.query_answer": _exec_query_answer}
VERIFIERS = {"edc.query_answer": _verify_query_answer}
# 其他业务模块按动作类型登记（见 services/startup.py）：
BLOCKERS: dict = {}        # action_key → fn(s, p) -> str：非空表示存在阻断项，只能拒绝
ON_REJECT: dict = {}       # action_key → fn(s, p, user, reason)：拒绝后对业务对象的处理（如退回申请）
DETAIL_EXTRAS: dict = {}   # action_key → fn(s, p) -> dict：提案详情页的业务附加信息
VALIDATORS: dict = {}      # action_key → fn(s, p, role, stage, fields) -> dict：本环节可填写的结构化字段（校验后）
CHECK_LABELS = STEP_LABELS | {"rules": "规则核查", "ethics": "伦理要点预检"}


# ---------------- read ----------------
def visible(s: Session, user: User, scope: str = "open", study_code: str | None = None) -> list[Proposal]:
    vis = {st.id: st for st, _ in views.visible_studies(s, user)}
    q = select(Proposal).where(Proposal.study_id.in_(list(vis) or [-1])).order_by(Proposal.id.desc())
    if study_code:
        q = q.where(Proposal.study_id.in_([i for i, st in vis.items() if st.code == study_code] or [-1]))
    rows = s.scalars(q).all()
    if scope == "open":
        rows = [p for p in rows if p.status in OPEN]
    elif scope == "mine":
        rows = [p for p in rows if p.status in machine.PENDING
                and (acting_role(s, user, p.study_id) or "") in stages_of(p)[p.stage_index].roles]
    elif scope == "done":
        rows = [p for p in rows if p.status not in OPEN]
    return rows


def to_dict(s: Session, p: Proposal, user: User, *, detail: bool = False) -> dict:
    stages = stages_of(p)
    role = acting_role(s, user, p.study_id)
    study = s.get(Study, p.study_id)
    cur = stages[p.stage_index] if stages else None
    pending = p.status in machine.PENDING
    stage_rows = []
    for i, st in enumerate(stages):
        if p.status in (machine.EXECUTED, machine.VERIFIED, machine.FAILED) or i < p.stage_index:
            state = "done"
        elif i == p.stage_index and pending:
            state = "current"
        elif i == p.stage_index and p.status in (machine.REJECTED, machine.EXPIRED):
            state = "stopped"
        else:
            state = "waiting"
        stage_rows.append(st.as_dict() | {"state": state, "role_labels": [roles.role_label(r) for r in st.roles]})
    pb = machine.PLAYBOOK.get(p.action_key)
    out = {"id": p.id, "code": p.code, "study": study.code if study else None,
           "study_title": study.short_title if study else "", "subject": p.subject_code, "action_key": p.action_key,
           "action_label": roles.ACTIONS_BY_KEY[p.action_key].label if p.action_key in roles.ACTIONS_BY_KEY else p.action_key,
           "lifecycle": p.lifecycle, "tier": p.kind, "tier_label": roles.TIERS.get(p.kind, p.kind), "title": p.title,
           "conclusion": p.conclusion, "status": p.status, "stage_index": p.stage_index, "stages": stage_rows,
           "current_stage": cur.as_dict() | {"role_labels": [roles.role_label(r) for r in cur.roles]} if cur and pending else None,
           "can_act": bool(pending and cur and role in cur.roles), "can_route": p.status == machine.DRAFT,
           "my_role": role, "confidence": p.confidence, "model": p.model, "created_by": p.created_by,
           "created_at": iso_cn(p.created_at), "updated_at": iso_cn(p.updated_at),
           "due_at": iso_cn(p.due_at), "escalated_to": roles.role_label(p.escalated_to) if p.escalated_to else None,
           "target": {"type": p.target_type, "id": p.target_id}, "after": pb.after if pb else "",
           "problems": len(p.problems or [])}
    if detail:
        ai = p.ai_payload or {}
        traces = list({p.trace_id, p.trace_id.split(".")[0]}) if p.trace_id else []   # QC: run-level events share the prefix
        events = s.scalars(select(AuditEvent).where(AuditEvent.trace_id.in_(traces)).order_by(AuditEvent.id)).all() \
            if traces else []
        out |= {"evidence": p.evidence or [], "quotes": p.quotes or [], "problem_list": p.problems or [],
                "checks": [{"key": k, "label": CHECK_LABELS.get(k, k), "text": v} for k, v in (p.checks or {}).items()],
                "ai_text": ai.get("draft", ""), "explanation": ai.get("explanation", ""),
                "suggested_action": ai.get("suggested_action", ""), "ref_labels": ai.get("ref_labels", {}),
                "human_text": (p.human_edit or {}).get("text"), "human_by": (p.human_edit or {}).get("by"),
                "fields": current_fields(p), "ai_fields": (p.ai_payload or {}).get("fields") or {},
                "versions": (p.human_edit or {}).get("versions") or [],
                "final": p.final_payload or None, "current_text": current_text(p),
                "export_preview": export_text(current_text(p), ai.get("ref_labels", {})),
                "history": [views.audit_dict(e, {p.study_id: study.code if study else ""}) | {"signature": e.signature}
                            for e in events],
                "extra": DETAIL_EXTRAS[p.action_key](s, p) if p.action_key in DETAIL_EXTRAS else {}}
    return out


def get_visible(s: Session, user: User, pid: int) -> Proposal:
    p = s.get(Proposal, pid)
    if p is None or acting_role(s, user, p.study_id) is None:
        raise ServiceError(404, "没有这个提案，或当前身份无权查看")
    return p
