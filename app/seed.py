"""把 examples/seed/*.json 导入数据库。

- 所有日期按 (今天 − seed_anchor) 整体平移，演示时"今天"总是种子描述的那一天（可在 .env 关闭）。
- 访视按方案 schedule 由受试者 D1 自动生成：窗口已过的记为已完成（实际日期 = 计划日期），
  脱落之后的记为不适用，其余为计划中（窗口期内 / 未到期 / 缺失 在读取时按今天计算）。
  subjects.json 里的 visits 按访视序号覆盖。
"""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app import audit
from app.config import get_settings
from app.models import (AdverseEvent, DataQuery, Document, EmrNote, Exposure, LabResult, Study, StudyMember, Subject,
                        User, Visit)
from app.timeutil import UTC, today_cn


def _read(seed_dir: Path, name: str):
    return json.loads((seed_dir / name).read_text(encoding="utf-8"))


class _Shift:
    def __init__(self, delta: timedelta):
        self.delta = delta

    def d(self, s: str | None) -> date | None:
        return date.fromisoformat(s) + self.delta if s else None

    def dt(self, s: str | None) -> datetime | None:
        return datetime.fromisoformat(s).astimezone(UTC) + self.delta if s else None

    def iso(self, s: str | None) -> str | None:
        return (date.fromisoformat(s) + self.delta).isoformat() if s else None


def is_empty(s: Session) -> bool:
    return (s.scalar(select(func.count()).select_from(User)) or 0) == 0


def load(s: Session, seed_dir: Path | None = None, *, anchor: date | None = None,
         shift_to_today: bool | None = None) -> dict:
    cfg = get_settings()
    seed_dir = seed_dir or cfg.resolve(cfg.seed_dir)
    anchor = anchor or date.fromisoformat(cfg.seed_anchor)
    shift_to_today = cfg.seed_shift_to_today if shift_to_today is None else shift_to_today
    sh = _Shift(today_cn() - anchor if shift_to_today else timedelta(0))
    today = anchor + sh.delta

    for i, u in enumerate(_read(seed_dir, "users.json")):
        s.add(User(id=u["id"], short=u["short"], name=u["name"], role=u["role"], title=u.get("title", ""),
                   department=u.get("department", ""), sort=i))
    s.flush()

    studies: dict[str, Study] = {}
    for st in _read(seed_dir, "studies.json"):
        study = Study(
            code=st["code"], title=st["title"], short_title=st.get("short_title", ""), phase=st.get("phase", ""),
            indication=st.get("indication", ""), sponsor=st.get("sponsor", ""), department=st.get("department", ""),
            stage=st["stage"], pi_name=st.get("pi_name", ""), target_enrollment=st.get("target_enrollment", 0),
            enrolled_override=st.get("enrolled_override"), protocol_version=st.get("protocol_version", ""),
            protocol=st.get("protocol") or {},
            gates=[g | {"date": sh.iso(g.get("date"))} for g in st.get("gates", [])],
            milestones=[m | {"date": sh.iso(m.get("date"))} for m in st.get("milestones", [])],
            accepted_on=sh.d(st.get("accepted_on")), startup_target_weeks=st.get("startup_target_weeks"),
            sop_versions=st.get("sop_versions") or {}, sponsor_protocol_no=st.get("sponsor_protocol_no", ""),
            study_type=st.get("study_type", "药物"), hgr_required=bool(st.get("hgr_required", False)),
            application=_shift_dates(st.get("application") or {}, sh),
            startup_log=_shift_dates(st.get("startup_log") or {}, sh), prereview={})
        study.members = [StudyMember(user_id=m["user"], role=m["role"]) for m in st.get("members", [])]
        s.add(study)
        studies[study.code] = study
    s.flush()

    subjects: dict[tuple[str, str], Subject] = {}
    visits: dict[tuple[str, str, int], Visit] = {}
    for code, rows in _read(seed_dir, "subjects.json").items():
        if code.startswith("_"):
            continue
        study = studies[code]
        schedule = (study.protocol or {}).get("schedule", [])
        for r in rows:
            subj = Subject(study_id=study.id, code=r["code"], status=r["status"], sex=r.get("sex", ""),
                           age=r.get("age"), consent_version=r.get("consent_version", ""),
                           consented_on=sh.d(r.get("consented_on")), enrolled_on=sh.d(r.get("enrolled_on")),
                           day1=sh.d(r.get("day1")), withdrawn_on=sh.d(r.get("withdrawn_on")))
            overrides = r.get("visits") or {}
            if subj.day1:
                for item in schedule:
                    v = _make_visit(item, subj, today, overrides.get(str(item["seq"])) or {}, sh)
                    subj.visits.append(v)
                    visits[(code, subj.code, v.seq)] = v
            s.add(subj)
            subjects[(code, subj.code)] = subj
    s.flush()

    rec = _read(seed_dir, "records.json")
    for lab in rec.get("labs", []):
        subj = subjects[(lab["study"], lab["subject"])]
        v = visits.get((lab["study"], lab["subject"], lab.get("visit")))
        s.add(LabResult(id=lab["id"], subject_id=subj.id, visit_id=v.id if v else None, item=lab["item"],
                        value=lab["value"], unit=lab.get("unit", ""), ref_low=lab.get("ref_low"),
                        ref_high=lab.get("ref_high"), collected_on=sh.d(lab["collected_on"])))
    for n in rec.get("notes", []):
        subj = subjects[(n["study"], n["subject"])]
        s.add(EmrNote(id=n["id"], subject_id=subj.id, written_on=sh.d(n["written_on"]), kind=n.get("kind", "病程记录"),
                      author=n.get("author", ""), text=_shift_text_dates(n["text"], sh)))
    for ex in rec.get("exposures", []):
        subj = subjects[(ex["study"], ex["subject"])]
        s.add(Exposure(id=ex["id"], subject_id=subj.id, drug=ex["drug"], dose=ex.get("dose", ""), unit=ex.get("unit", ""),
                       route=ex.get("route", ""), given_on=sh.d(ex["given_on"]), end_on=sh.d(ex.get("end_on")),
                       cycle=ex.get("cycle", "")))
    for ae in rec.get("adverse_events", []):
        subj = subjects[(ae["study"], ae["subject"])]
        s.add(AdverseEvent(subject_id=subj.id, code=ae["code"], term=ae["term"], onset_on=sh.d(ae["onset_on"]),
                           serious=ae.get("serious", False), serious_criteria=ae.get("serious_criteria", ""),
                           severity=ae.get("severity"), causality=ae.get("causality"),
                           expectedness=ae.get("expectedness"), outcome=ae.get("outcome", ""), status=ae["status"],
                           aware_at=sh.dt(ae.get("aware_at")), report_due_at=sh.dt(ae.get("report_due_at"))))
    for q in rec.get("queries", []):
        subj = subjects.get((q["study"], q.get("subject", "")))
        v = visits.get((q["study"], q.get("subject", ""), q.get("visit")))
        s.add(DataQuery(study_id=studies[q["study"]].id, subject_id=subj.id if subj else None,
                        visit_id=v.id if v else None, code=q["code"], text=q["text"], status=q["status"],
                        opened_on=sh.d(q["opened_on"]), due_on=sh.d(q.get("due_on")),
                        opened_by=q.get("opened_by", ""), answer=q.get("answer", ""),
                        answered_by=q.get("answered_by", ""), answered_on=sh.d(q.get("answered_on")),
                        closed_by=q.get("closed_by", ""), closed_on=sh.d(q.get("closed_on"))))
    for doc in rec.get("documents", []):
        s.add(Document(study_id=studies[doc["study"]].id, kind=doc["kind"], title=doc["title"],
                       version=doc.get("version", ""), status=doc["status"], effective_on=sh.d(doc.get("effective_on")),
                       note=doc.get("note", ""), source=doc.get("source", "eTMF"), meta=doc.get("meta") or {},
                       content=_shift_text_dates(doc.get("content", ""), sh)))
    s.flush()

    from app.services import startup as startup_service      # gates / start-up lines are computed, not seeded
    for study in studies.values():
        if study.stage in startup_service.FLOW_STAGES:
            s.refresh(study)
            startup_service.refresh(s, study)
    s.flush()

    counts = {"users": len(_read(seed_dir, "users.json")), "studies": len(studies), "subjects": len(subjects),
              "visits": len(visits), "labs": len(rec.get("labs", [])), "notes": len(rec.get("notes", [])),
              "adverse_events": len(rec.get("adverse_events", [])), "exposures": len(rec.get("exposures", [])),
              "queries": len(rec.get("queries", [])),
              "documents": len(rec.get("documents", []))}
    audit.record(s, action="导入演示种子数据", actor_type="system", actor_id="seed", actor_name="系统",
                 target_type="database", target_id="examples/seed", new=counts,
                 reason=f"种子日期整体平移 {sh.delta.days} 天（锚定日 {anchor.isoformat()} → {today.isoformat()}）")
    return counts


