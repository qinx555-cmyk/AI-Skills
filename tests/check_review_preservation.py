"""用临时合成 1211 布局测试修改边界，既不发布也不改真实原卷。"""
from pathlib import Path
import runpy
import sys
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook, load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font

SCRIPTS = Path(__file__).resolve().parents[1] / "ls-research-rubric" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from audit_1211 import FIELDS, HOME, HOME_RULE, TASK_RULE
# 测试与脚本同名，避免 unittest discover 把测试模块本身当成生产脚本。
compare = runpy.run_path(str(SCRIPTS / "check_targeted_review.py"))["compare"]


class TestTargetedReview(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old, self.new = (Path(tmp.name) / file for file in ("原表.xlsx", "另存.xlsx"))
        book = Workbook()
        home = book.active
        home.title = HOME
        home["B18"], home["D19"] = HOME_RULE, "T"
        home["D33"], home["D34"] = "=SUMPRODUCT(C20:C31,D20:D31)", "=D33/D33"
        home["A37"] = "风险标记criteria总数"
        task = book.create_sheet("T")
        task["B7"] = TASK_RULE
        task.merge_cells("B3:I3")
        task["B3"] = "测试题"
        for i, label in enumerate((*FIELDS, "qa_status", "review_notes"), 1):
            task.cell(11, i, label)
        for n in (12, 13):
            task[f"A{n}"] = f"C{n:03}"
            task[f"D{n}"], task[f"E{n}"] = "答对", "答错"
        task["H12"] = "来源"
        task["H12"].hyperlink = "https://example.org/old"
        task["J12"], task["K12"] = "核对是否任选", "保留原意见"
        task["K12"].comment = Comment("复核原文", "审核人")
        task["D12"].font = Font(bold=True)
        task.column_dimensions["K"].width = 26
        task.freeze_panes = "A12"
        book.save(self.old)
        book.close()

    def amend(self, edit):
        book = load_workbook(self.old)
        edit(book["T"], book[HOME])
        book.save(self.new)
        book.close()

    def test_allowed(self):
        def edit(t, h):
            t["D12"], t["E12"] = "任选其一", "两组均未给出"
            t["H12"].hyperlink = "https://example.org/new"
            h["D37"] = 0
        self.amend(edit)
        allowed = [HOME + "!D37", "T!D12", "T!E12", "T!H12"]
        self.assertEqual(compare(self.old, self.new, allowed), allowed)
        with self.assertRaisesRegex(ValueError, "H12"):
            compare(self.old, self.new, allowed[:-1])

    def test_protected(self):
        self.amend(lambda t, h: None)
        self.assertEqual(compare(self.old, self.new), [])
        for token in ["T!J12", "T!K12", "T!B7", "T!A12", "T!F12", "T!D11", "T!D14", "T!D12:D13",
                      HOME + "!B18", HOME + "!C36", "X!D12"]:
            with self.subTest(token=token), self.assertRaises(ValueError):
                compare(self.old, self.new, [token])
        with self.assertRaisesRegex(ValueError, "分别保留"):
            compare(self.old, self.old)

    def test_extra_edits(self):
        for label, edit in [
            ("J12", lambda t, h: t.__setitem__("J12", None)),
            ("K12", lambda t, h: t.__setitem__("K12", "已处理")),
            ("批注", lambda t, h: setattr(t["K12"], "comment", None)),
            ("D13", lambda t, h: t.__setitem__("D13", "其他考点")),
            ("B18", lambda t, h: h.__setitem__("B18", "重写规则")),
            ("D34", lambda t, h: h.__setitem__("D34", "=135/D33")),
            ("样式", lambda t, h: setattr(t["D12"], "font", Font(bold=False))),
            ("列宽", lambda t, h: setattr(t.column_dimensions["K"], "hidden", True)),
            ("merged_cells", lambda t, h: t.unmerge_cells("B3:I3")),
            ("顺序", lambda t, h: t.parent.move_sheet(t, -1)),
        ]:
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, label):
                self.amend(edit)
                compare(self.old, self.new, ["T!D12"])

    def test_fit_only_edited_rows(self):
        def edit(t, _):
            t["D12"] = "较长判据"
            t.row_dimensions[12].height = 40
        self.amend(edit)
        with self.assertRaisesRegex(ValueError, "行高"):
            compare(self.old, self.new, ["T!D12"])
        self.assertEqual(compare(self.old, self.new, ["T!D12"], True), ["T!D12"])
        self.amend(lambda t, h: setattr(t.row_dimensions[13], "height", 40))
        with self.assertRaisesRegex(ValueError, "行高"):
            compare(self.old, self.new, ["T!D12"], True)


if __name__ == "__main__":
    unittest.main()
