"""自建研究的访视计划与体验环境手工录入（3.2）。

正式部署时，受试者、访视、检验、病程、AE、用药都由 HIS / LIS / EDC 接口只读取得；体验环境没有这些接口，
所以在系统里新建的研究（有立项申请编号的研究）进入「实施中」后，允许研究团队手工录入，
让访视后质控、SAE 报告草拟在客户自己的研究上也能跑通。录入都留痕，并标明"手工录入"。

访视计划：预审时 AI 从方案抽取草稿（原句逐字核对），由 CRC / PI / 机构办 / DM 核对、修改、确认后才生效。
"""
from __future__ import annotations

import re
import secrets
from datetime import date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, roles
from app.agent import schedule_extract
from app.agent.llm_base import LLMFailure
from app.config import get_settings
from app.db import session_scope
from app.models import (AdverseEvent, Document, EmrNote, Exposure, LabResult, Study, Subject, User, Visit)
from app.services import jobs, llm as llm_service, proposals
from app.services.proposals import ServiceError
from app.timeutil import CN, UTC, iso_cn, iso_date, now_utc, today_cn
from app.web import views
from app.workflow import schedule as sch

ENTRY_NOTE = "体验环境手工录入，正式部署时由 HIS / LIS / EDC 接口读取"
SOURCE = "手工录入"
SERIOUS_CRITERIA = ("导致住院或延长住院", "危及生命", "导致死亡", "导致永久或严重残疾", "先天异常 / 出生缺陷", "其他重要医学事件")
OUTCOMES = ("未恢复", "恢复中", "已恢复", "已恢复伴后遗症", "死亡", "未知")
NOTE_KINDS = ("病程记录", "入院记录", "门诊记录", "出院小结", "护理记录")
CS_VALUES = ("有临床意义", "无临床意义")
EXTRACT_STEPS = [("read", "读取方案正文（只读）"), ("extract", "模型整理访视计划"), ("verify", "逐字核对原句与数字"),
                 ("save", "保存草稿，等待人工确认")]


# ---------------- helpers ----------------
def is_self_built(st: Study) -> bool:
    """在本系统里提交立项申请建立的研究（没有 HIS / EDC 接口数据）。"""
    return bool((st.application or {}).get("application_no"))


def entry_info(st: Study, role: str) -> dict:
    allowed = is_self_built(st) and st.stage == "实施中"
    sched = (st.protocol or {}).get("schedule") or []
    return {"allowed": allowed, "can": allowed and roles.can(role, "entry.record"), "note": ENTRY_NOTE,
            "has_schedule": bool(sched), "can_judge": roles.can(role, "lab.judge"),
            "serious_criteria": list(SERIOUS_CRITERIA), "outcomes": list(OUTCOMES), "note_kinds": list(NOTE_KINDS),
            "cs_values": list(CS_VALUES)}


def _study(s: Session, user: User, code: str) -> tuple[Study, str]:
    found = views.study_for(s, user, code)
    if not found:
        raise ServiceError(404, "没有这个研究，或当前身份无权查看")
    st, role = found
    return st, role or user.role


def _need_entry(st: Study, role: str) -> None:
    if not is_self_built(st):
        raise ServiceError(409, "这个研究的数据来自 HIS / LIS / EDC 接口，不能手工录入")
    if st.stage != "实施中":
        raise ServiceError(409, f"研究当前为「{st.stage}」，启动会完成、进入实施后才能录入受试者数据")
    if not roles.can(role, "entry.record"):
        raise ServiceError(403, "录入受试者数据需要 CRC、PI 或研究者角色")


def _date(v, label: str, *, required: bool = True, not_after: date | None = None) -> date | None:
    raw = str(v or "").strip()
    if not raw:
        if required:
            raise ServiceError(422, f"请填写{label}")
        return None
    try:
        d = date.fromisoformat(raw[:10])
    except ValueError:
        raise ServiceError(422, f"{label}应为 YYYY-MM-DD") from None
    if not_after and d > not_after:
        raise ServiceError(422, f"{label}不能晚于 {not_after.isoformat()}")
    if d < date(2000, 1, 1):
        raise ServiceError(422, f"{label}不合理")
    return d


