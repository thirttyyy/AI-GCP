"""智能体内核的纯函数测试：不需要数据库、网络或第三方库。

运行：python -m unittest discover -s tests -v
"""
import threading
import unittest
from datetime import date

from app import roles
from app.agent import guards, quotes, steps, textutil
from app.agent.llm_base import LLMFailure, Usage, parse_json, prompt_hash


class TestText(unittest.TestCase):
    def test_numbers_skip_identifiers_and_partials(self):
        self.assertEqual(textutil.numbers_in("ALT 92 U/L，2.3×ULN，体重71kg，1,234"), {"92", "2.3", "71", "1234"})
        self.assertEqual(textutil.numbers_in("S007"), set())          # allMessAI would have found "07"
        self.assertEqual(textutil.numbers_in("评分 +18，−6"), {"18", "-6"})

    def test_quote_verbatim(self):
        note = "2026-10-27 查房：患者诉昨夜头痛，程度轻，未服药，今晨缓解。生命体征平稳。"
        self.assertTrue(textutil.quote_in_text("患者诉昨夜头痛，程度轻，未服药，今晨缓解。", note))
        self.assertTrue(textutil.quote_in_text("患者诉昨夜头痛, 程度轻", note))       # full/half-width comma
        self.assertFalse(textutil.quote_in_text("患者诉昨夜剧烈头痛", note))
        self.assertFalse(textutil.quote_in_text("头痛", note))                       # too short to prove anything


class TestRefs(unittest.TestCase):
    def test_clean_refs(self):
        out = guards.clean_refs("见 [L#2031] 与 [L#9999]，方案 [P#8.3]，链接 https://x.com/a", {"L#2031", "P#8.3"})
        self.assertIn("[L#2031]", out)
        self.assertIn("[P#8.3]", out)
        self.assertNotIn("[L#9999]", out)
        self.assertIn("（无出处）", out)
        self.assertIn("[未验证链接]", out)

    def test_ref_formats(self):
        text = "[V#S007-3] [N#5512] [AUD#77] [S#SOP-07] [Q#Q-2026-118]"
        self.assertEqual(guards.cited_refs(text), ["V#S007-3", "N#5512", "AUD#77", "S#SOP-07", "Q#Q-2026-118"])

    def test_flush_holds_partial_ref(self):
        part, rest = guards.flush_text("ALT 升高 [L#20", {"L#2031"})
        self.assertEqual(part, "ALT 升高 ")
        self.assertEqual(rest, "[L#20")
        part, rest = guards.flush_text("ALT 升高 [L#2031] 需判定", {"L#2031"})
        self.assertEqual(rest, "")


class TestNumbersAndDates(unittest.TestCase):
    def setUp(self):
        self.nums = guards.allowed_number_forms([92, 40, 2.3, "方案 §8.3：ALT>2×ULN 须在 48h 内评估"])
        self.dates = guards.allowed_date_forms([date(2026, 10, 26), "访视计划日 2026-10-24"])

    def test_identifiers_are_not_numbers(self):
        text = "S007 访视 3（R-012@v1.0，方案 v2.1，Q-2026-118，D-28）"
        self.assertEqual(guards.unknown_numbers(text, self.nums), [])

    def test_unknown_numbers(self):
        self.assertEqual(guards.unknown_numbers("ALT 92 U/L，为 2.3×ULN（参考 <40），48h 内评估", self.nums), [])
        self.assertEqual(guards.unknown_numbers("ALT 95 U/L", self.nums), ["95"])
        self.assertEqual(guards.unknown_numbers("超窗 14 天", self.nums), ["14"])   # durations are data here

    def test_dates_are_checked(self):
        self.assertEqual(guards.unknown_dates("10-26 采血，计划 2026-10-24", self.dates), [])
        self.assertEqual(guards.unknown_dates("10月26日采血", self.dates), [])
        self.assertEqual(guards.unknown_dates("2026-10-27 发生", self.dates), ["2026-10-27"])
        self.assertEqual(guards.unknown_dates("3-5 天内复查", self.dates), [])          # a range, not a date
        # dates and clock times never count as numbers
        self.assertEqual(guards.unknown_numbers("2026-10-27 08:30 记录", self.nums), [])

    def test_problems_summary(self):
        p = guards.problems("ALT 95 U/L [L#1] 于 2026-10-27", {"L#2031"}, self.nums, self.dates)
        self.assertEqual(len(p), 3)


