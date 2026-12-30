"""3.2 自助体验、第 5 步 SAE、第 6 步稽查问答、第 7 步演示缓存的纯逻辑测试（不需要数据库）。"""
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from app import files
from app.agent import app_draft, audit_qa, llm_cache, sae_draft, schedule_extract
from app.agent.llm_base import LLMFailure
from app.workflow import inbox, sae as wsae, schedule as sch

ROOT = Path(__file__).resolve().parent.parent
CASE = ROOT / "examples" / "cases" / "gt417" / "files"


def protocol_text() -> str:
    return files.extract("p.docx", (CASE / "GT417-HCC-201 临床试验方案 v1.0.docx").read_bytes()).text


SCHEDULE_ROWS = [
    {"label": "筛选期", "day": -28, "before": 0, "after": 0, "every": 0, "quote": "筛选期\nD-28 ~ D-1"},
    {"label": "C1D1", "day": 1, "before": 0, "after": 0, "every": 0, "quote": "C1D1\n第 1 天"},
    {"label": "C1D8", "day": 8, "before": 1, "after": 1, "every": 0, "quote": "C1D8\n第 8 天\n±1 天"},
    {"label": "C2D1 起每周期 D1", "day": 22, "before": 3, "after": 3, "every": 21, "quote": "C2D1 起每周期 D1\n每 21 天\n±3 天"},
    {"label": "影像评估", "day": 43, "before": 7, "after": 7, "every": 42, "quote": "影像评估\n每 6 周\n±7 天"},
    {"label": "随访", "day": 200, "before": 0, "after": 0, "every": 0, "quote": "治疗结束后每 3 个月电话随访"},
]


class FakeJson:
    default_model = "fake"

    def __init__(self, *answers):
        self.answers = list(answers)
        self.calls = []

    def complete_json(self, messages, **kw):
        self.calls.append(kw.get("purpose", ""))
        return self.answers.pop(0)


class TestApplicationDraft(unittest.TestCase):
    def test_rules_take_everything_from_the_sample_protocol(self):
        got = app_draft.rule_draft(protocol_text())
        self.assertEqual({k: v["value"] for k, v in got.items()},
                         {"title": "GT-417 注射液联合 PD-1 抑制剂二线治疗晚期肝细胞癌的多中心、开放标签 II 期临床研究",
                          "sponsor": "示例肿瘤药业有限公司", "sponsor_protocol_no": "GT417-HCC-201", "protocol_version": "v1.0",
                          "target": 24, "phase": "II 期", "study_type": "药物"})
        self.assertTrue(all(v["by"] == "规则" and v["quote"] for v in got.values()))

    def test_model_only_for_missing_fields_and_quotes_are_checked(self):
        text = "某研究方案\n版本号：v2.0\n本研究拟用于治疗中重度斑块状银屑病。\n申办单位为示例生物科技股份有限公司。"
        llm = FakeJson({"fields": [
            {"key": "sponsor", "value": "示例生物科技股份有限公司", "quote": "申办单位为示例生物科技股份有限公司。"},
            {"key": "indication", "value": "中重度斑块状银屑病", "quote": "本研究拟用于治疗中重度斑块状银屑病。"},
            {"key": "title", "value": "编造的标题", "quote": "这句话不在正文里，模型编的"},
            {"key": "study_type", "value": "生物制品", "quote": "某研究方案"}]})
        r = app_draft.draft(text, llm=llm, doc_ref="D#1")
        f = r["fields"]
        self.assertEqual(f["protocol_version"]["by"], "规则")
        self.assertEqual((f["sponsor"]["value"], f["sponsor"]["by"]), ("示例生物科技股份有限公司", "模型"))
        self.assertEqual(f["indication"]["value"], "中重度斑块状银屑病")
        self.assertNotIn("title", f)                                  # quote not found in the text
        self.assertNotIn("study_type", f)                             # not one of 药物 / 器械
        self.assertEqual(len(r["problems"]), 2)
        self.assertNotIn("protocol_version", r["asked"])

    def test_phase_normalisation(self):
        for raw, want in (("Ⅱ期", "II 期"), ("2 期", "II 期"), ("I/II期", "I/II 期"), ("Ⅲ 期", "III 期"), ("一期", "I 期")):
            self.assertEqual(app_draft.norm_phase(raw), want)


