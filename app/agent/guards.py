"""模型输出的守卫：引用编号、链接、数字、日期都必须能追溯到本轮给模型的资料。

移植自 allMessAI app/pipeline/citations.py：
- clean_refs（原 clean_links）：只允许本轮提供过的编号和链接，其余替换成可见标记"（无出处）"。
- flush_text：流式输出时立刻放行正文，只扣住可能被截断的编号，等它完整后再核对。
- unknown_numbers：文中每个数字都必须能在资料快照里找到。

GCP 语境下的改动：
- 编号格式换成源记录编号：[L#2031] 检验、[V#S007-3] 访视、[N#5512] 病程、[P#8.3] 方案条款、
  [R#..] eCRF 记录、[A#..] 不良事件、[Q#..] Query、[D#..] 文件、[S#..] SOP、[AUD#..] 稽查事件。
- 日期是数据（SAE 叙述里最容易错的就是日期），不再像行情场景那样当作无关内容忽略，改由 unknown_dates 单独核对。
- 时长（"48h"、"超窗 14 天"）同样是数据，不再忽略。
- 字母开头带数字的标识符（S007、Q-2026-118、R-012@v1.0、v2.1、D-28）不当作数字。
"""
from __future__ import annotations

import re
from datetime import date, datetime

from app.agent.textutil import numbers_in

REF_PATTERN = r"(?:AUD|[LVNPRAQDS])#[A-Za-z0-9][A-Za-z0-9.\-]*"
_REF_IN_BRACKETS = re.compile(r"\[(" + REF_PATTERN + r")\]")


def clean_refs(text: str, refs: set[str], urls: set[str] | None = None) -> str:
    urls = urls or set()
    text = _REF_IN_BRACKETS.sub(lambda m: m[0] if m[1] in refs else "（无出处）", text or "")
    text = re.sub(r"\[([^\]]+)\]\((https?://[^\s)]+)\)",
                  lambda m: m.group(0) if m[2] in urls else m[1] + "（来源未验证）", text)
    return re.sub(r"https?://[^\s<>　-〿＀-￯)]+",
                  lambda m: m[0] if m[0] in urls else "[未验证链接]", text)


def flush_text(pending: str, refs: set[str], urls: set[str] | None = None,
               final: bool = False) -> tuple[str, str]:
    """流式输出：正文立即放行，只扣住可能被截断的编号或链接。"""
    cut = len(pending)
    if not final:
        bracket = pending.rfind("[")
        if bracket >= 0:
            tail = pending[bracket:]
            closing = tail.find("]")
            if closing < 0 or closing == len(tail) - 1 or (tail[closing + 1:].startswith("(")
                                                            and ")" not in tail[closing + 1:]):
                cut = bracket
        url = re.search(r"(?:https?://[^\s)<>]*|https?:?/?/?|http|htt|ht|h)$", pending)
        if url:
            cut = min(cut, url.start())
    return clean_refs(pending[:cut], refs, urls), pending[cut:]


def cited_refs(text: str) -> list[str]:
    seen: list[str] = []
    for m in _REF_IN_BRACKETS.findall(text or ""):
        if m not in seen:
            seen.append(m)
    return seen


# ---------------- dates ----------------
_FULL_DATE = re.compile(r"(\d{4})\s*[-/.年]\s*(\d{1,2})\s*[-/.月]\s*(\d{1,2})\s*日?")
_MD_CN = re.compile(r"(?<!\d)(\d{1,2})\s*月\s*(\d{1,2})\s*日?")
_MD_DASH = re.compile(r"(?<![\d\-./])(\d{2})-(\d{2})(?![\d\-])")
_TIME = re.compile(r"(?<!\d)\d{1,2}:\d{2}(?::\d{2})?(?!\d)")


def _valid(m: int, d: int) -> bool:
    return 1 <= m <= 12 and 1 <= d <= 31


