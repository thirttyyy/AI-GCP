"""研究创建与启动（纯逻辑）：立项规则核查、门禁、立项 / 伦理 / 合同 / 人遗多线进度、下一步动作。

输入是普通字典（服务层从数据库组装），不碰数据库，便于测试：
    study = {"code", "stage", "study_type", "hgr_required", "target", "protocol_version", "sponsor",
             "sponsor_protocol_no", "title", "phase", "indication", "department", "pi_name",
             "accepted_on": date | None, "target_weeks": int | None,
             "team": [{"name", "role"}], "log": {...}, "prereview": {...} | None}
    docs  = [{"id", "kind", "title", "version", "status", "effective_on": date | None, "meta": {...}, "content"}]

规则只做确定性检查（参数、材料、版本、资质、时效）；伦理常见问题由模型预检（agent/checklist.py），
结果作为建议挂在知情同意书门禁上。所有推进动作都由人完成，这里只判断"能不能做、做完变成什么"。
"""
from __future__ import annotations

from datetime import date, timedelta

from app.roles import ACTIONS_BY_KEY

# ---------------- materials ----------------
REQUIRED_DOCS = {
    "药物": ("方案", "知情同意书", "研究者手册", "临床试验批准文件", "保险证明", "病例报告表样稿"),
    "器械": ("方案", "知情同意书", "研究者手册", "注册检验报告", "保险证明", "病例报告表样稿"),
}
BLOCKING_DOCS = ("方案", "知情同意书")
DOC_GATE = {"方案": "protocol", "知情同意书": "icf"}
REQUIRED_PARAMS = (("sponsor", "申办方"), ("sponsor_protocol_no", "方案编号"), ("title", "研究名称"),
                   ("phase", "期别"), ("indication", "适应症"), ("department", "承担科室"), ("pi_name", "主要研究者"),
                   ("target", "目标例数"), ("protocol_version", "方案版本"))
IB_MAX_AGE_DAYS = 365

GATE_LABELS = {"params": "立项参数", "protocol": "方案", "icf": "知情同意书", "qual": "研究者资质",
               "docs": "其他立项材料", "hgr": "人类遗传资源备案", "sci": "科学性审查", "ethics": "伦理批件",
               "contract": "合同"}
MATERIAL_GATES = ("params", "protocol", "icf", "qual", "docs")
STATUS_RANK = {"missing": 3, "warn": 2, "pending": 1, "ok": 0}
SEVERITY_STATUS = {"阻断": "missing", "需补正": "warn", "提示": None}
ETHICS_OPEN = ("不充分", "缺失", "待核对", "未判断")     # 与 agent/checklist.OPEN 一致


def current_docs(docs: list[dict]) -> list[dict]:
    """有效文件：去掉已替代、缺失占位的文件。"""
    return [d for d in docs if d.get("status") not in ("已替代", "缺失")]


def latest(docs: list[dict], kind: str) -> dict | None:
    rows = [d for d in current_docs(docs) if d["kind"] == kind]
    if not rows:
        return None
    return max(rows, key=lambda d: (d.get("effective_on") or date.min, str(d.get("id"))))


def _finding(rule: str, severity: str, title: str, detail: str, gate: str, refs: list[str] | None = None,
             status: str | None = None, fix: str = "") -> dict:
    return {"rule": rule, "severity": severity, "title": title, "detail": detail, "gate": gate,
            "refs": refs or [], "status": status or SEVERITY_STATUS.get(severity), "fix": fix}


def _ref(d: dict) -> str:
    return f"D#{d['id']}"


