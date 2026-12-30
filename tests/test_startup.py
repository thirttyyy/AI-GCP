"""第 3 步纯逻辑：立项规则核查、门禁、多线进度、下一步动作、伦理要点预检的守卫。只用标准库即可运行。"""
import functools
import importlib.util
import json
import unittest
from datetime import date
from pathlib import Path

from app import files
from app.agent import elements
from app.agent.checklist import ETHICS_ITEMS, run_checklist
from app.workflow import machine, startup as su

CASE_DIR = Path(__file__).resolve().parents[1] / "examples" / "cases" / "gt417"
CASE = json.loads((CASE_DIR / "case.json").read_text("utf-8"))
HAVE_PDF = importlib.util.find_spec("pypdf") is not None
TODAY = date(2026, 11, 2)
NAMES = {"u-li-pi": "李卫东", "u-chen-subi": "陈静", "u-wang-crc": "王敏"}
TEAM = tuple(NAMES.values())


@functools.lru_cache(maxsize=None)
def _extract(name):
    return files.extract(name, (CASE_DIR / "files" / name).read_bytes())


def _doc(i, item):
    """把示例案例里的一个真实文件按上传流程处理：提取文字 → 规则抽取要素 → 文件记录。"""
    ex = _extract(item["file"])
    meta = elements.to_meta(elements.rule_extract(item["kind"], ex.text, name=item["file"], team=TEAM))
    eff = meta.get("version_date") or meta.get("issued_on")
    return {"id": i, "kind": item["kind"], "title": item["file"], "version": meta.get("version") or files.guess_version(item["file"]),
            "status": item.get("status", "待审"), "effective_on": date.fromisoformat(eff) if eff else TODAY,
            "meta": meta, "content": ex.text}


def pack_study(**over):
    a = CASE["application"]
    st = {k: a[k] for k in ("title", "sponsor", "sponsor_protocol_no", "phase", "study_type", "indication",
                            "department", "pi_name", "target", "protocol_version", "hgr_required")}
    st |= {"code": "GCP-2026-003", "stage": "立项中", "team": [{"name": NAMES[m["user"]], "role": m["role"]}
                                                           for m in a["team"]],
           "log": {"accepted": {"on": "2026-11-02", "by": "张机构办"}}, "prereview": None,
           "accepted_on": TODAY, "target_weeks": 16}
    return st | over


def pack_docs():
    return [_doc(i + 1, item) for i, item in enumerate(CASE["files"])]


def supplement(docs, key):
    item = next(x for x in CASE["supplements"] if x["key"] == key)
    out = list(docs)
    if item["kind"] == "知情同意书":
        out = [x | {"status": "已替代"} if x["kind"] == "知情同意书" else x for x in out]
    out.append(_doc(len(out) + 1, item))
    return out


def rules(study, docs, others=()):
    return {f["rule"]: f for f in su.review_rules(study, docs, list(others), TODAY)}


