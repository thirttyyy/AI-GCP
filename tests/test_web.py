"""后端集成测试：临时 SQLite + 种子数据 + FastAPI TestClient。需要先 pip install -r requirements.txt。

运行：python -m unittest discover -s tests -v
"""
import importlib.util
import os
import tempfile
import unittest

HAVE_DEPS = all(importlib.util.find_spec(m) for m in ("fastapi", "sqlalchemy", "pydantic_settings", "httpx"))

if HAVE_DEPS:
    from unittest.mock import patch
    from app.config import Settings, get_settings

    _tmp = tempfile.mkdtemp(prefix="aigcp-test-")
    # Cache isolated settings before importing the engine or application. Ignore local .env files.
    with patch.dict(os.environ, {
        "DATABASE_URL": "sqlite:///" + os.path.join(_tmp, "test.db").replace("\\", "/"),
        "UPLOAD_DIR": os.path.join(_tmp, "uploads"),
        "JOBS_INLINE": "true",
    }, clear=True), patch.dict(Settings.model_config, {"env_file": None}):
        get_settings.cache_clear()
        get_settings()
    from datetime import timedelta

    from fastapi.testclient import TestClient
    from sqlalchemy import text

    from app.db import engine, init_db, session_scope
    from app.models import AuditEvent, Proposal
    from app.services import llm as llm_service
    from app.timeutil import now_utc
    from app.web.main import app


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestWeb(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()          # runs the lifespan: create tables, load seed data

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def as_user(self, uid):
        r = self.c.post("/api/session", json={"user_id": uid})
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def codes(self):
        return [s["code"] for s in self.c.get("/api/studies").json()["studies"]]

    def test_index_and_health(self):
        self.assertEqual(self.c.get("/health").json(), {"ok": True})
        r = self.c.get("/")
        self.assertIn("AI-GCP", r.text)
        self.assertIn("/static/app.js?v=", r.text)
        self.assertIn("Disallow: /", self.c.get("/robots.txt").text)
        self.assertEqual(self.c.get("/static/app.css").status_code, 200)

    def test_visibility_follows_identity(self):
        me = self.as_user("u-wang-crc")
        self.assertEqual(me["user"]["role"], "CRC")
        self.assertLessEqual({"GCP-2026-001", "GCP-2026-002"}, set(self.codes()))
        self.assertNotIn("GCP-2025-017", self.codes())
        self.assertEqual(self.c.get("/api/studies/GCP-2025-017").status_code, 404)

        self.as_user("u-zhou-cra")
        self.assertEqual(self.codes(), ["GCP-2026-001"])

        self.as_user("u-zhang-office")
        self.assertGreaterEqual(len(self.codes()), 3)
        self.assertEqual(self.c.get("/api/studies/GCP-2025-017").status_code, 200)

        self.assertEqual(self.c.post("/api/session", json={"user_id": "nobody"}).status_code, 404)

    def test_study_detail(self):
        self.as_user("u-wang-crc")
        d = self.c.get("/api/studies/GCP-2026-001").json()
        self.assertEqual(d["counts"]["enrolled"], 12)
        self.assertEqual(d["counts"]["open_sae"], 1)
        self.assertEqual(d["counts"]["open_queries"], 2)
        self.assertEqual(d["counts"]["overdue_queries"], 1)
        reconsent = sorted(x["code"] for x in d["subjects"] if x["needs_reconsent"])
        self.assertEqual(reconsent, ["S002", "S005", "S011"])
        s003 = next(x for x in d["subjects"] if x["code"] == "S003")
        self.assertEqual(s003["next_visit"]["name"], "访视 4")
        self.assertEqual(s003["next_visit"]["state"], "窗口期内")
        self.assertFalse(s003["next_visit"]["booked"])
        s009 = next(x for x in d["subjects"] if x["code"] == "S009")
        self.assertEqual(s009["visits_done"], 4)                 # visit 4 was out of window but done
        self.assertEqual({c["id"] for c in d["clauses"]}, {"6.3", "8.3", "9.1", "9.4"})
        crc_keys = {a["key"] for group in d["my_actions"].values() for a in group}
        self.assertIn("qc.review", crc_keys)
        self.assertNotIn("sae.sign", crc_keys)

        self.as_user("u-li-pi")
        d = self.c.get("/api/studies/GCP-2026-001").json()
        self.assertIn("sae.sign", [a["key"] for a in d["my_actions"]["never"]])

        d2 = self.c.get("/api/studies/GCP-2026-002").json()
        self.assertEqual(d2["startup"]["target_weeks"], 20)
        self.assertEqual([m["key"] for m in d2["milestones"]], ["approval", "ethics", "contract", "hgr"])
        gates = {g["key"]: g["status"] for g in d2["gates"]}                 # computed from documents, not seeded
        self.assertEqual(gates["icf"], "warn")                                # ICF v1.0 cites protocol v1.0, protocol is v1.1
        self.assertEqual(gates["qual"], "missing")                            # Sub-I GCP certificate missing
        self.assertEqual(gates["ethics"], "pending")
        f = d2["startup_flow"]
        self.assertEqual(f["log"]["ethics"]["submitted_by"], "王CRC")
        self.assertIn("prereview.run", [a["key"] for a in f["next_actions"]])

    def test_audit_is_append_only(self):
        self.as_user("u-chen-subi")
        self.as_user("u-zhao-dm")
        events = self.c.get("/api/audit").json()["events"]
        self.assertTrue(any(e["action"] == "切换演示身份" for e in events))
        self.assertTrue(any(e["action"] == "导入演示种子数据" for e in events))
        with self.assertRaises(Exception):
            with engine.begin() as conn:
                conn.execute(text("UPDATE audit_events SET action = 'x'"))
        with self.assertRaises(Exception):
            with engine.begin() as conn:
                conn.execute(text("DELETE FROM audit_events"))
        with self.assertRaises(PermissionError):
            with session_scope() as s:
                ev = s.query(AuditEvent).first()
                ev.reason = "tamper"
                s.flush()

    def test_settings(self):
        d = self.c.get("/api/settings").json()
        self.assertFalse(d["endpoint"]["configured"])
        self.assertEqual(len(d["matrix"]["roles"]), 8)
        r = self.c.post("/api/settings/probe").json()
        self.assertTrue(all(not v["ok"] and v["code"] == "NOT_CONFIGURED" for v in r.values()))


class FakeLLM:
    """按顺序返回预设的综合结果；三段核验返回固定短文本。"""
    default_model = "fake-llm"

    def __init__(self):
        self.synth = []

    def complete(self, messages, **kw):
        return "已核对源记录与 Query 内容。"

    def complete_json(self, messages, **kw):
        return self.synth.pop(0)

    def close(self):
        pass


GOOD_118 = {"explanation": "病程记录与访视 2 eCRF 一致：体重 71 kg，访视 1 为 77 kg [N#5490][V#S005-2]。",
            "confidence": "高", "suggested_action": "确认回复后提交", "required_roles": ["CRC"],
            "draft": "经核实，受试者访视 2 前一周食欲差，进食量减少约一半，当日测体重 71 kg（访视 1 为 77 kg）[N#5490]，"
                     "并已记录不良事件“食欲下降” [A#AE-004]。数据与源文件一致。",
            "quotes": [{"source": "N#5490", "text": "今日测体重 71 kg（上次访视 77 kg）"}]}
GOOD_121 = {"explanation": "入院记录载明长期服用阿司匹林，起始时间不详 [N#5503]。", "confidence": "中",
            "suggested_action": "请研究者确认起始日期", "required_roles": ["CRC", "PI"],
            "draft": "经核实，入院记录载明长期口服阿司匹林肠溶片 100 mg 每日一次，起始时间患者记不清，约为 2021 年 [N#5503]，"
                     "需研究者确认后补录起始日期。",
            "quotes": [{"source": "N#5503", "text": "起始时间患者记不清，约为 2021 年"}]}
BAD = {"explanation": "体重 65 kg [N#5503]", "confidence": "高", "draft": "经核实体重 65 kg。"}


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestWorkflowApi(unittest.TestCase):
    """第 2 步：待办、AI 草拟 Query 回复、审批、写回、回读核验、人工关闭、拒绝、过期。"""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeLLM()
        llm_service.factory = lambda: cls.fake
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def as_user(self, uid):
        self.assertEqual(self.c.post("/api/session", json={"user_id": uid}).status_code, 200)

    def draft(self, code):
        r = self.c.post(f"/api/queries/{code}/draft")
        self.assertEqual(r.status_code, 200, r.text)
        job = self.c.get(f"/api/jobs/{r.json()['job']}").json()
        return job

    def test_a_guard_blocks_unsupported_draft(self):
        self.as_user("u-wang-crc")
        self.fake.synth = [dict(BAD), dict(BAD)]                 # first answer and the one rewrite both fail
        job = self.draft("Q-2026-121")
        self.assertEqual(job["status"], "failed")
        self.assertIn("核对", job["error"])
        events = self.c.get("/api/audit?study=GCP-2026-001").json()["events"]
        self.assertTrue(any(e["action"] == "AI 草拟未通过核对" for e in events))
        self.assertTrue(any(e["action"] == "读取源记录（只读）" and e["actor_type"] == "ai_service" for e in events))

    def test_b_query_reply_flow(self):
        self.as_user("u-wang-crc")
        tasks = self.c.get("/api/inbox").json()["tasks"]
        t = next(t for t in tasks if t["key"] == "query:Q-2026-118")
        self.assertEqual(t["op"]["op"], "draft_reply")

        self.fake.synth = [dict(GOOD_118)]
        job = self.draft("Q-2026-118")
        self.assertEqual(job["status"], "done", job)
        self.assertTrue(all(st["status"] == "done" for st in job["steps"]))
        pid = job["result"]["proposal_id"]

        p = self.c.get(f"/api/proposals/{pid}").json()
        self.assertEqual(p["status"], "待审阅")
        self.assertTrue(p["can_act"])
        self.assertEqual(p["confidence"], "高")
        self.assertTrue(p["quotes"][0]["verified"])
        self.assertIn("病程记录", p["export_preview"])
        self.assertNotIn("[N#", p["export_preview"])
        self.assertEqual(self.c.post("/api/queries/Q-2026-118/draft").json()["proposal_id"], pid)  # no duplicate

        inbox_keys = [t["key"] for t in self.c.get("/api/inbox").json()["tasks"]]
        self.assertIn(f"proposal:{pid}", inbox_keys)
        self.assertNotIn("query:Q-2026-118", inbox_keys)

        self.as_user("u-zhao-dm")
        self.assertEqual(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True}).status_code, 403)
        self.assertFalse(self.c.get(f"/api/proposals/{pid}").json()["can_act"])

        self.as_user("u-wang-crc")
        r = self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept"})
        self.assertEqual(r.status_code, 409)                                   # signature meaning not acknowledged
        edited = GOOD_118["draft"].replace("数据与源文件一致。", "数据与源文件一致，无需修改。")
        r = self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "text": edited})
        self.assertEqual(r.status_code, 200, r.text)
        p = r.json()
        self.assertEqual(p["status"], "已核验")
        self.assertEqual(p["human_text"], edited)
        self.assertIn("无需修改", p["final"]["export_text"])
        actions = [e["action"] for e in p["history"]]
        for a in ("读取源记录（只读）", "AI 生成提案", "修改 AI 草稿", "批准：审阅并确认 Query 回复",
                  "写入 EDC：Query 回复", "回读核验通过"):
            self.assertIn(a, actions)
        signed = next(e for e in p["history"] if e["action"].startswith("批准"))
        self.assertTrue(signed["signature"]["content_hash"])
        self.assertEqual(signed["actor_type"], "human")

        q = next(x for x in self.c.get("/api/studies/GCP-2026-001/queries").json()["queries"] if x["code"] == "Q-2026-118")
        self.assertEqual(q["status"], "已回复")
        self.assertEqual(q["answer"], p["final"]["export_text"])
        self.assertEqual(self.c.post("/api/queries/Q-2026-118/draft").status_code, 409)
        self.assertEqual(self.c.post("/api/queries/Q-2026-118/close", json={}).status_code, 403)   # CRC cannot close

        self.as_user("u-zhao-dm")
        keys = [t["key"] for t in self.c.get("/api/inbox").json()["tasks"]]
        self.assertIn("query-close:Q-2026-118", keys)
        r = self.c.post("/api/queries/Q-2026-118/close", json={"note": "回复与源文件一致"})
        self.assertEqual(r.json()["status"], "已关闭")

    def test_c_reject_then_retry(self):
        self.as_user("u-li-pi")                                   # the PI may also answer queries
        self.fake.synth = [dict(GOOD_121)]
        pid = self.draft("Q-2026-121")["result"]["proposal_id"]
        self.assertEqual(self.c.post(f"/api/proposals/{pid}/act", json={"op": "reject"}).status_code, 409)
        r = self.c.post(f"/api/proposals/{pid}/act", json={"op": "reject", "reason": "需先与受试者核实起始年份"})
        self.assertEqual(r.json()["status"], "已拒绝")
        self.assertEqual(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True}).status_code, 409)
        self.fake.synth = [dict(GOOD_121)]
        self.assertNotEqual(self.draft("Q-2026-121")["result"]["proposal_id"], pid)

    def test_d_expiry_escalates(self):
        self.as_user("u-wang-crc")
        open_props = self.c.get("/api/proposals?scope=open").json()["proposals"]
        pid = next(p["id"] for p in open_props if p["target"]["id"] == "Q-2026-121")
        with session_scope() as s:
            s.get(Proposal, pid).due_at = now_utc() - timedelta(hours=1)
        p = self.c.get(f"/api/proposals/{pid}").json()
        self.assertEqual(p["status"], "已过期")
        self.assertEqual(p["escalated_to"], "PI")
        keys = [t["key"] for t in self.c.get("/api/inbox").json()["tasks"]]
        self.assertIn("query:Q-2026-121", keys)                  # back on the list once the proposal lapsed

    def test_e_schema_is_stamped(self):
        self.assertIsNone(init_db())                             # same version: safe to reopen