class TestSchedule(unittest.TestCase):
    def test_extract_verify_and_expand(self):
        r = schedule_extract.run(FakeJson({"rows": SCHEDULE_ROWS}), text=protocol_text(), doc_ref="D#9")
        self.assertEqual([x["label"] for x in r["rows"]], ["筛选期", "C1D1", "C1D8", "C2D1 起每周期 D1", "影像评估"])
        self.assertEqual(len(r["problems"]), 1)                      # the invented follow-up row
        imaging = r["rows"][-1]
        self.assertFalse(imaging["numbers_ok"])                       # 6 周 → 42 天 is derived: flagged for the reviewer
        self.assertTrue(r["rows"][3]["numbers_ok"])                   # C2D1 day 22 follows from the 21-day cycle
        plan, notes = sch.expand(r["rows"])
        self.assertEqual([x["day"] for x in plan], [1, 8, 22, 43, 64, 85, 106, 127, 148])
        self.assertEqual(plan[3]["label"], "C3D1 · 影像评估")
        self.assertEqual((plan[3]["before"], plan[3]["after"]), (3, 3))   # merged visits keep the narrower window
        self.assertEqual([x["seq"] for x in plan], list(range(1, 10)))
        self.assertIn("筛选期", notes[0])

    def test_clean_schedule(self):
        ok, problems = sch.clean_schedule([{"label": "C1D8", "day": "8", "before": "1", "after": 1}, {"label": "C1D1", "day": 1}])
        self.assertEqual(problems, [])
        self.assertEqual([(x["seq"], x["day"]) for x in ok], [(1, 1), (2, 8)])
        self.assertIn("同一个方案日", "；".join(sch.clean_schedule([{"label": "A", "day": 1}, {"label": "B", "day": 1}])[1]))
        self.assertIn("时间窗", "；".join(sch.clean_schedule([{"label": "A", "day": 1, "before": 99}])[1]))
        self.assertIn("方案日应 ≥ 1", "；".join(sch.clean_schedule([{"label": "A", "day": 0}])[1]))
        self.assertEqual(sch.clean_schedule([])[1], ["访视计划为空"])

    def test_visits_and_status(self):
        plan = [{"seq": 1, "name": "访视 1", "day": 1, "before": 0, "after": 0}, {"seq": 2, "name": "访视 2", "day": 8, "before": 1, "after": 1}]
        vs = sch.make_visits(plan, date(2026, 11, 2), date(2026, 11, 3))
        self.assertEqual([v["planned_on"] for v in vs], [date(2026, 11, 2), date(2026, 11, 9)])
        self.assertEqual(sch.record_status(date(2026, 11, 9), 1, 1, date(2026, 11, 10)), "已完成")
        self.assertEqual(sch.record_status(date(2026, 11, 9), 1, 1, date(2026, 11, 12)), "超窗")


class TestSaeRules(unittest.TestCase):
    FULL = {"severity": "3 级", "causality": "可能有关", "expectedness": "非预期", "action_taken": "暂停用药"}

    def test_judgement_only_at_the_sign_stage(self):
        with self.assertRaises(wsae.FieldError) as e:
            wsae.validate("review", {"causality": "可能有关"})
        self.assertEqual(e.exception.code, "forbidden")
        self.assertEqual(wsae.validate("review", {"outcome": "恢复中", "severity": ""}), {"outcome": "恢复中"})
        with self.assertRaises(wsae.FieldError) as e:
            wsae.validate("sign", {"severity": "3 级"})
        self.assertEqual(e.exception.code, "required")
        self.assertEqual(wsae.validate("sign", self.FULL), self.FULL)
        with self.assertRaises(wsae.FieldError):
            wsae.validate("sign", self.FULL | {"severity": "很严重"})
        with self.assertRaises(wsae.FieldError):
            wsae.validate("review", {"anything": "x"})

    def test_susar_and_clock(self):
        self.assertTrue(wsae.susar_hint(self.FULL))
        self.assertFalse(wsae.susar_hint(self.FULL | {"expectedness": "预期"}))
        now = datetime(2026, 11, 3, 10, tzinfo=timezone.utc)
        self.assertEqual(wsae.clock(None, now + timedelta(hours=3), now)["state"], "danger")
        self.assertEqual(wsae.clock(None, now + timedelta(hours=10), now)["state"], "warn")
        self.assertEqual(wsae.clock(None, now - timedelta(hours=2), now)["state"], "overdue")
        self.assertEqual(wsae.clock(None, now, now, reported_at=now - timedelta(hours=1))["state"], "done")
        self.assertEqual(wsae.clock(None, None, now)["state"], "none")


