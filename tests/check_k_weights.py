"""用与文件相同的行布局验证 K 的默认权重、例外和分母，不改动实际工作簿。"""
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ls-research-rubric" / "scripts"))
import audit_1211 as a
from module_weight import default_k_weight


class TestBook(dict):
    sheetnames = (a.HOME, "T")


def sample(base, count, weight):
    """3 个 L 各 1，剩余用 A 凑指定非 K 满分，直接走生产审计。"""
    home = [[None] * 4 for _ in range(38)]
    home[18][1], home[19][3] = a.HOME_RULE, "T"
    data = [[None] * 9 for _ in range(12)]
    data[1][1], data[2][1], data[3][1], data[7][1] = "T", "示例", "示例", a.TASK_RULE
    data[11] = a.FIELDS
    for i, m in enumerate("ABCDEFGHIJKL", 20):
        n = {"A": base - 3, "K": count, "L": 3}.get(m, 0)
        label = "K_Skill调用情况" if m == "K" else m + "_test"
        home[i] = [label, "", weight if m == "K" else 1, n]
        for j in range(n):
            title = a.L_TITLES[j] if m == "L" else "记录"
            data.append([m + str(j), home[i][0], title, "满足", "不满足",
                         '["output.md"]', "依据", "来源", ""])
    home[32][3], home[33][3], home[34][3] = base + count, base + count * weight, 1
    home[36] = ["风险", "", 0.5, 0]
    home[37] = ["风险标记criteria总数", "", "", 0]
    return TestBook({a.HOME: home, "T": data})


class TestKWeight(unittest.TestCase):
    def audit(self, book, cache=None, **options):
        with patch.object(a, "rows", side_effect=lambda sheet, width: sheet), redirect_stdout(StringIO()):
            return a.audit(book, cache or book, "T", **options)

    def test_tiers(self):
        for base, target in [(0, 3), (49, 3), (50, 5), (51, 5), (99, 5), (100, 5), (101, 10), (110, 10)]:
            self.assertEqual(default_k_weight(base), target)
            if not base:
                continue
            for count in (0, 1, 2):
                for actual in (1, 3, 5, 10):
                    with self.subTest(base=base, count=count, actual=actual):
                        log = []
                        result = self.audit(sample(base, count, actual), review_log=log)
                        self.assertEqual(result, int(actual != target))
                        self.assertFalse(log)

    def test_explicit_and_stale_totals(self):
        for count in (0, 1):
            book = sample(110, count, 5)
            log = []
            self.assertEqual(self.audit(book, k_weight=5, review_log=log), 0)
            self.assertTrue(log)
            self.assertEqual(self.audit(book, k_weight=3), 1)
            book[a.HOME][33][3] = 49
            self.assertEqual(self.audit(book, k_weight=5), 1)

    def test_invalid_inputs(self):
        for base in (-1, None, True, 99.5):
            with self.assertRaises(ValueError):
                default_k_weight(base)

    def test_k_layout_is_not_a_weight_override(self):
        for count in (0, 1):
            for options in ({}, {"k_weight": 3}, {"k_weight": 3, "frozen": True}):
                with self.subTest(count=count, options=options):
                    book = sample(49, count, 3)
                    home = book[a.HOME]
                    self.assertEqual(self.audit(book, **options), 0)
                    # 连同条数和权重一起移动，分母及按名称算出的 K 档位仍然正确。
                    home[29], home[30] = home[30], home[29]
                    self.assertEqual(self.audit(book, **options), 1)
                    home[29], home[30] = home[30], home[29]
                    home[30][0] = "K_其他项目"
                    for row in book["T"][12:]:
                        if row[1].startswith("K_"):
                            row[1] = home[30][0]
                    self.assertEqual(self.audit(book, **options), 1)

    def test_correct_cached_values_cannot_hide_bad_formulas(self):
        cache = sample(49, 1, 3)
        product = "SUMPRODUCT(C20:C31,D20:D31)"
        guarded = ('IF(COUNTIFS(D20:D31,">0",C20:C31,">0")=COUNTIFS(D20:D31,">0"),'
                   + product + ',"")')
        expanded = "+".join(f"D{i}*C{i}" for i in range(31, 19, -1))
        for i, formula, expected in (
            (30, "COUNTIF('T'!$B$12:$B$1011, $A30)", 0),
            (30, "COUNTIF('T'!$B$12:$B$1011, A29)", 1),
            (30, "COUNTIF('T'!B12:B56,A30)", 1),
            (30, "COUNTIF('T'!B:B,A30)+1", 1),
            (32, "SUM(D20:D31)", 0),
            (33, product, 0), (33, guarded, 0), (33, expanded, 0),
            (33, guarded.replace("C20:C31", "C20:C29"), 1),
            (33, expanded.replace("D30*C30", "D30*C29"), 1),
            (33, expanded.replace("D30*C30", "D29*C29"), 1),
            (33, product + "+C30*D30", 1),
            (34, 'IFERROR(D33/D33,"")', 0),
            (34, f"({expanded})/D33", 0),
            (34, f"IFERROR({product}/D33,0)", 0),
            (34, "IFERROR(SUMPRODUCT(C20:C29,D20:D29)/D33,0)", 1),
            (34, "52/D33", 1), (34, "D33/D32", 1),
        ):
            with self.subTest(row=i, formula=formula):
                book = sample(49, 1, 3)
                book[a.HOME][i][3] = "=" + formula
                log = []
                self.assertEqual(self.audit(book, cache=cache, review_log=log), expected)
                self.assertFalse(log)

    def test_frozen_weight_not_regraded(self):
        book = sample(110, 1, 1)
        self.assertEqual(self.audit(book), 1)
        self.assertEqual(self.audit(book, k_weight=1, frozen=True), 0)

    def test_optional_k_share(self):
        for count in (0, 1):
            book, cache = sample(49, count, 3), sample(49, count, 3)
            for item in (book, cache):
                item[a.HOME][19].append("加权占比")
            cache[a.HOME][30].append(3 * count / (49 + 3 * count))
            book[a.HOME][30].append('=IFERROR(C30*D30/$D$33,"n.a.")')
            self.assertEqual(self.audit(book, cache=cache), 0)
            book[a.HOME][30][4] = '=IFERROR(C29*D30/$D$33,"n.a.")'
            self.assertEqual(self.audit(book, cache=cache), 1)
            book[a.HOME][30][4] = '=C30*D30/D33'
            cache[a.HOME][30][4] = 1
            self.assertEqual(self.audit(book, cache=cache), 1)


if __name__ == "__main__":
    unittest.main()
