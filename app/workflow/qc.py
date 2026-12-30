"""访视后质控规则（纯逻辑）：给一个访视的数据快照，算出质控发现。

结论行由代码生成，模型只在后面写解释与 Query 草稿（见 agent/steps.py）。规则只做确定性检查：
    R-010 访视超窗          R-011 检查项目在访视窗口外完成     R-012 ALT/AST >2×ULN 超 48 小时未判定临床意义
    R-013 检验异常未判定临床意义   R-014 eCRF 必填项为空        R-015 病程记录提及的症状未见 AE 记录（候选来自模型抽取）
每条发现带稳定的 key（规则 + 受试者 + 访视 + 对象），用于去重：已有进行中的提案或待回复的 Query 时只记为提示。

输入是普通字典（服务层从数据库组装）：
    visit = {"subject", "seq", "name", "day", "planned_on", "window": (start, end), "actual_on", "ecrf", "ref"}
    labs  = [{"ref", "item", "value", "unit", "ref_low", "ref_high", "collected_on"}]
    aes   = [{"ref", "code", "term"}]
    open_queries = [{"code", "visit_seq", "text"}]       # 同一受试者待回复 / 已回复未关闭的 Query
    candidates   = [{"term", "source", "quote", "written_on", "covered_by"}]   # agent/ae_extract 的核对结果
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

RULES: dict[str, dict] = {
    "R-010": {"title": "访视超窗", "version": "v1.0", "clause": "6.3", "level": "中"},
    "R-011": {"title": "检查项目在访视窗口外完成", "version": "v1.0", "clause": "6.3", "level": "中"},
    "R-012": {"title": "ALT / AST 超过 2×ULN 未在 48 小时内判定临床意义", "version": "v1.0", "clause": "8.3", "level": "高"},
    "R-013": {"title": "检验异常未判定临床意义", "version": "v1.0", "clause": "", "level": "中"},
    "R-014": {"title": "eCRF 必填项为空", "version": "v1.0", "clause": "", "level": "低"},
    "R-015": {"title": "病程记录提及的症状未见 AE 记录", "version": "v1.0", "clause": "9.1", "level": "中"},
}
LIVER = ("ALT", "AST")
CS_KEY = "clinical_significance"
BREAKER_LIMIT = 3            # 同一规则连续被判为误报的次数，达到后只提示、不再生成提案
SYNONYMS = {"头疼": "头痛", "发烧": "发热", "恶心呕吐": "恶心", "腹泻稀便": "腹泻", "皮疹瘙痒": "皮疹"}


def _md(d: date) -> str:
    return d.strftime("%m-%d")


def _num(v: float) -> str:
    return f"{v:g}"


def _finding(rule: str, visit: dict, obj: str, conclusion: str, refs: list[str], *, hint: str, short: str,
             source: str = "规则", quote: dict | None = None) -> dict:
    r = RULES[rule]
    clause = [f"P#{r['clause']}"] if r["clause"] else []
    return {"key": f"{rule}:{visit['subject']}:{visit['seq']}:{obj}", "rule": rule, "rule_id": f"{rule}@{r['version']}",
            "title": r["title"], "level": r["level"], "subject": visit["subject"], "visit_seq": visit["seq"],
            "visit": visit["name"], "object": obj, "conclusion": conclusion, "short": short,
            "refs": list(dict.fromkeys(refs + clause)), "query_hint": hint, "source": source, "quote": quote}


def _covered_by_query(obj_words: list[str], visit: dict, open_queries: list[dict]) -> str | None:
    for q in open_queries:
        if q.get("visit_seq") not in (None, visit["seq"]):
            continue
        if any(w and w in (q.get("text") or "") for w in obj_words):
            return q["code"]
    return None


def check_visit(visit: dict, labs: list[dict], open_queries: list[dict], now: datetime) -> list[dict]:
    """确定性规则。只检查已经完成的访视（有实际日期）。"""
    if not visit.get("actual_on"):
        return []
    out: list[dict] = []
    start, end = visit["window"]
    subj, name, vref = visit["subject"], visit["name"], visit["ref"]
    actual = visit["actual_on"]
    ecrf = visit.get("ecrf") or {}

    if actual < start or actual > end:
        days = (start - actual).days if actual < start else (actual - end).days
        out.append(_finding("R-010", visit, "visit",
                            f"{subj} {name} 实际 {_md(actual)} 完成，超出访视窗口（{_md(start)} ~ {_md(end)}）{days} 天", [vref],
                            hint="请确认超窗原因，并按 SOP 判断是否记录为方案偏离", short=f"访视超窗 {days} 天"))

    for section, data in ecrf.items():
        if not isinstance(data, dict) or not data.get("done_on"):
            continue
        done = date.fromisoformat(str(data["done_on"]))
        if start <= done <= end:
            continue
        days = (done - end).days if done > end else (start - done).days
        gap = (done - actual).days
        out.append(_finding("R-011", visit, section,
                            f"{subj} {name} 实际 {_md(actual)}，{section} 于 {_md(done)} 完成，"
                            f"{'晚于' if gap > 0 else '早于'}访视 {abs(gap)} 天、超出窗口（{_md(start)} ~ {_md(end)}）{days} 天", [vref],
                            hint=f"请核实 {section} 的实际检查日期，并说明未在访视当日 / 窗口内完成的原因",
                            short=f"{section} 超窗 {days} 天"))

    lab_section = ecrf.get("实验室") if isinstance(ecrf.get("实验室"), dict) else {}
    for lab in labs:
        item, value, hi, lo = lab["item"], lab["value"], lab.get("ref_high"), lab.get("ref_low")
        abnormal_high = hi is not None and value > hi
        abnormal_low = lo is not None and value < lo
        if not (abnormal_high or abnormal_low):
            continue
        entry = lab_section.get(item) if isinstance(lab_section.get(item), dict) else None
        if entry and entry.get(CS_KEY):
            continue                                                    # judged already
        refs = [lab["ref"], vref]
        if item in LIVER and abnormal_high and value > 2 * hi:
            hours = (now - datetime.combine(lab["collected_on"], datetime.min.time(), tzinfo=now.tzinfo)).total_seconds() / 3600
            if hours >= 48:
                ratio = f"{value / hi:.1f}"
                out.append(_finding("R-012", visit, item,
                                    f"{subj} {name} {item} {_num(value)} {lab['unit']}（{ratio}×ULN），超过 48 小时未见临床意义判定",
                                    refs, hint=f"请研究者判定 {item} 升高的临床意义（有临床意义 / 无临床意义），并在 eCRF 中记录；"
                                               "如有临床意义，请评估是否记录为 AE", short=f"{item} {ratio}×ULN 未判定临床意义"))
                continue
        where = f"高于参考上限 {_num(hi)}" if abnormal_high else f"低于参考下限 {_num(lo)}"
        out.append(_finding("R-013", visit, item,
                            f"{subj} {name} {item} {_num(value)} {lab['unit']}，{where}，eCRF 未见临床意义判定", refs,
                            hint=f"请研究者判定 {item} 异常的临床意义并在 eCRF 中记录", short=f"{item} 异常未判定临床意义"))

    for section, data in ecrf.items():
        rows = data if isinstance(data, list) else [data] if isinstance(data, dict) else []
        for row in rows:
            if not isinstance(row, dict):
                continue
            label = row.get("药名") or row.get("名称") or ""
            for k, v in row.items():
                if v is None and k != CS_KEY and not isinstance(row.get(k), dict):
                    obj = f"{section}:{label}:{k}" if label else f"{section}:{k}"
                    what = f"{section}「{label}」{k}" if label else f"{section} {k}"
                    out.append(_finding("R-014", visit, obj, f"{subj} {name} {what}为空", [vref],
                                        hint=f"请补充{what}，或说明无法获得的原因", short=f"{what}为空"))

    for f in out:
        words = [f["object"].split(":")[-1], f["object"].split(":")[1] if f["object"].count(":") >= 2 else ""]
        if f["rule"] in ("R-012", "R-013"):
            words = [f["object"]]
        code = _covered_by_query([w for w in words if w and w != "visit"], visit, open_queries)
        if code:
            f["covered_by"] = code
    return out


def _norm_term(t: str) -> str:
    t = (t or "").strip()
    return SYNONYMS.get(t, t)


def ae_findings(visit: dict, candidates: list[dict], aes: list[dict]) -> list[dict]:
    """模型抽取的症状候选（原句已核对）与已记录的 AE 对比：没有对应记录的才是发现。"""
    out = []
    terms = [_norm_term(a["term"]) for a in aes]
    refs = {a["ref"] for a in aes}
    for c in candidates:
        term = _norm_term(c["term"])
        if not term or not c.get("quote", {}).get("verified"):
            continue
        if c.get("covered_by") in refs:
            continue
        if any(term in t or t in term for t in terms if t):
            continue
        written = c.get("written_on")
        when = f"病程记录（{_md(written)}）" if isinstance(written, date) else "病程记录"
        out.append(_finding("R-015", visit, term, f"{visit['subject']} {when}提及「{term}」，未见对应 AE 记录",
                            [c["source"], visit["ref"]], source="模型抽取 + 规则比对", quote=c["quote"],
                            hint=f"请研究者判断「{term}」是否为不良事件；如是，请在 AE 页记录（名称、开始日期、严重程度、"
                                 "与研究药物关系、转归）", short=f"「{term}」未见 AE 记录"))
    return out


def tripped(rule_states: dict[str, dict], rule: str) -> bool:
    st = rule_states.get(rule) or {}
    return bool(st.get("tripped"))


def after_decision(state: dict | None, rejected: bool) -> dict:
    """一次人工审阅之后的规则状态：被拒累计，连续 BREAKER_LIMIT 次熔断；被接受清零。"""
    st = dict(state or {"rejects": 0, "tripped": False})
    if rejected:
        st["rejects"] = int(st.get("rejects", 0)) + 1
        st["tripped"] = st["rejects"] >= BREAKER_LIMIT
    else:
        st["rejects"], st["tripped"] = 0, False
    return st


def recent_unchecked(visits: list[dict], checked: set, today: date, days: int = 10) -> list[dict]:
    """近 days 天内完成、还没做过质控的访视（待办提醒用）。"""
    return [v for v in visits if v.get("actual_on") and today - timedelta(days=days) <= v["actual_on"] <= today
            and v["id"] not in checked]