# ---------------- rules ----------------
def review_rules(study: dict, docs: list[dict], others: list[dict], today: date) -> list[dict]:
    """确定性规则核查。others = 系统里其他研究 [{"code", "sponsor_protocol_no"}]，用于查重。"""
    out: list[dict] = []
    missing = [label for key, label in REQUIRED_PARAMS if not str(study.get(key) or "").strip()]
    if missing:
        out.append(_finding("R-S01", "阻断", "必要参数未填写", "缺少：" + "、".join(missing), "params",
                            fix="补全立项申请表"))
    no = str(study.get("sponsor_protocol_no") or "").strip()
    dup = [o["code"] for o in others if no and str(o.get("sponsor_protocol_no") or "").strip() == no
           and o.get("code") != study.get("code")]
    if dup:
        out.append(_finding("R-S02", "阻断", "疑似重复立项", f"方案编号 {no} 已用于 " + "、".join(dup), "params",
                            fix="核对是否为同一研究；同一研究请在原研究下补充材料"))

    for kind in REQUIRED_DOCS.get(study.get("study_type") or "药物", REQUIRED_DOCS["药物"]):
        if latest(docs, kind) is None:
            blocking = kind in BLOCKING_DOCS
            out.append(_finding("R-S03", "阻断" if blocking else "需补正", f"缺少{kind}", f"立项材料清单要求提交{kind}",
                                DOC_GATE.get(kind, "docs"), status="missing", fix=f"补充{kind}"))

    proto, icf = latest(docs, "方案"), latest(docs, "知情同意书")
    if proto and icf:
        refers = str((icf.get("meta") or {}).get("refers_protocol") or "").strip()
        if refers and refers != str(proto.get("version") or "").strip():
            out.append(_finding("R-S04", "需补正", "知情同意书引用的方案版本不一致",
                                f"知情同意书 {icf.get('version')} 引用方案 {refers}，当前方案为 {proto.get('version')}",
                                "icf", [_ref(icf), _ref(proto)], fix=f"更新知情同意书，引用方案 {proto.get('version')}"))
    if proto:
        p_target = (proto.get("meta") or {}).get("target")
        if p_target and study.get("target") and int(p_target) != int(study["target"]):
            out.append(_finding("R-S05", "需补正", "目标例数与方案不一致",
                                f"申请表填写 {study['target']} 例，方案为 {p_target} 例", "params", [_ref(proto)],
                                fix=f"把目标例数修正为 {p_target}，或提交方案修订说明"))
        p_no = str((proto.get("meta") or {}).get("protocol_no") or "").strip()
        if p_no and study.get("sponsor_protocol_no") and p_no != str(study["sponsor_protocol_no"]).strip():
            out.append(_finding("R-S05", "需补正", "申请表方案编号与方案文件不一致",
                                f"申请表 {study['sponsor_protocol_no']}，方案文件 {p_no}", "params", [_ref(proto)],
                                fix="核对方案编号"))
        if proto.get("version") and study.get("protocol_version") and proto["version"] != study["protocol_version"]:
            out.append(_finding("R-S05", "需补正", "申请表方案版本与方案文件不一致",
                                f"申请表 {study['protocol_version']}，方案文件 {proto['version']}", "params", [_ref(proto)],
                                fix="核对方案版本"))

    quals = [d for d in current_docs(docs) if d["kind"] == "研究者资质"]
    for member in study.get("team", []):
        if member["role"] not in ("PI", "SUBI"):
            continue
        need = ("简历", "GCP") if member["role"] == "PI" else ("GCP",)
        have = {str((d.get("meta") or {}).get("cert")) for d in quals if (d.get("meta") or {}).get("person") == member["name"]}
        lack = [c for c in need if c not in have]
        if lack:
            who = "主要研究者" if member["role"] == "PI" else "研究者"
            names = "、".join(("GCP 培训证书" if c == "GCP" else c) for c in lack)
            out.append(_finding("R-S06", "需补正", f"缺少{who}资质文件", f"{member['name']}：缺少{names}", "qual",
                                status="missing", fix=f"补充{member['name']}的{names}"))

    ib = latest(docs, "研究者手册")
    if ib and ib.get("effective_on") and (today - ib["effective_on"]).days > IB_MAX_AGE_DAYS:
        out.append(_finding("R-S07", "提示", "研究者手册超过一年未更新",
                            f"版本 {ib.get('version')} 生效于 {ib['effective_on'].isoformat()}", "docs", [_ref(ib)],
                            fix="向申办方确认是否有更新版本"))

    if study.get("hgr_required") and latest(docs, "人遗材料") is None:
        out.append(_finding("R-S08", "需补正", "涉及人类遗传资源，尚未提交备案材料",
                            "研究涉及生物样本出境或国际合作，需按人类遗传资源管理要求备案", "hgr", status="missing",
                            fix="提交人类遗传资源备案材料"))
    return out


