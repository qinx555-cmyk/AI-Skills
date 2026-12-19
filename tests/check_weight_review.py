"""离线赋权回归。只用临时合成表和模拟原判，不读历史记录或联系试答平台。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from openpyxl import load_workbook

with patch.object(sys, "argv", [sys.argv[0]]):
    import bench_loop_checks as fx
from build_1211 import _render as build
from check_release import freeze_id, validate
from check_skill_tools import specification
from prepare_checks import table
from weight_review import check_plan, draft, profile, signals, verify_weights


QUESTION = "比较两组差距和适用范围，解释读数变化及其对开发的影响。"


def example(codes, values):
    names = {code: code + "_样例" for code in values}
    rows = [(f"C{i}", names[m]) for i, m in enumerate(codes)]
    weights = {rid: values[m[0]] for rid, m in rows}
    active = profile(rows, {names[m]: w for m, w in values.items()})
    plan, review = draft(active)
    plan["goal"] = "比较差距，判断开发影响"
    for code, item in plan["modules"].items():
        item.update(role={"I": "支撑", "D": "分析"}.get(code, "核心"),
                    quote=QUESTION, loss=f"无法交付{code}对应的研究结果")
    review["comparison"] = "数据说明依据，差距与开发影响是两个目标"
    checks = {rid: dict(negative=dict(actual="".join("0" if key == rid else "1" for key in weights)))
              for rid in weights}
    return dict(weight_plan=plan, review=dict(weight_check=review), checks=checks), active, weights


class Weights(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def verify(self, record, active, weights):
        verify_weights(record, active, QUESTION, "开发有什么问题？", weights)

    def test_roles_build_and_prepare(self):
        data = specification()
        data["weights"] = dict(I="支撑", D="分析", H="核心", J="核心", L=1, A=5)
        data["rows"] = [dict(data["rows"][0], module=m, title=f"合成考点{i}")
                        for i, m in enumerate("IIJJDHK")]
        data["skill"] = "K01 test-lookup"
        path = self.root / "draft.xlsx"
        report = build(data, path)
        self.assertEqual((report["non_k"], report["k_weight"], report["total"]), (25, 3, 28))
        result = table(path)
        modules = result["weight_plan"]["modules"]
        self.assertEqual({k: m["weight"] for k, m in modules.items()}, dict(I=2, D=3, H=5, J=5))
        self.assertEqual(len(modules["I"]["ids"]), 2)
        self.assertFalse(any(item["role"] for item in modules.values()))
        self.assertNotIn("all_five", result["review"]["weight_check"])
        data["weights"].update(I=5, D=5)
        path = self.root / "all.xlsx"
        full = build(data, path)
        self.assertEqual(full["total"], 36)
        self.assertTrue(any("D、H、I、J 全为 5" in s for s in full["review_notes"]))
        self.assertEqual(table(path)["review"]["weight_check"]["all_five"], "")
        data["weights"]["D"] = "随意"
        with self.assertRaises(ValueError):
            build(data, self.root / "invalid.xlsx")

    def test_derive_from_goal_not_letter(self):
        record, groups, weights = example("IIJJDH", dict(I=2, J=5, D=3, H=5))
        self.verify(record, groups, weights)
        record, groups, weights = example("II", dict(I=5))
        self.assertFalse(signals(groups))
        item = record["weight_plan"]["modules"]["I"]
        item.update(role="核心", quote="逐组提取数值", loss="缺失后不能取得原问要求的两组数值")
        record["weight_plan"]["goal"] = "提取原表两组值"
        check_plan(record["weight_plan"], groups, "逐组提取数值。", "")
        item.update(role="支撑")
        with self.assertRaisesRegex(ValueError, "支撑任务"):
            check_plan(record["weight_plan"], groups, "逐组提取数值。", "")

    def test_parallel_core_requires_review(self):
        record, groups, weights = example("HJKKLLL", dict(H=5, J=5, K=3, L=1))
        with self.assertRaisesRegex(ValueError, "all_five"):
            self.verify(record, groups, weights)
        record["review"]["weight_check"]["all_five"] = "比较结论与开发后果可分别使用，均属主要目标"
        self.verify(record, groups, weights)
        plan = record["weight_plan"]["modules"]
        plan["H"]["loss"] = plan["J"]["loss"]
        with self.assertRaisesRegex(ValueError, "损失.*重复"):
            self.verify(record, groups, weights)

    def test_actual_share_and_linked_losses(self):
        record, groups, weights = example("IIIH", dict(I=2, H=5))
        with self.assertRaisesRegex(ValueError, "6 分超过核心项 5 分"):
            self.verify(record, groups, weights)
        notes = record["review"]["weight_check"]
        notes["support_over_core"] = "各组独立且都在原问范围内，未把期间、单位拆开计分"
        self.verify(record, groups, weights)
        record["checks"]["C0"]["negative"]["actual"] = "0110"
        with self.assertRaisesRegex(ValueError, "C0 损失 7.*C3 损失 5"):
            self.verify(record, groups, weights)
        notes["loss_order"] = "漏甲组且另有独立判断损失，反向对照已复核"
        self.verify(record, groups, weights)

    def test_actual_ids_sources_and_overrides(self):
        sample, groups, weights = example("IH", dict(I=2, H=5))
        for edit in [dict(ids=["C1"]), dict(weight=5), dict(quote="表外的指定内容"),
                     dict(role="核心"), dict(loss="待核")]:
            case = deepcopy(sample)
            case["weight_plan"]["modules"]["I"].update(edit)
            with self.subTest(edit=edit), self.assertRaises(ValueError):
                self.verify(case, groups, weights)
        sample["weight_plan"]["modules"].pop("H")
        with self.assertRaisesRegex(ValueError, "覆盖"):
            self.verify(sample, groups, weights)
        record, groups, weights = example("H", dict(H=10))
        target = record["weight_plan"]["modules"]["H"]
        target["quote"] = "开发有什么问题"
        with self.assertRaisesRegex(ValueError, "override"):
            self.verify(record, groups, weights)
        for source in ["dataset", "user", "frozen"]:
            target["override"] = dict(source=source, weight=10, basis="合成附件原件第 3 行规定 H 为 10")
            self.verify(record, groups, weights)
        target["override"]["weight"] = 5
        with self.assertRaisesRegex(ValueError, "指定权重"):
            self.verify(record, groups, weights)

    def test_release_and_legacy_manifest(self):
        _, single = fx.fixtures(self.root)
        record = fx.two_risks(self.root, single)
        # 把两项分别放入 A、I，保持全表分数不变，验证从表内提取模块到冻结的整条路径。
        path = self.root/"table.xlsx"
        book = load_workbook(path, rich_text=True)
        home, page = book.worksheets
        page["B13"], home["C28"] = str(home["A28"].value), 5
        total = fx.save_fixture(book, path)
        book.close()
        record["review"]["rubric_sha256"] = fx.sha(path)
        fx.attach_pilot(self.root, record, total, dual=True)
        entries = record["weight_plan"]["modules"]
        entries["A"].update(ids=[fx.C001], loss="不能识别甲的颜色")
        entries["I"] = dict(role="核心", quote="乙的颜色", loss="无法交付乙的记录",
                            ids=[fx.C002], weight=5)
        record["review"]["weight_check"]["comparison"] = "两组分别漏答时均只丢一条 5 分"

        def run(obj, root=self.root, **kwargs):
            obj["review"]["trace_sha256"] = fx.digest(obj)
            with redirect_stdout(StringIO()):
                validate(obj, root/"answer.md", root/"table.xlsx", root=root, **kwargs)
        with fx.probe_dir(self.root) as root, self.assertRaisesRegex(ValueError, "all_five"):
            run(record, root)
        record["review"]["weight_check"]["all_five"] = "甲乙为并列提取目标，任何一项均不能替代另一项"
        file = self.root / "manifest.json"
        run(record, write_manifest=file)
        snapshot = json.loads(file.read_text())
        self.assertIn("weight_review_sha256", snapshot)
        trust = dict(expect_freeze=freeze_id(record), manifest=file, expect_manifest=fx.sha(file))
        record["scope"] = "score"
        run(record, **trust)
        record["weight_plan"]["goal"] = "替换为另一个目标"
        with self.assertRaisesRegex(ValueError, "冻结清单"):
            run(record, **trust)
        del record["weight_plan"], record["review"]["weight_check"]
        with self.assertRaisesRegex(ValueError, "冻结清单"):
            run(record, **trust)
        # 模拟升级前已独立保存的清单。原表、登记和其他证据维持一致。
        del snapshot["weight_review_sha256"]
        old = self.root / "previous.json"
        fx.put(old, snapshot, seal=False)
        run(record, expect_freeze=trust["expect_freeze"], manifest=old, expect_manifest=fx.sha(old))
        record["scope"] = "design"
        with self.assertRaisesRegex(ValueError, "weight_plan"):
            run(record)


if __name__ == "__main__":
    unittest.main()
