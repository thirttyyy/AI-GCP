"""从方案正文起草立项申请表：规则能取到的直接取，取不到的交给模型，值必须出现在逐字核对通过的原句里。

起草结果只是建议，申请人逐项确认后才提交；每个值都带来源（规则 / 模型）与原句，界面上可以查看。
"""
from __future__ import annotations

import re

from app.agent import elements
from app.agent.llm_base import ChatModel

FIELDS: tuple[tuple[str, str], ...] = (
    ("title", "研究名称（方案封面上的完整标题）"), ("sponsor", "申办方名称"), ("sponsor_protocol_no", "申办方方案编号"),
    ("phase", "研究分期，如 II 期"), ("indication", "适应症（疾病名称，不含入排条件）"), ("target", "本中心计划入组例数"),
    ("protocol_version", "方案版本号"), ("study_type", "研究类型：药物 或 器械"))
LABELS = dict(FIELDS)
SHORT = {"title": "研究名称", "sponsor": "申办方", "sponsor_protocol_no": "方案编号", "phase": "期别", "indication": "适应症",
         "target": "目标例数", "protocol_version": "方案版本", "study_type": "研究类型"}
_ROMAN = {"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "1": "I", "2": "II", "3": "III", "4": "IV", "一": "I", "二": "II",
          "三": "III", "四": "IV"}
_PHASE = re.compile(r"(?<![A-Za-z])(IV|I{1,3}|[ⅠⅡⅢⅣ1-4一二三四])\s*(?:[/／a-b期]\s*(IV|I{1,3}|[ⅠⅡⅢⅣ1-4]))?\s*期")


def norm_phase(v: str) -> str:
    m = _PHASE.search(v or "")
    if not m:
        return (v or "").strip()[:20]
    a = _ROMAN.get(m[1], m[1])
    b = _ROMAN.get(m[2], m[2]) if m[2] else ""
    return f"{a}/{b} 期" if b and b != a else f"{a} 期"


def _line_hit(text: str, pattern: str, group: int = 1, conv=lambda x: x.strip()):
    m = re.search(pattern, text)
    if not m:
        return None
    value = conv(m[group])
    if value in (None, ""):
        return None
    return {"value": value, "quote": elements._quote(text, m.start(), m.end(), limit=140), "by": "规则"}


def rule_draft(text: str) -> dict[str, dict]:
    t = text or ""
    head = t[:6000]
    out: dict[str, dict | None] = {}
    out["title"] = _line_hit(head, r"(?:研究名称|项目名称|试验名称|方案名称|研究题目|方案题目)\s*[:：]\s*([^\n]{6,200})")
    out["sponsor"] = _line_hit(head, r"申办(?:方|者|单位)(?:名称)?\s*[:：]\s*([^\n，。；（(]{2,60})")
    el = elements.rule_extract("方案", t)
    if el.get("protocol_no"):
        out["sponsor_protocol_no"] = el["protocol_no"]
    if el.get("version"):
        out["protocol_version"] = el["version"]
    if el.get("target"):
        out["target"] = el["target"]
    phase_src = (out["title"] or {}).get("value", "") if out.get("title") else ""
    m = _PHASE.search(phase_src)
    if m:
        out["phase"] = {"value": norm_phase(m[0]), "quote": out["title"]["quote"], "by": "规则"}
    else:
        out["phase"] = _line_hit(head, r"(?:研究分期|试验分期|分期)\s*[:：]?\s*\n?\s*([^\n]{1,20}期)", conv=norm_phase)
    out["indication"] = _line_hit(head, r"适应症\s*[:：]\s*([^\n，。；]{2,80})")
    dev = re.search(r"医疗器械|器械临床试验", head)
    if dev:
        out["study_type"] = {"value": "器械", "quote": elements._quote(head, dev.start(), dev.end()), "by": "规则"}
    elif re.search(r"药物|注射液|片|胶囊|给药", head):
        m2 = re.search(r"药物|注射液|胶囊|给药", head)
        out["study_type"] = {"value": "药物", "quote": elements._quote(head, m2.start(), m2.end()), "by": "规则"}
    return {k: v for k, v in out.items() if v}


def draft(text: str, *, llm: ChatModel | None, doc_ref: str, trace_id: str = "") -> dict:
    """返回 {"fields": {key: {value, quote, by}}, "problems": [...], "asked": [...]}。"""
    found = rule_draft(text)
    missing = [k for k, _ in FIELDS if k not in found]
    problems: list[str] = []
    if missing and llm is not None:
        got, problems = elements.model_extract(llm, kind="方案", text=text, fields=missing, doc_ref=doc_ref,
                                               purpose="application_draft", trace_id=trace_id, labels=LABELS)
        for k, v in got.items():
            if k == "phase":
                v = v | {"value": norm_phase(str(v["value"]))}
            if k == "study_type" and v["value"] not in ("药物", "器械"):
                problems.append(f"{LABELS[k]}：「{v['value']}」不在可选范围，未采信")
                continue
            found[k] = v
    return {"fields": found, "problems": problems, "asked": missing}


__all__ = ["FIELDS", "SHORT", "rule_draft", "draft", "norm_phase"]
