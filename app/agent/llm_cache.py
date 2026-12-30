"""演示缓存：同一份提示词复用上一次成功的回答。

用途：对外演示时，同一个示例案例反复跑，回答稳定、不用等模型；换了文件或改了数据，提示词就不同，不会命中。
- 键 = 完整提示词 + 模型 + 输出模式的哈希；只缓存正常结束（且 JSON 能解析）的回答。
- 命中时模型标签显示"（演示缓存）"，模型调用留痕记为 CACHE_HIT，审阅人看得出这是回放。
- 守卫、原句核对照常执行，缓存不绕过任何检查。
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Callable, Iterator, Protocol

from app.agent.llm_base import ChatModel, parse_json


class Store(Protocol):
    def get(self, key: str, *, purpose: str, model: str, trace_id: str) -> str | None: ...

    def put(self, key: str, text: str, *, kind: str, purpose: str, model: str) -> None: ...


def cache_key(kind: str, messages: list[dict], model: str, json_mode: bool) -> str:
    raw = json.dumps({"kind": kind, "model": model, "json": json_mode, "messages": messages}, ensure_ascii=False,
                     sort_keys=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class CachedLLM:
    def __init__(self, inner: ChatModel, store: Store, *, chunk: int = 8, delay: float = 0.012,
                 sleep: Callable[[float], None] = time.sleep):
        self.inner, self.store = inner, store
        self.hits = self.misses = 0
        self.chunk, self.delay, self.sleep = chunk, delay, sleep

    @property
    def default_model(self) -> str:
        base = getattr(self.inner, "default_model", "")
        return f"{base}（演示缓存）" if self.hits and not self.misses else base

    def _model(self, kw: dict) -> str:
        if kw.get("model"):
            return kw["model"]
        if hasattr(self.inner, "model_for"):
            return self.inner.model_for(kw.get("purpose", ""))
        return getattr(self.inner, "default_model", "")

    def complete(self, messages: list[dict], **kw: Any) -> str:
        key = cache_key("text", messages, self._model(kw), bool(kw.get("json_mode")))
        hit = self.store.get(key, purpose=kw.get("purpose", ""), model=self._model(kw), trace_id=kw.get("trace_id", ""))
        if hit is not None:
            self.hits += 1
            return hit
        self.misses += 1
        text = self.inner.complete(messages, **kw)
        self.store.put(key, text, kind="text", purpose=kw.get("purpose", ""), model=self._model(kw))
        return text

    def complete_json(self, messages: list[dict], **kw: Any) -> dict:
        key = cache_key("text", messages, self._model(kw), True)
        hit = self.store.get(key, purpose=kw.get("purpose", ""), model=self._model(kw), trace_id=kw.get("trace_id", ""))
        if hit is not None:
            try:
                out = parse_json(hit)
                self.hits += 1
                return out
            except Exception:  # noqa: BLE001  (a bad cached answer is ignored, the model is asked again)
                pass
        self.misses += 1
        kw.pop("json_mode", None)
        text = self.inner.complete(messages, json_mode=True, **kw)
        out = parse_json(text)                          # raises on bad JSON: nothing is cached
        self.store.put(key, text, kind="text", purpose=kw.get("purpose", ""), model=self._model(kw))
        return out

    def stream(self, messages: list[dict], **kw: Any) -> Iterator[str]:
        key = cache_key("stream", messages, self._model(kw), False)
        hit = self.store.get(key, purpose=kw.get("purpose", ""), model=self._model(kw), trace_id=kw.get("trace_id", ""))
        if hit is not None:
            self.hits += 1
            for i in range(0, len(hit), self.chunk):
                if self.delay:
                    self.sleep(self.delay)
                yield hit[i:i + self.chunk]
            return
        self.misses += 1
        parts: list[str] = []
        for piece in self.inner.stream(messages, **kw):      # raises LLMFailure when the stream does not finish
            parts.append(piece)
            yield piece
        self.store.put(key, "".join(parts), kind="stream", purpose=kw.get("purpose", ""), model=self._model(kw))

    def close(self) -> None:
        fn = getattr(self.inner, "close", None)
        if callable(fn):
            fn()


__all__ = ["CachedLLM", "cache_key", "Store"]
