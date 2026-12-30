"""第 4 步纯逻辑：访视质控规则、AE 候选抽取与核对、熔断。只用标准库即可运行。"""
import unittest
from datetime import date, datetime, timezone

from app.agent.ae_extract import run_extract
from app.workflow import qc

NOW = datetime(2026, 11, 2, 9, 0, tzinfo=timezone.utc)
S007_V3 = {"subject": "S007", "seq": 3, "name": "访视 3", "day": 15, "planned_on": date(2026, 10, 24),
           "window": (date(2026, 10, 22), date(2026, 10, 26)), "actual_on": date(2026, 10, 24), "ref": "V#S007-3",
           "ecrf": {"ECG": {"done_on": "2026-10-28", "result": "窦性心律，未见明显异常"},
                    "实验室": {"ALT": {"value": 92, "unit": "U/L", "clinical_significance": None},
                              "AST": {"value": 45, "unit": "U/L", "clinical_significance": None}}}}
LABS = [{"ref": "L#2031", "item": "ALT", "value": 92, "unit": "U/L", "ref_low": 0, "ref_high": 40, "collected_on": date(2026, 10, 24)},
        {"ref": "L#2032", "item": "AST", "value": 45, "unit": "U/L", "ref_low": 0, "ref_high": 40, "collected_on": date(2026, 10, 24)},
        {"ref": "L#2033", "item": "中性粒细胞计数", "value": 2.1, "unit": "×10⁹/L", "ref_low": 2.0, "ref_high": 7.5,
         "collected_on": date(2026, 10, 24)}]
AES = [{"ref": "A#AE-002", "code": "AE-002", "term": "中性粒细胞计数降低"}, {"ref": "A#SAE-001", "code": "SAE-001", "term": "肺炎"}]
NOTE = "患者诉昨夜头痛，程度轻，未服药，今晨缓解。生命体征平稳，神志清，饮食睡眠可。"