def _num(v, label: str, *, required: bool = False) -> float | None:
    raw = str(v if v is not None else "").strip()
    if not raw:
        if required:
            raise ServiceError(422, f"请填写{label}")
        return None
    try:
        return float(raw)
    except ValueError:
        raise ServiceError(422, f"{label}应为数字") from None


def _text(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _visible_subject(s: Session, user: User, subject_id: int) -> tuple[Subject, Study, str]:
    subj = s.get(Subject, subject_id)
    role = proposals.acting_role(s, user, subj.study_id) if subj else None
    if subj is None or role is None:
        raise ServiceError(404, "没有这个受试者，或当前身份无权查看")
    return subj, s.get(Study, subj.study_id), role


def _visible_visit(s: Session, user: User, visit_id: int) -> tuple[Visit, Subject, Study, str]:
    v = s.get(Visit, visit_id)
    if v is None:
        raise ServiceError(404, "没有这个访视，或当前身份无权查看")
    subj, st, role = _visible_subject(s, user, v.subject_id)
    return v, subj, st, role


# ---------------- schedule ----------------
def protocol_doc(st: Study) -> Document | None:
    rows = [d for d in st.documents if d.kind == "方案" and d.status not in ("已替代", "缺失") and d.content]
    return max(rows, key=lambda d: (d.effective_on or date.min, d.id)) if rows else None


def extract_draft(client, doc_id: int, text: str, trace: str, by: str) -> dict:
    """调模型抽取访视计划草稿并展开周期性访视。失败时返回带 error 的草稿（不抛异常）。"""
    draft = {"at": iso_cn(now_utc()), "by": by, "doc_id": doc_id, "doc_ref": f"D#{doc_id}", "trace_id": trace,
             "rows": [], "preview": [], "notes": [], "problems": [], "error": ""}
    try:
        r = schedule_extract.run(client, text=text, doc_ref=f"D#{doc_id}", trace_id=trace)
    except LLMFailure as f:
        draft["error"] = "尚未配置模型服务" if f.code == "NOT_CONFIGURED" else f"模型没有完成回答（{f.code}）"
        return draft
    preview, notes = sch.expand(r["rows"])
    draft |= {"rows": r["rows"], "problems": r["problems"], "preview": preview, "notes": notes}
    if not r["rows"]:
        draft["error"] = "方案正文里没有找到可核对的访视安排，请手工填写访视计划"
    return draft


def save_draft(s: Session, st: Study, draft: dict) -> None:
    st.protocol = {**(st.protocol or {}), "schedule_draft": draft}
    audit.record(s, action="AI 整理访视计划草稿", actor_type="ai_service", target_type="study", target_id=st.code,
                 study_id=st.id, trace_id=draft.get("trace_id", ""),
                 new={"rows": len(draft["rows"]), "visits": len(draft["preview"]), "source": draft.get("doc_ref")},
                 reason=draft.get("error") or "原句已逐字核对；须由研究团队确认后生效")


def schedule_view(st: Study, role: str) -> dict:
    proto = st.protocol or {}
    draft = proto.get("schedule_draft") or None
    return {"schedule": proto.get("schedule") or [], "confirmed": proto.get("schedule_confirmed") or None,
            "draft": draft, "self_built": is_self_built(st),
            "can_confirm": is_self_built(st) and roles.can(role, "schedule.confirm")
            and st.stage in ("立项中", "实施中") and not _has_subjects(st),
            "can_extract": is_self_built(st) and roles.can(role, "schedule.confirm") and protocol_doc(st) is not None
            and st.stage in ("待受理", "立项中", "实施中") and not _has_subjects(st)}


def _has_subjects(st: Study) -> bool:
    return bool(st.subjects)


def start_extract(s: Session, user: User, code: str) -> dict:
    st, role = _study(s, user, code)
    view = schedule_view(st, role)
    if not view["can_extract"]:
        raise ServiceError(403 if not roles.can(role, "schedule.confirm") else 409,
                           "重新整理访视计划需要 CRC、PI、机构办或 DM 角色，且研究有方案正文、尚未登记受试者")
    doc = protocol_doc(st)
    sid, did, text, uid = st.id, doc.id, doc.content, user.id

    def run(job: jobs.Job) -> dict:
        trace = "tr-" + secrets.token_hex(6)
        job.progress("read", "done")
        job.progress("extract", "running")
        client = llm_service.get_llm()
        try:
            with session_scope() as s2:
                by = s2.get(User, uid).short
            draft = extract_draft(client, did, text, trace, by)
        finally:
            llm_service.close(client)
        job.progress("extract", "failed" if draft["error"] and not draft["rows"] else "done")
        job.progress("verify", "done")
        job.progress("save", "running")
        with session_scope() as s2:
            save_draft(s2, s2.get(Study, sid), draft)
        job.progress("save", "done")
        return {"rows": len(draft["rows"]), "visits": len(draft["preview"]), "error": draft["error"]}

    job = jobs.start("schedule_extract", uid, EXTRACT_STEPS, run, inline=get_settings().jobs_inline)
    return {"job": job.id}


def confirm_schedule(s: Session, user: User, code: str, items: list, note: str = "") -> dict:
    st, role = _study(s, user, code)
    if not roles.can(role, "schedule.confirm"):
        raise ServiceError(403, "确认访视计划需要 CRC、PI、机构办或 DM 角色")
    if not is_self_built(st):
        raise ServiceError(409, "这个研究的访视计划来自 CTMS / EDC，不在这里修改")
    if st.stage not in ("立项中", "实施中"):
        raise ServiceError(409, f"研究当前为「{st.stage}」，受理后才能确认访视计划")
    if _has_subjects(st):
        raise ServiceError(409, "已经登记了受试者，访视计划不能再修改（正式系统里需走方案修正流程）")
    schedule, problems = sch.clean_schedule(items if isinstance(items, list) else [])
    if problems:
        raise ServiceError(422, "；".join(problems))
    proto = dict(st.protocol or {})
    old = proto.get("schedule") or []
    draft = proto.get("schedule_draft") or {}
    ai = [{k: x[k] for k in ("label", "day", "before", "after")} for x in draft.get("preview") or []]
    mine = [{k: x[k] for k in ("label", "day", "before", "after")} for x in schedule]
    proto["schedule"] = schedule
    proto["schedule_confirmed"] = {"by": user.short, "on": today_cn().isoformat(), "role": role,
                                   "from_ai": bool(ai), "edited": bool(ai) and ai != mine}
    st.protocol = proto
    audit.record(s, actor=user, action="确认访视计划", target_type="study", target_id=st.code, study_id=st.id,
                 old={"visits": len(old)} if old else None,
                 new={"visits": len(schedule), "days": [x["day"] for x in schedule],
                      "edited_from_ai": proto["schedule_confirmed"]["edited"]},
                 reason=_text(note, 200) or ("核对方案原文后确认 AI 草稿" if ai else "人工填写访视计划"))
    return {"ok": True, "schedule": schedule}


# ---------------- subjects ----------------
def _next_subject_code(st: Study) -> str:
    n = max((int(m[1]) for x in st.subjects if (m := re.fullmatch(r"S(\d+)", x.code or ""))), default=0)
    return f"S{n + 1:03d}"


def register_subject(s: Session, user: User, code: str, body: dict) -> dict:
    st, role = _study(s, user, code)
    _need_entry(st, role)
    schedule = (st.protocol or {}).get("schedule") or []
    if not schedule:
        raise ServiceError(409, "请先在「访视」页确认访视计划，登记受试者时按计划生成访视")
    today = today_cn()
    scode = _text(body.get("code"), 20).upper() or _next_subject_code(st)
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9\-]{0,19}", scode):
        raise ServiceError(422, "受试者编号只能包含字母、数字和短横线")
    if any(x.code == scode for x in st.subjects):
        raise ServiceError(409, f"受试者 {scode} 已存在")
    sex = _text(body.get("sex"), 2)
    if sex not in ("男", "女"):
        raise ServiceError(422, "请选择性别")
    age = _num(body.get("age"), "年龄", required=True)
    if not 0 < age < 120:
        raise ServiceError(422, "年龄不合理")
    consented = _date(body.get("consented_on"), "知情同意日期", not_after=today)
    day1 = _date(body.get("day1"), "首次给药日（D1）")
    if day1 < consented:
        raise ServiceError(422, "首次给药日不能早于知情同意日期")
    if day1 > today + timedelta(days=60) or day1 < today - timedelta(days=400):
        raise ServiceError(422, "首次给药日应在今天前 400 天到后 60 天之间")
    icf = [d for d in st.documents if d.kind == "知情同意书" and d.status == "生效"]
    version = _text(body.get("consent_version"), 20) or (max(icf, key=lambda d: d.id).version if icf else "")
    subj = Subject(study_id=st.id, code=scode, status="治疗中" if day1 <= today else "筛选中", sex=sex, age=int(age),
                   consent_version=version, consented_on=consented, enrolled_on=consented, day1=day1)
    for v in sch.make_visits(schedule, day1, today):
        subj.visits.append(Visit(seq=v["seq"], name=v["name"], day=v["day"], planned_on=v["planned_on"],
                                 window_before=v["window_before"], window_after=v["window_after"], status=v["status"],
                                 ecrf={}))
    s.add(subj)
    s.flush()
    audit.record(s, actor=user, action="登记受试者（手工录入）", target_type="subject", target_id=scode, study_id=st.id,
                 new={"sex": sex, "age": int(age), "consented_on": consented.isoformat(), "day1": day1.isoformat(),
                      "consent_version": version, "visits": len(subj.visits)}, reason=ENTRY_NOTE)
    return {"ok": True, "subject": scode, "subject_id": subj.id, "visits": len(subj.visits)}


