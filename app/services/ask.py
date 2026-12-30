"""稽查问答服务：检索（代码）→ 流式回答（模型）→ 守卫 → 问答本身写入稽查轨迹。

SSE 事件：
    meta   {"events": [...相关事件...], "entities": {...}, "scope": "..."}   先发，界面立刻列出依据
    delta  {"text": "..."}                                                编号核对后的正文片段
    done   {"cited": [...], "problems": [...], "model": "..."}
    error  {"message": "..."}                                             模型不可用：依据列表仍然有效
"""
from __future__ import annotations

import json
from typing import Iterator

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent import audit_qa, guards
from app.agent.llm_base import LLMFailure
from app.db import session_scope
from app.models import AuditEvent, User
from app.services import llm as llm_service
from app.services.proposals import ServiceError
from app.timeutil import iso_cn
from app.web import views

POOL = 600


def prepare(s: Session, user: User, question: str, study_code: str = "") -> dict:
    question = " ".join((question or "").split())[:200]
    if len(question) < 2:
        raise ServiceError(422, "请输入问题")
    if not roles.can(user.role, "audit.query"):
        raise ServiceError(403, "当前身份不能查询稽查轨迹")
    vis = {st.id: st.code for st, _ in views.visible_studies(s, user)}
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(POOL)
    if study_code:
        sid = next((i for i, c in vis.items() if c == study_code), None)
        if sid is None:
            raise ServiceError(404, "没有这个研究，或当前身份无权查看")
        q = q.where(AuditEvent.study_id == sid)
        scope = f"研究 {study_code} 最近 {POOL} 条稽查事件"
    else:
        q = q.where((AuditEvent.study_id.is_(None)) | (AuditEvent.study_id.in_(list(vis) or [-1])))
        scope = f"你可见的全部研究最近 {POOL} 条稽查事件"
    rows = []
    for e in s.scalars(q).all():
        rows.append({"id": e.id, "ts": iso_cn(e.ts), "actor_type": e.actor_type, "actor_name": e.actor_name,
                     "actor_role": e.actor_role, "action": e.action, "target_type": e.target_type,
                     "target_id": e.target_id, "study": vis.get(e.study_id), "old_value": e.old_value,
                     "new_value": e.new_value, "reason": e.reason, "signature": bool(e.signature),
                     "trace_id": e.trace_id})
    people = sorted({u.short for u in s.scalars(select(User)).all()} | {u.name for u in s.scalars(select(User)).all()})
    events, ent = audit_qa.select_events(question, rows, people)
    return {"question": question, "events": events, "entities": ent, "scope": scope, "study": study_code,
            "user_id": user.id, "study_id": next((i for i, c in vis.items() if c == study_code), None)}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def stream(prep: dict) -> Iterator[str]:
    events = prep["events"]
    brief = [{"id": e["id"], "ref": f"AUD#{e['id']}", "ts": e["ts"], "actor": e["actor_name"], "actor_type": e["actor_type"],
              "action": e["action"], "target": f"{e['target_type']} {e['target_id']}".strip(), "study": e["study"],
              "reason": (e["reason"] or "")[:160]} for e in events]
    yield _sse("meta", {"events": brief, "entities": prep["entities"], "scope": prep["scope"]})
    refs = {f"AUD#{e['id']}" for e in events}
    blob = [audit_qa.event_line(e) for e in events]
    nums, dates = guards.allowed_number_forms(blob), guards.allowed_date_forms(blob)
    text, pending, problems, error, model = "", "", [], "", ""
    client = llm_service.get_llm()
    try:
        msgs = audit_qa.messages(prep["question"], events, prep["scope"])
        if hasattr(client, "stream"):
            pieces = client.stream(msgs, max_tokens=900, purpose="audit_qa", trace_id="")
        else:                                          # models without streaming: one piece
            pieces = iter([client.complete(msgs, max_tokens=900, purpose="audit_qa", trace_id="")])
        for piece in pieces:
            pending += piece
            out, pending = guards.flush_text(pending, refs)
            if out:
                text += out
                yield _sse("delta", {"text": out})
        out, pending = guards.flush_text(pending, refs, final=True)
        if out:
            text += out
            yield _sse("delta", {"text": out})
        model = getattr(client, "default_model", "")
    except LLMFailure as f:
        error = "尚未配置模型服务，下面只列出检索到的相关事件" if f.code == "NOT_CONFIGURED" else \
            f"模型没有完成回答（{f.code}），下面只列出检索到的相关事件"
        yield _sse("error", {"message": error})
    finally:
        llm_service.close(client)
    if text:
        problems = [p for p in guards.problems(text, refs, nums, dates) if not p.startswith("资料中没有的编号")]
    cited = guards.cited_refs(text)
    if not error:
        yield _sse("done", {"cited": cited, "problems": problems, "model": model})
    try:
        with session_scope() as s:
            user = s.get(User, prep["user_id"])
            audit.record(s, actor=user, action="稽查问答", target_type="audit", target_id=prep["study"] or "全部研究",
                         study_id=prep["study_id"], new={"question": prep["question"], "events": len(events),
                                                          "cited": cited, "problems": problems},
                         reason=(text[:600] if text else error) or "没有回答")
    except Exception:  # noqa: BLE001  (留痕失败不影响已经返回的回答，但要进日志)
        import logging
        logging.getLogger(__name__).exception("could not record audit Q&A")


__all__ = ["prepare", "stream"]