class FakeQcLLM:
    """访视质控的假模型：病程抽取按病程编号返回候选；三段核验与综合返回不含数字的通用文本。"""
    default_model = "fake-qc"

    def __init__(self):
        self.fail = False
        self.calls = []

    def _maybe_fail(self):
        if self.fail:
            from app.agent.llm_base import LLMFailure
            raise LLMFailure("TIMEOUT", "fake timeout")

    def complete(self, messages, **kw):
        self._maybe_fail()
        self.calls.append(kw.get("purpose", ""))
        return "已核对源记录，发现成立。"

    def complete_json(self, messages, **kw):
        self._maybe_fail()
        purpose = kw.get("purpose", "")
        self.calls.append(purpose)
        text = messages[-1]["content"]
        if purpose == "ae_extract":
            cands = []
            if "N#5512" in text:
                cands.append({"term": "头痛", "source": "N#5512", "quote": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。", "covered_by": ""})
            if "N#5490" in text:
                cands.append({"term": "食欲差", "source": "N#5490", "quote": "受试者诉近一周食欲差，进食量较前减少约一半。",
                              "covered_by": "A#AE-004"})
            return {"candidates": cands}
        return {"explanation": "规则发现与源记录一致。", "confidence": "高", "suggested_action": "审阅后提交 DM / CRA 发出",
                "required_roles": ["CRC", "DM"], "draft": "经核查，上述问题与源记录一致，请研究中心核实并在 eCRF 中补充记录。"}

    def close(self):
        pass


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestWorkflowQc(unittest.TestCase):
    """第 4 步：访视后质控 → 提案（CRC 审阅 → DM 签发）→ 写入 EDC 新 Query → CRC 可草拟回复；去重、熔断、模型失败回退。"""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeQcLLM()
        llm_service.factory = lambda: cls.fake
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def as_user(self, uid):
        self.assertEqual(self.c.post("/api/session", json={"user_id": uid}).status_code, 200)

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def visit_id(self, subject, seq):
        rows = self.ok(self.c.get("/api/studies/GCP-2026-001/visits"))["visits"]
        return next(v["id"] for v in rows if v["subject"] == subject and v["seq"] == seq)

    def run_qc(self, vid):
        r = self.ok(self.c.post(f"/api/visits/{vid}/qc"))
        job = self.ok(self.c.get(f"/api/jobs/{r['job']}"))
        self.assertEqual(job["status"], "done", job)
        return job

    def test_a_s007_visit3_to_query(self):
        self.as_user("u-wang-crc")
        listing = self.ok(self.c.get("/api/studies/GCP-2026-001/visits"))
        self.assertGreaterEqual(listing["pending"], 1)
        keys = {t["key"]: t for t in self.ok(self.c.get("/api/inbox"))["tasks"]}
        self.assertEqual(keys["qc:GCP-2026-001"]["op"]["op"], "run_qc_batch")
        self.assertEqual(keys["qc:GCP-2026-001"]["category"], "quality")

        vid = self.visit_id("S007", 3)
        job = self.run_qc(vid)
        self.assertEqual(len(job["result"]["proposals"]), 4)
        d = self.ok(self.c.get(f"/api/visits/{vid}"))
        rules = {f["rule"]: f for f in d["qc"]["findings"]}
        self.assertEqual(set(rules), {"R-011", "R-012", "R-013", "R-015"})
        self.assertTrue(all(f["outcome"] == "proposal" for f in rules.values()))
        self.assertEqual([c["term"] for c in d["qc"]["candidates"]], ["头痛"])
        self.assertTrue(d["qc"]["candidates"][0]["quote"]["verified"])
        self.assertEqual([n["ref"] for n in d["notes"]], ["N#5512"])           # the pneumonia admission is outside the window
        events = [e["action"] for e in self.ok(self.c.get("/api/audit?study=GCP-2026-001"))["events"]]
        self.assertIn("读取访视数据（只读）", events)
        self.assertIn("访视后质控完成", events)

        pid = rules["R-012"]["proposal_id"]
        p = self.ok(self.c.get(f"/api/proposals/{pid}"))
        self.assertEqual(p["action_key"], "query.send")
        self.assertIn("2.3×ULN", p["conclusion"])
        self.assertEqual(p["status"], "待审阅")
        self.assertTrue(p["can_act"])
        self.assertEqual(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept"}).status_code, 409)
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True}))
        self.assertEqual(p["status"], "待签署")
        self.assertFalse(p["can_act"])                                            # CRC cannot send queries

        self.as_user("u-zhao-dm")
        self.assertIn(f"proposal:{pid}", [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]])
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True}))
        self.assertEqual(p["status"], "已核验", p)
        code = p["final"]["query_code"]
        self.assertTrue(code.startswith("Q-"))
        self.assertNotIn("[", p["final"]["export_text"])                         # refs turned into source names
        self.assertIn("写入 EDC：发出 Query", [e["action"] for e in p["history"]])
        q = next(x for x in self.ok(self.c.get("/api/studies/GCP-2026-001/queries"))["queries"] if x["code"] == code)
        self.assertEqual((q["status"], q["opened_by"], q["subject"]), ("待回复", "赵DM", "S007"))

        self.as_user("u-wang-crc")                                                # the loop closes: AI can draft the reply
        task = next(t for t in self.ok(self.c.get("/api/inbox"))["tasks"] if t["key"] == f"query:{code}")
        self.assertEqual(task["op"]["op"], "draft_reply")

        # a rejected finding counts against its rule; re-running does not duplicate open proposals
        p13 = rules["R-013"]["proposal_id"]
        self.assertEqual(self.ok(self.c.post(f"/api/proposals/{p13}/act", json={"op": "reject", "reason": "AST 轻度升高，研究者已口头判定，待补录"}))["status"], "已拒绝")
        self.fake.fail = True                                                     # model down: findings still stand
        try:
            self.run_qc(vid)
        finally:
            self.fake.fail = False
        d = self.ok(self.c.get(f"/api/visits/{vid}"))
        again = {f["rule"]: f for f in d["qc"]["findings"]}
        self.assertEqual(again["R-011"]["outcome"], "hint")
        self.assertIn("进行中的提案", again["R-011"]["reason"])
        self.assertEqual(again["R-012"]["outcome"], "hint")                        # the query mentions ALT now
        self.assertIn(code, again["R-012"]["reason"])
        self.assertEqual(again["R-013"]["outcome"], "proposal")
        self.assertNotIn("R-015", again)                                           # extraction failed this time
        self.assertTrue(d["qc"]["error"])
        p = self.ok(self.c.get(f"/api/proposals/{again['R-013']['proposal_id']}"))
        self.assertEqual(p["confidence"], "低")
        self.assertTrue(any("模型解释未完成" in x for x in p["problem_list"]))
        self.assertIn("AST", p["ai_text"])                                         # rule template draft

    def test_b_breaker_and_reset(self):
        from app.models import RuleState, Study
        with session_scope() as s:
            sid = s.query(Study).filter_by(code="GCP-2026-001").one().id
            row = s.query(RuleState).filter_by(study_id=sid, rule="R-013").one_or_none()
            if row is None:
                row = RuleState(study_id=sid, rule="R-013")
                s.add(row)
            row.rejects, row.tripped = 3, True
        self.as_user("u-wang-crc")
        vid = self.visit_id("S005", 2)
        self.run_qc(vid)
        d = self.ok(self.c.get(f"/api/visits/{vid}"))
        f13 = next(f for f in d["qc"]["findings"] if f["rule"] == "R-013")
        self.assertEqual(f13["outcome"], "hint")
        self.assertIn("暂停自动生成提案", f13["reason"])
        self.assertNotIn("R-015", [f["rule"] for f in d["qc"]["findings"]])     # 食欲差 is covered by AE-004
        self.assertEqual(self.c.post("/api/rules/GCP-2026-001/R-013/reset").status_code, 403)
        self.as_user("u-zhang-office")
        st = self.ok(self.c.get("/api/settings"))
        self.assertIn("R-013", [b["rule"] for b in st["breakers"] if b["tripped"]])
        self.ok(self.c.post("/api/rules/GCP-2026-001/R-013/reset"))
        self.assertNotIn("R-013", [b["rule"] for b in self.ok(self.c.get("/api/settings"))["breakers"]])

    def test_c_batch_and_roles(self):
        self.as_user("u-li-pi")
        self.assertEqual(self.c.post("/api/studies/GCP-2026-001/qc").status_code, 403)
        self.as_user("u-zhou-cra")
        r = self.c.post("/api/studies/GCP-2026-001/qc")
        if r.status_code == 200:
            job = self.ok(self.c.get(f"/api/jobs/{r.json()['job']}"))
            self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.c.post("/api/studies/GCP-2026-001/qc").status_code, 409)   # everything recent is checked
        self.assertNotIn("qc:GCP-2026-001", [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]])
        self.as_user("u-wu-pharm")                                         # on the team, but QC is not a pharmacist's task
        vid = self.visit_id("S007", 3)
        self.assertEqual(self.c.get(f"/api/visits/{vid}").status_code, 200)
        self.assertEqual(self.c.post(f"/api/visits/{vid}/qc").status_code, 403)
        self.as_user("u-zhang-office")                                     # sees all studies, still not a QC role
        self.assertEqual(self.c.post(f"/api/visits/{vid}/qc").status_code, 403)