# ---------------- visits ----------------
def record_visit(s: Session, user: User, visit_id: int, body: dict) -> dict:
    v, subj, st, role = _visible_visit(s, user, visit_id)
    _need_entry(st, role)
    today = today_cn()
    actual = _date(body.get("actual_on"), "访视实际日期", not_after=today)
    if subj.day1 and actual < subj.day1 - timedelta(days=60):
        raise ServiceError(422, "访视实际日期早于首次给药日太多，请核对")
    ecrf = dict(v.ecrf or {})
    vit = body.get("vitals") or {}
    vitals = {k: _num(vit.get(k), k) for k in ("体重", "收缩压", "舒张压")}
    vitals = {k: (int(x) if x is not None and float(x).is_integer() else x) for k, x in vitals.items() if x is not None}
    if vitals:
        ecrf["生命体征"] = vitals | ({"单位": "kg"} if "体重" in vitals else {})
    for row in (body.get("checks") or [])[:4]:
        name = _text((row or {}).get("name"), 20)
        if not name:
            continue
        if name in ("生命体征", "实验室", "合并用药"):
            raise ServiceError(422, f"检查项目名称「{name}」与 eCRF 页面重名")
        done = _date(row.get("done_on"), f"{name} 检查日期", not_after=today)
        entry = {"done_on": done.isoformat()}
        result = _text(row.get("result"), 120)
        if result:
            entry["result"] = result
        ecrf[name] = entry
    old = {"actual_on": iso_date(v.actual_on), "status": v.status}
    v.actual_on = actual
    v.status = sch.record_status(v.planned_on, v.window_before, v.window_after, actual)
    v.ecrf = ecrf
    s.flush()
    audit.record(s, actor=user, action="记录访视（手工录入）", target_type="visit", target_id=f"V#{subj.code}-{v.seq}",
                 study_id=st.id, old=old if old["actual_on"] else None,
                 new={"actual_on": actual.isoformat(), "status": v.status, "ecrf": sorted(ecrf)}, reason=ENTRY_NOTE)
    return {"ok": True, "status": v.status}