def blockers(findings: list[dict]) -> list[str]:
    return [f["title"] for f in findings if f["severity"] == "阻断"]


# ---------------- ethics precheck (model output) on the ICF gate ----------------
def ethics_open(prereview: dict | None, icf: dict | None) -> tuple[int, bool]:
    """(需关注条数, 预检是否针对当前知情同意书)。没有预检返回 (0, False)。"""
    if not prereview or not icf:
        return 0, False
    fresh = str(prereview.get("icf_id")) == str(icf.get("id"))
    n = sum(1 for it in prereview.get("ethics", []) if it.get("status") in ETHICS_OPEN)
    return n, fresh


# ---------------- gates ----------------
def _log_date(log: dict, *path: str) -> str | None:
    cur = log
    for p in path:
        cur = (cur or {}).get(p) if isinstance(cur, dict) else None
    return cur if isinstance(cur, str) else None


def gates(study: dict, docs: list[dict], findings: list[dict]) -> list[dict]:
    log = study.get("log") or {}
    by_gate: dict[str, list[dict]] = {}
    for f in findings:
        if f.get("status"):
            by_gate.setdefault(f["gate"], []).append(f)

    def material(key: str, ok_note: str, ok_date: str | None = None, source: str = "AI-GCP 规则") -> dict:
        fs = by_gate.get(key, [])
        if not fs:
            return {"key": key, "label": GATE_LABELS[key], "status": "ok", "note": ok_note, "date": ok_date, "source": source}
        worst = max(fs, key=lambda f: STATUS_RANK[f["status"]])
        note = "；".join(f["detail"] for f in fs)
        return {"key": key, "label": GATE_LABELS[key], "status": worst["status"], "note": note, "date": None,
                "source": source}

    proto, icf = latest(docs, "方案"), latest(docs, "知情同意书")
    out = [material("params", "参数完整，与方案一致"),
           material("protocol", f"{proto.get('version')} 已提交" if proto else "", _iso(proto and proto.get("effective_on")))]
    refers = (icf.get("meta") or {}).get("refers_protocol") if icf else None
    g = material("icf", (f"{icf.get('version')} 已提交" + (f"，引用方案 {refers}" if refers else "")) if icf else "",
                 _iso(icf and icf.get("effective_on")))
    n, fresh = ethics_open(study.get("prereview"), icf)
    if g["status"] == "ok" and icf:
        if study.get("prereview") and not fresh:
            g.update(status="warn", note="知情同意书已更新，建议 AI 重新预审", stale=True, blocking=False)
        elif n:
            g.update(status="warn", note=f"伦理预检 {n} 项需关注（建议，由伦理委员会审查时判断）", blocking=False)
        elif fresh:
            g["note"] += "；伦理预检通过"
    out.append(g)
    out.append(material("qual", "主要研究者与研究者资质齐全"))
    out.append(material("docs", "立项材料齐全"))
    if study.get("hgr_required"):
        filed = _log_date(log, "hgr", "filed_on")
        if filed:
            out.append({"key": "hgr", "label": GATE_LABELS["hgr"], "status": "ok", "note": "备案已完成", "date": filed,
                        "source": "CTMS"})
        else:
            m = material("hgr", "材料已提交，待机构办备案")
            m.update(status="missing" if m["status"] == "missing" else "pending", source="CTMS")
            out.append(m)
    sci = log.get("sci") or {}
    out.append({"key": "sci", "label": GATE_LABELS["sci"], "status": "ok" if sci.get("on") else "pending",
                "note": "通过" if sci.get("on") else "待科学性审查", "date": sci.get("on"), "source": "CTMS"})
    eth = log.get("ethics") or {}
    decision = eth.get("decision")
    if decision == "同意":
        e = ("ok", "同意，批件已签发", eth.get("decided_on"))
    elif decision == "修改后同意":
        e = ("warn", "修改后同意：待按意见修改后复审", eth.get("decided_on"))
    elif decision == "不同意":
        e = ("missing", "不同意", eth.get("decided_on"))
    elif eth.get("submitted_on"):
        e = ("pending", "已提交，待伦理审查", eth.get("submitted_on"))
    else:
        e = ("pending", "待提交伦理审查", None)
    out.append({"key": "ethics", "label": GATE_LABELS["ethics"], "status": e[0], "note": e[1], "date": e[2],
                "source": "伦理系统"})
    signed = _log_date(log, "contract", "signed_on")
    draft = latest(docs, "合同")
    out.append({"key": "contract", "label": GATE_LABELS["contract"], "status": "ok" if signed else "pending",
                "note": "已签署" if signed else ("草案已提供，待签署" if draft else "待申办方提供合同草案"),
                "date": signed, "source": "CTMS"})
    return out


