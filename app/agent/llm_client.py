"""OpenAI 兼容端点客户端（智谱 GLM、院内 DeepSeek / Qwen 推理服务都是这个接口）。

移植自 allMessAI app/llm/client.py，行为保持一致：
- 只有 finish_reason == "stop" 的回答才算数；截断或空回答是失败，不是部分结果。
- 429 / 5xx 指数退避重试；传输或可用性错误时试一次备用模型。
- 错误信息只保留 HTTP 状态，不回显模型提供方的响应正文。
- 有的模型不接受 `thinking` / `reasoning_effort`：遇到 HTTP 400 就对该模型去掉这些可选字段再试一次；
  去不掉思考的模型给更多输出空间，免得答案被截断。

相对 allMessAI 的改动：
- 类名 GLM → LLMClient；`thinking` 字段是否发送由 llm_send_thinking 控制（GLM 默认发，院内端点可关）。
- 每次调用可带 purpose / trace_id，并通过 recorder 回调留痕（模型、提示词哈希、用量、耗时、成败）。
"""
from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Iterator

import httpx

from app.agent.llm_base import CallRecord, LLMFailure, Recorder, Usage, parse_json, prompt_hash
from app.config import Settings, get_settings

log = logging.getLogger(__name__)
FALLBACK_HTTP_STATUSES = frozenset({401, 403, 408, 429, 500, 502, 503, 504, 529})
OPTIONAL_FIELDS = ("thinking", "reasoning_effort")      # dropped in this order when a model rejects them
_semaphore: threading.BoundedSemaphore | None = None
_dropped: dict[str, set[str]] = {}      # model -> optional fields it rejected
_reasons_anyway: set[str] = set()       # models that reason even when asked not to: give them output headroom


def _error_detail(response: httpx.Response) -> str:
    """Providers may echo credentials or prompts. Never forward their response body."""
    return f"HTTP {response.status_code}"


def _url(base: str) -> str:
    base = base.rstrip("/")
    if base.lower().endswith("/chat/completions"):
        return base
    return base + "/chat/completions"


def _gate(s: Settings) -> threading.BoundedSemaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = threading.BoundedSemaphore(max(1, s.llm_max_concurrency))
    return _semaphore