def add_lab(s: Session, user: User, visit_id: int, body: dict) -> dict:
    v, subj, st, role = _visible_visit(s, user, visit_id)
    _need_entry(st, role)
    today = today_cn()
    item = _text(body.get("item"), 20).upper() if re.fullmatch(r"[A-Za-z]{2,6}", _text(body.get("item"), 20)) \
        else _text(body.get("item"), 20)
    if not item:
        raise ServiceError(422, "请填写检验项目")
    value = _num(body.get("value"), "检验值", required=True)
    low, high = _num(body.get("ref_low"), "参考下限"), _num(body.get("ref_high"), "参考上限")
    if low is not None and high is not None and low > high:
        raise ServiceError(422, "参考下限不能高于上限")
    collected = _date(body.get("collected_on"), "采样日期", not_after=today)
    cs = _text(body.get("clinical_significance"), 10)
    if cs and cs not in CS_VALUES:
        raise ServiceError(422, "临床意义只能是「有临床意义」或「无临床意义」")
    if cs and not roles.can(role, "lab.judge"):
        raise ServiceError(403, "临床意义由研究者（PI / Sub-I）判定")
    unit = _text(body.get("unit"), 20)
    lab = LabResult(subject_id=subj.id, visit_id=v.id, item=item, value=value, unit=unit, ref_low=low, ref_high=high,
                    collected_on=collected, source=SOURCE)
    s.add(lab)
    ecrf = dict(v.ecrf or {})
    section = dict(ecrf.get("实验室") or {})
    section[item] = {"value": int(value) if value.is_integer() else value, "unit": unit,
                     "clinical_significance": cs or None}
    ecrf["实验室"] = section
    v.ecrf = ecrf
    s.flush()
    audit.record(s, actor=user, action="录入检验结果（手工录入）", target_type="lab", target_id=f"L#{lab.id}",
                 study_id=st.id, new={"subject": subj.code, "visit": v.name, "item": item, "value": value, "unit": unit,
                                      "ref": [low, high], "clinical_significance": cs or None}, reason=ENTRY_NOTE)
    return {"ok": True, "ref": f"L#{lab.id}"}


