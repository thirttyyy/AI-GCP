"""把数据库里当前身份可见的数据整理成 workflow.inbox 需要的快照。"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.models import AdverseEvent, DataQuery, Proposal, Study, Subject, User
from app.timeutil import today_cn
from app.web import views
from app.workflow import machine


def build(s: Session, user: User) -> dict:
    today = today_cn()
    vis = views.visible_studies(s, user)
    ids = [st.id for st, _ in vis]
    studies = s.scalars(select(Study).where(Study.id.in_(ids or [-1])).options(
        selectinload(Study.subjects).selectinload(Subject.visits), selectinload(Study.documents))).all()
    code_of = {st.id: st.code for st in studies}
    subj_index: dict[int, tuple[str, str]] = {}
    snap: dict = {"today": today, "studies": [], "subjects": [], "visits": [], "queries": [], "aes": [],
                  "proposals": [], "qc": []}
    for st in studies:
        row = {"code": st.code, "short_title": st.short_title, "stage": st.stage, "gates": st.gates or [],
               "startup": views._startup(st, today), "next_actions": []}
        if st.stage == "立项中":
            from app.services import startup              # imports views; keep it out of module import time
            row["next_actions"] = startup.evaluate(s, st, today)["next_actions"]
        snap["studies"].append(row)
        icf = views._current_icf(st.documents)
        for x in st.subjects:
            subj_index[x.id] = (st.code, x.code)
            snap["subjects"].append({"study": st.code, "code": x.code, "status": x.status,
                                     "consent_version": x.consent_version,
                                     "needs_reconsent": bool(icf and x.status in views.ACTIVE_SUBJECT
                                                             and x.consent_version != icf)})
            for v in x.visits:
                vs = views.visit_state(v, today)
                if vs["state"] in ("窗口期内", "缺失"):
                    snap["visits"].append({"study": st.code, "subject": x.code, "name": v.name, "state": vs["state"],
                                           "closes_in": vs["closes_in"], "booked": v.booked, "planned_on": v.planned_on})

    open_props = s.scalars(select(Proposal).where(Proposal.study_id.in_(ids or [-1]),
                                                  Proposal.status.in_(list(machine.PENDING | {machine.DRAFT})))).all()
    pending_by_target = {(p.action_key, p.target_id): p.id for p in open_props}
    for q in s.scalars(select(DataQuery).where(DataQuery.study_id.in_(ids or [-1]))).all():
        snap["queries"].append({"study": code_of.get(q.study_id), "code": q.code,
                                "subject": subj_index.get(q.subject_id, ("", ""))[1], "status": q.status,
                                "due_on": q.due_on, "text": q.text, "answer": q.answer,
                                "pending_proposal": pending_by_target.get(("query.answer", q.code))})
    if subj_index:
        for ae in s.scalars(select(AdverseEvent).where(AdverseEvent.subject_id.in_(list(subj_index)))).all():
            study_code, subj_code = subj_index[ae.subject_id]
            snap["aes"].append({"id": ae.id, "study": study_code, "subject": subj_code, "code": ae.code, "term": ae.term,
                                "serious": ae.serious, "status": ae.status, "due_at": ae.report_due_at,
                                "pending_proposal": pending_by_target.get(("sae.report", str(ae.id)))})
    for p in open_props:
        if p.status not in machine.PENDING:
            continue
        st = (p.stages or [])[p.stage_index]
        snap["proposals"].append({"id": p.id, "study": code_of.get(p.study_id), "subject": p.subject_code,
                                  "title": p.title, "status": p.status, "stage_roles": list(st["roles"]),
                                  "stage_label": st["label"], "due_at": p.due_at, "tier": p.kind,
                                  "confidence": p.confidence})
    from app.services import qc                       # imports views; keep it out of module import time
    snap["qc"] = qc.inbox_rows(s, list(studies))
    return snap
