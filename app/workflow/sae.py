"""SAE 报告（纯逻辑）：字段分工、校验、时限与 SUSAR 提示。

字段分三类，谁能填写由这里写死，不由模型决定：
    事实字段   代码从 EDC / EMR / LIS / 用药记录预填并标注来源，CRC 核对时可以修正「报告类型」「目前转归」
    事件描述   模型起草（编号、数字、日期、原句都要核对），CRC 修改，PI 可再修改
    医学判断   严重程度、与研究药物的关系、预期性、对研究药物采取的措施 —— 只有主要研究者在签署环节填写，
               AI 不预填，CRC 不能填写
三份快照：AI 原稿（提案 ai_payload）、CRC 核对版、PI 签署版（提案 human_edit.versions）。
"""
from __future__ import annotations

from datetime import datetime

JUDGEMENT: dict[str, tuple[str, tuple[str, ...]]] = {
    "severity": ("严重程度（CTCAE 分级）", ("1 级", "2 级", "3 级", "4 级", "5 级")),
    "causality": ("与研究药物的关系", ("肯定有关", "很可能有关", "可能有关", "可能无关", "肯定无关", "无法评价")),
    "expectedness": ("预期性（对照研究者手册）", ("预期", "非预期")),
    "action_taken": ("对研究药物采取的措施", ("剂量不变", "减量", "暂停用药", "永久停药", "不适用")),
}
EDITABLE: dict[str, tuple[str, tuple[str, ...]]] = {
    "report_type": ("报告类型", ("首次报告", "随访报告", "总结报告")),
    "outcome": ("目前转归", ("未恢复", "恢复中", "已恢复", "已恢复伴后遗症", "死亡", "未知")),
}
RELATED = ("肯定有关", "很可能有关", "可能有关")
JUDGEMENT_WORDS = r"(?:肯定|很可能|可能)(?:有关|无关)|与研究药物(?:有关|无关|相关|不相关)|非预期|SUSAR"


class FieldError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code             # forbidden | required | invalid


def options() -> dict:
    return {"judgement": [{"key": k, "label": v[0], "options": list(v[1])} for k, v in JUDGEMENT.items()],
            "editable": [{"key": k, "label": v[0], "options": list(v[1])} for k, v in EDITABLE.items()]}


def validate(stage_kind: str, fields: dict | None, current: dict | None = None) -> dict:
    """校验一个环节提交的字段，返回要写入的字段。

    stage_kind：review（CRC 核对）| sign（PI 判断并签名）。医学判断只能在 sign 环节填写，而且必须填全。
    """
    fields = {k: v for k, v in (fields or {}).items() if v not in (None, "")}
    current = current or {}
    out: dict = {}
    for k, v in fields.items():
        if k in JUDGEMENT:
            if stage_kind != "sign":
                raise FieldError("forbidden", f"「{JUDGEMENT[k][0]}」是医学判断，由主要研究者在签署环节填写")
            if v not in JUDGEMENT[k][1]:
                raise FieldError("invalid", f"「{JUDGEMENT[k][0]}」不在可选范围")
            out[k] = v
        elif k in EDITABLE:
            if v not in EDITABLE[k][1]:
                raise FieldError("invalid", f"「{EDITABLE[k][0]}」不在可选范围")
            out[k] = v
        else:
            raise FieldError("invalid", f"未知字段 {k}")
    if stage_kind == "sign":
        merged = {**current, **out}
        lack = [JUDGEMENT[k][0] for k in JUDGEMENT if not merged.get(k)]
        if lack:
            raise FieldError("required", "签署前请填写：" + "、".join(lack))
    return out


def susar_hint(fields: dict) -> str:
    """严重 + 相关 + 非预期 = 疑似 SUSAR。只提示报告路径，判断本身来自研究者。"""
    if fields.get("causality") in RELATED and fields.get("expectedness") == "非预期":
        return "按研究者判断，本事件为疑似 SUSAR（可疑且非预期的严重不良反应），申办者须按快速报告时限向药监部门报告"
    return ""


def clock(aware_at: datetime | None, due_at: datetime | None, now: datetime, reported_at: datetime | None = None) -> dict:
    """24 小时报告时限的状态。"""
    if not due_at:
        return {"state": "none", "text": "没有获知时间，无法计算报告时限"}
    if reported_at:
        late = (reported_at - due_at).total_seconds() / 3600
        return {"state": "late" if late > 0 else "done",
                "text": f"已于时限后 {late:.1f} 小时报告" if late > 0 else "已在 24 小时时限内报告"}
    left = (due_at - now).total_seconds() / 3600
    if left < 0:
        return {"state": "overdue", "hours": round(left, 1), "text": f"已超过 24 小时报告时限 {-left:.1f} 小时"}
    return {"state": "danger" if left <= 6 else "warn", "hours": round(left, 1), "text": f"距 24 小时报告时限还有 {left:.1f} 小时"}


__all__ = ["JUDGEMENT", "EDITABLE", "FieldError", "options", "validate", "susar_hint", "clock", "JUDGEMENT_WORDS"]