def _iso(d) -> str | None:
    return d.isoformat() if isinstance(d, date) else (d if isinstance(d, str) else None)


def gate_map(gs: list[dict]) -> dict[str, dict]:
    return {g["key"]: g for g in gs}


def passes(g: dict) -> bool:
    """门禁是否放行：通过，或只有建议性问题（如伦理预检意见）。"""
    return g["status"] == "ok" or not g.get("blocking", True)


def materials_ready(gs: list[dict]) -> bool:
    gm = gate_map(gs)
    return all(passes(gm[k]) for k in MATERIAL_GATES if k in gm)


# ---------------- lines (立项 / 伦理 / 合同 / 人遗) ----------------
def lines(study: dict, docs: list[dict], gs: list[dict]) -> list[dict]:
    log = study.get("log") or {}
    gm = gate_map(gs)
    eth = log.get("ethics") or {}

    def line(key: str, label: str, steps: list[tuple[str, bool, str | None]]) -> dict:
        done = sum(1 for _, ok, _ in steps if ok)
        nxt = next((s for s in steps if not s[1]), None)
        status = "done" if done == len(steps) else ("active" if done else "waiting")
        dates = [d for _, ok, d in steps if ok and d]
        return {"key": key, "label": label, "progress": round(done / len(steps) * 100),
                "steps": [{"label": s, "done": ok, "date": d} for s, ok, d in steps],
                "detail": ("已完成" if not nxt else f"下一步：{nxt[0]}"), "date": max(dates) if dates else None,
                "status": status}

    out = [
        line("approval", "立项", [("受理", bool(_log_date(log, "accepted", "on")), _log_date(log, "accepted", "on")),
                                  ("材料补正", materials_ready(gs), None),
                                  ("科学性审查", gm["sci"]["status"] == "ok", gm["sci"]["date"]),
                                  ("批准立项", bool(_log_date(log, "approved", "on")), _log_date(log, "approved", "on"))]),
        line("ethics", "伦理", [("材料提交", bool(eth.get("submitted_on")), eth.get("submitted_on")),
                                ("审查意见", bool(eth.get("decision")), eth.get("decided_on")),
                                ("批件", eth.get("decision") == "同意", eth.get("decided_on"))]),
        line("contract", "合同", [("合同草案", latest(docs, "合同") is not None, None),
                                  ("签署", bool(_log_date(log, "contract", "signed_on")), _log_date(log, "contract", "signed_on"))]),
    ]
    if study.get("hgr_required"):
        out.append(line("hgr", "人遗", [("备案材料", latest(docs, "人遗材料") is not None, None),
                                        ("备案完成", bool(_log_date(log, "hgr", "filed_on")), _log_date(log, "hgr", "filed_on"))]))
    return out


def parallel_count(ls: list[dict]) -> int:
    return sum(1 for ln in ls if ln["status"] == "active")


