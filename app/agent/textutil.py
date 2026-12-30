"""纯文本工具（无 I/O）：规范化、逐字匹配、句数、数字提取、相似度。

移植自 allMessAI app/pipeline/textutil.py。改动：
- numbers_in 的前向排除加上数字和小数点，"S007" 不再被拆出 "07"，"1.25" 不会拆出 "25"。
- 去掉采集专用的 SimHash / url_hash。
"""
from __future__ import annotations

import re
import unicodedata

_CJK = re.compile(r"[一-鿿]")
_LATIN = re.compile(r"[A-Za-z]")


def guess_lang(text: str) -> str:
    """只区分中文 / 英文 / 其他，用于决定是否需要中文大意。"""
    sample = text[:2000]
    zh, en = len(_CJK.findall(sample)), len(_LATIN.findall(sample)) // 4
    if zh == 0 and en == 0:
        return "other"
    return "zh" if zh >= en else "en"


def normalize_for_match(text: str) -> str:
    """统一全半角、引号、破折号和空白，让逐字摘录不因排版噪声失配。

    比 allMessAI 多一步：中文字符和标点两侧的空白一律去掉（病历里"头痛, 程度轻"与"头痛，程度轻"是同一句话），
    英文单词之间的空格保留。
    """
    t = unicodedata.normalize("NFKC", text or "")
    t = (t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
         .replace("—", "-").replace("–", "-"))
    t = re.sub(r"\s+", " ", t)
    t = re.sub(r"\s*([^\w\s]|[一-鿿])\s*", r"\1", t)
    return t.strip().lower()


def quote_in_text(quote: str, text: str) -> bool:
    """只有规范化后逐字出现在源文本里才算 True；少于 6 个字符不足以证明任何事。"""
    q = normalize_for_match(quote)
    if len(q) < 6:
        return False
    hay = normalize_for_match(text)
    if q in hay:
        return True
    q2 = q.rstrip("。.!！?？;；")            # tolerate a trailing sentence mark added or dropped by the model
    return len(q2) >= 6 and q2 in hay


def sentence_count(text: str) -> int:
    parts = [p for p in re.split(r"(?<=[。！？!?；;])\s*|(?<=\.)\s+(?=[A-Z0-9\"'])", text.strip()) if p.strip()]
    return max(1, len(parts))


def clip(text: str, max_chars: int = 220) -> str:
    t = (text or "").strip()
    return t if len(t) <= max_chars else t[:max_chars].rstrip() + "…"


_NUM = re.compile(r"(?<![A-Za-z0-9.])[-+−]?\d+(?:[.,]\d+)*%?")


def numbers_in(text: str) -> set[str]:
    """文中出现的数字（统一负号，去掉千分位）。"""
    out = set()
    for m in _NUM.findall(text or ""):
        n = m.replace("−", "-").replace(",", "").lstrip("+")
        out.add(n)
    return out


def bigram_similarity(a: str, b: str) -> float:
    """去掉标点空白后的字符二元组 Jaccard 相似度，0..1。"""
    def grams(t: str) -> set[str]:
        t = re.sub(r"[\W_]+", "", normalize_for_match(t))
        return {t[i:i + 2] for i in range(len(t) - 1)}
    ga, gb = grams(a or ""), grams(b or "")
    if not ga or not gb:
        return 0.0
    return len(ga & gb) / len(ga | gb)
