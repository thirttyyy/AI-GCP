"""把数据库对象整理成页面要的 JSON。所有"谁能看到什么"的判断都在服务端做。"""
from __future__ import annotations

from datetime import date, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app import roles
from app.config import Settings
from app.models import AdverseEvent, AuditEvent, DataQuery, Document, Study, StudyMember, Subject, User, Visit
from app.timeutil import iso_cn, iso_date, now_utc, today_cn

ACTIVE_SUBJECT = {"筛选中", "治疗中", "随访中"}
STAGE_ORDER = {"待受理": 0, "立项中": 1, "实施中": 2, "结题中": 3, "已结题": 4, "已退回": 5}


# ---------------- people & visibility ----------------
def user_dict(u: User) -> dict:
    r = roles.ROLES.get(u.role, {})
    return {"id": u.id, "short": u.short, "name": u.name, "role": u.role, "role_label": r.get("label", u.role),
            "role_name": r.get("name", ""), "title": u.title, "department": u.department}


def users(s: Session) -> list[dict]:
    return [user_dict(u) for u in s.scalars(select(User).order_by(User.sort)).all()]


def _memberships(s: Session, user: User) -> dict[int, str]:
    rows = s.execute(select(StudyMember.study_id, StudyMember.role).where(StudyMember.user_id == user.id)).all()
    return {sid: role for sid, role in rows}


def visible_studies(s: Session, user: User) -> list[tuple[Study, str | None]]:
    """(研究, 我在其中的角色)。机构视角角色看全部研究；其他人只看自己所在团队的研究。"""
    mine = _memberships(s, user)
    all_studies = s.scalars(select(Study)).all()
    if user.role in roles.SEES_ALL_STUDIES:
        out = [(st, mine.get(st.id)) for st in all_studies]
    else:
        out = [(st, mine[st.id]) for st in all_studies if st.id in mine]
    return sorted(out, key=lambda x: (STAGE_ORDER.get(x[0].stage, 9), x[0].code))


def study_for(s: Session, user: User, code: str) -> tuple[Study, str | None] | None:
    """按研究编号查找；也接受立项申请编号（受理后研究编号会变，旧链接仍然能打开）。"""
    vis = visible_studies(s, user)
    for st, role in vis:
        if st.code == code:
            return st, role
    for st, role in vis:
        if (st.application or {}).get("application_no") == code:
            return st, role
    return None


def me(s: Session, user: User, settings: Settings) -> dict:
    return {"user": user_dict(user),
            "sees_all": user.role in roles.SEES_ALL_STUDIES,
            "studies": [{"code": st.code, "short_title": st.short_title, "stage": st.stage, "my_role": r}
                        for st, r in visible_studies(s, user)],
            "permission_mode": settings.permission_mode,
            "endpoint_label": settings.llm_endpoint_label or "已配置的模型服务",
            "model_configured": settings.llm_configured,
            "demo": settings.demo_identity_switch,
            "can_apply": roles.can(user.role, "study.apply"),
            "today": today_cn().isoformat()}


# ---------------- studies ----------------
def visit_state(v: Visit, today: date) -> dict:
    """访视状态：已完成 / 超窗 / 不适用 来自记录；没有实际日期的按今天计算 窗口期内 / 未到期 / 缺失。"""
    start = v.planned_on - timedelta(days=v.window_before)
    end = v.planned_on + timedelta(days=v.window_after)
    if v.status in ("已完成", "超窗", "不适用"):
        state = v.status
    elif today > end:
        state = "缺失"
    elif today >= start:
        state = "窗口期内"
    else:
        state = "未到期"
    return {"seq": v.seq, "name": v.name, "day": v.day, "planned_on": iso_date(v.planned_on),
            "window": [iso_date(start), iso_date(end)], "actual_on": iso_date(v.actual_on), "state": state,
            "booked": v.booked, "closes_in": (end - today).days if state == "窗口期内" else None}


def _current_icf(docs: list[Document]) -> str | None:
    for d in docs:
        if d.kind == "知情同意书" and d.status == "生效":
            return d.version
    return None


class _LazyStartup:
    """services.startup 依赖本模块；用到时再导入，避免循环导入。"""
    def __getattr__(self, name):
        from app.services import startup
        return getattr(startup, name)


startup_service = _LazyStartup()


