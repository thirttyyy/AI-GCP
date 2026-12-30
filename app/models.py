"""数据表。

分两类：
1. 模拟的医院 GCP 系统数据（研究、受试者、访视、检验、病程、AE、Query、文件）。原型里存在同一个 SQLite，
   产品期由适配层从机构管理系统 / HIS / LIS / EDC / eTMF 只读取得，这些表届时只做缓存或不存在。
2. AI-GCP 自己的数据（提案、任务、稽查事件、模型调用）。稽查事件只追加，人和 AI 服务账号写在同一条轨迹里。

约定：时刻列存 UTC；JSON 列整体赋值才会被持久化（不要原地修改）。
"""
from __future__ import annotations

from datetime import date, datetime

from sqlalchemy import (JSON, Boolean, Date, DateTime, Float, ForeignKey, Index, Integer, String, Text,
                        UniqueConstraint, event)
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.db import Base
from app.timeutil import now_utc

# Bump when tables change. Startup refuses to modify an incompatible database.
SCHEMA_VERSION = "6"


class Meta(Base):
    __tablename__ = "meta"
    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")


# ---------------- people ----------------
class User(Base):
    """演示用户。产品期对接医院统一认证，这里只保留身份与角色。"""
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    short: Mapped[str] = mapped_column(String(40))              # 王CRC
    name: Mapped[str] = mapped_column(String(40))               # 王敏
    role: Mapped[str] = mapped_column(String(10))               # roles.ROLES key
    title: Mapped[str] = mapped_column(String(80), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)


# ---------------- simulated hospital GCP data ----------------
class Study(Base):
    __tablename__ = "studies"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(40), unique=True)  # GCP-2026-001
    title: Mapped[str] = mapped_column(Text)
    short_title: Mapped[str] = mapped_column(String(80), default="")
    phase: Mapped[str] = mapped_column(String(20), default="")
    indication: Mapped[str] = mapped_column(String(80), default="")
    sponsor: Mapped[str] = mapped_column(String(120), default="")
    department: Mapped[str] = mapped_column(String(80), default="")
    stage: Mapped[str] = mapped_column(String(10))              # 待受理 | 已退回 | 立项中 | 实施中 | 结题中 | 已结题
    pi_name: Mapped[str] = mapped_column(String(40), default="")
    target_enrollment: Mapped[int] = mapped_column(Integer, default=0)
    enrolled_override: Mapped[int | None] = mapped_column(Integer, nullable=True)  # studies without subject rows
    protocol_version: Mapped[str] = mapped_column(String(20), default="")
    protocol: Mapped[dict] = mapped_column(JSON, default=dict)  # {schedule: [...], clauses: [...]}
    gates: Mapped[list] = mapped_column(JSON, default=list)     # [{key, label, status, note, date, source}]
    milestones: Mapped[list] = mapped_column(JSON, default=list)  # start-up lines: 立项 / 伦理 / 合同
    accepted_on: Mapped[date | None] = mapped_column(Date, nullable=True)        # 立项受理日（启动时限起点）
    startup_target_weeks: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sop_versions: Mapped[dict] = mapped_column(JSON, default=dict)
    # 研究创建与启动（第 3 步）：立项申请参数、启动推进记录、最近一次 AI 预审结果
    sponsor_protocol_no: Mapped[str] = mapped_column(String(60), default="")
    study_type: Mapped[str] = mapped_column(String(10), default="药物")          # 药物 | 器械
    hgr_required: Mapped[bool] = mapped_column(Boolean, default=False)
    application: Mapped[dict] = mapped_column(JSON, default=dict)   # {applied_on, applied_by, hgr_reason, template_from}
    startup_log: Mapped[dict] = mapped_column(JSON, default=dict)   # accepted / sci / approved / ethics / contract / hgr / kickoff
    prereview: Mapped[dict] = mapped_column(JSON, default=dict)     # {at, by, icf_id, rules, ethics, summary, model, ...}
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    members: Mapped[list["StudyMember"]] = relationship(back_populates="study", cascade="all, delete-orphan")
    subjects: Mapped[list["Subject"]] = relationship(back_populates="study", cascade="all, delete-orphan",
                                                     order_by="Subject.code")
    documents: Mapped[list["Document"]] = relationship(back_populates="study", cascade="all, delete-orphan",
                                                       order_by="Document.id")


class StudyMember(Base):
    """研究团队成员与其在本研究中的角色；决定谁能看到这个研究（机构视角角色除外）。"""
    __tablename__ = "study_members"
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), primary_key=True)
    role: Mapped[str] = mapped_column(String(10))
    study: Mapped[Study] = relationship(back_populates="members")
    user: Mapped[User] = relationship()


