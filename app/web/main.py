"""Web 服务：页面与 JSON API。启动：uvicorn app.web.main:app --reload

原型阶段不做登录：右上角选择演示身份，服务端用签名 Cookie 记住它，所有可见性与权限判断都在服务端按该身份执行。
请只在本机用虚构数据演示。演示身份无法用于真实登录或签署。
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import HTMLResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeSerializer
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, seed
from app.config import get_settings
from app.db import SessionLocal, init_db, session_scope
from app.models import User
from app.services import entry, jobs, proposals, qc, queries, sae, snapshot, startup, uploads
from app.services.proposals import ServiceError
from app.timeutil import iso_cn, now_utc
from app.web import views
from app.workflow import inbox

log = logging.getLogger(__name__)
if not logging.getLogger().handlers:          # uvicorn only configures its own loggers; show ours in docker logs
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:     %(name)s  %(message)s")
# Avoid recording model URLs and audit questions in HTTP client request logs.
logging.getLogger("httpx").setLevel(logging.WARNING)
HERE = Path(__file__).parent
COOKIE = "aigcp_identity"
settings = get_settings()
signer = URLSafeSerializer(settings.secret_key, salt="aigcp-identity")
templates = Jinja2Templates(directory=str(HERE / "templates"))


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    if settings.auto_seed:
        with session_scope() as s:
            counts = seed.seed_if_empty(s)
            if counts:
                log.info("seed data loaded: %s", counts)
    yield


app = FastAPI(title="AI-GCP", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")


def db() -> Session:
    s = SessionLocal()
    try:
        yield s
    finally:
        s.close()


def current_user(request: Request, s: Session = Depends(db)) -> User:
    """演示身份：Cookie 里签过名的用户 id；没有或无效时用第一个演示用户。"""
    raw = request.cookies.get(COOKIE)
    if raw:
        try:
            user = s.get(User, signer.loads(raw))
            if user:
                return user
        except BadSignature:
            pass
    user = s.scalars(select(User).order_by(User.sort)).first()
    if not user:
        raise HTTPException(503, "还没有演示数据：运行 python -m app.cli init")
    return user


@app.exception_handler(ServiceError)
async def service_error(_request: Request, exc: ServiceError):
    from fastapi.responses import JSONResponse
    return JSONResponse({"detail": str(exc)}, status_code=exc.status)


@app.middleware("http")
async def headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["X-Content-Type-Options"] = "nosniff"
    if request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


def _asset_version() -> str:
    files = [p for p in (HERE / "static").rglob("*") if p.is_file()]
    return str(int(max((f.stat().st_mtime for f in files), default=0)))


# ---------------- pages ----------------
@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {"site": settings.site_name, "v": _asset_version()})


@app.get("/health")
def health() -> dict:
    return {"ok": True}


@app.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    return "User-agent: *\nDisallow: /\n"


# ---------------- identity ----------------
@app.get("/api/me")
def api_me(user: User = Depends(current_user), s: Session = Depends(db)):
    return views.me(s, user, settings)


@app.get("/api/users")
def api_users(_: User = Depends(current_user), s: Session = Depends(db)):
    if not settings.demo_identity_switch:
        raise HTTPException(404)
    return {"users": views.users(s)}


class SessionBody(BaseModel):
    user_id: str = Field(min_length=1, max_length=40)


@app.post("/api/session")
def api_session(body: SessionBody, response: Response, prev: User = Depends(current_user), s: Session = Depends(db)):
    if not settings.demo_identity_switch:
        raise HTTPException(404)
    user = s.get(User, body.user_id)
    if not user:
        raise HTTPException(404, "没有这个演示用户")
    if user.id != prev.id:
        audit.record(s, actor=user, action="切换演示身份", target_type="user", target_id=user.id,
                     old={"user": prev.id, "role": prev.role}, new={"user": user.id, "role": user.role},
                     reason="原型演示模式，未接入统一认证")
        s.commit()
    response.set_cookie(COOKIE, signer.dumps(user.id), max_age=30 * 24 * 3600, httponly=True, samesite="lax")
    return views.me(s, user, settings)


# ---------------- studies ----------------
@app.get("/api/studies")
def api_studies(user: User = Depends(current_user), s: Session = Depends(db)):
    return {"studies": views.study_list(s, user)}


@app.get("/api/studies/{code}")
def api_study(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    detail = views.study_detail(s, user, code)
    if detail is None:          # unknown or not visible to this identity: same answer, nothing leaks
        raise HTTPException(404, "没有这个研究，或当前身份无权查看")
    return detail


@app.get("/api/studies/{code}/queries")
def api_study_queries(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    found = views.study_for(s, user, code)
    if not found:
        raise HTTPException(404, "没有这个研究，或当前身份无权查看")
    study, role = found
    return {"queries": queries.study_queries(s, user, study, role or user.role)}


# ---------------- files & sample cases ----------------
class UploadBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    data: str = Field(min_length=1, max_length=15_000_000)      # base64; 10 MB file ≈ 13.4 MB


@app.post("/api/uploads")
def api_upload(body: UploadBody, user: User = Depends(current_user), s: Session = Depends(db)):
    import base64
    import binascii
    try:
        raw = base64.b64decode(body.data.split(",", 1)[-1], validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "文件内容无法解码") from None
    up = uploads.save(s, user, body.name, raw)
    s.commit()
    return uploads.upload_dict(up)


@app.post("/api/uploads/{uid}/application-draft")
def api_upload_draft(uid: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = uploads.start_application_draft(s, user, uid)
    s.commit()
    return out


@app.get("/api/cases")
def api_cases(_: User = Depends(current_user)):
    return {"cases": uploads.list_cases()}


@app.post("/api/cases/{key}/load")
def api_case_load(key: str, user: User = Depends(current_user), s: Session = Depends(db)):
    names = {u.id: u.name for u in s.scalars(select(User)).all()}
    out = uploads.load_case(s, user, key, names)
    s.commit()
    return out


@app.post("/api/cases/{key}/files/{file_key}")
def api_case_file(key: str, file_key: str, study: str = "", user: User = Depends(current_user), s: Session = Depends(db)):
    team: tuple[str, ...] = ()
    if study:
        found = views.study_for(s, user, study)
        if found:
            team = tuple(m.user.name for m in found[0].members if m.user)
    out = uploads.load_case_file(s, user, key, file_key, team)
    s.commit()
    return out


# ---------------- study start-up (step 3) ----------------
class ApplyBody(BaseModel):
    title: str = Field(default="", max_length=300)
    short_title: str = Field(default="", max_length=80)
    sponsor: str = Field(default="", max_length=120)
    sponsor_protocol_no: str = Field(default="", max_length=60)
    phase: str = Field(default="", max_length=20)
    study_type: str = Field(default="药物", max_length=10)
    indication: str = Field(default="", max_length=80)
    department: str = Field(default="", max_length=80)
    pi_name: str = Field(default="", max_length=40)
    target: int | str | None = None
    protocol_version: str = Field(default="", max_length=20)
    hgr_required: bool = False
    hgr_reason: str = Field(default="", max_length=120)
    startup_target_weeks: int = Field(default=16, ge=1, le=104)
    team: list[dict] = Field(default_factory=list, max_length=20)
    investigators: list[dict] = Field(default_factory=list, max_length=20)
    files: list[dict] = Field(default_factory=list, max_length=60)
    case: str = Field(default="", max_length=32)
    drafted_from: str = Field(default="", max_length=24)


@app.post("/api/studies/apply")
def api_study_apply(body: ApplyBody, user: User = Depends(current_user), s: Session = Depends(db)):
    out = startup.start_apply(s, user, body.model_dump())
    s.commit()
    return out


@app.post("/api/studies/{code}/prereview")
def api_study_prereview(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = startup.start_prereview(s, user, code)
    s.commit()
    return out


class StartupBody(BaseModel):
    decision: str = Field(default="", max_length=10)
    note: str = Field(default="", max_length=200)


@app.post("/api/studies/{code}/startup/{key}")
def api_study_startup(code: str, key: str, body: StartupBody, user: User = Depends(current_user),
                      s: Session = Depends(db)):
    out = startup.act(s, user, code, key, body.model_dump())
    s.commit()
    return out


class MaterialBody(BaseModel):
    upload_id: str = Field(default="", max_length=24)
    kind: str = Field(default="", max_length=20)
    version: str = Field(default="", max_length=20)
    meta: dict = Field(default_factory=dict)
    params: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=200)


@app.post("/api/studies/{code}/materials")
def api_study_materials(code: str, body: MaterialBody, user: User = Depends(current_user), s: Session = Depends(db)):
    out = startup.add_material(s, user, code, body.model_dump())
    s.commit()
    return out


@app.get("/api/documents/{doc_id}")
def api_document(doc_id: int, user: User = Depends(current_user), s: Session = Depends(db)):
    return startup.document(s, user, doc_id)


@app.get("/api/documents/{doc_id}/file")
def api_document_file(doc_id: int, user: User = Depends(current_user), s: Session = Depends(db)):
    from fastapi.responses import FileResponse
    path, name = startup.document_file(s, user, doc_id)
    return FileResponse(path, filename=name)


class MetaBody(BaseModel):
    meta: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=200)


@app.post("/api/documents/{doc_id}/meta")
def api_document_meta(doc_id: int, body: MetaBody, user: User = Depends(current_user), s: Session = Depends(db)):
    out = startup.update_meta(s, user, doc_id, body.meta, body.note)
    s.commit()
    return out


# ---------------- visits & post-visit QC (step 4) ----------------
@app.get("/api/studies/{code}/visits")
def api_study_visits(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    return qc.study_visits(s, user, code)


@app.post("/api/studies/{code}/qc")
def api_study_qc(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = qc.start_batch(s, user, code)
    s.commit()
    return out


@app.get("/api/visits/{visit_id}")
def api_visit(visit_id: int, user: User = Depends(current_user), s: Session = Depends(db)):
    return qc.visit_detail(s, user, visit_id)


@app.post("/api/visits/{visit_id}/qc")
def api_visit_qc(visit_id: int, user: User = Depends(current_user), s: Session = Depends(db)):
    out = qc.start_visit(s, user, visit_id)
    s.commit()
    return out


# ---------------- visit schedule & trial data entry (step 3.2) ----------------
@app.post("/api/studies/{code}/schedule/extract")
def api_schedule_extract(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = entry.start_extract(s, user, code)
    s.commit()
    return out


class ScheduleBody(BaseModel):
    items: list[dict] = Field(default_factory=list, max_length=40)
    note: str = Field(default="", max_length=200)


@app.post("/api/studies/{code}/schedule")
def api_schedule_confirm(code: str, body: ScheduleBody, user: User = Depends(current_user), s: Session = Depends(db)):
    out = entry.confirm_schedule(s, user, code, body.items, body.note)
    s.commit()
    return out


@app.post("/api/studies/{code}/subjects")
def api_subject_add(code: str, body: dict, user: User = Depends(current_user), s: Session = Depends(db)):
    out = entry.register_subject(s, user, code, body)
    s.commit()
    return out


@app.post("/api/visits/{visit_id}/record")
def api_visit_record(visit_id: int, body: dict, user: User = Depends(current_user), s: Session = Depends(db)):
    out = entry.record_visit(s, user, visit_id, body)
    s.commit()
    return out


@app.post("/api/visits/{visit_id}/labs")
def api_visit_lab(visit_id: int, body: dict, user: User = Depends(current_user), s: Session = Depends(db)):
    out = entry.add_lab(s, user, visit_id, body)
    s.commit()
    return out


ENTRY_KINDS = {"notes": entry.add_note, "aes": entry.add_ae, "exposures": entry.add_exposure}


@app.post("/api/subjects/{subject_id}/{kind}")
def api_subject_record(subject_id: int, kind: str, body: dict, user: User = Depends(current_user),
                       s: Session = Depends(db)):
    fn = ENTRY_KINDS.get(kind)
    if fn is None:
        raise HTTPException(404, "未知的记录类型")
    out = fn(s, user, subject_id, body)
    s.commit()
    return out


@app.post("/api/rules/{study}/{rule}/reset")
def api_rule_reset(study: str, rule: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = qc.reset_rule(s, user, study, rule)
    s.commit()
    return out


# ---------------- AE / SAE (step 5) ----------------
@app.get("/api/studies/{code}/safety")
def api_study_safety(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    return sae.safety_view(s, user, code)


@app.post("/api/aes/{ae_id}/sae-draft")
def api_sae_draft(ae_id: int, blank: bool = False, user: User = Depends(current_user), s: Session = Depends(db)):
    out = sae.start_draft(s, user, ae_id, blank=blank)
    s.commit()
    return out


# ---------------- inbox ----------------
@app.get("/api/inbox")
def api_inbox(user: User = Depends(current_user), s: Session = Depends(db)):
    if proposals.expire_overdue(s):
        s.commit()
    tasks = inbox.build_inbox(user.role, snapshot.build(s, user), now_utc())
    recent = [proposals.to_dict(s, p, user) for p in proposals.visible(s, user, "all")[:6]]
    return {"tasks": tasks, "summary": inbox.summarize(tasks), "recent_proposals": recent, "now": iso_cn(now_utc())}


# ---------------- queries ----------------
@app.post("/api/queries/{code}/draft")
def api_query_draft(code: str, user: User = Depends(current_user), s: Session = Depends(db)):
    out = queries.start_draft(s, user, code)
    s.commit()
    return out


class CloseBody(BaseModel):
    note: str = Field(default="", max_length=200)


@app.post("/api/queries/{code}/close")
def api_query_close(code: str, body: CloseBody, user: User = Depends(current_user), s: Session = Depends(db)):
    out = queries.close(s, user, code, body.note)
    s.commit()
    return out


# ---------------- jobs ----------------
@app.get("/api/jobs/{job_id}")
def api_job(job_id: str, user: User = Depends(current_user)):
    job = jobs.get(job_id)
    if job is None or job.user_id != user.id:
        raise HTTPException(404, "任务不存在或已过期（服务重启后进行中的任务会丢失，请重试）")
    return job.as_dict()


# ---------------- proposals ----------------
@app.get("/api/proposals")
def api_proposals(scope: str = "open", study: str = "", user: User = Depends(current_user),
                  s: Session = Depends(db)):
    if proposals.expire_overdue(s):
        s.commit()
    rows = proposals.visible(s, user, scope if scope in ("open", "mine", "done", "all") else "open", study or None)
    return {"proposals": [proposals.to_dict(s, p, user) for p in rows]}


@app.get("/api/proposals/{pid}")
def api_proposal(pid: int, user: User = Depends(current_user), s: Session = Depends(db)):
    if proposals.expire_overdue(s):
        s.commit()
    return proposals.to_dict(s, proposals.get_visible(s, user, pid), user, detail=True)


class ActBody(BaseModel):
    op: str = Field(pattern="^(accept|reject|route)$")
    text: str | None = Field(default=None, max_length=2000)
    reason: str = Field(default="", max_length=500)
    ack: bool = False
    fields: dict | None = None


@app.post("/api/proposals/{pid}/act")
def api_proposal_act(pid: int, body: ActBody, user: User = Depends(current_user), s: Session = Depends(db)):
    p = proposals.get_visible(s, user, pid)
    proposals.act(s, p, user, body.op, text=body.text, reason=body.reason, ack=body.ack, fields=body.fields)
    s.commit()
    return proposals.to_dict(s, p, user, detail=True)


# ---------------- audit ----------------
@app.get("/api/audit")
def api_audit(study: str = "", limit: int = 200, user: User = Depends(current_user), s: Session = Depends(db)):
    return {"events": views.audit_list(s, user, study or None, limit)}


# ---------------- settings ----------------
@app.get("/api/settings")
def api_settings(user: User = Depends(current_user), s: Session = Depends(db)):
    from app.services import llm as llm_service
    return views.settings_view(settings) | {"breakers": qc.breaker_view(s, user),
                                            "can_manage": user.role in ("OFFICE",),
                                            "cache": {"mode": settings.llm_cache} | llm_service.cache_stats(s),
                                            "jobs_running": jobs.running()}


class ResetBody(BaseModel):
    confirm: str = Field(default="", max_length=10)


@app.post("/api/settings/reset")
def api_reset(body: ResetBody, user: User = Depends(current_user), s: Session = Depends(db)):
    """一键重置演示数据（机构办）：清空全部业务数据、稽查轨迹与上传的原件，重新导入种子数据。演示缓存保留。"""
    from app.db import drop_all
    if user.role != "OFFICE":
        raise HTTPException(403, "重置演示数据需要机构办身份")
    if body.confirm != "重置":
        raise HTTPException(422, "请输入「重置」确认")
    if jobs.running():
        raise HTTPException(409, "有 AI 任务正在运行，请等它结束后再重置")
    uid = user.id
    originals = uploads.reset_manifest(s)
    s.close()                                     # release this request's connection before dropping tables
    drop_all()
    init_db()
    with session_scope() as s2:
        counts = seed.load(s2)
        audit.record(s2, actor=s2.get(User, uid), action="重置演示数据",
                     target_type="database", target_id="examples/seed", new=counts,
                     reason="清空全部业务数据、稽查轨迹与上传的原件，重新导入种子数据；演示缓存保留")
    skipped = uploads.remove_originals(originals)
    log.info("demo data reset by %s: %s", uid, counts)
    return {"ok": True, "counts": counts, "skipped_originals": skipped}


@app.post("/api/settings/cache/clear")
def api_cache_clear(user: User = Depends(current_user), s: Session = Depends(db)):
    from app.services import llm as llm_service
    if user.role != "OFFICE":
        raise HTTPException(403, "清空演示缓存需要机构办身份")
    n = llm_service.clear_cache(s)
    audit.record(s, actor=user, action="清空演示缓存", target_type="llm_cache", target_id="all", new={"entries": n},
                 reason="之后的 AI 任务都会重新调用模型")
    s.commit()
    return {"ok": True, "cleared": n}


# ---------------- audit Q&A (step 6) ----------------
@app.get("/api/ask")
def api_ask(q: str = "", study: str = "", user: User = Depends(current_user), s: Session = Depends(db)):
    from fastapi.responses import StreamingResponse

    from app.services import ask
    prep = ask.prepare(s, user, q, study)
    s.close()                                     # the stream outlives this request's session
    return StreamingResponse(ask.stream(prep), media_type="text/event-stream",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


@app.post("/api/settings/probe")
def api_probe(user: User = Depends(current_user), s: Session = Depends(db)):
    from app.agent.llm_client import probe
    result = probe(settings, recorder=audit.llm_recorder())
    audit.record(s, actor=user, action="测试模型端点", target_type="llm_endpoint",
                 target_id=settings.llm_endpoint_label or "chat-completions",
                 new={k: {"model": v.get("model"), "ok": v.get("ok")} for k, v in result.items()})
    s.commit()
    return result