@unittest.skipUnless(HAVE_PDF, "示例案例含 PDF，需要 pypdf")
class TestCaseFiles(unittest.TestCase):
    def test_extraction_and_guesses(self):
        for item in CASE["files"] + CASE["supplements"]:
            data = (CASE_DIR / "files" / item["file"]).read_bytes()
            ex = files.extract(item["file"], data)
            self.assertTrue(ex.ok, item["file"])
            self.assertNotRegex(ex.text, "[\u2f00-\u2fdf]")                    # Kangxi radicals normalised
            self.assertEqual(files.guess_kind(item["file"], ex.text), item["kind"], item["file"])
        docs = {d["title"]: d for d in pack_docs()}
        proto = docs["GT417-HCC-201 临床试验方案 v1.0.docx"]["meta"]
        self.assertEqual((proto["version"], proto["protocol_no"], proto["target"]), ("v1.0", "GT417-HCC-201", 24))
        self.assertEqual(proto["_src"]["target"]["by"], "规则")
        self.assertIn("24", proto["_src"]["target"]["quote"])
        icf = docs["知情同意书 v1.0.docx"]["meta"]
        self.assertEqual((icf["version"], icf["refers_protocol"]), ("v1.0", "v0.9"))
        ib = docs["GT-417 研究者手册 v3.0（摘要）.pdf"]
        self.assertEqual(ib["effective_on"], date(2025, 6, 1))
        cv = docs["主要研究者简历（李卫东）.pdf"]["meta"]
        self.assertEqual((cv["person"], cv["cert"]), ("李卫东", "简历"))           # a CV that mentions GCP is still a CV

    def test_rejections_and_scans(self):
        with self.assertRaises(files.FileRejected):
            files.extract("old.doc", b"x")
        with self.assertRaises(files.FileRejected):
            files.extract("photo.jpg", b"x")
        with self.assertRaises(files.FileRejected):
            files.extract("big.txt", b"x" * (files.MAX_BYTES + 1))
        blank = _blank_pdf()
        ex = files.extract("扫描件.pdf", blank)
        self.assertFalse(ex.ok)
        self.assertIn("扫描件", ex.note)
        ex = files.extract("说明.txt", "知情同意书（版本号 v2.0）".encode("gb18030"))
        self.assertTrue(ex.ok)
        self.assertEqual(files.guess_version("说明.txt", ex.text), "v2.0")


def _blank_pdf() -> bytes:
    """一页没有文字层的 PDF（相当于扫描件）。"""
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += f"{i} 0 obj\n".encode() + o + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offs)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()
    return out


class TestElements(unittest.TestCase):
    def test_rule_patterns(self):
        el = elements.rule_extract("方案", "方案编号: ABC-001\n版本号：V2.1\n本研究计划入组 36 例。")
        self.assertEqual(el["protocol_no"]["value"], "ABC-001")
        self.assertEqual(el["version"]["value"], "v2.1")
        self.assertEqual(el["target"]["value"], 36)
        el = elements.rule_extract("知情同意书", "本知情同意书对应方案版本号：v3.0。")
        self.assertEqual(el["refers_protocol"]["value"], "v3.0")

    def test_model_fallback_must_quote(self):
        text = "研究方案（编号为 XJ-2026-07）\n第一版定稿于今年。本院预计招募二十四名患者，全国共六十名。"
        class LLM:
            def complete_json(self, messages, **kw):
                return {"fields": [{"key": "target", "value": "24", "quote": "本院预计招募 24 名患者"},       # not verbatim
                                   {"key": "version", "value": "1.0", "quote": "第一版定稿于今年。"}]}       # value not in quote
        got, problems = elements.model_extract(LLM(), kind="方案", text=text, fields=["target", "version"], doc_ref="D#9")
        self.assertEqual(got, {})
        self.assertEqual(len(problems), 2)
        class Good:
            def complete_json(self, messages, **kw):
                return {"fields": [{"key": "target", "value": "60", "quote": "全国共六十名"},                  # 60 not in quote
                                   {"key": "protocol_no", "value": "XJ-2026-07", "quote": "研究方案（编号为 XJ-2026-07）"}]}
        got, problems = elements.model_extract(Good(), kind="方案", text=text, fields=["target", "protocol_no"], doc_ref="D#9")
        self.assertEqual(list(got), ["protocol_no"])
        self.assertEqual(got["protocol_no"]["by"], "模型")


