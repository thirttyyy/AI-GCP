"""访视计划（纯逻辑）：模型从方案里抽出的访视行 → 校验 → 展开周期性访视 → 人确认后生成受试者访视。

    方案「访视安排」──模型抽取（原句逐字核对）──▶ 草稿行 ──人核对、修改、确认──▶ protocol.schedule
                                                                   └─▶ 登记受试者时按 D1 生成访视

一行草稿：{"label", "day", "before", "after", "every", "quote", "verified", "numbers_ok", "note"}
    day     相对首次给药日 D1 的方案日（D1 = 1，D8 = 8）；筛选期（D1 之前）不生成访视
    every   周期性访视的间隔天数（0 表示不重复），例如"每 21 天"
确认后的计划：[{"seq", "name", "label", "day", "before", "after"}]，与种子数据里的格式一致。
"""
from __future__ import annotations

import re
from datetime import date, timedelta

HORIZON_DAYS = 168          # 周期性访视展开到 24 周
MAX_VISITS = 16
MAX_DAY = 1000
MAX_WINDOW = 60
_CYCLE = re.compile(r"C(\d+)\s*D(\d+)", re.I)


def _int(v, lo: int, hi: int) -> int | None:
    try:
        n = int(str(v).strip())
    except (TypeError, ValueError):
        return None
    return n if lo <= n <= hi else None


def clean_row(row: dict) -> tuple[dict | None, str]:
    """校验一行（模型抽取或人工修改）。返回 (行, 问题)；行为 None 表示不可用。"""
    label = str(row.get("label") or "").strip()[:40]
    if not label:
        return None, "缺少访视名称"
    day = _int(row.get("day"), -365, MAX_DAY)
    if day is None:
        return None, f"「{label}」方案日不是整数"
    before = _int(row.get("before") or 0, 0, MAX_WINDOW)
    after = _int(row.get("after") or 0, 0, MAX_WINDOW)
    every = _int(row.get("every") or 0, 0, 365)
    if before is None or after is None:
        return None, f"「{label}」时间窗应为 0–{MAX_WINDOW} 天"
    if every is None:
        return None, f"「{label}」重复间隔应为 0–365 天"
    out = {"label": label, "day": day, "before": before, "after": after, "every": every}
    for k in ("quote", "verified", "numbers_ok", "note", "by"):
        if k in row:
            out[k] = row[k]
    return out, ""


def numbers_in_quote(row: dict, quote: str) -> bool:
    """行里的数字（方案日、窗口、间隔）是否都能在原句里找到。CxDy 写法按周期推算的方案日不算缺失。"""
    q = quote or ""
    nums = set(re.findall(r"\d+", q))
    need = [n for n in (row.get("before"), row.get("after"), row.get("every")) if n]
    day = row.get("day")
    m = _CYCLE.search(row.get("label") or "") or _CYCLE.search(q)
    if day and day > 1 and not (m and row.get("every")):
        need.append(day)
    return all(str(n) in nums for n in need)


def _next_label(label: str, n: int, every: int) -> str:
    """周期性访视的第 n 次（n 从 1 起）：C2D1 → C3D1；其他名称后面加序号。"""
    m = _CYCLE.search(label)
    if m:
        return _CYCLE.sub(f"C{int(m[1]) + n}D{m[2]}", label, count=1).split("起")[0].strip()
    return f"{label} 第 {n + 1} 次"


def expand(rows: list[dict], *, horizon: int = HORIZON_DAYS, limit: int = MAX_VISITS) -> tuple[list[dict], list[str]]:
    """草稿行 → 确认用的访视计划。周期性访视展开到 horizon 天；同一天的访视合并（窗口取较窄的一个）。"""
    notes: list[str] = []
    items: list[dict] = []
    for r in rows:
        if r["day"] < 1:
            notes.append(f"「{r['label']}」在首次给药前（筛选期），不生成访视")
            continue
        base = r["label"]
        first = _CYCLE.sub(lambda m: f"C{m[1]}D{m[2]}", base).split("起")[0].strip() if r.get("every") else base
        items.append({"label": first, "day": r["day"], "before": r["before"], "after": r["after"]})
        if r.get("every"):
            n, day = 1, r["day"] + r["every"]
            while day <= horizon:
                items.append({"label": _next_label(first, n, r["every"]), "day": day, "before": r["before"],
                              "after": r["after"]})
                n, day = n + 1, day + r["every"]
    merged: dict[int, dict] = {}
    for it in sorted(items, key=lambda x: x["day"]):
        if it["day"] in merged:
            m = merged[it["day"]]
            if it["label"] not in m["label"]:
                m["label"] = f"{m['label']} · {it['label']}"[:60]
            m["before"], m["after"] = min(m["before"], it["before"]), min(m["after"], it["after"])
        else:
            merged[it["day"]] = dict(it)
    out = list(merged.values())
    if len(out) > limit:
        notes.append(f"访视超过 {limit} 个，只保留前 {limit} 个（到方案日 D{out[limit - 1]['day']}）")
        out = out[:limit]
    return [{"seq": i, "name": f"访视 {i}", "label": it["label"], "day": it["day"], "before": it["before"],
             "after": it["after"]} for i, it in enumerate(out, 1)], notes


def clean_schedule(items: list[dict]) -> tuple[list[dict], list[str]]:
    """人工确认时提交的计划：逐行校验，按方案日排序重新编号。"""
    problems: list[str] = []
    rows: list[dict] = []
    for it in items or []:
        r, why = clean_row({**it, "every": 0})
        if r is None:
            problems.append(why)
        elif r["day"] < 1:
            problems.append(f"「{r['label']}」方案日应 ≥ 1（D1 为首次给药日）")
        else:
            rows.append(r)
    days = [r["day"] for r in rows]
    if len(set(days)) != len(days):
        problems.append("有两个访视在同一个方案日，请合并")
    if not rows:
        problems.append("访视计划为空")
    if len(rows) > 30:
        problems.append("访视不超过 30 个")
    rows.sort(key=lambda r: r["day"])
    return [{"seq": i, "name": f"访视 {i}", "label": r["label"], "day": r["day"], "before": r["before"],
             "after": r["after"]} for i, r in enumerate(rows, 1)], problems


def make_visits(schedule: list[dict], day1: date, today: date) -> list[dict]:
    """登记受试者时按 D1 生成访视（都还没有实际日期）。状态在读取时按今天计算。"""
    out = []
    for it in schedule:
        planned = day1 + timedelta(days=int(it["day"]) - 1)
        out.append({"seq": it["seq"], "name": it["name"], "day": it["day"], "planned_on": planned,
                    "window_before": it.get("before", 0), "window_after": it.get("after", 0), "status": "计划中"})
    return out


def record_status(planned_on: date, before: int, after: int, actual: date) -> str:
    """记录访视实际日期后的状态：窗口内为已完成，窗口外为超窗（质控规则 R-010 会提示）。"""
    return "已完成" if planned_on - timedelta(days=before) <= actual <= planned_on + timedelta(days=after) else "超窗"


__all__ = ["clean_row", "numbers_in_quote", "expand", "clean_schedule", "make_visits", "record_status"]
