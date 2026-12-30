"""工作流纯逻辑测试：提案状态机、角色待办推导、原句核对与进度回调。不需要数据库和第三方库。"""
import threading
import unittest
from datetime import date, datetime, timedelta, timezone

from app.agent import steps
from app.workflow import inbox, machine
from app.workflow.machine import Stage, TransitionError

UTC = timezone.utc
NOW = datetime(2026, 11, 2, 6, 0, tzinfo=UTC)          # 14:00 Beijing
TODAY = date(2026, 11, 2)


class TestMachine(unittest.TestCase):
    QA = machine.PLAYBOOK["query.answer"].stages
    TWO = (Stage("review", ("CRC",), "CRC 审阅"), Stage("sign", ("PI",), "PI 签名", "我确认医学判断"))

    def test_modes(self):
        self.assertEqual(machine.initial_status("confirm", self.QA), "待审阅")
        self.assertEqual(machine.initial_status("confirm", self.TWO[1:]), "待签署")
        self.assertEqual(machine.initial_status("plan", self.QA), "草稿")
        with self.assertRaises(TransitionError):
            machine.initial_status("readonly", self.QA)

    def test_single_stage_with_signature(self):
        with self.assertRaises(TransitionError) as e:
            machine.decide("待审阅", self.QA, 0, "accept", "DM")
        self.assertEqual(e.exception.code, "forbidden")          # DM cannot answer a query
        with self.assertRaises(TransitionError) as e:
            machine.decide("待审阅", self.QA, 0, "accept", "CRC")
        self.assertEqual(e.exception.code, "ack_required")       # signature meaning must be acknowledged
        d = machine.decide("待审阅", self.QA, 0, "accept", "CRC", ack=True)
        self.assertTrue(d.execute)
        self.assertEqual(d.status, "已执行")
        self.assertTrue(d.signature_meaning)

    def test_two_stages(self):
        d = machine.decide("待审阅", self.TWO, 0, "accept", "CRC")
        self.assertEqual((d.status, d.stage_index, d.execute), ("待签署", 1, False))
        with self.assertRaises(TransitionError):
            machine.decide("待签署", self.TWO, 1, "accept", "CRC", ack=True)   # CRC cannot sign for the PI
        d = machine.decide("待签署", self.TWO, 1, "accept", "PI", ack=True)
        self.assertTrue(d.execute)

    def test_reject_needs_reason_and_closed_is_final(self):
        with self.assertRaises(TransitionError) as e:
            machine.decide("待审阅", self.QA, 0, "reject", "CRC")
        self.assertEqual(e.exception.code, "reason_required")
        self.assertEqual(machine.decide("待审阅", self.QA, 0, "reject", "CRC", reason="不准确").status, "已拒绝")
        for closed in ("已核验", "已拒绝", "已过期", "执行失败", "已执行"):
            with self.assertRaises(TransitionError):
                machine.decide(closed, self.QA, 0, "accept", "CRC", ack=True)

    def test_route_from_plan_mode(self):
        self.assertEqual(machine.decide("草稿", self.QA, 0, "route", "CRC").status, "待审阅")
        with self.assertRaises(TransitionError):
            machine.decide("草稿", self.QA, 0, "route", "CRC", mode="plan")

    def test_expiry_and_escalation(self):
        self.assertTrue(machine.is_expired("待审阅", NOW - timedelta(minutes=1), NOW))
        self.assertFalse(machine.is_expired("已核验", NOW - timedelta(days=1), NOW))
        self.assertEqual(machine.escalation_target(("CRC", "PI")), "PI")
        self.assertEqual(machine.escalation_target(("PI",)), "OFFICE")

    def test_ai_is_never_an_approver(self):
        for pb in machine.PLAYBOOK.values():
            for st in pb.stages:
                self.assertNotIn("AI", st.roles)
                self.assertTrue(st.roles)


