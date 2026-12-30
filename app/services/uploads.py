"""上传文件与示例案例。

- 上传：校验格式与大小 → 原件存入数据卷 → 提取文字 → 推测类别、版本与关键要素（规则），交上传人确认。
- 示例案例：examples/cases/<key>/ 下的一套真实文件（Word / PDF），载入时与上传走完全相同的流程。
- 归档：提交申请或补正时，把上传转成研究文件（Document），关键要素写入 meta 并记录来源（规则 / 模型 / 人工）。
"""
from __future__ import annotations

import json
import re
import secrets
from datetime import date
from functools import lru_cache
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import audit, files
from app.agent import elements
from app.config import get_settings
from app.db import session_scope
from app.models import Document, Study, Upload, User
from app.services.proposals import ServiceError
from app.timeutil import today_cn


def root() -> Path:
    cfg = get_settings()
    return cfg.resolve(cfg.upload_dir)


def path_of(rel: str) -> Path:
    p = (root() / rel).resolve()
    if root().resolve() not in p.parents:
        raise ServiceError(404, "文件不存在")
    return p


def reset_manifest(s: Session) -> list[tuple[str, str]]:
    """Keep only files recorded by this demo before resetting its tables."""
    return [(path, digest) for path, digest in s.execute(select(Upload.path, Upload.sha256))]


def remove_originals(manifest: list[tuple[str, str]]) -> int:
    """Remove unchanged originals only, never the configured directory or unrelated files."""
    base = root().resolve()
    skipped = 0
    for rel, digest in manifest:
        if not re.fullmatch(r"incoming/[0-9a-f]{16}\.(?:pdf|docx|txt|md)", rel):
            skipped += 1
            continue
        path = base / rel
        try:
            if (path.resolve() != path or path.is_symlink() or path.stat().st_size > files.MAX_BYTES
                    or files.sha256(path.read_bytes()) != digest):
                skipped += 1
                continue
            path.unlink()
        except FileNotFoundError:
            pass
        except (OSError, RuntimeError):
            skipped += 1
    return skipped


# ---------------- upload ----------------
def save(s: Session, user: User, name: str, data: bytes, *, source: str = "上传") -> Upload:
    try:
        ex = files.extract(name, data)
    except files.FileRejected as e:
        raise ServiceError(422, str(e)) from None
    uid = secrets.token_hex(8)
    rel = f"incoming/{uid}{files.ext_of(name)}"
    target = root() / rel
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    note = "；".join([ex.note] + ex.warnings)
    up = Upload(id=uid, name=files.safe_name(name), ext=files.ext_of(name), size=len(data), sha256=files.sha256(data),
                path=rel, text=ex.text, pages=ex.pages, ok=ex.ok, note=note[:200],
                guess_kind=files.guess_kind(name, ex.text), guess_version=files.guess_version(name, ex.text),
                source=source[:40], uploaded_by=user.id)
    s.add(up)
    s.flush()
    audit.record(s, actor=user, action="上传文件", target_type="upload", target_id=uid,
                 new={"name": up.name, "size": up.size, "sha256": up.sha256[:16], "text_chars": len(ex.text)},
                 reason=source + "；" + note)
    return up


def upload_dict(up: Upload, *, kind: str | None = None, team: tuple[str, ...] = ()) -> dict:
    k = kind or up.guess_kind
    el = elements.rule_extract(k, up.text, name=up.name, team=team) if up.ok else {}
    return {"id": up.id, "name": up.name, "ext": up.ext, "size": up.size, "pages": up.pages, "ok": up.ok, "note": up.note,
            "kind": k, "version": up.guess_version or (el.get("version") or {}).get("value", ""), "source": up.source,
            "elements": {f: {"value": v["value"], "quote": v["quote"], "by": v["by"],
                             "label": elements.LABELS.get(k, {}).get(f, f)} for f, v in el.items()},
            "fields": [{"key": f, "label": label} for f, label in elements.FIELDS.get(k, ())],
            "preview": up.text[:240]}


def get_mine(s: Session, user: User, uid: str) -> Upload:
    up = s.get(Upload, uid)
    if up is None or up.uploaded_by != user.id:
        raise ServiceError(404, "找不到这个上传文件，请重新上传")
    if up.used_doc_id:
        raise ServiceError(409, f"文件「{up.name}」已经归档过")
    return up


# ---------------- sample cases ----------------
def _cases_dir() -> Path:
    cfg = get_settings()
    return cfg.resolve(cfg.cases_dir)