class LLMClient:
    """同步小客户端。每个任务一个实例，跨调用累计用量。"""

    def __init__(self, settings: Settings | None = None, usage: Usage | None = None,
                 recorder: Recorder | None = None):
        self.s = settings or get_settings()
        self.usage = usage or Usage()
        self.recorder = recorder
        self.http = httpx.Client(timeout=self.s.llm_timeout)

    @property
    def configured(self) -> bool:
        return self.s.llm_configured

    @property
    def default_model(self) -> str:
        return self.s.llm_review_model

    def model_for(self, purpose: str) -> str:
        if purpose.partition(":")[0] in {"application_draft", "ae_extract", "element_extract", "schedule_extract"}:
            return self.s.llm_extract_model or self.default_model
        return self.default_model

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.s.llm_api_key}", "Content-Type": "application/json"}

    def _body(self, model: str, messages: list[dict], *, max_tokens: int, json_mode: bool, stream: bool,
              temperature: float, thinking: bool) -> dict[str, Any]:
        dropped = _dropped.get(model, set())
        if model in _reasons_anyway:
            max_tokens += self.s.llm_reasoning_headroom
        body: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens,
                                "temperature": temperature, "stream": stream}
        if self.s.llm_send_thinking and "thinking" not in dropped:
            body["thinking"] = {"type": "enabled" if thinking else "disabled"}
        if self.s.llm_reasoning_effort and "reasoning_effort" not in dropped:
            body["reasoning_effort"] = self.s.llm_reasoning_effort
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        return body

    @staticmethod
    def _drop_optional(model: str, body: dict) -> bool:
        """HTTP 400 之后：不再发送本次请求带的下一个可选字段。没有可去的就返回 False。"""
        for key in OPTIONAL_FIELDS:
            if key in body:
                _dropped.setdefault(model, set()).add(key)
                if key == "thinking":           # it cannot switch reasoning off, so it needs output headroom
                    _reasons_anyway.add(model)
                log.warning("model %s rejected %r; retrying without it", model, key)
                return True
        return False

    def _record(self, model: str, messages: list[dict], purpose: str, trace_id: str, ok: bool, t0: float,
                before: tuple[int, int], failure: LLMFailure | None = None) -> None:
        if not self.recorder:
            return
        try:
            self.recorder(CallRecord(
                model=model, purpose=purpose, prompt_hash=prompt_hash(messages), ok=ok,
                code=failure.code if failure else "", http_status=failure.http_status if failure else 0,
                ms=round((time.monotonic() - t0) * 1000),
                prompt_tokens=self.usage.prompt_tokens - before[0],
                completion_tokens=self.usage.completion_tokens - before[1], trace_id=trace_id))
        except Exception:  # noqa: BLE001  (留痕失败不能让业务调用失败，但要看得见)
            log.exception("llm call recorder failed")

    def _post_once(self, model: str, messages: list[dict], **kw: Any) -> str:
        doubled = False
        for _ in range(len(OPTIONAL_FIELDS) + 3):
            body = self._body(model, messages, stream=False, **kw)
            with _gate(self.s):
                try:
                    r = self.http.post(_url(self.s.llm_base_url), headers=self._headers(), json=body)
                    if r.status_code >= 400:
                        detail = _error_detail(r)
                        if r.status_code == 400 and self._drop_optional(model, body):
                            continue
                        log.warning("model %s HTTP %s: %s", model, r.status_code, detail)
                        raise LLMFailure("MODEL_UNAVAILABLE", f"HTTP {r.status_code}", http_status=r.status_code,
                                         fallback_ok=r.status_code in FALLBACK_HTTP_STATUSES, detail=detail)
                    payload = r.json()
                except httpx.TransportError as exc:
                    raise LLMFailure("MODEL_UNAVAILABLE", type(exc).__name__, fallback_ok=True,
                                     detail=type(exc).__name__) from None
                except ValueError:
                    raise LLMFailure("MODEL_ERROR", "invalid model response", fallback_ok=True) from None
            choice = ((payload or {}).get("choices") or [{}])[0] or {}
            message = choice.get("message") or {}
            text = str(message.get("content") or "")
            self.usage.add(payload.get("model") or model, payload.get("usage"))
            if choice.get("finish_reason") == "length" and message.get("reasoning_content"):
                if model not in _reasons_anyway:    # reasoning used up the budget: retry with headroom
                    _reasons_anyway.add(model)
                    log.warning("model %s reasons even with thinking disabled; adding output headroom", model)
                    continue
                if not doubled:                     # a long think on a hard input: once more with double room
                    doubled = True
                    kw["max_tokens"] = kw.get("max_tokens", 2048) * 2 + self.s.llm_reasoning_headroom
                    continue
            if not text.strip():
                raise LLMFailure("EMPTY", "empty model response", fallback_ok=True)
            if choice.get("finish_reason") != "stop":
                raise LLMFailure("INCOMPLETE", f"finish_reason={choice.get('finish_reason')}",
                                 detail=f"finish_reason={choice.get('finish_reason')}")
            return text
        raise LLMFailure("MODEL_UNAVAILABLE", "model kept rejecting the request", http_status=400)

    def complete(self, messages: list[dict], *, model: str | None = None, max_tokens: int = 2048,
                 json_mode: bool = False, temperature: float = 0.2, thinking: bool = False,
                 retries: int = 2, purpose: str = "", trace_id: str = "") -> str:
        """返回完整回答文本。429/5xx 退避重试，然后试一次备用模型。"""
        if not self.configured:
            raise LLMFailure("NOT_CONFIGURED", "Model endpoint, model name or key is missing")
        models = [model or self.model_for(purpose)]
        if self.s.llm_fallback_model and self.s.llm_fallback_model not in models:
            models.append(self.s.llm_fallback_model)
        last: LLMFailure | None = None
        for i, m in enumerate(models):
            for attempt in range(retries + 1):
                t0, before = time.monotonic(), (self.usage.prompt_tokens, self.usage.completion_tokens)
                try:
                    text = self._post_once(m, messages, max_tokens=max_tokens, json_mode=json_mode,
                                           temperature=temperature, thinking=thinking)
                    self._record(m, messages, purpose, trace_id, True, t0, before)
                    return text
                except LLMFailure as f:
                    self._record(m, messages, purpose, trace_id, False, t0, before, f)
                    last = f
                    if f.http_status == 429 or 500 <= f.http_status <= 599:
                        time.sleep(min(30, 2 ** attempt * 2))
                        continue
                    break
            if last is None or not last.fallback_ok or i == len(models) - 1:
                break
            log.warning("model %s failed (%s), trying fallback", m, last.code)
        raise last or LLMFailure("MODEL_UNAVAILABLE", "no model answered")

    def complete_json(self, messages: list[dict], **kw: Any) -> dict:
        text = self.complete(messages, json_mode=True, **kw)
        return parse_json(text)

    def stream(self, messages: list[dict], *, model: str | None = None, max_tokens: int = 2048,
               temperature: float = 0.3, purpose: str = "", trace_id: str = "") -> Iterator[str]:
        """逐段产出文本；流没有正常结束时抛 LLMFailure。"""
        if not self.configured:
            raise LLMFailure("NOT_CONFIGURED", "Model endpoint, model name or key is missing")
        m = model or self.model_for(purpose)
        stopped = done = False
        usage = None
        t0, before = time.monotonic(), (self.usage.prompt_tokens, self.usage.completion_tokens)
        try:
            with _gate(self.s):
                for _ in range(len(OPTIONAL_FIELDS) + 1):
                    body = self._body(m, messages, max_tokens=max_tokens, json_mode=False, stream=True,
                                      temperature=temperature, thinking=False)
                    try:
                        with self.http.stream("POST", _url(self.s.llm_base_url), headers=self._headers(),
                                              json=body) as r:
                            if r.status_code >= 400:
                                r.read()
                                detail = _error_detail(r)
                                if r.status_code == 400 and self._drop_optional(m, body):
                                    continue            # nothing was yielded yet, so a retry is safe
                                raise LLMFailure("MODEL_UNAVAILABLE", f"HTTP {r.status_code}",
                                                 http_status=r.status_code, detail=detail)
                            for line in r.iter_lines():
                                if not line.startswith("data:"):
                                    continue
                                raw = line[5:].strip()
                                if raw == "[DONE]":
                                    done = True
                                    break
                                try:
                                    ev = json.loads(raw)
                                except ValueError:
                                    continue
                                usage = ev.get("usage") or usage
                                for ch in ev.get("choices") or []:
                                    reason = ch.get("finish_reason")
                                    if reason and reason != "stop":
                                        if reason == "length":
                                            _reasons_anyway.add(m)
                                        raise LLMFailure("TRUNCATED", "answer truncated")
                                    stopped |= reason == "stop"
                                    piece = (ch.get("delta") or {}).get("content")
                                    if piece:
                                        yield str(piece)
                    except httpx.TransportError as exc:
                        raise LLMFailure("DISCONNECTED", type(exc).__name__) from None
                    break
            self.usage.add(m, usage)
            if not (done or stopped):
                raise LLMFailure("DISCONNECTED", "stream ended early")
            self._record(m, messages, purpose, trace_id, True, t0, before)
        except LLMFailure as f:
            self._record(m, messages, purpose, trace_id, False, t0, before, f)
            raise

    def close(self) -> None:
        self.http.close()