@unittest.skipUnless(HAVE_PDF, "示例案例含 PDF，需要 pypdf")
class TestRules(unittest.TestCase):
    def test_initial_pack_findings(self):
        found = su.review_rules(pack_study(), pack_docs(), [], TODAY)
        by_rule = {}
        for f in found:
            by_rule.setdefault(f["rule"], []).append(f)
        self.assertEqual(set(by_rule), {"R-S04", "R-S05", "R-S06", "R-S07", "R-S08"})
        self.assertEqual(su.blockers(found), [])                       # nothing blocks acceptance
        self.assertIn("24", by_rule["R-S05"][0]["detail"])
        self.assertIn("v0.9", by_rule["R-S04"][0]["detail"])
        self.assertEqual(len(by_rule["R-S05"]), 1)                       # protocol number and version agree
        self.assertIn("陈静", by_rule["R-S06"][0]["detail"])
        self.assertEqual(by_rule["R-S07"][0]["severity"], "提示")
        self.assertIsNone(by_rule["R-S07"][0]["status"])              # a hint never holds a gate

    def test_blocking_rules(self):
        docs = [d for d in pack_docs() if d["kind"] != "方案"]
        r = rules(pack_study(), docs, [{"code": "GCP-2026-002", "sponsor_protocol_no": "GT417-HCC-201"}])
        self.assertEqual(r["R-S02"]["severity"], "阻断")
        self.assertIn("GCP-2026-002", r["R-S02"]["detail"])
        b = su.blockers(su.review_rules(pack_study(sponsor=""), docs, [], TODAY))
        self.assertIn("缺少方案", b)
        self.assertIn("必要参数未填写", b)

    def test_supplements_clear_rules(self):
        docs = pack_docs()
        for key in ("subi-gcp", "icf-v1.1", "hgr"):
            docs = supplement(docs, key)
        r = rules(pack_study(target=24), docs)
        self.assertEqual(set(r), {"R-S07"})                           # only the IB-age hint is left


