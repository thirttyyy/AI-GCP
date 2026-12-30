"""角色待办推导（纯逻辑）：给定一份数据快照和当前角色，算出"我下一步要做什么"。

待办有两种来源：
1. 提案：AI 生成、当前环节轮到我审批的提案。
2. 提醒：由规则从院内数据直接算出（SAE 时限、访视窗口、Query、再次知情、研究启动的下一步），不经过模型。

快照结构（服务层从数据库组装，日期为 date，时刻为带时区的 datetime）：
    {"today": date,
     "studies":   [{"code", "short_title", "stage", "gates": [...], "startup": {...} | None,
                    "next_actions": [...]}],          # workflow.startup.next_actions，立项中的研究才有
     "qc":        [{"study", "short_title", "count", "items", "oldest": date}],   # 近期完成、尚未质控的访视
     "subjects":  [{"study", "code", "status", "needs_reconsent", "consent_version"}],
     "visits":    [{"study", "subject", "name", "state", "closes_in", "booked", "planned_on"}],
     "queries":   [{"study", "code", "subject", "status", "due_on", "text", "answer", "pending_proposal"}],
     "aes":       [{"study", "subject", "code", "term", "serious", "status", "due_at"}],
     "proposals": [{"id", "study", "subject", "title", "status", "stage_roles", "stage_label", "due_at", "tier",
                    "confidence"}]}
"""
from __future__ import annotations

from datetime import date, datetime, timezone

URGENCY_RANK = {"danger": 0, "warn": 1, "info": 2}
# 待办分类（界面按这个分组与筛选）。key → 名称；顺序即展示顺序
CATEGORIES = {"approve": "待我审批", "safety": "安全 / SAE", "visit": "访视窗口", "query": "Query",
              "quality": "质控发现", "consent": "知情同意", "startup": "研究启动"}
KIND_CATEGORY = {"proposal": "approve", "sae": "safety", "visit": "visit", "query": "query", "qc": "quality",
                 "consent": "consent", "startup": "startup"}
CLINICAL = {"CRC", "PI", "SUBI"}
STARTUP_DETAIL = {
    "sci.pass": "立项材料已齐备，可以提交学术委员会 / 专家做科学性审查",
    "startup.approve": "材料与科学性审查均已通过",
    "ethics.submit": "方案与知情同意书已具备，可以提交伦理审查",
    "ethics.record": "研究团队已提交伦理审查，请记录伦理委员会的审查意见",
    "contract.sign": "合同草案已提供",
    "hgr.file": "人遗备案材料已提交",
    "kickoff.done": "立项、伦理、合同与备案均已完成，可以召开启动会",
}
STARTUP_NEXT = {
    "materials.add": "在研究页补正材料 → AI 复审 → 门禁变绿",
    "prereview.run": "AI 规则核查 + 伦理要点预检，结果更新到门禁",
    "sci.pass": "机构办记录科学性审查结论（仅限人工）",
    "startup.approve": "机构办批准立项（仅限人工）",
    "ethics.submit": "研究团队提交伦理审查（仅限人工）",
    "ethics.record": "伦理秘书记录审查意见（仅限人工）",
    "contract.sign": "机构办记录合同签署（仅限人工）",
    "hgr.file": "机构办记录备案完成（仅限人工）",
    "kickoff.done": "启动会完成后研究进入实施（仅限人工）",
}


def _hours_left(due_at: datetime | None, now: datetime) -> float | None:
    if due_at is None:
        return None
    if due_at.tzinfo is None:
        due_at = due_at.replace(tzinfo=timezone.utc)
    return (due_at - now).total_seconds() / 3600


def _iso(v) -> str | None:
    if v is None:
        return None
    if isinstance(v, datetime):
        if v.tzinfo is None:
            v = v.replace(tzinfo=timezone.utc)
        return v.isoformat(timespec="seconds")
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _task(**kw) -> dict:
    base = {"key": "", "kind": "", "title": "", "detail": "", "study": None, "subject": None, "sources": [],
            "tier": "readonly", "urgency": "info", "due": None, "due_label": "", "next_step": "",
            "link": None, "op": None, "proposal_id": None, "escalation": ""}
    base.update(kw)
    base["due"] = _iso(base["due"])
    base["category"] = KIND_CATEGORY.get(base["kind"], "other")
    return base