# ---------------- next actions ----------------
_LABELS = {
    "materials.add": ("补正 / 更新材料", "materials.add"),
    "params.update": ("修正立项参数", "materials.add"),
    "prereview.run": ("AI 预审（规则 + 伦理要点）", "startup.prereview"),
    "sci.pass": ("记录科学性审查通过", "sci.pass"),
    "startup.approve": ("批准立项", "startup.approve"),
    "ethics.submit": ("提交伦理审查", "ethics.submit"),
    "ethics.record": ("记录伦理审查意见", "ethics.record"),
    "contract.sign": ("记录合同签署", "contract.sign"),
    "hgr.file": ("记录人遗备案完成", "hgr.file"),
    "kickoff.done": ("启动会完成，进入实施", "kickoff.done"),
}
ACTIONS = {k: (label, ACTIONS_BY_KEY[perm].roles) for k, (label, perm) in _LABELS.items()}   # 角色取自权限矩阵
INBOX_ROLES = {"materials.add": ("CRC", "PI"), "params.update": ("CRC", "PI"), "prereview.run": ("CRC", "PI"),
               "kickoff.done": ("OFFICE",)}            # 谁的待办里出现这一步（默认 = 能做的角色）


def next_actions(study: dict, docs: list[dict], gs: list[dict]) -> list[dict]:
    """还没完成的推进动作：能不能做（enabled）、为什么不能（blocked_by）、是否建议现在做（suggested）。"""
    if study.get("stage") != "立项中":
        return []
    log = study.get("log") or {}
    gm = gate_map(gs)
    eth = log.get("ethics") or {}
    open_materials = [gm[k] for k in MATERIAL_GATES + ("hgr",) if k in gm and gm[k]["status"] in ("missing", "warn")
                      and not gm[k].get("stale")]
    icf_stale = bool(gm["icf"].get("stale"))
    out = []

    def add(key: str, enabled: bool = True, blocked_by: list[str] | None = None, suggested: bool | None = None,
            hint: str = "") -> None:
        label, roles = ACTIONS[key]
        out.append({"key": key, "label": label, "roles": list(roles), "inbox_roles": list(INBOX_ROLES.get(key, roles)),
                    "enabled": enabled,
                    "blocked_by": blocked_by or [], "suggested": enabled if suggested is None else suggested,
                    "hint": hint})

    add("materials.add", suggested=bool(open_materials),
        hint=f"待补正 {len(open_materials)} 项：" + "、".join(g["label"] for g in open_materials) if open_materials else "")
    if gm["params"]["status"] != "ok":
        add("params.update", hint=gm["params"]["note"])
    add("prereview.run", suggested=icf_stale or not study.get("prereview"),
        hint="知情同意书已更新" if icf_stale else ("尚未做过伦理预检" if not study.get("prereview") else ""))
    if not (log.get("sci") or {}).get("on"):
        need = [gm[k]["label"] for k in MATERIAL_GATES if not passes(gm[k])]
        add("sci.pass", enabled=not need, blocked_by=need)
    if not _log_date(log, "approved", "on"):
        need = [gm[k]["label"] for k in MATERIAL_GATES if not passes(gm[k])] + \
               ([] if gm["sci"]["status"] == "ok" else ["科学性审查"])
        add("startup.approve", enabled=not need, blocked_by=need)
    if not eth.get("submitted_on"):
        need = [gm[k]["label"] for k in ("protocol", "icf") if gm[k]["status"] == "missing"]
        add("ethics.submit", enabled=not need, blocked_by=need,
            hint="知情同意书已更新，建议先让 AI 重新预审再提交" if icf_stale
            else "知情同意书仍有待处理意见，建议补正后再提交" if gm["icf"]["status"] == "warn" else "")
    elif eth.get("decision") != "同意":
        add("ethics.record")
    if not _log_date(log, "contract", "signed_on"):
        has = latest(docs, "合同") is not None
        add("contract.sign", enabled=has, blocked_by=[] if has else ["合同草案"])
    if study.get("hgr_required") and not _log_date(log, "hgr", "filed_on"):
        has = latest(docs, "人遗材料") is not None
        add("hgr.file", enabled=has, blocked_by=[] if has else ["人遗备案材料"])
    need = []
    if not _log_date(log, "approved", "on"):
        need.append("批准立项")
    if eth.get("decision") != "同意":
        need.append("伦理批件")
    if not _log_date(log, "contract", "signed_on"):
        need.append("合同签署")
    if study.get("hgr_required") and not _log_date(log, "hgr", "filed_on"):
        need.append("人遗备案")
    add("kickoff.done", enabled=not need, blocked_by=need)
    return out