class Subject(Base):
    __tablename__ = "subjects"
    __table_args__ = (UniqueConstraint("study_id", "code", name="uq_subject_code"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))               # S007
    status: Mapped[str] = mapped_column(String(10))             # 筛选中 | 筛选失败 | 治疗中 | 随访中 | 已完成 | 已脱落
    sex: Mapped[str] = mapped_column(String(2), default="")
    age: Mapped[int | None] = mapped_column(Integer, nullable=True)
    consent_version: Mapped[str] = mapped_column(String(20), default="")
    consented_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    enrolled_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    day1: Mapped[date | None] = mapped_column(Date, nullable=True)             # 首次给药日（D1）
    withdrawn_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    study: Mapped[Study] = relationship(back_populates="subjects")
    visits: Mapped[list["Visit"]] = relationship(back_populates="subject", cascade="all, delete-orphan",
                                                 order_by="Visit.seq")


class Visit(Base):
    __tablename__ = "visits"
    __table_args__ = (UniqueConstraint("subject_id", "seq", name="uq_visit_seq"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    name: Mapped[str] = mapped_column(String(40))               # 访视 3
    day: Mapped[int] = mapped_column(Integer)                   # 方案日 D15
    planned_on: Mapped[date] = mapped_column(Date)
    window_before: Mapped[int] = mapped_column(Integer, default=0)
    window_after: Mapped[int] = mapped_column(Integer, default=0)
    actual_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    status: Mapped[str] = mapped_column(String(10))             # 已完成 | 窗口期内 | 未到期 | 超窗 | 缺失 | 不适用
    booked: Mapped[bool] = mapped_column(Boolean, default=False)
    ecrf: Mapped[dict] = mapped_column(JSON, default=dict)      # eCRF snapshot (simulated EDC)
    subject: Mapped[Subject] = relationship(back_populates="visits")


class LabResult(Base):
    """检验结果（模拟 LIS）。id 即引用编号 L#<id>。"""
    __tablename__ = "lab_results"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    visit_id: Mapped[int | None] = mapped_column(ForeignKey("visits.id"), nullable=True)
    item: Mapped[str] = mapped_column(String(40))
    value: Mapped[float] = mapped_column(Float)
    unit: Mapped[str] = mapped_column(String(20), default="")
    ref_low: Mapped[float | None] = mapped_column(Float, nullable=True)
    ref_high: Mapped[float | None] = mapped_column(Float, nullable=True)
    collected_on: Mapped[date] = mapped_column(Date)
    source: Mapped[str] = mapped_column(String(10), default="LIS")


class EmrNote(Base):
    """病程记录（模拟 EMR）。id 即引用编号 N#<id>；全文是原句核对的源。"""
    __tablename__ = "emr_notes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    written_on: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(20), default="病程记录")
    author: Mapped[str] = mapped_column(String(40), default="")
    text: Mapped[str] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(10), default="EMR")


class AdverseEvent(Base):
    """不良事件（模拟 EDC AE 页 + 安全报告）。医学判定字段由研究者填写，AI 不预填。"""
    __tablename__ = "adverse_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    code: Mapped[str] = mapped_column(String(20))               # AE-003 / SAE-001
    term: Mapped[str] = mapped_column(String(80))
    onset_on: Mapped[date] = mapped_column(Date)
    serious: Mapped[bool] = mapped_column(Boolean, default=False)
    serious_criteria: Mapped[str] = mapped_column(String(40), default="")   # 住院 / 危及生命 …
    severity: Mapped[str | None] = mapped_column(String(20), nullable=True)
    causality: Mapped[str | None] = mapped_column(String(20), nullable=True)
    expectedness: Mapped[str | None] = mapped_column(String(20), nullable=True)
    outcome: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(10))             # 记录中 | 待判定 | 待上报 | 已上报 | 已关闭
    aware_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    report_due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="EDC")
    action_taken: Mapped[str | None] = mapped_column(String(20), nullable=True)   # 对研究药物采取的措施（研究者判定）
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    report: Mapped[dict] = mapped_column(JSON, default=dict)     # 研究者签署的 SAE 报告快照（含内容哈希）


class Exposure(Base):
    """研究用药记录（模拟 EDC 药物暴露页）。引用编号 R#EX-<id>。"""
    __tablename__ = "exposures"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"), index=True)
    drug: Mapped[str] = mapped_column(String(60))
    dose: Mapped[str] = mapped_column(String(20), default="")
    unit: Mapped[str] = mapped_column(String(20), default="")
    route: Mapped[str] = mapped_column(String(20), default="")
    given_on: Mapped[date] = mapped_column(Date)
    end_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    cycle: Mapped[str] = mapped_column(String(20), default="")
    source: Mapped[str] = mapped_column(String(10), default="EDC")