def build_inbox(role: str, snap: dict, now: datetime) -> list[dict]:
    today: date = snap["today"]
    tasks: list[dict] = []

    # 1. proposals waiting for my role
    for p in snap.get("proposals", []):
        if p["status"] not in ("待审阅", "待签署") or role not in p["stage_roles"]:
            continue
        left = _hours_left(p.get("due_at"), now)
        urgency = "danger" if left is not None and left < 6 else "warn"
        tasks.append(_task(
            key=f"proposal:{p['id']}", kind="proposal", title=p["title"], study=p["study"], subject=p.get("subject"),
            detail=f"AI 提案 · 置信度 {p.get('confidence') or '—'} · 当前环节：{p['stage_label']}",
            sources=["AI 提案"], tier=p.get("tier", "draft"), urgency=urgency, due=p.get("due_at"),
            due_label=_due_label(left), next_step=p["stage_label"], link=f"#proposal/{p['id']}",
            op={"op": "open_proposal", "label": "审阅提案", "target": p["id"]}, proposal_id=p["id"]))

    # 2. SAE reporting clocks
    for ae in snap.get("aes", []):
        if not (ae["serious"] and ae["status"] in ("待上报", "待判定")):
            continue
        if role not in CLINICAL | {"OFFICE"}:
            continue
        pending = ae.get("pending_proposal")
        if pending and role != "OFFICE":
            continue                       # the report proposal itself is in the inbox of whoever holds its stage
        left = _hours_left(ae.get("due_at"), now)
        overdue = left is not None and left < 0
        title = {"CRC": f"{ae['subject']} · {ae['code']} {ae['term']}：整理 SAE 报告材料",
                 "OFFICE": f"{ae['subject']} · {ae['code']} {ae['term']}：SAE 上报时限监督"}.get(
            role, f"{ae['subject']} · {ae['code']} {ae['term']}：待你医学判断并报告")
        op = None
        if role in ("CRC", "PI", "SUBI") and ae.get("id"):
            op = {"op": "draft_sae", "label": "AI 草拟 SAE 报告", "target": ae["id"]}
        elif pending:
            op = {"op": "open_proposal", "label": "查看报告进度", "target": pending}
        tasks.append(_task(
            key=f"sae:{ae['study']}:{ae['code']}", kind="sae", title=title, study=ae["study"], subject=ae["subject"],
            detail=("SAE 报告已在审批中。" if pending else "")
            + "事实字段由系统预填并标注来源，事件描述由 AI 起草；严重程度、因果关系、预期性由主要研究者在签署环节判断。",
            sources=["EDC", "HIS"], tier="submit", urgency="danger", due=ae.get("due_at"),
            due_label=_due_label(left, prefix="距上报时限"), next_step="CRC 核对事实与叙述 → PI 医学判断并签名 → 报告申办者与伦理",
            link=f"#study/{ae['study']}/safety", op=op, proposal_id=pending,
            escalation="已超时，已提醒 PI 与机构办" if overdue else ""))

    # 3. visit windows (CRC books visits; a missed window concerns the PI too)
    for v in snap.get("visits", []):
        if v["state"] == "窗口期内" and not v.get("booked") and role == "CRC" and (v.get("closes_in") or 0) <= 3:
            n = v.get("closes_in") or 0
            tasks.append(_task(
                key=f"visit:{v['study']}:{v['subject']}:{v['name']}", kind="visit",
                title=f"{v['subject']} · {v['name']} 窗口{'今天' if n == 0 else f' {n} 天后'}关闭，尚未预约",
                study=v["study"], subject=v["subject"], sources=["CTMS"], urgency="warn" if n > 0 else "danger",
                due_label="窗口今天关闭" if n == 0 else f"{n} 天后关闭", next_step="CRC 联系受试者并预约",
                link=f"#study/{v['study']}/subjects", detail=f"计划日 {_iso(v.get('planned_on'))}"))
        elif v["state"] == "缺失" and role in ("CRC", "PI"):
            tasks.append(_task(
                key=f"visit-missed:{v['study']}:{v['subject']}:{v['name']}", kind="visit",
                title=f"{v['subject']} · {v['name']} 窗口已过，未见访视记录", study=v["study"], subject=v["subject"],
                sources=["CTMS"], urgency="danger", due_label="已错过", next_step="核实是否为方案偏离并按 SOP 记录",
                link=f"#study/{v['study']}/subjects"))

    # 4. queries
    for q in snap.get("queries", []):
        overdue = q.get("due_on") is not None and q["due_on"] < today
        days = (q["due_on"] - today).days if q.get("due_on") else None
        if q["status"] == "待回复" and role in CLINICAL:
            if q.get("pending_proposal"):
                continue                                    # the proposal task above already covers it
            tasks.append(_task(
                key=f"query:{q['code']}", kind="query", title=f"{q['subject']} · {q['code']} 待回复：{q['text']}",
                study=q["study"], subject=q["subject"], sources=["EDC"], tier="draft",
                urgency="warn" if overdue else "info", due=q.get("due_on"),
                due_label=(f"逾期 {-days} 天" if overdue else f"剩 {days} 天") if days is not None else "",
                next_step="AI 草拟回复 → 你审阅确认 → 写入 EDC → DM / CRA 关闭",
                link=f"#study/{q['study']}/queries", op={"op": "draft_reply", "label": "AI 草拟回复", "target": q["code"]},
                escalation="已逾期，已提醒 PI" if overdue and role == "CRC" else ""))
        elif q["status"] == "已回复" and role in ("DM", "CRA"):
            tasks.append(_task(
                key=f"query-close:{q['code']}", kind="query", title=f"{q['subject']} · {q['code']} 已回复，待关闭",
                study=q["study"], subject=q["subject"], sources=["EDC"], tier="draft", urgency="info",
                detail=f"研究中心回复：{q.get('answer') or '—'}", next_step="核对回复后由你关闭（仅限人工）",
                link=f"#study/{q['study']}/queries", op={"op": "close_query", "label": "关闭 Query", "target": q["code"]}))
        elif q["status"] == "待回复" and overdue and role in ("DM", "CRA"):
            tasks.append(_task(
                key=f"query-overdue:{q['code']}", kind="query", title=f"{q['subject']} · {q['code']} 逾期未回复",
                study=q["study"], subject=q["subject"], sources=["EDC"], urgency="warn",
                due=q.get("due_on"), due_label=f"逾期 {-days} 天", next_step="提醒研究中心回复",
                link=f"#study/{q['study']}/queries"))

    # 5. re-consent after an ICF update (one task per study)
    if role in ("CRC", "PI"):
        by_study: dict[str, list[str]] = {}
        for x in snap.get("subjects", []):
            if x.get("needs_reconsent"):
                by_study.setdefault(x["study"], []).append(x["code"])
        for study, codes in by_study.items():
            tasks.append(_task(
                key=f"reconsent:{study}", kind="consent", title=f"知情同意书新版本已生效，{len(codes)} 名受试者需再次知情",
                study=study, detail="、".join(codes) + "。告知与签署由研究者完成，AI 不参与。", sources=["eTMF"],
                urgency="info", next_step="研究者安排再次知情", link=f"#study/{study}/subjects"))

    # 6. study start-up: each role's next step, computed by workflow.startup.next_actions
    for st in snap.get("studies", []):
        if st["stage"] != "立项中":
            continue
        su = st.get("startup") or {}
        left = su.get("days_left")
        for a in st.get("next_actions", []):
            if not (a["enabled"] and a["suggested"]) or role not in a.get("inbox_roles", a["roles"]):
                continue
            tasks.append(_task(
                key=f"startup:{st['code']}:{a['key']}", kind="startup", title=f"{st['short_title']}：{a['label']}",
                study=st["code"], detail=a.get("hint") or STARTUP_DETAIL.get(a["key"], ""),
                sources=["CTMS", "伦理系统"] if a["key"].startswith("ethics") else ["CTMS"],
                tier="readonly" if a["key"] == "prereview.run" else ("draft" if a["key"] in ("materials.add", "params.update") else "submit"),
                urgency="warn" if left is not None and left < 30 else "info",
                due_label=f"距 {su.get('target_weeks')} 周启动时限 {left} 天" if left is not None else "",
                next_step=STARTUP_NEXT.get(a["key"], ""), link=f"#study/{st['code']}",
                op={"op": "open_study", "label": "去处理", "target": st["code"]}))

    # 7. completed visits that nobody has run post-visit QC on yet (one task per study)
    if role in ("CRC", "DM", "CRA"):
        for row in snap.get("qc", []):
            late = (today - row["oldest"]).days if row.get("oldest") else 0
            tasks.append(_task(
                key=f"qc:{row['study']}", kind="qc", title=f"{row['short_title']}：{row['count']} 个已完成访视尚未 AI 质控",
                study=row["study"], detail="、".join(row["items"]) + ("…" if row["count"] > len(row["items"]) else ""),
                sources=["EDC", "LIS", "EMR"], tier="readonly", urgency="warn" if late > 3 else "info",
                due_label=f"最早一个已完成 {late} 天" if late else "",
                next_step="AI 规则核查 + 病程 AE 候选抽取 → Query 草稿提案 → CRC 审阅 → DM / CRA 发出",
                link=f"#study/{row['study']}/visits", op={"op": "run_qc_batch", "label": "批量 AI 质控", "target": row["study"]}))

    tasks.sort(key=lambda t: (URGENCY_RANK.get(t["urgency"], 9), t["due"] or "9999", t["key"]))
    return tasks