def snapshot():
    return {
        "today": TODAY,
        "studies": [{"code": "GCP-2026-002", "short_title": "EF-305", "stage": "立项中",
                     "gates": [{"key": "qual", "label": "研究者资质", "status": "missing"},
                               {"key": "ethics", "label": "伦理批件", "status": "pending"},
                               {"key": "sci", "label": "科学性审查", "status": "ok"}],
                     "startup": {"days_left": 89, "target_weeks": 20},
                     "next_actions": [
                         {"key": "materials.add", "label": "补正 / 更新材料", "roles": ["CRC", "PI", "OFFICE"],
                          "inbox_roles": ["CRC", "PI"], "enabled": True, "suggested": True, "blocked_by": [],
                          "hint": "待补正 1 项：研究者资质"},
                         {"key": "sci.pass", "label": "记录科学性审查通过", "roles": ["OFFICE"], "enabled": False,
                          "suggested": False, "blocked_by": ["研究者资质"], "hint": ""},
                         {"key": "ethics.record", "label": "记录伦理审查意见", "roles": ["EC_SEC"], "enabled": True,
                          "suggested": True, "blocked_by": [], "hint": ""},
                         {"key": "contract.sign", "label": "记录合同签署", "roles": ["OFFICE"], "enabled": True,
                          "suggested": True, "blocked_by": [], "hint": ""}]}],
        "subjects": [{"study": "GCP-2026-001", "code": "S002", "status": "治疗中", "needs_reconsent": True},
                     {"study": "GCP-2026-001", "code": "S005", "status": "治疗中", "needs_reconsent": True}],
        "visits": [{"study": "GCP-2026-001", "subject": "S003", "name": "访视 4", "state": "窗口期内", "closes_in": 2,
                    "booked": False, "planned_on": date(2026, 11, 1)},
                   {"study": "GCP-2026-001", "subject": "S012", "name": "访视 3", "state": "窗口期内", "closes_in": 2,
                    "booked": True, "planned_on": TODAY},
                   {"study": "GCP-2026-001", "subject": "S002", "name": "访视 7", "state": "窗口期内", "closes_in": 6,
                    "booked": False, "planned_on": date(2026, 11, 1)}],
        "queries": [{"study": "GCP-2026-001", "code": "Q-2026-118", "subject": "S005", "status": "待回复",
                     "due_on": date(2026, 10, 30), "text": "体重相差 6 kg", "pending_proposal": None},
                    {"study": "GCP-2026-001", "code": "Q-2026-121", "subject": "S009", "status": "待回复",
                     "due_on": date(2026, 11, 6), "text": "缺起始日期", "pending_proposal": 7},
                    {"study": "GCP-2026-001", "code": "Q-2026-105", "subject": "S010", "status": "已回复",
                     "due_on": date(2026, 10, 28), "text": "AE 结束日期", "answer": "持续随访中"}],
        "aes": [{"study": "GCP-2026-001", "subject": "S007", "code": "SAE-001", "term": "肺炎", "serious": True,
                 "status": "待上报", "due_at": NOW + timedelta(hours=5, minutes=42)},
                {"study": "GCP-2026-001", "subject": "S007", "code": "AE-002", "term": "中性粒细胞降低",
                 "serious": False, "status": "记录中", "due_at": None}],
        "proposals": [{"id": 7, "study": "GCP-2026-001", "subject": "S009", "title": "Q-2026-121 回复草稿",
                       "status": "待审阅", "stage_roles": ["CRC", "PI", "SUBI"], "stage_label": "审阅并确认 Query 回复",
                       "due_at": NOW + timedelta(days=3), "tier": "draft", "confidence": "高"},
                      {"id": 8, "study": "GCP-2026-001", "subject": "S005", "title": "已完成的提案",
                       "status": "已核验", "stage_roles": ["CRC"], "stage_label": "x", "due_at": None, "tier": "draft"}],
    }