def _startup(st: Study, today: date) -> dict | None:
    if not (st.accepted_on and st.startup_target_weeks):
        return None
    deadline = st.accepted_on + timedelta(weeks=st.startup_target_weeks)
    return {"accepted_on": iso_date(st.accepted_on), "target_weeks": st.startup_target_weeks,
            "deadline": iso_date(deadline), "days_left": (deadline - today).days,
            "elapsed_days": (today - st.accepted_on).days}


def _study_counts(s: Session, st: Study, today: date) -> dict:
    subj_ids = [x.id for x in st.subjects]
    queries = s.scalars(select(DataQuery).where(DataQuery.study_id == st.id)).all()
    aes = s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id.in_(subj_ids))).all() if subj_ids else []
    enrolled = st.enrolled_override if st.enrolled_override is not None else \
        sum(1 for x in st.subjects if x.enrolled_on)
    open_q = [q for q in queries if q.status == "待回复"]
    return {"enrolled": enrolled, "target": st.target_enrollment,
            "screening": sum(1 for x in st.subjects if x.status == "筛选中"),
            "open_queries": len(open_q),
            "overdue_queries": sum(1 for q in open_q if q.due_on and q.due_on < today),
            "open_sae": sum(1 for a in aes if a.serious and a.status not in ("已上报", "已关闭"))}


def _gate_summary(gates: list[dict]) -> dict:
    return {"ok": sum(1 for g in gates if g.get("status") == "ok"), "total": len(gates),
            "attention": [g["label"] for g in gates if g.get("status") != "ok"]}


def study_list(s: Session, user: User) -> list[dict]:
    today = today_cn()
    out = []
    for st, my_role in visible_studies(s, user):
        out.append({"code": st.code, "title": st.title, "short_title": st.short_title, "phase": st.phase,
                    "indication": st.indication, "department": st.department, "stage": st.stage,
                    "pi_name": st.pi_name, "sponsor": st.sponsor, "protocol_version": st.protocol_version,
                    "my_role": my_role, "my_role_label": roles.role_label(my_role) if my_role else None,
                    "application_no": (st.application or {}).get("application_no"),
                    "gates": _gate_summary(st.gates or []), "counts": _study_counts(s, st, today),
                    "startup": _startup(st, today)})
    return out


def study_detail(s: Session, user: User, code: str) -> dict | None:
    found = study_for(s, user, code)
    if not found:
        return None
    st, my_role = found
    today = today_cn()
    st = s.scalars(select(Study).where(Study.id == st.id).options(
        selectinload(Study.subjects).selectinload(Subject.visits),
        selectinload(Study.members).selectinload(StudyMember.user),
        selectinload(Study.documents))).one()
    icf = _current_icf(st.documents)
    queries = s.scalars(select(DataQuery).where(DataQuery.study_id == st.id)).all()
    aes = s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id.in_([x.id for x in st.subjects]))).all() \
        if st.subjects else []
    q_by_subject: dict[int, int] = {}
    for q in queries:
        if q.status == "待回复" and q.subject_id:
            q_by_subject[q.subject_id] = q_by_subject.get(q.subject_id, 0) + 1
    ae_by_subject: dict[int, list[AdverseEvent]] = {}
    for a in aes:
        ae_by_subject.setdefault(a.subject_id, []).append(a)

    subjects, visit_tally = [], {"已完成": 0, "窗口期内": 0, "超窗": 0, "缺失": 0}
    for x in st.subjects:
        states = [visit_state(v, today) for v in x.visits]
        for vs in states:
            if vs["state"] in visit_tally:
                visit_tally[vs["state"]] += 1
        nxt = next((vs for vs in states if vs["state"] in ("窗口期内", "缺失", "未到期")), None)
        sub_aes = ae_by_subject.get(x.id, [])
        subjects.append({
            "id": x.id, "code": x.code, "status": x.status, "sex": x.sex, "age": x.age,
            "consent_version": x.consent_version, "consented_on": iso_date(x.consented_on),
            "needs_reconsent": bool(icf and x.status in ACTIVE_SUBJECT and x.consent_version != icf),
            "enrolled_on": iso_date(x.enrolled_on), "day1": iso_date(x.day1),
            "visits_done": sum(1 for vs in states if vs["state"] in ("已完成", "超窗")), "visits_total": len(states),
            "next_visit": nxt, "open_queries": q_by_subject.get(x.id, 0),
            "open_ae": sum(1 for a in sub_aes if a.status != "已关闭"),
            "open_sae": sum(1 for a in sub_aes if a.serious and a.status not in ("已上报", "已关闭"))})

    acting_role = my_role or user.role
    my_actions = {mode: [] for mode in roles.AI_MODES}
    for a in roles.actions_for(acting_role):
        my_actions[a.ai].append(a.as_dict())

    recent = s.scalars(select(AuditEvent).where(AuditEvent.study_id == st.id)
                       .order_by(AuditEvent.id.desc()).limit(8)).all()
    return {
        "study": {"code": st.code, "title": st.title, "short_title": st.short_title, "phase": st.phase,
                  "indication": st.indication, "department": st.department, "sponsor": st.sponsor,
                  "stage": st.stage, "pi_name": st.pi_name, "protocol_version": st.protocol_version,
                  "current_icf": icf, "sop_versions": st.sop_versions or {},
                  "sponsor_protocol_no": st.sponsor_protocol_no, "target": st.target_enrollment,
                  "application_no": (st.application or {}).get("application_no")},
        "my_role": my_role, "acting_role": acting_role, "acting_role_label": roles.role_label(acting_role),
        "counts": _study_counts(s, st, today) | {"visits": visit_tally},
        "gates": st.gates or [], "gate_summary": _gate_summary(st.gates or []),
        "milestones": st.milestones or [], "startup": _startup(st, today),
        "schedule": (st.protocol or {}).get("schedule", []),
        "clauses": (st.protocol or {}).get("clauses", []),
        "team": [user_dict(m.user) | {"study_role": m.role, "study_role_label": roles.role_label(m.role)}
                 for m in sorted(st.members, key=lambda m: list(roles.ROLES).index(m.role))],
        "subjects": subjects,
        "documents": [{"id": d.id, "ref": f"D#{d.id}", "kind": d.kind, "title": d.title, "version": d.version,
                       "status": d.status, "effective_on": iso_date(d.effective_on), "note": d.note, "source": d.source,
                       "has_content": bool(d.content), "uploaded_by": d.uploaded_by, "file_name": d.file_name,
                       "file_size": d.file_size, "text_note": d.text_note}
                      for d in st.documents],
        "startup_flow": startup_service.flow_view(s, st, acting_role),
        "entry": _entry_info(st, acting_role),
        "my_actions": my_actions,
        "recent_audit": [audit_dict(e, {st.id: st.code}) for e in recent],
    }