@lru_cache
def _case(key: str) -> dict:
    if not re.fullmatch(r"[a-z0-9\-]{1,32}", key or ""):
        raise ServiceError(404, "没有这个示例案例")
    p = _cases_dir() / key / "case.json"
    if not p.exists():
        raise ServiceError(404, "没有这个示例案例")
    return json.loads(p.read_text(encoding="utf-8"))


def list_cases() -> list[dict]:
    out = []
    for p in sorted(_cases_dir().glob("*/case.json")):
        c = _case(p.parent.name)
        out.append({"key": c["key"], "title": c["title"], "summary": c["summary"], "files": len(c["files"]),
                    "supplements": len(c.get("supplements", []))})
    return out


def _case_file(key: str, item: dict) -> bytes:
    p = (_cases_dir() / key / "files" / item["file"]).resolve()
    if (_cases_dir() / key / "files").resolve() not in p.parents or not p.exists():
        raise ServiceError(404, f"示例文件缺失：{item['file']}")
    return p.read_bytes()


def load_case(s: Session, user: User, key: str, names: dict[str, str]) -> dict:
    """载入示例案例的申请材料：每个文件都按上传处理（存原件、提取文字、推测要素）。"""
    c = _case(key)
    team = [{"user": m["user"], "role": m["role"], "name": names.get(m["user"], m["user"])} for m in c["application"]["team"]]
    team_names = tuple(m["name"] for m in team)
    ups = []
    for item in c["files"]:
        up = save(s, user, item["file"], _case_file(key, item), source=f"示例案例：{key}/{item['key']}")
        ups.append(upload_dict(up, kind=item["kind"], team=team_names) | {"status": item.get("status")})
    return {"case": {"key": c["key"], "title": c["title"], "summary": c["summary"]},
            "application": {k: v for k, v in c["application"].items() if k != "team"}, "team": team, "uploads": ups}


def load_case_file(s: Session, user: User, key: str, file_key: str, team: tuple[str, ...] = ()) -> dict:
    c = _case(key)
    item = next((x for x in c["files"] + c.get("supplements", []) if x["key"] == file_key), None)
    if item is None:
        raise ServiceError(404, "示例案例里没有这个文件")
    up = save(s, user, item["file"], _case_file(key, item), source=f"示例案例：{key}/{item['key']}")
    return upload_dict(up, kind=item["kind"], team=team)


def case_supplements(st: Study) -> list[dict]:
    info = st.application or {}
    key = info.get("case")
    if not key:
        return []
    used = set(info.get("case_used", []))
    return [{"key": x["key"], "file": x["file"], "kind": x["kind"], "fixes": x.get("fixes", "")}
            for x in _case(key).get("supplements", []) if x["key"] not in used]


# ---------------- archive into a study ----------------
def _clean(kind: str, key: str, value):
    if value in (None, ""):
        return None
    if key == "target":
        try:
            return int(str(value).strip())
        except ValueError:
            raise ServiceError(422, "本中心计划例数应为整数") from None
    if key in ("version", "refers_protocol"):
        return files.norm_version(str(value)) or None
    if key in ("version_date", "issued_on"):
        m = re.search(r"(\d{4})\D(\d{1,2})\D(\d{1,2})", str(value))
        if not m:
            raise ServiceError(422, "日期格式应为 YYYY-MM-DD")
        return f"{int(m[1]):04d}-{int(m[2]):02d}-{int(m[3]):02d}"
    return str(value).strip()[:60]


def merge_meta(kind: str, meta: dict, overrides: dict | None) -> dict:
    """人工填写的值覆盖抽取结果，来源记为"人工"。只接受该类文件定义过的字段。"""
    out = {k: v for k, v in (meta or {}).items() if k != "_src"}
    src = dict((meta or {}).get("_src") or {})
    allowed = {f for f, _ in elements.FIELDS.get(kind, ())}
    for k, v in (overrides or {}).items():
        if k not in allowed:
            continue
        v = _clean(kind, k, v)
        if v is None or v == out.get(k):
            continue
        out[k] = v
        src[k] = {"quote": "", "by": "人工"}
    out["_src"] = src
    return out