@unittest.skipUnless(HAVE_PDF, "示例案例含 PDF，需要 pypdf")
class TestGatesAndLines(unittest.TestCase):
    def test_initial_gates(self):
        st, docs = pack_study(), pack_docs()
        gs = su.gate_map(su.gates(st, docs, su.review_rules(st, docs, [], TODAY)))
        self.assertEqual(gs["params"]["status"], "warn")
        self.assertEqual(gs["icf"]["status"], "warn")
        self.assertEqual(gs["qual"]["status"], "missing")
        self.assertEqual(gs["docs"]["status"], "ok")                  # the IB hint does not hold the gate
        self.assertEqual(gs["hgr"]["status"], "missing")
        self.assertEqual(gs["sci"]["status"], "pending")
        self.assertEqual(gs["contract"]["note"], "草案已提供，待签署")

    def test_next_actions_block_until_ready(self):
        st, docs = pack_study(), pack_docs()
        gs = su.gates(st, docs, su.review_rules(st, docs, [], TODAY))
        na = {a["key"]: a for a in su.next_actions(st, docs, gs)}
        self.assertTrue(na["materials.add"]["suggested"])
        self.assertFalse(na["sci.pass"]["enabled"])
        self.assertFalse(na["startup.approve"]["enabled"])
        self.assertIn("科学性审查", na["startup.approve"]["blocked_by"])
        self.assertTrue(na["ethics.submit"]["enabled"])               # protocol and ICF exist
        self.assertTrue(na["contract.sign"]["enabled"])
        self.assertFalse(na["kickoff.done"]["enabled"])
        self.assertEqual(na["sci.pass"]["roles"], ["OFFICE"])
        with self.assertRaises(su.ActionError) as e:
            su.apply_action("sci.pass", st, docs, gs, "OFFICE", "张机构办", TODAY)
        self.assertEqual(e.exception.code, "blocked")
        with self.assertRaises(su.ActionError) as e:
            su.apply_action("contract.sign", st, docs, gs, "CRC", "王CRC", TODAY)
        self.assertEqual(e.exception.code, "forbidden")

    def test_stale_icf_and_ethics_advice(self):
        st, docs = pack_study(target=24), pack_docs()
        for key in ("subi-gcp", "hgr"):
            docs = supplement(docs, key)
        icf = su.latest(docs, "知情同意书")
        pre = {"icf_id": icf["id"], "ethics": [{"id": "E1", "status": "不充分"}, {"id": "E3", "status": "不充分"}]}
        st["prereview"] = pre
        gs = su.gate_map(su.gates(st, docs, su.review_rules(st, docs, [], TODAY)))
        self.assertEqual(gs["icf"]["status"], "warn")                 # R-S04 still open: v0.9
        docs = supplement(docs, "icf-v1.1")
        g = su.gates(st, docs, su.review_rules(st, docs, [], TODAY))
        icf_gate = su.gate_map(g)["icf"]
        self.assertTrue(icf_gate.get("stale"))
        self.assertTrue(su.passes(icf_gate))                         # advice, not a block
        na = {a["key"]: a for a in su.next_actions(st, docs, g)}
        self.assertTrue(na["prereview.run"]["suggested"])
        self.assertTrue(na["sci.pass"]["enabled"])

        st["prereview"] = {"icf_id": su.latest(docs, "知情同意书")["id"], "ethics": [{"id": "E1", "status": "充分"}]}
        icf_gate = su.gate_map(su.gates(st, docs, su.review_rules(st, docs, [], TODAY)))["icf"]
        self.assertEqual(icf_gate["status"], "ok")
        self.assertIn("伦理预检通过", icf_gate["note"])

    def test_full_startup_to_kickoff(self):
        st, docs = pack_study(target=24), pack_docs()
        for key in ("subi-gcp", "icf-v1.1", "hgr"):
            docs = supplement(docs, key)

        def step(key, role, by, **payload):
            gs = su.gates(st, docs, su.review_rules(st, docs, [], TODAY))
            log, stage, text = su.apply_action(key, st, docs, gs, role, by, TODAY, payload)
            st["log"] = log
            if stage:
                st["stage"] = stage
            return text

        lines0 = {ln["key"]: ln for ln in su.lines(st, docs, su.gates(st, docs, []))}
        self.assertEqual(set(lines0), {"approval", "ethics", "contract", "hgr"})
        self.assertEqual(lines0["approval"]["progress"], 50)          # accepted + materials complete

        step("sci.pass", "OFFICE", "张机构办")
        step("ethics.submit", "CRC", "王CRC")
        with self.assertRaises(su.ActionError):
            step("ethics.record", "EC_SEC", "孙伦理秘书", decision="通过吧")
        self.assertIn("修改后同意", step("ethics.record", "EC_SEC", "孙伦理秘书", decision="修改后同意"))
        gs = su.gate_map(su.gates(st, docs, []))
        self.assertEqual(gs["ethics"]["status"], "warn")
        step("ethics.record", "EC_SEC", "孙伦理秘书", decision="同意")
        step("startup.approve", "OFFICE", "张机构办")
        step("contract.sign", "OFFICE", "张机构办")
        gs = su.gates(st, docs, [])
        na = {a["key"]: a for a in su.next_actions(st, docs, gs)}
        self.assertFalse(na["kickoff.done"]["enabled"])
        self.assertEqual(na["kickoff.done"]["blocked_by"], ["人遗备案"])
        step("hgr.file", "OFFICE", "张机构办")
        self.assertIn("进入实施", step("kickoff.done", "PI", "李PI"))
        self.assertEqual(st["stage"], "实施中")
        self.assertEqual(su.next_actions(st, docs, su.gates(st, docs, [])), [])
        lines1 = su.lines(st, docs, su.gates(st, docs, []))
        self.assertTrue(all(ln["status"] == "done" for ln in lines1))

    def test_clock_and_template(self):
        c = su.startup_clock(pack_study(), TODAY)
        self.assertEqual(c["days_left"], 112)
        tpl = su.suggest_template(pack_study(), [
            {"code": "GCP-2026-001", "department": "肿瘤内科", "phase": "II 期", "study_type": "药物", "stage": "实施中",
             "short_title": "AB-101", "sop_versions": {"startup-checklist": "v1.0"}},
            {"code": "GCP-2025-017", "department": "心血管内科", "phase": "II 期", "stage": "结题中"}])
        self.assertEqual(tpl["code"], "GCP-2026-001")