class TestSaeNarrative(unittest.TestCase):
    RECORDS = {"A#SAE-001": "SAE-001 肺炎，发生 2026-10-30，严重性标准：导致住院",
               "N#5530": "2026-11-01 入院记录：患者因发热 2 天、咳嗽咳痰于 2026-11-01 入院，胸部 CT 示右下肺炎。",
               "R#EX-305": "2026-10-24 C1D15 AB-101 注射液 10 mg/kg 静脉输注"}

    def run_draft(self, *answers):
        llm = FakeJson(*answers)
        r = sae_draft.draft(llm, context={"资料": self.RECORDS}, allowed_refs=set(self.RECORDS),
                            trusted_numbers=list(self.RECORDS.values()) + [62], trusted_dates=list(self.RECORDS.values()),
                            quote_sources={"N#5530": self.RECORDS["N#5530"]})
        return r, llm

    def test_good_narrative_passes(self):
        good = {"narrative": "受试者 62 岁，2026-10-24 末次给药 AB-101 注射液 10 mg/kg [R#EX-305]。10-30 出现肺炎 [A#SAE-001]，"
                             "因发热 2 天于 2026-11-01 入院 [N#5530]。",
                "quotes": [{"source": "N#5530", "text": "胸部 CT 示右下肺炎。"}]}
        r, llm = self.run_draft(good)
        self.assertTrue(r.ok, r.problems)
        self.assertFalse(r.rewritten)
        self.assertTrue(r.quotes[0].verified)
        self.assertEqual(llm.calls, ["sae_narrative"])

    def test_judgement_or_invented_numbers_are_rewritten_then_dropped(self):
        bad1 = {"narrative": "肺炎 [A#SAE-001] 与研究药物可能有关。", "quotes": []}
        bad2 = {"narrative": "2026-10-28 出现发热 39.5 ℃ [A#SAE-001]。", "quotes": []}
        r, llm = self.run_draft(bad1, bad2)
        self.assertFalse(r.ok)
        self.assertTrue(r.rewritten)
        self.assertEqual(llm.calls, ["sae_narrative", "sae_narrative:rewrite"])
        self.assertTrue(any("资料中没有的" in p for p in r.problems))

    def test_rewrite_can_fix_it(self):
        bad = {"narrative": "非预期的肺炎 [A#SAE-001]。"}
        good = {"narrative": "2026-10-30 出现肺炎 [A#SAE-001]，2026-11-01 入院 [N#5530]。"}
        r, _ = self.run_draft(bad, good)
        self.assertTrue(r.ok)
        self.assertTrue(r.rewritten)


class TestAuditQa(unittest.TestCase):
    EVENTS = [
        {"id": 1, "ts": "2026-11-02T09:00:00+08:00", "actor_type": "system", "actor_name": "系统", "actor_role": "",
         "action": "导入演示种子数据", "target_type": "database", "target_id": "examples/seed", "study": None, "reason": ""},
        {"id": 2, "ts": "2026-11-03T10:00:00+08:00", "actor_type": "ai_service", "actor_name": "AI 服务账号", "actor_role": "",
         "action": "AI 生成提案", "target_type": "proposal", "target_id": "P-0007", "study": "GCP-2026-001",
         "new_value": {"action": "sae.report", "target": "12"}, "reason": "由 王CRC 发起"},
        {"id": 3, "ts": "2026-11-03T11:00:00+08:00", "actor_type": "human", "actor_name": "李PI", "actor_role": "PI",
         "action": "写入安全报告：SAE 报告已签署并提交", "target_type": "ae", "target_id": "A#SAE-001", "study": "GCP-2026-001",
         "new_value": {"severity": "3 级"}, "reason": "", "signature": True},
        {"id": 4, "ts": "2026-11-03T11:05:00+08:00", "actor_type": "human", "actor_name": "王CRC", "actor_role": "CRC",
         "action": "修改 AI 草稿", "target_type": "proposal", "target_id": "P-0003", "study": "GCP-2026-001", "reason": ""},
    ]

    def test_entities(self):
        ent = audit_qa.entities("s007 的 SAE-001 报告是谁签署的？李PI 改过吗", ["李PI", "王CRC"])
        self.assertEqual(ent["subject"], ["S007"])
        self.assertEqual(ent["ae"], ["SAE-001"])
        self.assertEqual(ent["person"], ["李PI"])
        self.assertIn("签名", ent["keyword"])

    def test_selection_prefers_matching_events(self):
        chosen, _ = audit_qa.select_events("SAE-001 的报告是谁签署的？", self.EVENTS, ["李PI", "王CRC"])
        self.assertEqual([e["id"] for e in chosen], [3])
        chosen, _ = audit_qa.select_events("王CRC 修改过什么", self.EVENTS, ["李PI", "王CRC"])
        self.assertEqual([e["id"] for e in chosen], [2, 4])             # what 王CRC did, and what was done at their request
        chosen, _ = audit_qa.select_events("最近发生了什么", self.EVENTS, [])
        self.assertEqual(len(chosen), 4)                              # nothing specific: most recent events

    def test_event_line_and_messages(self):
        line = audit_qa.event_line(self.EVENTS[2])
        self.assertTrue(line.startswith("[AUD#3]"))
        self.assertIn("李PI（PI）", line)
        self.assertIn("含电子签名", line)
        msgs = audit_qa.messages("谁签的", self.EVENTS[2:3], "研究 GCP-2026-001")
        self.assertIn("[AUD#3]", msgs[1]["content"])