class TestQuotes(unittest.TestCase):
    SOURCES = {"N#5512": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。生命体征平稳。"}

    def test_verified(self):
        c = quotes.check_quote("患者诉昨夜头痛，程度轻", "[N#5512]", self.SOURCES)
        self.assertTrue(c.verified)
        self.assertEqual(c.label, "原句已逐字核对")

    def test_rejections_keep_reason(self):
        self.assertEqual(quotes.check_quote("患者诉昨夜剧烈头痛", "N#5512", self.SOURCES).reason, "not_found")
        self.assertEqual(quotes.check_quote("患者诉昨夜头痛，程度轻", "N#1", self.SOURCES).reason, "unknown_source")
        self.assertEqual(quotes.check_quote("头痛", "N#5512", self.SOURCES).reason, "too_short")
        long = "患者诉昨夜头痛。程度轻。未服药，今晨缓解。"
        self.assertEqual(quotes.check_quote(long, "N#5512", {"N#5512": long}).reason, "too_long")

    def test_list(self):
        out = quotes.check_quotes([{"ref": "N#5512", "text": "未服药，今晨缓解"}, "孤立文本"], self.SOURCES)
        self.assertEqual([c.verified for c in out], [True, False])
        self.assertFalse(quotes.all_verified(out))


class TestLLMBase(unittest.TestCase):
    def test_parse_json(self):
        self.assertEqual(parse_json('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(parse_json('说明如下 {"a": 2} 以上'), {"a": 2})
        with self.assertRaises(LLMFailure):
            parse_json("没有 JSON")

    def test_usage_and_hash(self):
        u = Usage()
        u.add("m", {"prompt_tokens": 3, "completion_tokens": 2})
        self.assertEqual(u.as_dict()["by_model"]["m"]["calls"], 1)
        self.assertEqual(len(prompt_hash([{"role": "user", "content": "x"}])), 16)


class FakeLLM:
    """按 purpose 返回预设回答；记录调用，便于断言排步。"""

    default_model = "fake-1"

    def __init__(self, synth: list[dict], step_text: str = "依据 [L#2031] 与 [P#8.3]。"):
        self.synth = list(synth)
        self.step_text = step_text
        self.calls: list[str] = []
        self._lock = threading.Lock()

    def complete(self, messages, **kw):
        with self._lock:
            self.calls.append(kw.get("purpose", ""))
        return self.step_text

    def complete_json(self, messages, **kw):
        with self._lock:
            self.calls.append(kw.get("purpose", ""))
            return self.synth.pop(0)


class TestSteps(unittest.TestCase):
    CTX = {"finding": "S007 访视 3：ALT 92 U/L（2.3×ULN），eCRF 临床意义字段为空",
           "records": {"L#2031": "ALT 92 U/L，参考 <40，2026-10-26 采集", "P#8.3": "ALT>2×ULN 须在 48h 内评估"}}
    KW = dict(allowed_refs={"L#2031", "P#8.3"}, trusted_numbers=[92, 40, 2.3, "48h"],
              trusted_dates=[date(2026, 10, 26)])

    def test_good_answer_passes(self):
        llm = FakeLLM([{"explanation": "LIS 记录 ALT 92 U/L [L#2031]，方案要求 48h 内评估 [P#8.3]。",
                        "confidence": "高", "suggested_action": "转研究者判定临床意义",
                        "required_roles": ["crc", "PI", "PI", "ROBOT"],
                        "draft": "请研究者判定 2026-10-26 ALT 92 U/L 的临床意义 [L#2031]。"}])
        r = steps.run_review(self.CTX, llm=llm, **self.KW)
        self.assertTrue(r.ok)
        self.assertEqual(r.required_roles, ["CRC", "PI"])
        self.assertEqual(r.confidence, "高")
        self.assertIn("[L#2031]", r.draft)
        self.assertEqual(sorted(llm.calls[:3]), ["finding_review:counter", "finding_review:disposition",
                                                 "finding_review:evidence"])
        self.assertEqual(llm.calls[3], "finding_review:synth")
        self.assertFalse(r.rewritten)

    def test_bad_numbers_trigger_one_rewrite_then_fallback(self):
        bad = {"explanation": "ALT 120 U/L [L#2031]", "confidence": "高", "suggested_action": "x",
               "required_roles": ["PI"], "draft": "2026-10-30 复查"}
        llm = FakeLLM([bad, dict(bad)])
        r = steps.run_review(self.CTX, llm=llm, **self.KW)
        self.assertTrue(r.rewritten)
        self.assertFalse(r.ok)                       # caller shows the rule-only conclusion
        self.assertEqual(r.draft, "")
        self.assertTrue(any("120" in p for p in r.problems))
        self.assertTrue(any("2026-10-30" in p for p in r.problems))
        self.assertEqual(llm.calls[-1], "finding_review:rewrite")

    def test_rewrite_fixes(self):
        llm = FakeLLM([{"explanation": "ALT 120 [L#9]", "confidence": "?"},
                       {"explanation": "ALT 92 U/L [L#2031]", "confidence": "?"}])
        r = steps.run_review(self.CTX, llm=llm, **self.KW)
        self.assertTrue(r.ok)
        self.assertEqual(r.confidence, "低")         # invalid confidence falls back to 低

    def test_unverified_step_lowers_confidence(self):
        llm = FakeLLM([{"explanation": "ALT 92 U/L [L#2031]", "confidence": "高"}], step_text="ALT 150 U/L")
        r = steps.run_review(self.CTX, llm=llm, **self.KW)
        self.assertTrue(all(v.endswith(steps.UNVERIFIED_SUFFIX) for v in r.checks.values()))
        self.assertEqual(r.confidence, "中")


class TestRoles(unittest.TestCase):
    def test_ai_never_holds_human_only_actions(self):
        for a in roles.ACTIONS:
            self.assertIn(a.tier, roles.TIERS)
            self.assertIn(a.ai, roles.AI_MODES)
            self.assertTrue(set(a.roles) <= roles.ROLE_CODES, a.key)
            if a.tier == "submit":
                self.assertEqual(a.ai, "never", a.key)      # external / irreversible actions stay human

    def test_stages_are_contiguous(self):
        seen, last = [], None
        for a in roles.ACTIONS:
            if a.stage != last:
                self.assertNotIn(a.stage, seen, f"环节「{a.stage}」被拆成了两段")
                seen.append(a.stage)
                last = a.stage

    def test_key_boundaries(self):
        self.assertTrue(roles.can("PI", "sae.sign"))
        self.assertFalse(roles.can("CRC", "sae.sign"))
        self.assertFalse(roles.can("CRC", "enroll.confirm"))
        self.assertTrue(roles.can("OFFICE", "startup.approve"))
        self.assertTrue(roles.can("DM", "db.lock"))
        self.assertEqual(roles.ACTIONS_BY_KEY["lab.judge"].ai, "never")


if __name__ == "__main__":
    unittest.main()