class TestInbox(unittest.TestCase):
    def kinds(self, role):
        return [t["kind"] for t in inbox.build_inbox(role, snapshot(), NOW)]

    def test_crc(self):
        tasks = inbox.build_inbox("CRC", snapshot(), NOW)
        keys = [t["key"] for t in tasks]
        self.assertEqual(tasks[0]["kind"], "sae")                       # most urgent first
        self.assertIn("5 小时 42 分", tasks[0]["due_label"])
        self.assertIn("proposal:7", keys)
        self.assertNotIn("query:Q-2026-121", keys)                       # covered by the pending proposal
        q118 = next(t for t in tasks if t["key"] == "query:Q-2026-118")
        self.assertEqual(q118["op"]["op"], "draft_reply")
        self.assertEqual(q118["due_label"], "逾期 3 天")
        self.assertTrue(q118["escalation"])
        visits = [t for t in tasks if t["kind"] == "visit"]
        self.assertEqual([t["subject"] for t in visits], ["S003"])        # booked and far-off windows are skipped
        self.assertIn("reconsent:GCP-2026-001", keys)
        self.assertNotIn("proposal:8", keys)
        self.assertIn("startup:GCP-2026-002:materials.add", keys)               # the applicant supplements materials
        self.assertEqual(q118["category"], "query")
        sm = inbox.summarize(tasks)
        cats = {c["key"]: c["count"] for c in sm["categories"]}
        self.assertEqual(cats["approve"], 1)
        self.assertEqual(sum(cats.values()), sm["total"])
        self.assertEqual(list(cats), [k for k in inbox.CATEGORIES if k in cats])     # fixed display order
        self.assertEqual(sm["studies"], ["GCP-2026-001", "GCP-2026-002"])

    def test_dm_closes_and_chases(self):
        tasks = inbox.build_inbox("DM", snapshot(), NOW)
        keys = {t["key"]: t for t in tasks}
        self.assertEqual(keys["query-close:Q-2026-105"]["op"]["op"], "close_query")
        self.assertIn("query-overdue:Q-2026-118", keys)
        self.assertNotIn("sae", [t["kind"] for t in tasks])
        self.assertNotIn("proposal", [t["kind"] for t in tasks])         # DM is not on the query.answer stage

    def test_office_and_ethics(self):
        office = inbox.build_inbox("OFFICE", snapshot(), NOW)
        st = [t for t in office if t["kind"] == "startup"]
        self.assertEqual([t["key"] for t in st], ["startup:GCP-2026-002:contract.sign"])   # disabled / not-mine skipped
        self.assertIn("记录合同签署", st[0]["title"])
        self.assertIn("89 天", st[0]["due_label"])
        self.assertEqual(st[0]["op"]["op"], "open_study")
        self.assertIn("sae", [t["kind"] for t in office])
        ec = [t for t in inbox.build_inbox("EC_SEC", snapshot(), NOW) if t["kind"] == "startup"]
        self.assertEqual([t["key"] for t in ec], ["startup:GCP-2026-002:ethics.record"])

    def test_pi_and_pharmacist(self):
        pi = self.kinds("PI")
        self.assertIn("sae", pi)
        self.assertIn("proposal", pi)
        self.assertEqual(self.kinds("PHARM"), [])

    def test_overdue_sae_escalates(self):
        snap = snapshot()
        snap["aes"][0]["due_at"] = NOW - timedelta(hours=1)
        t = inbox.build_inbox("CRC", snap, NOW)[0]
        self.assertIn("已超时", t["due_label"])
        self.assertTrue(t["escalation"])
        self.assertEqual(inbox.summarize([t])["escalated"], 1)


class QuoteLLM:
    default_model = "fake"

    def __init__(self, synth):
        self.synth = synth
        self.lock = threading.Lock()

    def complete(self, messages, **kw):
        return "依据 [N#5490]。"

    def complete_json(self, messages, **kw):
        with self.lock:
            return dict(self.synth)


class TestStepsQuotesAndProgress(unittest.TestCase):
    SOURCES = {"N#5490": "受试者诉近一周食欲差，进食量较前减少约一半。今日测体重 71 kg（上次访视 77 kg）。"}
    KW = dict(allowed_refs={"N#5490", "Q#Q-2026-118"}, trusted_numbers=[SOURCES["N#5490"]])

    def run_it(self, quote_text):
        events = []
        llm = QuoteLLM({"explanation": "病程记录体重 71 kg [N#5490]。", "confidence": "高",
                        "suggested_action": "确认回复", "required_roles": ["CRC"],
                        "draft": "经核实，访视 2 体重 71 kg 与源文件一致 [N#5490]。",
                        "quotes": [{"source": "N#5490", "text": quote_text}]})
        r = steps.run_review({"q": 1}, llm=llm, quote_sources=self.SOURCES, task_hint="draft 是 Query 回复",
                             on_progress=lambda k, s: events.append((k, s)), **self.KW)
        return r, events

    def test_verified_quote_keeps_confidence(self):
        r, events = self.run_it("今日测体重 71 kg（上次访视 77 kg）")
        self.assertTrue(r.quotes[0].verified)
        self.assertEqual(r.confidence, "高")
        self.assertIn(("synth", "done"), events)
        self.assertEqual({k for k, s in events if s == "done"}, {"evidence", "counter", "disposition", "synth"})

    def test_unverified_quote_lowers_confidence(self):
        r, _ = self.run_it("今日测体重 69 kg")
        self.assertFalse(r.quotes[0].verified)
        self.assertEqual(r.confidence, "中")
        self.assertTrue(any("原句" in p for p in r.problems))

    def test_export_text(self):
        out = steps.export_text("经核实体重 71 kg [N#5490][A#AE-004]，与源文件一致 [X#1]。",
                                {"N#5490": "病程记录 07-27", "A#AE-004": "AE 页 AE-004"})
        self.assertEqual(out, "经核实体重 71 kg（病程记录 07-27；AE 页 AE-004），与源文件一致 [X#1]。")


if __name__ == "__main__":
    unittest.main()
