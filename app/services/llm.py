"""模型客户端工厂。测试时把 factory 换成假模型即可，业务代码不感知。

LLM_CACHE=on时，真实客户端外面包一层演示缓存（见 agent/llm_cache.py）：同一份提示词复用上一次成功的回答，
命中记为 CACHE_HIT 写进模型调用留痕。缓存保存在数据库 llm_cache 表，重置演示数据时保留。
"""
from __future__ import annotations

import logging
from typing import Callable

from sqlalchemy import func, select

from app.agent.llm_base import ChatModel

log = logging.getLogger(__name__)


class DbStore:
    """演示缓存的数据库实现。每次读写用独立会话，可在线程池里调用。"""

    def get(self, key: str, *, purpose: str, model: str, trace_id: str) -> str | None:
        from app.db import session_scope
        from app.models import LlmCache, LlmCall
        try:
            with session_scope() as s:
                row = s.get(LlmCache, key)
                if row is None:
                    return None
                row.hits = (row.hits or 0) + 1
                s.add(LlmCall(model=model or row.model, purpose=purpose or row.purpose, prompt_hash=key[:16], ok=True,
                              code="CACHE_HIT", trace_id=trace_id))
                return row.response
        except Exception:  # noqa: BLE001  (缓存坏了不能影响业务，退回到真实调用)
            log.exception("llm cache read failed")
            return None

    def put(self, key: str, text: str, *, kind: str, purpose: str, model: str) -> None:
        from app.db import session_scope
        from app.models import LlmCache
        try:
            with session_scope() as s:
                if s.get(LlmCache, key) is None:
                    s.add(LlmCache(key=key, kind=kind, purpose=purpose[:60], model=model[:60], response=text))
        except Exception:  # noqa: BLE001
            log.exception("llm cache write failed")


def cache_stats(s) -> dict:
    from app.models import LlmCache
    n, hits = s.execute(select(func.count(), func.coalesce(func.sum(LlmCache.hits), 0)).select_from(LlmCache)).one()
    return {"entries": int(n or 0), "hits": int(hits or 0)}


def clear_cache(s) -> int:
    from app.models import LlmCache
    rows = s.scalars(select(LlmCache)).all()
    for r in rows:
        s.delete(r)
    return len(rows)


def _default() -> ChatModel:
    from app.agent.llm_client import LLMClient
    from app.audit import llm_recorder
    from app.config import get_settings
    client = LLMClient(recorder=llm_recorder())
    if client.configured and get_settings().llm_cache == "on":
        from app.agent.llm_cache import CachedLLM
        return CachedLLM(client, DbStore())
    return client


factory: Callable[[], ChatModel] = _default


def get_llm() -> ChatModel:
    return factory()


def close(llm: ChatModel) -> None:
    fn = getattr(llm, "close", None)
    if callable(fn):
        fn()
