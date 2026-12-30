"""模型调用的公共类型：错误、用量统计、调用记录、JSON 解析。纯 Python，不发网络请求。

移植自 allMessAI app/llm/client.py 中与传输无关的部分，拆出来是为了让 steps.py 等上层逻辑
可以用假模型做单元测试，不必安装 httpx。
"""
from __future__ import annotations

import hashlib
import json
import re
import threading
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

_usage_lock = threading.Lock()


class LLMFailure(RuntimeError):
    """模型没有给出完整回答。截断、空回答、网络错误都算失败，绝不把半截回答当结果。"""

    def __init__(self, code: str, message: str, *, http_status: int = 0, fallback_ok: bool = False,
                 detail: str = ""):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.fallback_ok = fallback_ok
        self.detail = detail


@dataclass
class Usage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    by_model: dict = field(default_factory=dict)

    def add(self, model: str, usage: dict | None) -> None:
        with _usage_lock:
            self.calls += 1
            p = int((usage or {}).get("prompt_tokens") or 0)
            c = int((usage or {}).get("completion_tokens") or 0)
            self.prompt_tokens += p
            self.completion_tokens += c
            m = self.by_model.setdefault(model, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0})
            m["calls"] += 1
            m["prompt_tokens"] += p
            m["completion_tokens"] += c

    def as_dict(self) -> dict:
        return {"calls": self.calls, "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens, "by_model": self.by_model}


@dataclass
class CallRecord:
    """一次模型调用的留痕。只记提示词哈希，不记原文（病历内容不进日志）。"""
    model: str
    purpose: str
    prompt_hash: str
    ok: bool
    code: str = ""
    http_status: int = 0
    ms: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    trace_id: str = ""


Recorder = Callable[[CallRecord], None]


def prompt_hash(messages: list[dict]) -> str:
    raw = json.dumps(messages, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def parse_json(text: str) -> dict:
    """解析 JSON 对象，容忍代码块围栏或前后多余文字。"""
    t = text.strip()
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", t)
    try:
        v = json.loads(t)
        return v if isinstance(v, dict) else {"items": v}
    except ValueError:
        pass
    start, end = t.find("{"), t.rfind("}")
    if start >= 0 and end > start:
        try:
            v = json.loads(t[start:end + 1])
            return v if isinstance(v, dict) else {"items": v}
        except ValueError:
            pass
    raise LLMFailure("BAD_JSON", "model did not return valid JSON")


class ChatModel(Protocol):
    """steps.py 依赖的最小接口；LLMClient 和测试里的假模型都满足它。"""

    def complete(self, messages: list[dict], **kw: Any) -> str: ...

    def complete_json(self, messages: list[dict], **kw: Any) -> dict: ...
