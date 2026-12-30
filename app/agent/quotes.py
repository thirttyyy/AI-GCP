"""原句逐字核对：模型引用的病程记录、方案条款等原文，必须能在对应源文本里逐字找到。

移植自 allMessAI app/pipeline/events.py 的 _quotes_from / verify_event 思路。不同之处：
- allMessAI 直接丢弃核不上的摘录；这里保留并标出原因，界面显示"原句未核对"并降低置信度，
  让审阅人知道模型说了什么、为什么不可信。
- 源文本按记录编号索引（如 "N#5512" → 病程全文），模型必须说明摘录来自哪条记录。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

from app.agent.textutil import clip, normalize_for_match, quote_in_text, sentence_count

REASONS = {
    "": "原句已逐字核对",
    "empty": "未给出原句",
    "too_short": "原句过短，不足以核对",
    "unknown_source": "引用了本轮资料以外的记录",
    "not_found": "原句未在源记录中逐字找到",
    "too_long": "超过两句，未予采信",
}


@dataclass(frozen=True)
class QuoteCheck:
    source: str          # record ref without brackets, e.g. "N#5512"
    text: str            # the quote as shown (clipped)
    verified: bool
    reason: str = ""     # key of REASONS

    @property
    def label(self) -> str:
        return REASONS.get(self.reason, self.reason)

    def as_dict(self) -> dict:
        return asdict(self) | {"label": self.label}


def _ref(raw: object) -> str:
    return str(raw or "").strip().strip("[]【】").strip()


def check_quote(text: str, source: str, sources: dict[str, str], *, max_sentences: int = 2,
                max_chars: int = 220) -> QuoteCheck:
    text = (text or "").strip()
    source = _ref(source)
    if not text:
        return QuoteCheck(source, "", False, "empty")
    shown = clip(text, max_chars)
    if source not in sources:
        return QuoteCheck(source, shown, False, "unknown_source")
    if len(normalize_for_match(text)) < 6:
        return QuoteCheck(source, shown, False, "too_short")
    if sentence_count(text) > max_sentences:
        return QuoteCheck(source, shown, False, "too_long")
    if not quote_in_text(text, sources[source]):
        return QuoteCheck(source, shown, False, "not_found")
    return QuoteCheck(source, shown, True, "")


def check_quotes(raw: object, sources: dict[str, str], *, limit: int = 4, **kw) -> list[QuoteCheck]:
    """模型输出的摘录列表 [{"source": "N#5512", "text": "..."}]，逐条核对。容忍 ref / item 等别名。"""
    out: list[QuoteCheck] = []
    for q in (raw if isinstance(raw, list) else [])[:limit]:
        if isinstance(q, dict):
            src = q.get("source") or q.get("ref") or q.get("item") or ""
            out.append(check_quote(str(q.get("text") or ""), str(src), sources, **kw))
        elif isinstance(q, str):
            out.append(check_quote(q, "", sources, **kw))
    return out


def all_verified(checks: list[QuoteCheck]) -> bool:
    return bool(checks) and all(c.verified for c in checks)