class DataQuery(Base):
    """数据质疑（Query），模拟 EDC。类名避开 SQLAlchemy 的 Query。"""
    __tablename__ = "queries"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"), index=True)
    subject_id: Mapped[int | None] = mapped_column(ForeignKey("subjects.id"), nullable=True)
    visit_id: Mapped[int | None] = mapped_column(ForeignKey("visits.id"), nullable=True)
    code: Mapped[str] = mapped_column(String(20), unique=True)  # Q-2026-118
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10))             # 待回复 | 已回复 | 已关闭
    opened_on: Mapped[date] = mapped_column(Date)
    due_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    opened_by: Mapped[str] = mapped_column(String(40), default="")
    answer: Mapped[str] = mapped_column(Text, default="")
    answered_by: Mapped[str] = mapped_column(String(40), default="")
    answered_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    closed_by: Mapped[str] = mapped_column(String(40), default="")
    closed_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    source: Mapped[str] = mapped_column(String(10), default="EDC")


class Document(Base):
    __tablename__ = "documents"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"), index=True)
    kind: Mapped[str] = mapped_column(String(20))               # 方案 | 知情同意书 | 研究者手册 | 伦理批件 …
    title: Mapped[str] = mapped_column(String(200))
    version: Mapped[str] = mapped_column(String(20), default="")
    status: Mapped[str] = mapped_column(String(10))             # 生效 | 草稿 | 已替代 | 缺失 | 待签署
    effective_on: Mapped[date | None] = mapped_column(Date, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(10), default="eTMF")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)       # 结构化要素：方案例数、知情同意书引用的方案版本、资质归属
    content: Mapped[str] = mapped_column(Text, default="")       # 电子正文（预检与原文核对的源）；引用编号 D#<id>
    uploaded_by: Mapped[str] = mapped_column(String(40), default="")
    # 原件（上传的 PDF / Word / 文本）；种子里的历史文件没有原件
    file_name: Mapped[str] = mapped_column(String(160), default="")
    file_path: Mapped[str] = mapped_column(String(300), default="")   # 相对 upload_dir
    file_size: Mapped[int] = mapped_column(Integer, default=0)
    file_sha256: Mapped[str] = mapped_column(String(64), default="")
    file_pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    text_note: Mapped[str] = mapped_column(String(200), default="")   # 文字提取结果说明（如"可能是扫描件"）
    study: Mapped[Study] = relationship(back_populates="documents")


class QcRun(Base):
    """一次访视后质控：规则发现、模型抽取的 AE 候选（含原句核对结果）、每条发现的去向（提案 / 仅提示）。"""
    __tablename__ = "qc_runs"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"), index=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey("subjects.id"))
    visit_id: Mapped[int] = mapped_column(ForeignKey("visits.id"), index=True)
    trace_id: Mapped[str] = mapped_column(String(40), default="")
    run_by: Mapped[str] = mapped_column(String(40), default="")
    run_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    findings: Mapped[list] = mapped_column(JSON, default=list)
    candidates: Mapped[list] = mapped_column(JSON, default=list)
    rejected: Mapped[list] = mapped_column(JSON, default=list)
    notes: Mapped[list] = mapped_column(JSON, default=list)      # 读取的病程编号
    model: Mapped[str] = mapped_column(String(60), default="")
    error: Mapped[str] = mapped_column(String(200), default="")


class RuleState(Base):
    """质控规则在某个研究里的状态：连续被判为误报的次数与熔断。"""
    __tablename__ = "rule_states"
    __table_args__ = (UniqueConstraint("study_id", "rule", name="uq_rule_state"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"))
    rule: Mapped[str] = mapped_column(String(10))
    rejects: Mapped[int] = mapped_column(Integer, default=0)
    tripped: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


class Upload(Base):
    """上传的原件（还没归入某个研究的文件）。提交申请或补正时转成 Document。"""
    __tablename__ = "uploads"
    id: Mapped[str] = mapped_column(String(24), primary_key=True)
    name: Mapped[str] = mapped_column(String(160))
    ext: Mapped[str] = mapped_column(String(8))
    size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64))
    path: Mapped[str] = mapped_column(String(300))              # 相对 upload_dir
    text: Mapped[str] = mapped_column(Text, default="")
    pages: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)    # 提取到了文字
    note: Mapped[str] = mapped_column(String(200), default="")
    guess_kind: Mapped[str] = mapped_column(String(20), default="其他")
    guess_version: Mapped[str] = mapped_column(String(20), default="")
    source: Mapped[str] = mapped_column(String(40), default="上传")   # 上传 | 示例案例：gt417
    uploaded_by: Mapped[str] = mapped_column(ForeignKey("users.id"))
    used_doc_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


