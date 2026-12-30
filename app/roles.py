"""角色与权限矩阵（纯数据，无依赖）。

动作定义与角色边界见 docs/architecture.md。
- tier 是动作对系统的影响：只读 / 写草稿 / 对外提交（决定审批档位）。
- ai 是 AI 能参与到什么程度：auto = AI 可自动执行（只读、留痕）；propose = AI 提议、具备角色的人审批后执行；
  never = AI 不得触碰，最多准备材料。
- roles 是可以执行或批准该动作的角色。AI 服务账号不在任何 roles 里。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass

ROLES: dict[str, dict[str, str]] = {
    "CRC": {"label": "CRC", "name": "临床研究协调员"},
    "PI": {"label": "PI", "name": "主要研究者"},
    "SUBI": {"label": "Sub-I", "name": "研究者"},
    "DM": {"label": "DM", "name": "数据管理员"},
    "CRA": {"label": "CRA", "name": "监查员"},
    "PHARM": {"label": "药管", "name": "药物管理员"},
    "OFFICE": {"label": "机构办", "name": "机构办秘书 / 质控员"},
    "EC_SEC": {"label": "伦理秘书", "name": "伦理委员会秘书"},
}
ROLE_CODES = frozenset(ROLES)
SEES_ALL_STUDIES = frozenset({"OFFICE", "EC_SEC"})    # 机构视角：可查看全部研究

TIERS = {"readonly": "只读", "draft": "写草稿", "submit": "对外提交"}
AI_MODES = {
    "auto": "AI 可自动执行（只读、留痕）",
    "propose": "AI 提议，你审批后执行",
    "never": "仅限人工，AI 只准备材料",
}

ALL = tuple(ROLES)


@dataclass(frozen=True)
class Action:
    key: str
    label: str
    stage: str
    tier: str
    ai: str
    roles: tuple[str, ...]
    note: str = ""

    def as_dict(self) -> dict:
        return asdict(self) | {"tier_label": TIERS[self.tier], "ai_label": AI_MODES[self.ai]}


ACTIONS: tuple[Action, ...] = (       # 按生命周期顺序排列，同一环节的动作相邻（设置页按环节分组展示）
    Action("study.view", "查看研究、受试者与文件", "通用", "readonly", "auto", ALL),
    Action("study.apply", "提交立项申请", "研究创建 · 启动与治理", "draft", "never", ("CRC", "PI"),
           "申请由研究团队提交；AI 只做预审"),
    Action("startup.prereview", "立项 / 伦理材料预审", "研究创建 · 启动与治理", "readonly", "auto",
           ("CRC", "PI", "OFFICE", "EC_SEC")),
    Action("study.create", "受理立项并创建研究", "研究创建 · 启动与治理", "draft", "propose", ("OFFICE",),
           "AI 根据预审结果起草形式审查意见，机构办审阅后在 CTMS 创建研究"),
    Action("materials.add", "补正材料 / 修正立项参数", "研究创建 · 启动与治理", "draft", "never", ("CRC", "PI", "OFFICE")),
    Action("sci.pass", "记录科学性审查结论", "研究创建 · 启动与治理", "submit", "never", ("OFFICE",),
           "结论由学术委员会 / 专家作出，机构办记录"),
    Action("startup.approve", "批准立项", "研究创建 · 启动与治理", "submit", "never", ("OFFICE",)),
    Action("ethics.submit", "提交伦理审查", "研究创建 · 启动与治理", "submit", "never", ("CRC", "PI")),
    Action("ethics.record", "记录伦理审查意见", "研究创建 · 启动与治理", "submit", "never", ("EC_SEC",),
           "意见由伦理委员会作出，秘书记录"),
    Action("contract.sign", "记录合同签署", "研究创建 · 启动与治理", "submit", "never", ("OFFICE",)),
    Action("hgr.file", "记录人类遗传资源备案", "研究创建 · 启动与治理", "submit", "never", ("OFFICE",)),
    Action("kickoff.done", "启动会完成，研究进入实施", "研究创建 · 启动与治理", "submit", "never", ("OFFICE", "PI")),
    Action("schedule.confirm", "确认访视计划", "研究创建 · 启动与治理", "draft", "propose", ("CRC", "PI", "OFFICE", "DM"),
           "AI 从方案抽取访视计划草稿，人核对确认后才用于生成受试者访视"),
    Action("screen.prescreen", "按入排标准预筛候选", "候选与入组", "readonly", "auto", ("CRC", "PI", "SUBI")),
    Action("consent.record", "记录知情同意", "候选与入组", "draft", "never", ("CRC",), "告知与签署由研究者完成"),
    Action("enroll.confirm", "确认正式入组", "候选与入组", "submit", "never", ("PI", "SUBI")),
    Action("entry.record", "体验环境手工录入（受试者、访视、检验、病程、AE、用药）", "访视与 eCRF", "draft", "never",
           ("CRC", "PI", "SUBI"), "正式部署时由 HIS / LIS / EDC 接口读取，不手工录入"),
    Action("visit.qc", "访视后智能质控", "访视与 eCRF", "readonly", "auto", ("CRC", "DM", "CRA")),
    Action("lab.judge", "判定异常值临床意义", "访视与 eCRF", "draft", "never", ("PI", "SUBI")),
    Action("sdv.verify", "源数据核查（SDV）", "访视与 eCRF", "draft", "never", ("CRA",)),
    Action("qc.review", "审阅质控发现", "Query 与质量", "draft", "propose", ("CRC",)),
    Action("query.send", "发出 Query", "Query 与质量", "draft", "propose", ("DM", "CRA")),
    Action("query.answer", "回复 Query", "Query 与质量", "draft", "propose", ("CRC", "PI", "SUBI")),
    Action("query.close", "关闭 Query", "Query 与质量", "draft", "never", ("DM", "CRA")),
    Action("drug.reconcile", "药物台账一致性检查", "药物管理", "readonly", "auto", ("PHARM", "CRA")),
    Action("drug.confirm", "确认药物发放、回收与台账更正", "药物管理", "draft", "propose", ("PHARM",)),
    Action("sae.draft", "整理 SAE 报告材料", "AE/SAE 安全", "draft", "propose", ("CRC", "PI", "SUBI")),
    Action("sae.sign", "SAE 医学判断并电子签名", "AE/SAE 安全", "submit", "never", ("PI",),
           "严重性、因果关系、预期性由研究者判定"),
    Action("sae.report", "向申办者 / 伦理报告 SAE", "AE/SAE 安全", "submit", "never", ("PI",),
           "主要研究者负责报告（不得授权），机构秘书可按 SOP 代为递交"),
    Action("unblind", "紧急揭盲", "AE/SAE 安全", "submit", "never", ("PI",)),
    Action("db.lock", "数据库锁定 / 解锁", "锁库与分析", "submit", "never", ("DM",)),
    Action("closeout.check", "结题条件与材料齐备性检查", "结题与归档", "readonly", "auto", ("OFFICE", "CRC", "CRA")),
    Action("closeout.approve", "批准结题与归档", "结题与归档", "submit", "never", ("OFFICE", "PI")),
    Action("audit.query", "查询稽查轨迹", "质控与稽查", "readonly", "auto", ALL),
    Action("settings.manage", "调整 Skills 与权限模式", "设置", "submit", "never", ("OFFICE",), "在变更控制下执行"),
)
ACTIONS_BY_KEY = {a.key: a for a in ACTIONS}


def can(role: str, action_key: str) -> bool:
    a = ACTIONS_BY_KEY.get(action_key)
    return bool(a and role in a.roles)


def actions_for(role: str) -> list[Action]:
    return [a for a in ACTIONS if role in a.roles]


def role_label(role: str) -> str:
    return ROLES.get(role, {}).get("label", role)


def matrix() -> dict:
    return {"roles": [{"code": c, **v} for c, v in ROLES.items()],
            "tiers": TIERS, "ai_modes": AI_MODES,
            "actions": [a.as_dict() for a in ACTIONS]}