# ---------------- subject-level records ----------------
def add_note(s: Session, user: User, subject_id: int, body: dict) -> dict:
    subj, st, role = _visible_subject(s, user, subject_id)
    _need_entry(st, role)
    written = _date(body.get("written_on"), "记录日期", not_after=today_cn())
    kind = _text(body.get("kind"), 10) or "病程记录"
    if kind not in NOTE_KINDS:
        raise ServiceError(422, "记录类型不在可选范围")
    text = str(body.get("text") or "").strip()[:3000]
    if len(text) < 6:
        raise ServiceError(422, "请填写病程记录正文")
    note = EmrNote(subject_id=subj.id, written_on=written, kind=kind, author=user.name, text=text, source=SOURCE)
    s.add(note)
    s.flush()
    audit.record(s, actor=user, action="录入病程记录（手工录入）", target_type="note", target_id=f"N#{note.id}",
                 study_id=st.id, new={"subject": subj.code, "written_on": written.isoformat(), "kind": kind,
                                      "chars": len(text)}, reason=ENTRY_NOTE)
    return {"ok": True, "ref": f"N#{note.id}"}


def _next_ae_code(s: Session, st: Study, serious: bool) -> str:
    prefix = "SAE-" if serious else "AE-"
    ids = [x.id for x in st.subjects]
    codes = s.scalars(select(AdverseEvent.code).where(AdverseEvent.subject_id.in_(ids or [-1]))).all()
    n = max((int(m[1]) for c in codes if (m := re.fullmatch(re.escape(prefix) + r"(\d+)", c or ""))), default=0)
    return f"{prefix}{n + 1:03d}"