# ---------------- AI-GCP's own data ----------------
class Proposal(Base):
    """AI 提案。三份快照：AI 原文（ai_payload）、人工修改（human_edit）、最终版（final_payload）。

    审批环节（stages）在创建时按 workflow.machine.PLAYBOOK 固定写入，之后不再改变。
    角色待办由 workflow.inbox 实时推导，不单独落表。
    """
    __tablename__ = "proposals"
    __table_args__ = (Index("ix_proposals_study_status", "study_id", "status"),
                      Index("ix_proposals_target", "action_key", "target_id"))
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id"))
    subject_code: Mapped[str] = mapped_column(String(20), default="")
    action_key: Mapped[str] = mapped_column(String(40))         # workflow.machine.PLAYBOOK key
    target_type: Mapped[str] = mapped_column(String(30), default="")
    target_id: Mapped[str] = mapped_column(String(60), default="")
    lifecycle: Mapped[str] = mapped_column(String(20), default="")   # 生命周期环节（Query 与质量 …）
    kind: Mapped[str] = mapped_column(String(10))               # tier: readonly | draft | submit
    title: Mapped[str] = mapped_column(Text)
    conclusion: Mapped[str] = mapped_column(Text, default="")   # code-generated conclusion line
    evidence: Mapped[list] = mapped_column(JSON, default=list)  # [{ref, label, text}]
    checks: Mapped[dict] = mapped_column(JSON, default=dict)    # three-step review texts
    quotes: Mapped[list] = mapped_column(JSON, default=list)    # verbatim-checked quotes
    problems: Mapped[list] = mapped_column(JSON, default=list)  # guard findings shown to reviewers
    confidence: Mapped[str] = mapped_column(String(4), default="")
    rule_id: Mapped[str] = mapped_column(String(40), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    ai_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    human_edit: Mapped[dict] = mapped_column(JSON, default=dict)
    final_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(10), default="草稿")
    stages: Mapped[list] = mapped_column(JSON, default=list)    # [{kind, roles, label, meaning}]
    stage_index: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(40), default="")   # the person who asked AI for it
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    escalated_to: Mapped[str | None] = mapped_column(String(40), nullable=True)
    idempotency_key: Mapped[str] = mapped_column(String(64), unique=True)
    trace_id: Mapped[str] = mapped_column(String(40), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)

    @property
    def code(self) -> str:
        return f"P-{self.id:04d}"


class AuditEvent(Base):
    """稽查事件：只追加。数据库触发器拒绝 UPDATE / DELETE，ORM 层同样拒绝。"""
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_ts", "ts"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    actor_type: Mapped[str] = mapped_column(String(12))         # human | ai_service | system
    actor_id: Mapped[str] = mapped_column(String(40))
    actor_name: Mapped[str] = mapped_column(String(40), default="")
    actor_role: Mapped[str] = mapped_column(String(10), default="")
    action: Mapped[str] = mapped_column(String(60))
    target_type: Mapped[str] = mapped_column(String(30), default="")
    target_id: Mapped[str] = mapped_column(String(60), default="")
    study_id: Mapped[int | None] = mapped_column(ForeignKey("studies.id"), nullable=True)
    old_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    new_value: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    trace_id: Mapped[str] = mapped_column(String(40), default="")
    signature: Mapped[dict | None] = mapped_column(JSON, nullable=True)   # {meaning, content_hash} for e-sign events


class LlmCall(Base):
    """模型调用留痕：模型、用途、提示词哈希、用量、耗时、成败。不存提示词原文。"""
    __tablename__ = "llm_calls"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)
    model: Mapped[str] = mapped_column(String(60))
    purpose: Mapped[str] = mapped_column(String(60), default="")
    prompt_hash: Mapped[str] = mapped_column(String(32), default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    code: Mapped[str] = mapped_column(String(30), default="")
    http_status: Mapped[int] = mapped_column(Integer, default=0)
    ms: Mapped[int] = mapped_column(Integer, default=0)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    trace_id: Mapped[str] = mapped_column(String(40), default="")


class LlmCache(Base):
    """演示缓存：同一份提示词（哈希）复用上一次通过的回答，演示稳定、不等模型。重置演示数据时保留。

    只存回答文本，键是完整提示词的哈希；提示词里任何一个字不同（换了文件、改了数据）都不会命中。
    """
    __tablename__ = "llm_cache"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    kind: Mapped[str] = mapped_column(String(10), default="text")      # text | stream
    purpose: Mapped[str] = mapped_column(String(60), default="")
    model: Mapped[str] = mapped_column(String(60), default="")
    response: Mapped[str] = mapped_column(Text, default="")
    hits: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now_utc)


@event.listens_for(Session, "before_flush")
def _audit_is_append_only(session: Session, _ctx, _instances) -> None:  # noqa: ANN001
    for obj in list(session.dirty) + list(session.deleted):
        if isinstance(obj, AuditEvent) and (obj in session.deleted or session.is_modified(obj)):
            raise PermissionError("audit_events is append-only")
