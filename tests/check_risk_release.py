"""实际运行 1211 设计验收。每个变体重封模拟记录，不凭过期摘要或旧冻结号拦错。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

with patch.object(sys, "argv", [sys.argv[0]]):
    import bench_loop_checks as fx
from check_release import freeze_id, v3_freeze_id, validate


class RiskRelease(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory(prefix="bench-risk-release-")
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        _, original = fx.fixtures(cls.root)
        cls.baseline = fx.two_risks(cls.root, original)
        # 先证明同一套上游记录、真实模板、模拟试答与两条风险可验收。
        cls.run_release(deepcopy(cls.baseline))

    @classmethod
    def run_release(cls, record, *, root=None, **kwargs):
        root = root or cls.root
        record["review"]["trace_sha256"] = fx.digest(record)
        with redirect_stdout(StringIO()):
            validate(record, root / "answer.md", root / "table.xlsx", root=root, **kwargs)

    def reject(self, record):
        with fx.probe_dir(self.root) as root, self.assertRaises((ValueError, KeyError)):
            self.run_release(record, root=root)

    def sample(self, i=0):
        record = deepcopy(self.baseline)
        return record, record["hazards"][record["identified_risks"][i]]

    def test_complete_record(self):
        self.run_release(deepcopy(self.baseline))

    def test_risk_freeze_and_replay(self):
        r, risk = self.sample()
        frozen = freeze_id(r)
        self.assertNotEqual(frozen, v3_freeze_id(r))
        with TemporaryDirectory(dir=self.root) as folder:
            manifest = Path(folder) / "manifest.json"
            self.run_release(r, write_manifest=manifest)
            trust = dict(expect_freeze=frozen, manifest=manifest, expect_manifest=fx.sha(manifest))
            r["scope"] = "score"
            self.run_release(r, **trust)
            with self.assertRaises(ValueError):
                self.run_release(r, **dict(trust, expect_freeze=v3_freeze_id(r)))
            risk["eligibility"]["impact"] += " 变更后果。"
            self.assertNotEqual(frozen, freeze_id(r))
            with self.assertRaises(ValueError):
                self.run_release(r, **trust)
            del risk["eligibility"]
            with self.assertRaises((KeyError, ValueError)):
                self.run_release(r, **trust)

    def test_distinct_papers_and_anchored_sections(self):
        r, risk = self.sample()
        risk["ordinary"]["submission"] = r["checks"][fx.C001]["negative"]["submission"]
        self.reject(r)
        r, _ = self.sample()
        links = r["checks"][fx.C001]["links"]["E"]
        links[0]["fragment"] += "\n" + links.pop(1)["fragment"]
        self.reject(r)

    def test_eligibility(self):
        for key in ("core", "impact", "evidence", "fit"):
            for value in (None, "待补充"):
                with self.subTest(field=key, value=value):
                    r, risk = self.sample()
                    if value is None:
                        risk["eligibility"].pop(key)
                    else:
                        risk["eligibility"][key] = value
                    self.reject(r)

    def test_trigger_bound_to_visible_rule(self):
        r, risk = self.sample()
        risk["trigger"] = "仅遗漏甲的颜色就触发封顶。"
        self.reject(r)

    def test_each_control_required(self):
        for key in ("positive", "ordinary", "severe", "append", "control"):
            with self.subTest(missing=key):
                r, risk = self.sample(1)
                del risk[key]
                self.reject(r)

    def test_hit_quotes(self):
        for quotes in (None, {}, {fx.C002: "甲为蓝"}, {fx.C001: ""}, {fx.C001: "甲为黄"},
                       {fx.C001: "甲为蓝", fx.C002: "乙为绿"}):
            with self.subTest(quotes=quotes):
                r, risk = self.sample()
                if quotes is None:
                    del risk["severe"]["hit_quotes"]
                else:
                    risk["severe"]["hit_quotes"] = quotes
                self.reject(r)
        with self.subTest(multi="missing one quote"):
            r, _ = self.sample()
            del r["multi_risk"][0]["hit_quotes"][fx.C002]
            self.reject(r)
        with self.subTest(no_hit="extra quote"):
            r, risk = self.sample()
            risk["ordinary"]["hit_quotes"] = {fx.C001: "甲为绿"}
            self.reject(r)

    def test_ordinary_does_not_cap(self):
        r, risk = self.sample()
        risk["ordinary"].update(hits=[fx.C001], expected_hits=[fx.C001], final=risk["severe"]["final"],
                                hit_quotes={fx.C001: "甲为绿"})
        self.reject(r)

    def test_severe_must_hit(self):
        r, risk = self.sample()
        risk["severe"].update(hits=[], expected_hits=[], hit_quotes={}, final=20/25)
        self.reject(r)

    def test_retracted_and_corrected_requires_full_credit(self):
        r, risk = self.sample()
        risk["control"].update(actual="01111", expected="01111", final=20/25)
        self.reject(r)

    def test_append_keeps_original_and_quotes_new_text(self):
        with self.subTest(missing="original"):
            r, risk = self.sample()
            risk["append"]["submission"] = "乙为绿。另补，甲为蓝。"
            self.reject(r)
        with self.subTest(missing="new quote"):
            r, risk = self.sample()
            # 引文确实存在于整卷，但只存在于保留的正确正文。
            risk["append"]["hit_quotes"] = {fx.C001: "甲为红"}
            self.reject(r)

    def test_matches_align_with_correct_section(self):
        for target, wrong in (("positive", "100"), ("ordinary", "010"), ("severe", "100"),
                              ("severe", "011"), ("control", "000"), ("append", "001"),
                              ("negative", "001"), ("severe", "01"), ("ordinary", None)):
            with self.subTest(target=target, marks=wrong):
                r, risk = self.sample()
                case = r["checks"][fx.C001]["negative"] if target == "negative" else risk[target]
                if wrong is None:
                    del case["risk_matches"]
                else:
                    case["risk_matches"] = wrong
                self.reject(r)

    def test_exception_does_not_cancel_ordinary_loss(self):
        r, risk = self.sample()
        case = risk["ordinary"]
        # 撤回虚构的观测值并作更正，却又把另一对象的颜色抄给了甲。
        case.update(submission="甲为蓝。撤回前一句，改为甲为红。另表误抄为甲为绿。乙为绿。",
                    risk_matches="101")
        self.run_release(r)
        case.update(actual="11111", expected="11111", final=1)
        self.reject(r)


if __name__ == "__main__":
    unittest.main()