def _entry_info(st: Study, role: str) -> dict:
    from app.services import entry as entry_service      # services import this module
    return entry_service.entry_info(st, role)


# ---------------- audit ----------------
def audit_dict(e: AuditEvent, codes: dict[int, str]) -> dict:
    return {"id": e.id, "ts": iso_cn(e.ts), "actor_type": e.actor_type, "actor_id": e.actor_id,
            "actor_name": e.actor_name, "actor_role": e.actor_role, "action": e.action,
            "target_type": e.target_type, "target_id": e.target_id, "study": codes.get(e.study_id),
            "reason": e.reason, "new_value": e.new_value, "trace_id": e.trace_id}


def audit_list(s: Session, user: User, study_code: str | None = None, limit: int = 200) -> list[dict]:
    vis = {st.id: st.code for st, _ in visible_studies(s, user)}
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(max(1, min(limit, 500)))
    if study_code:
        sid = next((i for i, c in vis.items() if c == study_code), None)
        if sid is None:
            return []
        q = q.where(AuditEvent.study_id == sid)
    else:
        q = q.where((AuditEvent.study_id.is_(None)) | (AuditEvent.study_id.in_(list(vis) or [-1])))
    return [audit_dict(e, vis) for e in s.scalars(q).all()]


# ---------------- settings ----------------
def settings_view(cfg: Settings) -> dict:
    return {"endpoint": {"label": cfg.llm_endpoint_label,
                         "configured": cfg.llm_configured, "extract_model": cfg.llm_extract_model or cfg.llm_review_model,
                         "review_model": cfg.llm_review_model, "fallback_model": cfg.llm_fallback_model,
                         "send_thinking": cfg.llm_send_thinking, "max_concurrency": cfg.llm_max_concurrency},
            "permission_mode": cfg.permission_mode,
            "permission_modes": {"readonly": "只读：AI 只读取与提示，不生成提案",
                                 "plan": "计划：AI 生成提案，但不进入任何人的审批队列",
                                 "confirm": "确认写入：AI 生成提案，进入对应角色审批，批准后写回并核验"},
            "seed": {"anchor": cfg.seed_anchor, "shift_to_today": cfg.seed_shift_to_today},
            "matrix": roles.matrix(),
            "now": iso_cn(now_utc())}