def add_ae(s: Session, user: User, subject_id: int, body: dict) -> dict:
    subj, st, role = _visible_subject(s, user, subject_id)
    _need_entry(st, role)
    today = today_cn()
    term = _text(body.get("term"), 40)
    if not term:
        raise ServiceError(422, "请填写事件名称")
    onset = _date(body.get("onset_on"), "发生日期", not_after=today)
    serious = bool(body.get("serious"))
    criteria = _text(body.get("serious_criteria"), 20)
    if serious and criteria not in SERIOUS_CRITERIA:
        raise ServiceError(422, "严重不良事件请选择严重性标准")
    outcome = _text(body.get("outcome"), 20) or "未恢复"
    if outcome not in OUTCOMES:
        raise ServiceError(422, "转归不在可选范围")
    aware = None
    if serious:
        raw = str(body.get("aware_at") or "").strip()
        try:
            aware = datetime.fromisoformat(raw) if raw else now_utc()
        except ValueError:
            raise ServiceError(422, "获知时间应为 YYYY-MM-DDTHH:MM") from None
        aware = (aware if aware.tzinfo else aware.replace(tzinfo=CN)).astimezone(UTC)   # 时刻列存 UTC
        if aware > now_utc() + timedelta(minutes=5):
            raise ServiceError(422, "获知时间不能晚于现在")
    code = _next_ae_code(s, st, serious)
    ae = AdverseEvent(subject_id=subj.id, code=code, term=term, onset_on=onset, serious=serious,
                      serious_criteria=criteria if serious else "", outcome=outcome,
                      status="待上报" if serious else "记录中", aware_at=aware,
                      report_due_at=aware + timedelta(hours=24) if aware else None, source=SOURCE)
    s.add(ae)
    s.flush()
    audit.record(s, actor=user, action=("记录严重不良事件" if serious else "记录不良事件") + "（手工录入）",
                 target_type="ae", target_id=f"A#{code}", study_id=st.id,
                 new={"subject": subj.code, "term": term, "onset_on": onset.isoformat(), "serious": serious,
                      "criteria": criteria if serious else "", "aware_at": iso_cn(aware) if aware else None},
                 reason=ENTRY_NOTE + ("；SAE 须在获知后 24 小时内报告" if serious else ""))
    return {"ok": True, "code": code}


def add_exposure(s: Session, user: User, subject_id: int, body: dict) -> dict:
    subj, st, role = _visible_subject(s, user, subject_id)
    _need_entry(st, role)
    today = today_cn()
    drug = _text(body.get("drug"), 60)
    if not drug:
        raise ServiceError(422, "请填写药物名称")
    given = _date(body.get("given_on"), "给药日期", not_after=today)
    end = _date(body.get("end_on"), "末次日期", required=False, not_after=today)
    if end and end < given:
        raise ServiceError(422, "末次日期不能早于给药日期")
    ex = Exposure(subject_id=subj.id, drug=drug, dose=_text(body.get("dose"), 20), unit=_text(body.get("unit"), 20),
                  route=_text(body.get("route"), 20), given_on=given, end_on=end, cycle=_text(body.get("cycle"), 20),
                  source=SOURCE)
    s.add(ex)
    s.flush()
    audit.record(s, actor=user, action="录入研究用药（手工录入）", target_type="exposure", target_id=f"R#EX-{ex.id}",
                 study_id=st.id, new={"subject": subj.code, "drug": drug, "dose": f"{ex.dose} {ex.unit}".strip(),
                                      "given_on": given.isoformat()}, reason=ENTRY_NOTE)
    return {"ok": True, "ref": f"R#EX-{ex.id}"}


__all__ = ["entry_info", "schedule_view", "start_extract", "confirm_schedule", "register_subject", "record_visit",
           "add_lab", "add_note", "add_ae", "add_exposure", "extract_draft", "save_draft", "is_self_built"]
