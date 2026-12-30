"""提案状态机（纯逻辑）。

一条提案 = AI 对一个受控动作的建议。它按固定的审批环节推进，每个环节只有指定角色的自然人能操作；
AI 服务账号不在任何环节里，也不能自行批准。最后一个环节批准后由系统按批准人的授权执行写入，
再回读原系统核验真实状态。

    草稿 ──(路由)──▶ 待审阅 / 待签署 ──(逐环节批准)──▶ 已执行 ──(回读一致)──▶ 已核验
      │                    │                              └──(回读不一致)──▶ 执行失败
      │                    ├──(拒绝，必须写原因)──▶ 已拒绝
      │                    └──(超过截止时间)──────▶ 已过期（升级给上级角色）
    权限模式 plan 时停在草稿，不进入任何人的待办；readonly 时根本不生成提案。

审批环节由 PLAYBOOK 按动作类型固定写死，不由模型决定。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime

DRAFT, REVIEW, SIGN = "草稿", "待审阅", "待签署"
EXECUTED, VERIFIED, REJECTED, EXPIRED, FAILED = "已执行", "已核验", "已拒绝", "已过期", "执行失败"
PENDING = frozenset({REVIEW, SIGN})
CLOSED = frozenset({VERIFIED, REJECTED, EXPIRED, FAILED})
STATUSES = (DRAFT, REVIEW, SIGN, EXECUTED, VERIFIED, REJECTED, EXPIRED, FAILED)


@dataclass(frozen=True)
class Stage:
    kind: str                    # review | sign
    roles: tuple[str, ...]       # roles that may act on this stage
    label: str                   # 确认回复 / 医学判断并签名
    meaning: str = ""            # what the person attests to; non-empty → recorded as a signature event

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class Playbook:
    action_key: str              # roles.ACTIONS key the proposal ends in
    tier: str                    # readonly | draft | submit
    stages: tuple[Stage, ...]
    executor: str                # name of the write the system performs after the last approval
    after: str = ""              # what happens next, outside this proposal (shown to people)


PLAYBOOK: dict[str, Playbook] = {
    "query.answer": Playbook(
        action_key="query.answer", tier="draft",
        stages=(Stage("review", ("CRC", "PI", "SUBI"), "审阅并确认 Query 回复",
                      "我已审阅 AI 草拟的 Query 回复，确认其内容与源文件一致，同意以我的名义提交"),),
        executor="edc.query_answer", after="写入 EDC 后由 DM / CRA 人工关闭 Query"),
    "query.send": Playbook(
        action_key="query.send", tier="draft",
        stages=(Stage("review", ("CRC", "PI", "SUBI"), "审阅质控发现",
                      "我已核对源记录，确认该质控发现成立，同意把 Query 草稿提交数据管理员 / 监查员"),
                Stage("sign", ("DM", "CRA"), "发出 Query",
                      "我已审阅该 Query，确认内容准确、措辞中立，同意以我的名义在 EDC 中发出")),
        executor="edc.query_create", after="发出后研究中心在 EDC 回复；CRC 可以让 AI 草拟回复，由研究者判定的事项仍由研究者完成"),
    "sae.report": Playbook(
        action_key="sae.report", tier="submit",
        stages=(Stage("review", ("CRC", "SUBI"), "核对事实字段与事件描述",
                      "我已逐项核对 SAE 报告的事实字段与事件描述，与源记录一致，同意提交主要研究者判断并签署"),
                Stage("sign", ("PI",), "医学判断并电子签名",
                      "我作为主要研究者，已对该严重不良事件的严重程度、与研究药物的关系、预期性及对研究药物采取的措施"
                      "作出判断，确认报告内容真实、准确，同意以我的名义向申办者与伦理委员会报告")),
        executor="safety.sae_report", after="报告写入安全报告记录后，按 SOP 递交申办者与伦理委员会；病情进展以随访报告提交"),
    "study.create": Playbook(
        action_key="study.create", tier="draft",
        stages=(Stage("review", ("OFFICE",), "机构办形式审查并受理立项",
                      "我已审阅立项申请材料与 AI 预审结果，确认研究编号与必要参数，同意受理立项"),),
        executor="ctms.create_study", after="受理后研究进入「立项中」，在研究页补正材料并推进科学性审查、伦理、合同"),
}


class TransitionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code             # forbidden | invalid | reason_required | ack_required | mode | blocked


@dataclass(frozen=True)
class Decision:
    status: str
    stage_index: int
    execute: bool                # True: the last stage was approved, the system must now perform the write
    audit_action: str
    signature_meaning: str = ""


def stage_status(stages: tuple[Stage, ...], index: int) -> str:
    return SIGN if stages[index].kind == "sign" else REVIEW


def initial_status(mode: str, stages: tuple[Stage, ...]) -> str:
    if mode == "readonly":
        raise TransitionError("mode", "只读模式：AI 只读取与提示，不生成提案")
    if mode == "plan":
        return DRAFT
    return stage_status(stages, 0)


def decide(status: str, stages: tuple[Stage, ...], index: int, op: str, role: str, *, reason: str = "",
           ack: bool = False, mode: str = "confirm", blocked: str = "") -> Decision:
    """校验一次人工操作并给出新状态。只做判断，不改任何东西。

    blocked：非空表示提案对象存在阻断项（如立项预审发现缺少方案），此时只能拒绝，不能批准。
    """
    if op == "route":                                   # plan-mode draft → into the first reviewer's queue
        if status != DRAFT:
            raise TransitionError("invalid", f"只有草稿可以提交审批（当前：{status}）")
        if mode != "confirm":
            raise TransitionError("mode", "当前权限模式不允许把提案送入审批")
        if role not in stages[0].roles:
            raise TransitionError("forbidden", "需要 " + "、".join(stages[0].roles) + " 角色")
        return Decision(stage_status(stages, 0), 0, False, "提交草稿进入审批")

    if status not in PENDING:
        raise TransitionError("invalid", f"提案当前为「{status}」，不能再操作")
    stage = stages[index]
    if role not in stage.roles:
        raise TransitionError("forbidden", f"「{stage.label}」需要 " + "、".join(stage.roles) + " 角色")

    if op == "reject":
        if not reason.strip():
            raise TransitionError("reason_required", "拒绝必须写明原因")
        return Decision(REJECTED, index, False, "拒绝提案")
    if op == "accept":
        if blocked:
            raise TransitionError("blocked", f"存在阻断项，不能批准：{blocked}。请拒绝并写明需补正的内容")
        if stage.meaning and not ack:
            raise TransitionError("ack_required", "请先确认签名含义")
        nxt = index + 1
        if nxt >= len(stages):
            return Decision(EXECUTED, index, True, f"批准：{stage.label}", stage.meaning)
        return Decision(stage_status(stages, nxt), nxt, False, f"批准：{stage.label}", stage.meaning)
    raise TransitionError("invalid", f"未知操作 {op}")


def is_expired(status: str, due_at: datetime | None, now: datetime) -> bool:
    return status in PENDING and due_at is not None and now > due_at


ESCALATE_TO = {"CRC": "PI", "SUBI": "PI", "PI": "OFFICE", "DM": "OFFICE", "CRA": "OFFICE", "PHARM": "OFFICE"}


def escalation_target(roles: tuple[str, ...]) -> str:
    """过期提案升级给谁：取当前环节第一个角色的上级。"""
    return ESCALATE_TO.get(roles[0], "OFFICE") if roles else "OFFICE"