def _due_label(hours_left: float | None, prefix: str = "") -> str:
    if hours_left is None:
        return ""
    sep = " " if prefix else ""
    if hours_left < 0:
        return f"{prefix}{sep}已超时 {_hm(-hours_left)}" if prefix else f"已超时 {_hm(-hours_left)}"
    return f"{prefix}{sep}{_hm(hours_left)}" if prefix else f"剩 {_hm(hours_left)}"


def _hm(hours: float) -> str:
    total = int(hours * 60)
    h, m = divmod(total, 60)
    if h >= 48:
        return f"{h // 24} 天"
    return f"{h} 小时 {m:02d} 分" if h else f"{m} 分钟"


def summarize(tasks: list[dict]) -> dict:
    by_cat = {k: sum(t["category"] == k for t in tasks) for k in CATEGORIES}
    return {"total": len(tasks), "danger": sum(t["urgency"] == "danger" for t in tasks),
            "warn": sum(t["urgency"] == "warn" for t in tasks),
            "proposals": sum(t["kind"] == "proposal" for t in tasks),
            "escalated": sum(bool(t["escalation"]) for t in tasks),
            "categories": [{"key": k, "label": v, "count": by_cat[k]} for k, v in CATEGORIES.items() if by_cat[k]],
            "studies": sorted({t["study"] for t in tasks if t["study"]})}