class DictStore:
    def __init__(self):
        self.data, self.hits = {}, 0

    def get(self, key, **kw):
        if key in self.data:
            self.hits += 1
            return self.data[key]
        return None

    def put(self, key, text, **kw):
        self.data[key] = text


class Inner:
    default_model = "glm"

    def __init__(self):
        self.calls = 0

    def complete(self, messages, **kw):
        self.calls += 1
        return '{"ok": true}' if kw.get("json_mode") else "答案"

    def stream(self, messages, **kw):
        self.calls += 1
        yield from ("回", "答")


class Failing(Inner):
    def complete(self, messages, **kw):
        raise LLMFailure("TIMEOUT", "x")


class TestDemoCache(unittest.TestCase):
    MSG = [{"role": "user", "content": "你好"}]

    def test_replay_and_label(self):
        store, inner = DictStore(), Inner()
        a = llm_cache.CachedLLM(inner, store, delay=0)
        self.assertEqual(a.complete_json(self.MSG, purpose="x"), {"ok": True})
        self.assertEqual(a.default_model, "glm")
        b = llm_cache.CachedLLM(inner, store, delay=0)
        self.assertEqual(b.complete_json(self.MSG, purpose="x"), {"ok": True})
        self.assertEqual(inner.calls, 1)
        self.assertEqual(b.default_model, "glm（演示缓存）")
        self.assertEqual(b.complete(self.MSG), "答案")              # text and JSON answers are different keys
        self.assertEqual(inner.calls, 2)
        self.assertEqual(b.default_model, "glm")                      # a real call happened in this client

    def test_stream_and_failures_are_not_cached(self):
        store, inner = DictStore(), Inner()
        self.assertEqual("".join(llm_cache.CachedLLM(inner, store, delay=0).stream(self.MSG)), "回答")
        self.assertEqual("".join(llm_cache.CachedLLM(inner, store, delay=0).stream(self.MSG)), "回答")
        self.assertEqual(inner.calls, 1)
        f = llm_cache.CachedLLM(Failing(), DictStore(), delay=0)
        with self.assertRaises(LLMFailure):
            f.complete(self.MSG)
        self.assertEqual(f.store.data, {})

    def test_key_depends_on_model_and_prompt(self):
        k = llm_cache.cache_key
        self.assertNotEqual(k("text", self.MSG, "a", True), k("text", self.MSG, "b", True))
        self.assertNotEqual(k("text", self.MSG, "a", True), k("text", [{"role": "user", "content": "你好！"}], "a", True))


class TestSaeInbox(unittest.TestCase):
    NOW = datetime(2026, 11, 3, 10, tzinfo=timezone.utc)

    def snap(self, pending=None):
        return {"today": date(2026, 11, 3), "studies": [], "subjects": [], "visits": [], "queries": [], "proposals": [], "qc": [],
                "aes": [{"id": 12, "study": "GCP-2026-001", "subject": "S007", "code": "SAE-001", "term": "肺炎", "serious": True,
                         "status": "待上报", "due_at": self.NOW + timedelta(hours=8), "pending_proposal": pending}]}

    def test_draft_button_then_hidden_while_in_review(self):
        t = inbox.build_inbox("CRC", self.snap(), self.NOW)[0]
        self.assertEqual(t["op"], {"op": "draft_sae", "label": "AI 草拟 SAE 报告", "target": 12})
        self.assertEqual(t["link"], "#study/GCP-2026-001/safety")
        self.assertEqual(inbox.build_inbox("CRC", self.snap(pending=5), self.NOW), [])
        office = inbox.build_inbox("OFFICE", self.snap(pending=5), self.NOW)[0]
        self.assertEqual(office["op"]["op"], "open_proposal")


if __name__ == "__main__":
    unittest.main()