def _make_visit(item: dict, subj: Subject, today: date, ov: dict, sh: _Shift) -> Visit:
    planned = subj.day1 + timedelta(days=item["day"] - 1)
    before, after = item.get("before", 0), item.get("after", 0)
    end = planned + timedelta(days=after)
    actual, status = None, "计划中"
    if subj.withdrawn_on and planned > subj.withdrawn_on:
        status = "不适用"
    elif end < today:
        actual, status = planned, "已完成"
    if "actual_on" in ov:
        actual = sh.d(ov["actual_on"])
        within = planned - timedelta(days=before) <= actual <= end if actual else False
        status = ov.get("status") or ("已完成" if within else "超窗")
    elif "status" in ov:
        status = ov["status"]
    return Visit(seq=item["seq"], name=item["name"], day=item["day"], planned_on=planned, window_before=before,
                 window_after=after, actual_on=actual, status=status, booked=bool(ov.get("booked", False)),
                 ecrf=_shift_ecrf(ov.get("ecrf") or {}, sh))


def _shift_ecrf(ecrf: dict, sh: _Shift) -> dict:
    out = {}
    for k, v in ecrf.items():
        if isinstance(v, dict):
            out[k] = _shift_ecrf(v, sh)
        elif isinstance(v, str) and k.endswith("_on"):
            out[k] = sh.iso(v)
        else:
            out[k] = v
    return out


def _shift_dates(obj, sh: _Shift):
    """推进记录里的日期（键为 on 或以 _on 结尾）一起平移。"""
    if isinstance(obj, dict):
        return {k: (sh.iso(v) if isinstance(v, str) and (k == "on" or k.endswith("_on")) else _shift_dates(v, sh))
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [_shift_dates(v, sh) for v in obj]
    return obj


def _shift_text_dates(text: str, sh: _Shift) -> str:
    """病程原文里的完整日期也要一起平移，否则和结构化日期对不上。"""
    import re
    return re.sub(r"\d{4}-\d{2}-\d{2}", lambda m: sh.iso(m[0]) or m[0], text)


def seed_if_empty(s: Session) -> dict | None:
    return load(s) if is_empty(s) else None