class ActionError(Exception):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code                  # forbidden | blocked | invalid


ETHICS_DECISIONS = ("同意", "修改后同意", "不同意")


def apply_action(key: str, study: dict, docs: list[dict], gs: list[dict], role: str, by: str, today: date,
                 payload: dict | None = None) -> tuple[dict, str | None, str]:
    """校验一次人工推进动作，返回 (新的 log, 新的阶段或 None, 稽查说明)。不改任何东西。

    materials.add / params.update / prereview.run 由服务层单独处理（它们改文件或调用模型），这里只管流程记录。
    """
    payload = payload or {}
    if key not in ACTIONS or key in ("materials.add", "params.update", "prereview.run"):
        raise ActionError("invalid", f"未知的推进动作 {key}")
    label, roles = ACTIONS[key]
    if role not in roles:
        raise ActionError("forbidden", f"「{label}」需要 " + "、".join(roles) + " 角色")
    na = {a["key"]: a for a in next_actions(study, docs, gs)}
    if key not in na:
        raise ActionError("invalid", f"「{label}」已完成或当前不需要")
    if not na[key]["enabled"]:
        raise ActionError("blocked", f"「{label}」还不能做：先完成 " + "、".join(na[key]["blocked_by"]))
    log = {k: (dict(v) if isinstance(v, dict) else v) for k, v in (study.get("log") or {}).items()}
    d = today.isoformat()
    note = str(payload.get("note") or "").strip()[:200]
    stage = None
    if key == "sci.pass":
        log["sci"] = {"on": d, "by": by, "note": note}
        text = "科学性审查通过"
    elif key == "startup.approve":
        log["approved"] = {"on": d, "by": by}
        text = "批准立项"
    elif key == "ethics.submit":
        log["ethics"] = {**(log.get("ethics") or {}), "submitted_on": d, "submitted_by": by}
        text = "提交伦理审查"
    elif key == "ethics.record":
        decision = payload.get("decision")
        if decision not in ETHICS_DECISIONS:
            raise ActionError("invalid", "请选择伦理审查意见：" + " / ".join(ETHICS_DECISIONS))
        log["ethics"] = {**(log.get("ethics") or {}), "decision": decision, "decided_on": d, "decided_by": by,
                         "note": note}
        text = f"记录伦理审查意见：{decision}"
    elif key == "contract.sign":
        log["contract"] = {"signed_on": d, "by": by}
        text = "合同签署完成"
    elif key == "hgr.file":
        log["hgr"] = {"filed_on": d, "by": by}
        text = "人类遗传资源备案完成"
    else:                                   # kickoff.done
        log["kickoff"] = {"on": d, "by": by}
        stage = "实施中"
        text = "启动会完成，研究进入实施"
    return log, stage, text + (f"（{note}）" if note and key != "ethics.record" else "")


# ---------------- template ----------------
def suggest_template(study: dict, others: list[dict]) -> dict | None:
    """创建研究时：同科室、同类型、同期别的已有研究可作为模板（复用 SOP 版本与门禁清单）。"""
    best, score = None, 0
    for o in others:
        s = (2 if o.get("department") == study.get("department") else 0) + \
            (1 if o.get("phase") == study.get("phase") else 0) + \
            (1 if (o.get("study_type") or "药物") == (study.get("study_type") or "药物") else 0)
        if s > score and o.get("stage") in ("实施中", "结题中", "已结题"):
            best, score = o, s
    if not best or score < 3:
        return None
    return {"code": best["code"], "title": best.get("short_title") or best.get("title"),
            "reason": "同科室、同期别、同研究类型", "sop_versions": best.get("sop_versions") or {}}


def startup_clock(study: dict, today: date) -> dict | None:
    acc, weeks = study.get("accepted_on"), study.get("target_weeks")
    if not (acc and weeks):
        return None
    deadline = acc + timedelta(weeks=weeks)
    return {"accepted_on": acc.isoformat(), "target_weeks": weeks, "deadline": deadline.isoformat(),
            "days_left": (deadline - today).days, "elapsed_days": (today - acc).days}