class TestStudyCreatePlaybook(unittest.TestCase):
    def test_blocked_proposal_can_only_be_rejected(self):
        st = machine.PLAYBOOK["study.create"].stages
        with self.assertRaises(machine.TransitionError) as e:
            machine.decide("待审阅", st, 0, "accept", "OFFICE", ack=True, blocked="缺少方案")
        self.assertEqual(e.exception.code, "blocked")
        d = machine.decide("待审阅", st, 0, "reject", "OFFICE", reason="请补充方案", blocked="缺少方案")
        self.assertEqual(d.status, "已拒绝")
        self.assertTrue(machine.decide("待审阅", st, 0, "accept", "OFFICE", ack=True).execute)
        with self.assertRaises(machine.TransitionError):
            machine.decide("待审阅", st, 0, "accept", "CRC", ack=True)


ICF = files.extract("知情同意书 v1.0.docx", (CASE_DIR / "files" / "知情同意书 v1.0.docx").read_bytes()).text


class ScriptedLLM:
    default_model = "scripted"

    def __init__(self, *outs):
        self.outs = list(outs)
        self.calls = 0

    def complete_json(self, messages, **kw):
        self.calls += 1
        return self.outs.pop(0)


def _items(**over):
    base = {i: {"id": i, "verdict": "充分", "note": "已说明", "quote": ""} for i, _, _ in ETHICS_ITEMS}
    base["E2"]["quote"] = "研究医生会密切监测，出现不良反应时将及时处理，必要时调整剂量或停止治疗。"
    for k, v in over.items():
        base[k] |= v
    return {"items": list(base.values()), "summary": "补偿标准与受益表述需补正。"}


class TestChecklist(unittest.TestCase):
    def run_(self, *outs):
        llm = ScriptedLLM(*outs)
        return run_checklist(llm, doc_ref="D#2", doc_label="知情同意书 v1.0", text=ICF), llm

    def test_verdicts_and_quotes(self):
        out = _items(E1={"verdict": "不充分", "note": "只写了适当的交通补贴，未写标准", "quote": "参加研究期间将给予适当的交通补贴。"},
                     E3={"verdict": "不充分", "note": "受益表述绝对化", "quote": "GT-417 联合治疗有望显著延长您的生存期"})
        r, _ = self.run_(out)
        by = {it["id"]: it for it in r.items}
        self.assertEqual(by["E1"]["status"], "不充分")
        self.assertTrue(by["E1"]["quote"]["verified"])
        self.assertTrue(by["E3"]["quote"]["verified"])
        self.assertTrue(by["E2"]["quote"]["verified"])
        # "充分" without a verifiable quote cannot stand: handed to a person
        self.assertEqual(by["E4"]["status"], "待核对")
        self.assertEqual({it["id"] for it in r.open_items} >= {"E1", "E3", "E4"}, True)

    def test_invented_quote_and_numbers(self):
        out = _items(E1={"verdict": "充分", "note": "每次补贴 300 元", "quote": "每次访视补贴 300 元。"})
        r, llm = self.run_(out, out)                                  # rewrite asked once, still wrong
        self.assertEqual(llm.calls, 2)
        self.assertTrue(r.rewritten)
        e1 = next(it for it in r.items if it["id"] == "E1")
        self.assertEqual(e1["status"], "待核对")
        self.assertFalse(e1["quote"]["verified"])
        self.assertNotIn("300", e1["note"])
        self.assertTrue(any("300" in p for p in r.problems))

    def test_missing_and_unknown_verdicts(self):
        out = _items(E5={"verdict": "大概可以"})
        out["items"] = [x for x in out["items"] if x["id"] != "E8"]
        r, _ = self.run_(out)
        by = {it["id"]: it for it in r.items}
        self.assertEqual(by["E5"]["status"], "未判断")
        self.assertEqual(by["E8"]["status"], "未判断")
        self.assertEqual(len(r.items), len(ETHICS_ITEMS))


if __name__ == "__main__":
    unittest.main()