class FakeChecklist:
    """伦理要点预检的假模型：v1.0 知情同意书返回两项不充分，v1.1 全部充分；原文都能逐字核对。"""
    default_model = "fake-checklist"
    V10 = {"E1": ("不充分", "只写了适当的交通补贴，未写标准", "参加研究期间将给予适当的交通补贴。"),
           "E2": ("充分", "列出了已知不良反应与处理", "研究医生会密切监测，出现不良反应时将及时处理，必要时调整剂量或停止治疗。"),
           "E3": ("不充分", "受益表述绝对化", "参加本研究后，GT-417 联合治疗有望显著延长您的生存期，并有效控制肿瘤进展。"),
           "E4": ("充分", "说明了自愿与退出", "参加本研究完全出于自愿。"),
           "E5": ("充分", "说明了样本用途与保存", "采集的血液样本仅用于本研究方案规定的检测"),
           "E6": ("充分", "说明了损害处理与保险", "申办方已为本研究购买临床试验责任保险。"),
           "E7": ("充分", "给出了联系方式", "请联系研究医生李卫东，电话 000-0000 0001"),
           "E8": ("充分", "说明了替代治疗", "可以选择目前已上市的二线治疗药物或最佳支持治疗")}
    V11 = dict(V10, E1=("充分", "写明了每次访视补贴 200 元", "每完成一次方案规定的访视，给予交通补贴 200 元，于当次访视结束后发放；"),
               E3=("充分", "受益表述客观", "您可能从治疗中获益，也可能无法从本研究中直接获益。"))

    def __init__(self):
        self.calls = 0
        self.fail = False

    SCHEDULE = [   # 访视计划：方案第 7 节的表格行（原文逐字），最后一行是编造的原句，应被拒绝
        {"label": "筛选期", "day": -28, "before": 0, "after": 0, "every": 0, "quote": "筛选期\nD-28 ~ D-1"},
        {"label": "C1D1", "day": 1, "before": 0, "after": 0, "every": 0, "quote": "C1D1\n第 1 天"},
        {"label": "C1D8", "day": 8, "before": 1, "after": 1, "every": 0, "quote": "C1D8\n第 8 天\n±1 天"},
        {"label": "C2D1 起每周期 D1", "day": 22, "before": 3, "after": 3, "every": 21, "quote": "C2D1 起每周期 D1\n每 21 天\n±3 天"},
        {"label": "影像评估", "day": 43, "before": 7, "after": 7, "every": 42, "quote": "影像评估\n每 6 周\n±7 天"},
        {"label": "随访", "day": 200, "before": 0, "after": 0, "every": 0, "quote": "治疗结束后每 3 个月电话随访"}]

    def complete_json(self, messages, **kw):
        from app.agent.llm_base import LLMFailure
        self.calls += 1
        if self.fail:
            raise LLMFailure("TIMEOUT", "fake timeout")
        if "整理访视计划" in messages[0]["content"]:
            return {"rows": [dict(r) for r in self.SCHEDULE]}
        table = self.V11 if "知情同意书 v1.1" in messages[-1]["content"] else self.V10
        return {"items": [{"id": k, "verdict": v[0], "note": v[1], "quote": v[2]} for k, v in table.items()],
                "summary": "补偿标准与受益表述需补正。" if table is self.V10 else "各要点均已覆盖。"}

    def close(self):
        pass


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestWorkflowStartup(unittest.TestCase):
    """第 3 步：立项申请 → AI 预审 → 机构办受理 → 补正 → 复审 → 科学性审查 / 伦理 / 合同 / 人遗 → 启动会 → 实施中。"""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeChecklist()
        llm_service.factory = lambda: cls.fake
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def as_user(self, uid):
        self.assertEqual(self.c.post("/api/session", json={"user_id": uid}).status_code, 200)

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def study(self, code):
        return self.ok(self.c.get(f"/api/studies/{code}"))

    def act(self, code, key, **body):
        return self.c.post(f"/api/studies/{code}/startup/{key}", json=body)

    def load_case(self):
        r = self.ok(self.c.post("/api/cases/gt417/load"))
        return r

    def apply_from_case(self, drop=(), **over):
        r = self.load_case()
        body = dict(r["application"]) | {"case": "gt417", "team": [{"user": m["user"], "role": m["role"]} for m in r["team"]],
                                         "files": [{"upload_id": u["id"], "kind": u["kind"], "version": u["version"],
                                                    "status": u.get("status")} for u in r["uploads"] if u["kind"] not in drop]}
        body.update(over)
        return self.ok(self.c.post("/api/studies/apply", json=body)), r

    def supplement(self, code, key, **extra):
        up = self.ok(self.c.post(f"/api/cases/gt417/files/{key}?study={code}"))
        return self.ok(self.c.post(f"/api/studies/{code}/materials",
                                   json={"upload_id": up["id"], "kind": up["kind"], "version": up["version"]} | extra))

    def test_a_full_startup(self):
        from app.timeutil import today_cn
        year = today_cn().year
        self.as_user("u-wang-crc")
        self.assertTrue(self.ok(self.c.get("/api/me"))["can_apply"])
        self.assertEqual(self.ok(self.c.get("/api/cases"))["cases"][0]["key"], "gt417")

        r, case = self.apply_from_case()
        self.assertEqual(len(case["uploads"]), 9)
        proto = next(u for u in case["uploads"] if u["kind"] == "方案")
        self.assertEqual(proto["elements"]["target"]["value"], 24)
        self.assertTrue(all(u["ok"] for u in case["uploads"]))
        job = self.ok(self.c.get(f"/api/jobs/{r['job']}"))
        self.assertEqual(job["status"], "done", job)
        app_no, pid = r["study"], job["result"]["proposal_id"]
        self.assertTrue(app_no.startswith(f"SQ-{year}-"))
        d = self.study(app_no)
        self.assertEqual(d["study"]["stage"], "待受理")
        self.assertTrue(all(x["file_name"] for x in d["documents"]))
        f = d["startup_flow"]
        self.assertEqual(f["proposal"]["id"], pid)
        self.assertEqual(f["next_actions"], [])
        self.assertEqual({x["rule"] for x in f["findings"]}, {"R-S04", "R-S05", "R-S06", "R-S07", "R-S08"})
        eth = {it["id"]: it for it in f["prereview"]["ethics"]}
        self.assertEqual(eth["E1"]["status"], "不充分")
        self.assertTrue(eth["E3"]["quote"]["verified"])
        els = {e["kind"]: e for e in f["prereview"]["elements"]}
        self.assertEqual({x["key"]: x["by"] for x in els["方案"]["fields"]}, {"version": "规则", "protocol_no": "规则", "target": "规则"})
        self.assertEqual(self.fake.calls, 2)                          # rules found every element: ethics + visit schedule
        self.assertEqual(f["prereview"]["schedule"], {"rows": 5, "visits": 9, "error": ""})
        self.assertEqual(len(f["schedule"]["draft"]["preview"]), 9)
        self.assertEqual(self.act(app_no, "sci.pass").status_code, 409)

        doc = next(x for x in d["documents"] if x["kind"] == "方案")
        raw = self.c.get(f"/api/documents/{doc['id']}/file")
        self.assertEqual(raw.status_code, 200)
        self.assertEqual(raw.content[:2], b"PK")                       # the original .docx
        self.as_user("u-zhou-cra")                                      # not on the team
        self.assertEqual(self.c.get(f"/api/studies/{app_no}").status_code, 404)
        self.assertEqual(self.c.get(f"/api/documents/{doc['id']}/file").status_code, 404)

        self.as_user("u-zhang-office")
        keys = [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]]
        self.assertIn(f"proposal:{pid}", keys)
        p = self.ok(self.c.get(f"/api/proposals/{pid}"))
        self.assertEqual(p["action_key"], "study.create")
        self.assertEqual(p["confidence"], "高")
        self.assertEqual(p["extra"]["proposed_code"], f"GCP-{year}-003" if year == 2026 else f"GCP-{year}-001")
        self.assertIn("同意受理", p["ai_text"])
        self.assertTrue(all(q["verified"] for q in p["quotes"]))
        self.assertEqual(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept"}).status_code, 409)
        text = p["ai_text"] + "请于两周内完成补正。"
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "text": text}))
        self.assertEqual(p["status"], "已核验", p)
        code = p["final"]["study_code"]
        actions = [e["action"] for e in p["history"]]
        for a in ("读取申请材料（只读）", "AI 预审完成", "AI 生成提案", "修改 AI 草稿", "写入 CTMS：创建研究并受理立项", "回读核验通过"):
            self.assertIn(a, actions)
        d = self.study(app_no)                                       # the application number still resolves
        self.assertEqual((d["study"]["code"], d["study"]["stage"]), (code, "立项中"))
        self.assertIn("两周内", d["startup_flow"]["log"]["accepted"]["note"])

        self.as_user("u-wang-crc")
        f = self.study(code)["startup_flow"]
        self.assertTrue({a["key"]: a for a in f["next_actions"]}["materials.add"]["suggested"])
        self.assertEqual([x["key"] for x in f["supplements"]], ["subi-gcp", "icf-v1.1", "hgr"])
        keys = [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]]
        self.assertIn(f"startup:{code}:materials.add", keys)
        self.assertEqual(self.act(code, "sci.pass").status_code, 403)

        # a person corrects an element: the IB date (rule R-S07 then clears)
        ib = next(x for x in self.study(code)["documents"] if x["kind"] == "研究者手册")
        dd = self.ok(self.c.post(f"/api/documents/{ib['id']}/meta", json={"meta": {"version_date": "2026-09-01"}, "note": "申办方已提供新版日期"}))
        self.assertEqual({e["key"]: e["by"] for e in dd["elements"]}["version_date"], "人工")
        self.assertEqual(self.c.post(f"/api/documents/{ib['id']}/meta", json={"meta": {"version_date": "2026-09-01"}}).status_code, 422)

        for key in ("subi-gcp", "hgr", "icf-v1.1"):
            self.supplement(code, key)
        self.ok(self.c.post(f"/api/studies/{code}/materials", json={"params": {"target": 24}}))
        up = self.ok(self.c.post(f"/api/cases/gt417/files/hgr?study={code}"))      # same file again: a fresh upload is fine
        self.assertEqual(self.study(code)["startup_flow"]["supplements"], [])
        d = self.study(code)
        gates = {g["key"]: g for g in d["gates"]}
        self.assertTrue(gates["icf"].get("stale"))
        self.assertEqual(gates["qual"]["status"], "ok")
        self.assertEqual(d["study"]["target"], 24)
        self.assertEqual(d["study"]["current_icf"], None)                              # v1.1 is pending ethics approval
        icf11 = next(x for x in d["documents"] if x["kind"] == "知情同意书" and x["version"] == "v1.1")
        self.assertIn("200 元", self.ok(self.c.get(f"/api/documents/{icf11['id']}"))["content"])
        self.ok(self.c.post(f"/api/studies/{code}/materials", json={"upload_id": up["id"], "kind": "人遗材料"}))

        job = self.ok(self.c.get(f"/api/jobs/{self.ok(self.act(code, 'prereview.run'))['job']}"))
        self.assertEqual(job["status"], "done", job)
        d = self.study(code)
        self.assertEqual({g["key"]: g["status"] for g in d["gates"]}["icf"], "ok")
        self.assertEqual(d["startup_flow"]["prereview"]["icf_version"], "v1.1")
        self.assertEqual(d["startup_flow"]["findings"], [])                            # IB date corrected by a person

        self.as_user("u-zhang-office")
        keys = [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]]
        self.assertIn(f"startup:{code}:sci.pass", keys)
        self.ok(self.act(code, "sci.pass", note="学术委员会会议通过"))
        self.ok(self.act(code, "startup.approve"))
        self.assertEqual(self.act(code, "kickoff.done").status_code, 409)              # ethics, contract, hgr pending
        self.as_user("u-wang-crc")
        self.ok(self.act(code, "ethics.submit"))
        self.as_user("u-sun-ec")
        keys = [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]]
        self.assertIn(f"startup:{code}:ethics.record", keys)
        self.assertEqual(self.act(code, "ethics.record", decision="随便").status_code, 409)
        self.ok(self.act(code, "ethics.record", decision="同意", note="会议审查同意"))
        self.as_user("u-zhang-office")
        self.ok(self.act(code, "contract.sign"))
        self.ok(self.act(code, "hgr.file"))
        self.assertEqual(self.ok(self.act(code, "kickoff.done"))["stage"], "实施中")
        d = self.study(code)
        self.assertEqual((d["study"]["stage"], d["study"]["current_icf"]), ("实施中", "v1.1"))
        self.assertTrue(all(ln["status"] == "done" for ln in d["startup_flow"]["lines"]))
        events = [e["action"] for e in self.ok(self.c.get(f"/api/audit?study={code}"))["events"]]
        for a in ("提交立项申请", "补正材料", "修正立项参数", "修正文件要素", "启动推进：科学性审查通过（学术委员会会议通过）",
                  "启动推进：记录伦理审查意见：同意", "启动推进：启动会完成，研究进入实施"):
            self.assertIn(a, events)
        self.assertEqual(self.act(code, "sci.pass").status_code, 409)                  # nothing left once 实施中
        type(self).live_code = code

    def test_b_blocked_application_is_returned(self):
        self.as_user("u-li-pi")
        self.fake.fail = True                                                          # model down: rules still run
        try:
            r, _ = self.apply_from_case(drop=("方案",), sponsor_protocol_no="EF305-NSCLC-301")
            job = self.ok(self.c.get(f"/api/jobs/{r['job']}"))
        finally:
            self.fake.fail = False
        self.assertEqual(job["status"], "done", job)
        pid = job["result"]["proposal_id"]
        f = self.study(r["study"])["startup_flow"]
        self.assertIn("缺少方案", f["blockers"])
        self.assertIn("疑似重复立项", f["blockers"])
        self.assertTrue(f["prereview"]["ethics_error"])

        self.as_user("u-zhang-office")
        p = self.ok(self.c.get(f"/api/proposals/{pid}"))
        self.assertEqual(p["confidence"], "低")
        self.assertIn("暂不予受理", p["ai_text"])
        self.assertEqual(len(p["extra"]["blockers"]), 2)
        r2 = self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True})
        self.assertEqual(r2.status_code, 409)
        self.assertIn("阻断", r2.json()["detail"])
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "reject", "reason": "缺少方案，方案编号与 GCP-2026-002 重复"}))
        self.assertEqual(p["status"], "已拒绝")
        d = self.study(r["study"])
        self.assertEqual(d["study"]["stage"], "已退回")
        self.assertIn("重复", d["startup_flow"]["log"]["returned"]["reason"])

    def test_c_uploads_and_roles(self):
        import base64
        self.as_user("u-wang-crc")
        b64 = base64.b64encode("知情同意书（版本号 v2.0，依据临床试验方案 v2.0）\n参加本研究完全出于自愿。".encode("utf-8")).decode()
        up = self.ok(self.c.post("/api/uploads", json={"name": "ICF.txt", "data": b64}))
        self.assertEqual((up["kind"], up["version"]), ("知情同意书", "v2.0"))
        self.assertEqual(up["elements"]["refers_protocol"]["value"], "v2.0")
        self.assertEqual(self.c.post("/api/uploads", json={"name": "old.doc", "data": b64}).status_code, 422)
        self.as_user("u-zhao-dm")                                                   # uploads belong to the uploader
        self.assertEqual(self.c.post("/api/studies/apply", json={"files": [{"upload_id": up["id"], "kind": "知情同意书"}]}).status_code, 403)
        self.assertFalse(self.ok(self.c.get("/api/me"))["can_apply"])
        self.assertEqual(self.c.get("/api/documents/999999").status_code, 404)
        self.as_user("u-li-pi")
        self.assertEqual(self.c.post("/api/studies/apply", json={"files": [{"upload_id": up["id"], "kind": "知情同意书"}]}).status_code, 404)
        self.as_user("u-zhou-cra")                                        # CRA is not on the GCP-2026-002 team
        self.assertEqual(self.c.post("/api/studies/GCP-2026-002/materials", json={"params": {"target": 31}}).status_code, 404)
        self.as_user("u-sun-ec")
        self.assertEqual(self.c.post("/api/studies/GCP-2026-002/startup/contract.sign", json={}).status_code, 403)
        self.assertEqual(self.c.post("/api/cases/nope/load").status_code, 404)

    def test_d_trial_entry(self):
        """3.2：自建研究进入实施后——确认 AI 整理的访视计划 → 登记受试者 → 手工录入访视、检验、病程、用药、AE → SAE 空白模板。"""
        code = getattr(type(self), "live_code", None)
        if not code:
            self.skipTest("需要 test_a 建立的研究")
        from datetime import timedelta
        from app.timeutil import today_cn
        today = today_cn()

        def d(n):
            return (today - timedelta(days=n)).isoformat()
        self.as_user("u-wang-crc")
        v = self.ok(self.c.get(f"/api/studies/{code}/visits"))
        sv = v["schedule"]
        self.assertTrue(sv["self_built"] and sv["can_confirm"] and sv["can_extract"])
        self.assertEqual([x["day"] for x in sv["draft"]["preview"]], [1, 8, 22, 43, 64, 85, 106, 127, 148])
        self.assertEqual(len(sv["draft"]["problems"]), 1)
        self.assertTrue(v["entry"]["can"])
        self.assertFalse(v["entry"]["has_schedule"])
        subj = {"sex": "男", "age": 58, "consented_on": d(20), "day1": d(14)}
        self.assertEqual(self.c.post(f"/api/studies/{code}/subjects", json=subj).status_code, 409)     # no schedule yet

        items = [{k: x[k] for k in ("label", "day", "before", "after")} for x in sv["draft"]["preview"]][:4]
        items[1]["after"] = 2                                                                 # a person edits the AI draft
        bad = {"items": [{"label": "A", "day": 1}, {"label": "B", "day": 1}]}
        self.assertEqual(self.c.post(f"/api/studies/{code}/schedule", json=bad).status_code, 422)
        self.as_user("u-sun-ec")                                                               # sees every study, cannot confirm
        self.assertEqual(self.c.post(f"/api/studies/{code}/schedule", json={"items": items}).status_code, 403)
        self.as_user("u-wang-crc")
        r = self.ok(self.c.post(f"/api/studies/{code}/schedule", json={"items": items, "note": "核对方案第 7 节"}))
        self.assertEqual([x["day"] for x in r["schedule"]], [1, 8, 22, 43])
        conf = self.ok(self.c.get(f"/api/studies/{code}/visits"))["schedule"]["confirmed"]
        self.assertTrue(conf["from_ai"] and conf["edited"])

        r = self.ok(self.c.post(f"/api/studies/{code}/subjects", json=subj))
        self.assertEqual((r["subject"], r["visits"]), ("S001", 4))
        sid = r["subject_id"]
        self.assertEqual(self.c.post(f"/api/studies/{code}/subjects", json=subj | {"code": "S001"}).status_code, 409)
        self.assertEqual(self.c.post(f"/api/studies/{code}/schedule", json={"items": items}).status_code, 409)
        self.assertEqual(self.c.post("/api/studies/GCP-2026-001/subjects", json=subj).status_code, 409)   # interface data
        visits = self.ok(self.c.get(f"/api/studies/{code}/visits"))["visits"]
        v2 = next(x for x in visits if x["subject"] == "S001" and x["seq"] == 2)
        self.assertEqual(v2["planned_on"], d(7))                                               # D8 = D1 + 7

        vd = self.ok(self.c.get(f"/api/visits/{v2['id']}"))
        self.assertTrue(vd["entry"]["can"])
        self.assertEqual(vd["subject_id"], sid)
        future = (today + timedelta(days=1)).isoformat()
        self.assertEqual(self.c.post(f"/api/visits/{v2['id']}/record", json={"actual_on": future}).status_code, 422)
        r = self.ok(self.c.post(f"/api/visits/{v2['id']}/record", json={
            "actual_on": d(7), "vitals": {"体重": "66.5", "收缩压": "", "舒张压": ""},
            "checks": [{"name": "心电图", "done_on": d(3), "result": "窦性心律"}]}))
        self.assertEqual(r["status"], "已完成")
        lab = self.ok(self.c.post(f"/api/visits/{v2['id']}/labs", json={
            "item": "alt", "value": "130", "unit": "U/L", "ref_low": "0", "ref_high": "40", "collected_on": d(7)}))
        self.assertTrue(lab["ref"].startswith("L#"))
        r = self.c.post(f"/api/visits/{v2['id']}/labs", json={"item": "AST", "value": "50", "collected_on": d(7),
                                                              "clinical_significance": "有临床意义"})
        self.assertEqual(r.status_code, 403)                                                   # CRC does not judge
        note = self.ok(self.c.post(f"/api/subjects/{sid}/notes", json={"written_on": d(6), "text": "患者诉乏力两天，休息后好转。"}))
        vd = self.ok(self.c.get(f"/api/visits/{v2['id']}"))
        self.assertIsNone(vd["ecrf"]["实验室"]["ALT"]["clinical_significance"])
        self.assertEqual(vd["ecrf"]["心电图"]["done_on"], d(3))
        self.assertEqual(vd["ecrf"]["生命体征"]["体重"], 66.5)
        self.assertEqual([n["ref"] for n in vd["notes"]], [note["ref"]])

        ex = self.ok(self.c.post(f"/api/subjects/{sid}/exposures", json={
            "drug": "GT-417 注射液", "dose": "3", "unit": "mg/kg", "route": "静脉输注", "given_on": d(14), "cycle": "C1D1"}))
        self.assertTrue(ex["ref"].startswith("R#EX-"))
        sae = {"term": "肺炎", "onset_on": d(2), "serious": True}
        self.assertEqual(self.c.post(f"/api/subjects/{sid}/aes", json=sae).status_code, 422)           # criteria required
        ae = self.ok(self.c.post(f"/api/subjects/{sid}/aes", json=sae | {"serious_criteria": "导致住院或延长住院"}))
        self.assertEqual(ae["code"], "SAE-001")
        self.assertEqual(self.ok(self.c.post(f"/api/subjects/{sid}/aes", json={"term": "乏力", "onset_on": d(6)}))["code"], "AE-001")
        self.assertEqual(self.c.post(f"/api/subjects/{sid}/unknown", json={}).status_code, 404)
        safety = self.ok(self.c.get(f"/api/studies/{code}/safety"))
        row = next(a for a in safety["aes"] if a["code"] == "SAE-001")
        self.assertTrue(row["can_draft"])
        self.assertEqual(row["clock"]["state"], "warn")                                       # about 24 h left

        calls = self.fake.calls
        r = self.ok(self.c.post(f"/api/aes/{row['id']}/sae-draft?blank=true"))
        job = self.ok(self.c.get(f"/api/jobs/{r['job']}"))
        self.assertEqual(job["status"], "done", job)
        self.assertEqual(self.fake.calls, calls)                                              # blank template: no model call
        p = self.ok(self.c.get(f"/api/proposals/{job['result']['proposal_id']}"))
        self.assertEqual((p["action_key"], p["ai_text"]), ("sae.report", ""))
        self.assertTrue(p["extra"]["blank"])
        self.assertTrue(p["extra"]["template_text"])
        self.assertIn(ex["ref"], [f.get("ref") for f in p["extra"]["facts"]])
        self.assertEqual(self.ok(self.c.post(f"/api/aes/{row['id']}/sae-draft"))["proposal_id"], p["id"])   # one open report
        events = [e["action"] for e in self.ok(self.c.get(f"/api/audit?study={code}"))["events"]]
        for a in ("确认访视计划", "登记受试者（手工录入）", "记录访视（手工录入）", "录入检验结果（手工录入）", "录入病程记录（手工录入）",
                  "录入研究用药（手工录入）", "记录严重不良事件（手工录入）", "AI 整理访视计划草稿"):
            self.assertIn(a, events)