def dates_in(text: str) -> list[tuple[int | None, int, int]]:
    """文中的日期，规范为 (年或 None, 月, 日)。先取完整日期，再从剩余文字里取月-日。"""
    found: list[tuple[int | None, int, int]] = []
    rest = text or ""

    def take_full(m: re.Match) -> str:
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
        if _valid(mo, d):
            found.append((y, mo, d))
        return " "

    rest = _FULL_DATE.sub(take_full, rest)
    for pat in (_MD_CN, _MD_DASH):
        def take_md(m: re.Match) -> str:
            mo, d = int(m[1]), int(m[2])
            if _valid(mo, d):
                found.append((None, mo, d))
                return " "
            return m[0]
        rest = pat.sub(take_md, rest)
    return found


def allowed_date_forms(values) -> set[tuple[int | None, int, int]]:
    """可信日期的两种写法：带年份与只写月日。值可以是 date、datetime 或含日期的字符串。"""
    out: set[tuple[int | None, int, int]] = set()
    for v in values:
        if v is None:
            continue
        if isinstance(v, (date, datetime)):
            out |= {(v.year, v.month, v.day), (None, v.month, v.day)}
        else:
            for y, m, d in dates_in(str(v)):
                out.add((y, m, d))
                out.add((None, m, d))
    return out


def unknown_dates(text: str, allowed: set[tuple[int | None, int, int]]) -> list[str]:
    bad = []
    for y, m, d in dates_in(text):
        if (y, m, d) not in allowed:
            bad.append(f"{y}-{m:02d}-{d:02d}" if y else f"{m:02d}-{d:02d}")
    return sorted(set(bad))


# ---------------- numbers ----------------
_IGNORED = {"0", "1", "2", "3", "4", "5", "6", "7", "8", "9", "10"}
_IDENT = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][A-Za-z0-9]*(?:[-_@.#/][A-Za-z0-9]+)*")


def _scrub(text: str) -> str:
    """去掉不是数据声明的部分：引用编号、标识符、日期（由 unknown_dates 另查）、钟点时刻。"""
    t = _REF_IN_BRACKETS.sub(" ", text or "")
    t = _FULL_DATE.sub(" ", t)
    t = _MD_CN.sub(lambda m: " " if _valid(int(m[1]), int(m[2])) else m[0], t)
    t = _MD_DASH.sub(lambda m: " " if _valid(int(m[1]), int(m[2])) else m[0], t)
    t = _TIME.sub(" ", t)
    return _IDENT.sub(" ", t)


def allowed_number_forms(values) -> set[str]:
    """每个可信值的几种写法（不同小数位、带不带符号、百分号）。字符串值取其中出现的数字。"""
    out: set[str] = set()
    for v in values:
        if v is None:
            continue
        if isinstance(v, str):
            out |= numbers_in(_scrub(v))
            continue
        fv = float(v)
        for d in (0, 1, 2):
            s = f"{fv:.{d}f}"
            out.add(s)
            out.add(s.lstrip("-"))
            out.add(s + "%")
            out.add(s.lstrip("-") + "%")
        if fv.is_integer():
            out.add(str(int(fv)))
            out.add(str(abs(int(fv))))
    return out


def unknown_numbers(text: str, allowed: set[str]) -> list[str]:
    """文中既不是 0–10 小整数、也不在可信集合里的数字。"""
    bad = []
    for n in numbers_in(_scrub(text)):
        core = n.rstrip("%")
        if core in _IGNORED or n in allowed or core in allowed or core.lstrip("-") in allowed:
            continue
        bad.append(n)
    return sorted(bad)


def problems(text: str, refs: set[str], numbers: set[str], dates: set) -> list[str]:
    """一段模型输出的全部守卫问题，空列表表示通过。"""
    out = []
    bad_refs = [r for r in cited_refs(text) if r not in refs]
    if bad_refs:
        out.append("资料中没有的编号 " + "、".join(bad_refs))
    bad_nums = unknown_numbers(text, numbers)
    if bad_nums:
        out.append("资料中没有的数字 " + "、".join(bad_nums))
    bad_dates = unknown_dates(text, dates)
    if bad_dates:
        out.append("资料中没有的日期 " + "、".join(bad_dates))
    return out