def probe(settings: Settings | None = None, recorder: Recorder | None = None) -> dict:
    """每个已配置的模型发一次最小调用；设置页和 `python -m app.cli doctor` 用。"""
    s = settings or get_settings()
    out: dict[str, dict] = {}
    client = LLMClient(s, recorder=recorder)
    try:
        for label, m in (("extract", s.llm_extract_model), ("review", s.llm_review_model),
                         ("fallback", s.llm_fallback_model)):
            if not m and label != "review":
                continue
            if not client.configured:
                out[label] = {"model": m, "ok": False, "code": "NOT_CONFIGURED", "http": 0, "detail": "请配置 LLM_BASE_URL、LLM_REVIEW_MODEL 和 LLM_API_KEY"}
                continue
            t0 = time.monotonic()
            before = (client.usage.prompt_tokens, client.usage.completion_tokens)
            messages = [{"role": "user", "content": "只回复：好"}]
            try:
                client._post_once(m, messages, max_tokens=64, json_mode=False, temperature=0, thinking=False)
                client._record(m, messages, "probe", "", True, t0, before)
                out[label] = {"model": m, "ok": True, "ms": round((time.monotonic() - t0) * 1000),
                              "adapted": sorted(_dropped.get(m, set())) + (["headroom"] if m in _reasons_anyway else [])}
            except LLMFailure as f:
                client._record(m, messages, "probe", "", False, t0, before, f)
                out[label] = {"model": m, "ok": False, "code": f.code, "http": f.http_status, "detail": f.detail}
    finally:
        client.close()
    return out


__all__ = ["LLMClient", "LLMFailure", "Usage", "parse_json", "probe"]