class FakeSaeLLM:
    """SAE 叙述与稽查问答的假模型。叙述不写日期（种子日期按测试当天平移），数字都来自检验与用药记录。"""
    default_model = "fake-sae"

    def __init__(self):
        self.calls = []

    def complete_json(self, messages, **kw):
        self.calls.append(kw.get("purpose", ""))
        return {"narrative": "受试者 S007 末次给药 AB-101 注射液 10 mg/kg [R#EX-305]，随后出现肺炎 [A#SAE-001]，"
                             "因发热、咳嗽咳痰入院 [N#5530]，入院时白细胞计数 13.6 [L#2046]。",
                "quotes": [{"source": "N#5530", "text": "胸部 CT 示右下肺炎，予抗感染治疗。"}]}

    def stream(self, messages, **kw):
        import re
        self.calls.append(kw.get("purpose", ""))
        ids = re.findall(r"\[AUD#(\d+)\]", messages[-1]["content"])
        text = f"SAE-001 的报告由李PI 签署 [AUD#{ids[-1]}]，另有编造的引用 [AUD#999999]。"
        for i in range(0, len(text), 5):
            yield text[i:i + 5]

    def close(self):
        pass


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestWorkflowSae(unittest.TestCase):
    """第 5、6 步：SAE-001 → AI 草拟（事实预填 + 叙述核对）→ CRC 核对（不能填医学判断）→ PI 判断并签名 → 写入、回读；稽查问答。"""

    @classmethod
    def setUpClass(cls):
        cls.fake = FakeSaeLLM()
        llm_service.factory = lambda: cls.fake
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def as_user(self, uid):
        self.assertEqual(self.c.post("/api/session", json={"user_id": uid}).status_code, 200)

    def ok(self, r):
        self.assertEqual(r.status_code, 200, r.text)
        return r.json()

    def sae_row(self):
        return next(a for a in self.ok(self.c.get("/api/studies/GCP-2026-001/safety"))["aes"] if a["code"] == "SAE-001")

    def test_a_sae_report(self):
        self.as_user("u-wang-crc")
        row = self.sae_row()
        self.assertTrue(row["can_draft"])
        self.assertIsNone(row["severity"])
        t = next(t for t in self.ok(self.c.get("/api/inbox"))["tasks"] if t["key"] == "sae:GCP-2026-001:SAE-001")
        self.assertEqual(t["op"], {"op": "draft_sae", "label": "AI 草拟 SAE 报告", "target": row["id"]})
        self.as_user("u-wu-pharm")
        self.assertEqual(self.c.post(f"/api/aes/{row['id']}/sae-draft").status_code, 403)
        self.as_user("u-wang-crc")
        r = self.ok(self.c.post(f"/api/aes/{row['id']}/sae-draft"))
        job = self.ok(self.c.get(f"/api/jobs/{r['job']}"))
        self.assertEqual(job["status"], "done", job)
        pid = job["result"]["proposal_id"]
        p = self.ok(self.c.get(f"/api/proposals/{pid}"))
        self.assertEqual(p["status"], "待审阅")
        self.assertEqual(p["confidence"], "高", p["problem_list"])
        self.assertIn("[R#EX-305]", p["ai_text"])
        self.assertEqual(p["ai_fields"], {"report_type": "首次报告", "outcome": "未恢复"})
        self.assertFalse({"severity", "causality", "expectedness", "action_taken"} & set(p["fields"]))   # AI never prefills
        facts = {f["label"]: f for f in p["extra"]["facts"]}
        self.assertEqual(facts["末次给药（事件发生前）"]["ref"], "R#EX-305")
        self.assertEqual(facts["严重性标准"]["value"], "导致住院")
        self.assertTrue(p["quotes"] and all(q["verified"] for q in p["quotes"]))

        r = self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "fields": {"causality": "可能有关"}})
        self.assertEqual(r.status_code, 403)                                                   # CRC cannot judge
        text = p["ai_text"] + "目前仍在住院治疗中。"
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "text": text,
                                                                  "fields": {"outcome": "恢复中"}}))
        self.assertEqual(p["status"], "待签署")
        self.assertEqual(p["fields"]["outcome"], "恢复中")
        keys = [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]]
        self.assertNotIn("sae:GCP-2026-001:SAE-001", keys)                                     # the proposal carries it now

        self.as_user("u-li-pi")
        self.assertIn(f"proposal:{pid}", [t["key"] for t in self.ok(self.c.get("/api/inbox"))["tasks"]])
        r = self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "fields": {"severity": "3 级"}})
        self.assertEqual(r.status_code, 422)                                                   # all four judgements required
        judge = {"severity": "3 级", "causality": "可能有关", "expectedness": "非预期", "action_taken": "暂停用药"}
        p = self.ok(self.c.post(f"/api/proposals/{pid}/act", json={"op": "accept", "ack": True, "fields": judge}))
        self.assertEqual(p["status"], "已核验", p)
        self.assertEqual([v["kind"] for v in p["versions"]], ["review", "sign"])
        self.assertEqual(p["versions"][0]["by"], "王CRC")
        self.assertEqual(p["final"]["fields"], {"report_type": "首次报告", "outcome": "恢复中"} | judge)
        actions = [e["action"] for e in p["history"]]
        for a in ("读取 SAE 相关记录（只读）", "AI 生成提案", "修改 AI 草稿", "填写 / 修正报告字段",
                  "写入安全报告：SAE 报告已签署并提交", "回读核验通过"):
            self.assertIn(a, actions)
        self.assertEqual(len([e for e in p["history"] if e.get("signature")]), 2)
        self.assertTrue(p["extra"]["susar"])
        row = self.sae_row()
        self.assertEqual((row["status"], row["severity"], row["causality"]), ("已上报", "3 级", "可能有关"))
        self.assertEqual(row["report"]["signed_by"], "李卫东")
        self.assertIn(row["clock"]["state"], ("done", "late"))
        self.assertFalse(row["can_draft"])
        self.assertEqual(self.c.post(f"/api/aes/{row['id']}/sae-draft").status_code, 409)

    def test_b_audit_qa(self):
        import json
        self.as_user("u-zhang-office")
        r = self.c.get("/api/ask", params={"q": "SAE-001 的报告是谁签署的？", "study": "GCP-2026-001"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.headers.get("x-accel-buffering"), "no")
        blocks = [b for b in r.text.split("\n\n") if b.strip()]
        kinds = [b.split("\n")[0].replace("event: ", "") for b in blocks]
        self.assertEqual((kinds[0], kinds[-1]), ("meta", "done"), kinds)
        meta = json.loads(blocks[0].split("data: ", 1)[1])
        self.assertTrue(any("SAE 报告已签署" in e["action"] for e in meta["events"]))
        answer = "".join(json.loads(b.split("data: ", 1)[1])["text"] for b in blocks if b.startswith("event: delta"))
        self.assertIn("（无出处）", answer)                                                       # AUD#999999 was never retrieved
        self.assertNotIn("AUD#999999", answer)
        done = json.loads(blocks[-1].split("data: ", 1)[1])
        self.assertEqual(len(done["cited"]), 1)
        events = self.ok(self.c.get("/api/audit?study=GCP-2026-001"))["events"]
        self.assertEqual(events[0]["action"], "稽查问答")
        self.assertEqual(self.c.get("/api/ask", params={"q": ""}).status_code, 422)
        self.as_user("u-zhou-cra")
        self.assertEqual(self.c.get("/api/ask", params={"q": "谁改过", "study": "GCP-2025-017"}).status_code, 404)


@unittest.skipUnless(HAVE_DEPS, "需要先安装 requirements.txt 里的依赖")
class TestZDemoReset(unittest.TestCase):
    """第 7 步：一键重置演示数据（只有机构办；演示缓存保留）。最后运行：会清空前面测试留下的数据。"""

    @classmethod
    def setUpClass(cls):
        cls.ctx = TestClient(app)
        cls.c = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.ctx.__exit__(None, None, None)

    def test_reset_and_cache(self):
        from app.models import LlmCache, User
        from app.services import uploads

        with session_scope() as s:
            s.add(LlmCache(key="k" * 64, purpose="test", model="m", response="{}"))
            user = s.get(User, "u-wang-crc")
            original = uploads.path_of(uploads.save(s, user, "example.txt", b"sample").path)
            changed = uploads.path_of(uploads.save(s, user, "changed.txt", b"initial").path)
        changed.write_bytes(b"edited")
        unrelated = original.parent / "unrelated.txt"
        unrelated.write_bytes(b"unrelated")
        self.c.post("/api/session", json={"user_id": "u-wang-crc"})
        self.assertEqual(self.c.post("/api/settings/reset", json={"confirm": "重置"}).status_code, 403)
        self.c.post("/api/session", json={"user_id": "u-zhang-office"})
        self.assertEqual(self.c.post("/api/settings/reset", json={"confirm": "好"}).status_code, 422)
        r = self.c.post("/api/settings/reset", json={"confirm": "重置"})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertFalse(original.exists())
        self.assertEqual(changed.read_bytes(), b"edited")
        self.assertEqual(unrelated.read_bytes(), b"unrelated")
        self.assertEqual(r.json()["skipped_originals"], 1)
        self.assertEqual(r.json()["counts"]["studies"], 3)
        codes = [x["code"] for x in self.c.get("/api/studies").json()["studies"]]
        self.assertEqual(sorted(codes), ["GCP-2025-017", "GCP-2026-001", "GCP-2026-002"])
        events = self.c.get("/api/audit").json()["events"]
        self.assertEqual(events[0]["action"], "重置演示数据")
        self.assertFalse(any(e["action"] == "稽查问答" for e in events))
        d = self.c.get("/api/settings").json()
        self.assertEqual(d["cache"]["entries"], 1)                                             # the demo cache survives
        self.assertIsNone(init_db())  # schema stamp kept
        self.c.post("/api/session", json={"user_id": "u-wang-crc"})
        self.assertEqual(self.c.post("/api/settings/cache/clear").status_code, 403)
        self.c.post("/api/session", json={"user_id": "u-zhang-office"})
        self.assertEqual(self.c.post("/api/settings/cache/clear").json()["cleared"], 1)


if __name__ == "__main__":
    unittest.main()
