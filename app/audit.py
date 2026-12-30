"""稽查留痕。所有写入稽查轨迹的地方都走这里；人、AI 服务账号、系统用同一张表。"""
from __future__ import annotations

import logging

from sqlalchemy.orm import Session

from app.agent.llm_base import CallRecord, Recorder
from app.db import session_scope
from app.models import AuditEvent, LlmCall, User

log = logging.getLogger(__name__)

AI_SERVICE_ID = "ai-service"
AI_SERVICE_NAME = "AI 服务账号"


def record(s: Session, *, action: str, actor: User | None = None, actor_type: str = "human",
           actor_id: str = "", actor_name: str = "", target_type: str = "", target_id: str = "",
           study_id: int | None = None, old: dict | None = None, new: dict | None = None, reason: str = "",
           trace_id: str = "", signature: dict | None = None) -> AuditEvent:
    if actor is not None:
        actor_type, actor_id, actor_name, actor_role = "human", actor.id, actor.short, actor.role
    elif actor_type == "ai_service":
        actor_id, actor_name, actor_role = actor_id or AI_SERVICE_ID, actor_name or AI_SERVICE_NAME, ""
    else:
        actor_role = ""
    ev = AuditEvent(actor_type=actor_type, actor_id=actor_id or actor_type, actor_name=actor_name,
                    actor_role=actor_role, action=action, target_type=target_type, target_id=str(target_id),
                    study_id=study_id, old_value=old, new_value=new, reason=reason, trace_id=trace_id,
                    signature=signature)
    s.add(ev)
    return ev


def llm_recorder() -> Recorder:
    """模型调用留痕回调。每条记录用独立会话写入，可在线程池里调用。"""
    def _write(rec: CallRecord) -> None:
        try:
            with session_scope() as s:
                s.add(LlmCall(model=rec.model, purpose=rec.purpose, prompt_hash=rec.prompt_hash, ok=rec.ok,
                              code=rec.code, http_status=rec.http_status, ms=rec.ms,
                              prompt_tokens=rec.prompt_tokens, completion_tokens=rec.completion_tokens,
                              trace_id=rec.trace_id))
        except Exception:  # noqa: BLE001
            log.exception("could not record llm call")
    return _write