def attach(s: Session, st: Study, up: Upload, user: User, *, kind: str, version: str = "", meta: dict | None = None,
           status: str | None = None, source: str = "立项申请") -> Document:
    if kind not in files.DOC_KINDS:
        raise ServiceError(422, f"文件类别「{kind}」不在可选范围内")
    team = team_names(st)
    found = elements.rule_extract(kind, up.text, name=up.name, team=team) if up.ok else {}
    m = merge_meta(kind, elements.to_meta(found), meta)
    ver = files.norm_version(version) or m.get("version") or up.guess_version or ""
    eff = m.get("version_date") or m.get("issued_on")
    doc = Document(kind=kind, title=re.sub(r"\.[A-Za-z0-9]+$", "", up.name)[:200], version=ver[:20],
                   status=status or "待审", effective_on=date.fromisoformat(eff) if eff else today_cn(), source=source[:10],
                   meta=m, content=up.text, uploaded_by=user.short, file_name=up.name, file_path=up.path,
                   file_size=up.size, file_sha256=up.sha256, file_pages=up.pages, text_note=up.note[:200])
    st.documents.append(doc)
    s.flush()
    up.used_doc_id = doc.id
    if up.source.startswith("示例案例："):
        info = dict(st.application or {})
        info["case_used"] = sorted(set(info.get("case_used", [])) | {up.source.split("/")[-1]})
        st.application = info
    return doc


DRAFT_STEPS = [("read", "读取方案正文（只读）"), ("rules", "规则抽取：研究名称、申办方、方案编号、版本、例数"),
               ("model", "规则没取到的字段交给模型，值必须出现在逐字核对的原句里")]


def start_application_draft(s: Session, user: User, uid: str) -> dict:
    """用上传的方案起草立项申请表：规则优先，缺的交给模型；结果只是建议，由申请人逐项确认后提交。"""
    from app.agent import app_draft
    from app.agent.llm_base import LLMFailure
    from app.services import jobs, llm as llm_service

    up = get_mine(s, user, uid)
    if not up.ok or not up.text.strip():
        raise ServiceError(422, "这份文件没有可读取的文字（可能是扫描件），无法起草申请表")
    text, name, user_id, up_id = up.text, up.name, user.id, up.id

    def run(job) -> dict:
        trace = "tr-" + secrets.token_hex(6)
        job.progress("read", "done")
        job.progress("rules", "running")
        found = app_draft.rule_draft(text)
        job.progress("rules", "done")
        missing = [k for k, _ in app_draft.FIELDS if k not in found]
        problems: list[str] = []
        error = ""
        if missing:
            job.progress("model", "running")
            client = llm_service.get_llm()
            try:
                r = app_draft.draft(text, llm=client, doc_ref="D#draft", trace_id=trace)
                found, problems = r["fields"], r["problems"]
                job.progress("model", "done")
            except LLMFailure as f:
                error = "尚未配置模型服务，只用了规则抽取" if f.code == "NOT_CONFIGURED" else f"模型没有完成回答（{f.code}），只用了规则抽取"
                job.progress("model", "failed")
            finally:
                llm_service.close(client)
        else:
            job.label("model", "规则已取到全部字段，没有调用模型")
            job.progress("model", "done")
        with session_scope() as s2:
            audit.record(s2, action="AI 起草立项申请表", actor_type="ai_service", target_type="upload", target_id=up_id,
                         trace_id=trace, reason=f"依据 {name}；结果由申请人确认后提交",
                         new={"fields": sorted(found), "by_rule": sorted(k for k, v in found.items() if v["by"] == "规则"),
                              "by_model": sorted(k for k, v in found.items() if v["by"] == "模型"),
                              "not_found": [k for k, _ in app_draft.FIELDS if k not in found]})
        return {"upload": up_id, "fields": found, "problems": problems, "error": error,
                "missing": [app_draft.SHORT[k] for k, _ in app_draft.FIELDS if k not in found]}

    job = jobs.start("application_draft", user_id, DRAFT_STEPS, run, inline=get_settings().jobs_inline)
    return {"job": job.id}


def team_names(st: Study) -> tuple[str, ...]:
    """资质文件归属匹配用的姓名：系统账号成员 + 申请表里的其他研究者。"""
    names = [m.user.name for m in st.members if m.user]
    names += [x["name"] for x in (st.application or {}).get("investigators") or [] if x.get("name")]
    return tuple(dict.fromkeys(names))


def elements_view(doc: Document) -> list[dict]:
    meta = doc.meta or {}
    src = meta.get("_src") or {}
    return [{"key": f, "label": label, "value": meta.get(f), "by": (src.get(f) or {}).get("by", "" if meta.get(f) is None else "录入"),
             "quote": (src.get(f) or {}).get("quote", "")} for f, label in elements.FIELDS.get(doc.kind, ())]