class TestVisitRules(unittest.TestCase):
    def test_s007_visit3(self):
        found = {f["rule"]: f for f in qc.check_visit(S007_V3, LABS, [], NOW)}
        self.assertEqual(set(found), {"R-011", "R-012", "R-013"})
        self.assertIn("超出窗口（10-22 ~ 10-26）2 天", found["R-011"]["conclusion"])
        self.assertIn("晚于访视 4 天", found["R-011"]["conclusion"])
        self.assertIn("2.3×ULN", found["R-012"]["conclusion"])
        self.assertEqual(found["R-012"]["refs"], ["L#2031", "V#S007-3", "P#8.3"])
        self.assertEqual(found["R-013"]["object"], "AST")
        self.assertEqual(found["R-012"]["key"], "R-012:S007:3:ALT")
        self.assertEqual(found["R-012"]["rule_id"], "R-012@v1.0")

    def test_48_hours_and_judged_values(self):
        early = datetime(2026, 10, 25, 9, 0, tzinfo=timezone.utc)                   # 33 h after collection
        rules = [f["rule"] for f in qc.check_visit(S007_V3, LABS, [], early)]
        self.assertNotIn("R-012", rules)
        self.assertEqual(rules.count("R-013"), 2)                                    # ALT falls back to "abnormal, not judged"
        judged = dict(S007_V3, ecrf={"实验室": {"ALT": {"value": 92, "clinical_significance": "无临床意义"},
                                               "AST": {"value": 45, "clinical_significance": "无临床意义"}}})
        self.assertEqual(qc.check_visit(judged, LABS, [], NOW), [])

    def test_window_required_and_dedupe(self):
        v = dict(S007_V3, subject="S009", seq=4, name="访视 4", ref="V#S009-4", actual_on=date(2026, 10, 30), ecrf={})
        f = qc.check_visit(v, [], [], NOW)
        self.assertEqual([x["rule"] for x in f], ["R-010"])
        self.assertIn("4 天", f[0]["conclusion"])
        v1 = {"subject": "S009", "seq": 1, "name": "访视 1", "planned_on": date(2026, 9, 7), "ref": "V#S009-1",
              "window": (date(2026, 9, 7), date(2026, 9, 7)), "actual_on": date(2026, 9, 7),
              "ecrf": {"合并用药": [{"药名": "阿司匹林肠溶片", "剂量": "100 mg", "起始日期": None}]}}
        f = qc.check_visit(v1, [], [{"code": "Q-2026-121", "visit_seq": 1, "text": "合并用药“阿司匹林肠溶片”缺少起始日期"}], NOW)
        self.assertEqual(f[0]["rule"], "R-014")
        self.assertEqual(f[0]["covered_by"], "Q-2026-121")
        self.assertIn("「阿司匹林肠溶片」起始日期为空", f[0]["conclusion"])
        self.assertEqual(qc.check_visit(dict(v1, actual_on=None), [], [], NOW), [])  # not done yet

    def test_ae_findings(self):
        quote = {"text": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。", "verified": True}
        cands = [{"term": "头疼", "source": "N#5512", "quote": quote, "written_on": date(2026, 10, 25), "covered_by": ""},
                 {"term": "中性粒细胞计数降低", "source": "N#5512", "quote": quote, "covered_by": ""},
                 {"term": "乏力", "source": "N#5512", "quote": quote | {"verified": False}, "covered_by": ""},
                 {"term": "发热", "source": "N#5512", "quote": quote, "covered_by": "A#SAE-001"}]
        f = qc.ae_findings(S007_V3, cands, AES)
        self.assertEqual(len(f), 1)
        self.assertEqual(f[0]["object"], "头痛")                                      # synonym normalised
        self.assertIn("病程记录（10-25）提及「头痛」", f[0]["conclusion"])
        self.assertEqual(f[0]["refs"], ["N#5512", "V#S007-3", "P#9.1"])

    def test_breaker(self):
        st = None
        for _ in range(qc.BREAKER_LIMIT - 1):
            st = qc.after_decision(st, rejected=True)
        self.assertFalse(st["tripped"])
        st = qc.after_decision(st, rejected=True)
        self.assertTrue(st["tripped"])
        self.assertTrue(qc.tripped({"R-013": st}, "R-013"))
        self.assertEqual(qc.after_decision(st, rejected=False), {"rejects": 0, "tripped": False})

    def test_recent_unchecked(self):
        vs = [{"id": 1, "actual_on": date(2026, 10, 30)}, {"id": 2, "actual_on": date(2026, 10, 1)},
              {"id": 3, "actual_on": None}, {"id": 4, "actual_on": date(2026, 11, 1)}]
        self.assertEqual([v["id"] for v in qc.recent_unchecked(vs, {4}, date(2026, 11, 2))], [1])


class FakeLLM:
    def __init__(self, out):
        self.out = out

    def complete_json(self, messages, **kw):
        return self.out


class TestAeExtract(unittest.TestCase):
    NOTES = {"N#5512": {"text": NOTE, "written_on": date(2026, 10, 25), "kind": "病程记录"}}

    def test_verified_and_rejected(self):
        out = FakeLLM({"candidates": [
            {"term": "头痛", "source": "N#5512", "quote": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。", "covered_by": ""},
            {"term": "失眠", "source": "N#5512", "quote": "患者诉夜间失眠。", "covered_by": ""},              # invented
            {"term": "恶心", "source": "N#5512", "quote": "生命体征平稳，神志清，饮食睡眠可。", "covered_by": ""},  # not in quote
            {"term": "头痛", "source": "N#5512", "quote": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。"},                # duplicate
            {"term": "乏力", "source": "N#9999", "quote": "乏力", "covered_by": "A#AE-999"}]})
        r = run_extract(out, notes=self.NOTES, aes={"A#AE-002": "中性粒细胞计数降低"})
        self.assertEqual([c["term"] for c in r["candidates"]], ["头痛"])
        self.assertEqual(r["candidates"][0]["written_on"], date(2026, 10, 25))
        reasons = {c["term"]: c["reason"] for c in r["rejected"]}
        self.assertEqual(set(reasons), {"失眠", "恶心", "乏力"})
        self.assertIn("逐字", reasons["失眠"])
        self.assertIn("没有这个症状", reasons["恶心"])
        self.assertIn("covered_note", next(c for c in r["rejected"] if c["term"] == "乏力"))

    def test_covered_by_existing_ae(self):
        out = FakeLLM({"candidates": [{"term": "头痛", "source": "N#5512", "quote": "患者诉昨夜头痛，程度轻，未服药，今晨缓解。",
                                       "covered_by": "A#AE-009"}]})
        r = run_extract(out, notes=self.NOTES, aes={"A#AE-009": "头痛 1 级"})
        self.assertEqual(r["candidates"][0]["covered_by"], "A#AE-009")
        self.assertEqual(qc.ae_findings(S007_V3, r["candidates"], [{"ref": "A#AE-009", "term": "头痛"}]), [])


if __name__ == "__main__":
    unittest.main()
