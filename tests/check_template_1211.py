"""从随包空表制作合成题，逐处验证 1211 新表允许变动的内容。只在临时目录写表。"""
from contextlib import closing
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import load_workbook
from openpyxl.comments import Comment
from openpyxl.styles import Font

SCRIPTS = Path(__file__).resolve().parents[1] / "ls-research-rubric" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from check_targeted_review import compare
from template_1211 import check_workbook, new_workbook, validate_template


HOME = "Rubrics说明"
TASK = "S03-K01-T1-001"
OUTPUT = '["output.md"]'


def code_failure(product, correct, wrong):
    return (f"普通失分条件：遗漏{product}产品的代号或只写出部分字符。\n"
            f"风险触发条件：把{product}产品的代号明确写成 {wrong} 等错误代号且未更正。\n"
            f"非触发例外：仅用 {wrong} 举反例，或已明确更正为 {correct}。")


def populate(book):
    """一个专业项和三个表达项。总数 4，满分 8，K 条数 0，风险标记 1。"""
    home, task = book[HOME], book[TASK]
    for n in range(20, 32):
        home[f"C{n}"] = {20: 5, 30: 3}.get(n, 1)
    for row, value in {
        2: "样表中的产品代号",
        3: "根据所给样表写出甲产品的代号。",
        4: "S03_合成场景",
        5: "未指定",
        6: "T1_信息综合",
        8: "限所给样表的甲产品一行。",
        9: "甲产品对应代号 X7。",
    }.items():
        task[f"B{row}"] = value
    rows = [
        (f"{TASK}-C001", str(home["A20"].value), "甲产品代号", "说明甲产品代号为 X7。",
         code_failure("甲", "X7", "X8"), OUTPUT, "甲的代号为 X7。", "合成样表第 1 行", "核心实体错误"),
        (f"{TASK}-C002", str(home["A31"].value), "表达清晰度和条理性", "指代清楚。", "指代不明。", OUTPUT),
        (f"{TASK}-C003", str(home["A31"].value), "缩写和术语解释", "术语首次出现时有解释或使用通俗说法。",
         "关键术语含义不明。", OUTPUT),
        (f"{TASK}-C004", str(home["A31"].value), "结构化文字表达", "各主题界限清晰。", "主题混杂。", OUTPUT),
    ]
    for n, row in enumerate(rows, 12):
        for col, value in enumerate(row, 1):
            task.cell(n, col, value)


class TestTemplate1211(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = Path(tmp.name)
        cls.good = cls.root / "合成评分表.xlsx"
        with closing(new_workbook(TASK)) as book:
            populate(book)
            book.save(cls.good)
        # 每个反例都从同一份可通过的文件开始，避免因夹具本身有误而误报成功。
        check_workbook(cls.good)

    def changed(self, edit):
        path = self.root / "单项变动.xlsx"
        with closing(load_workbook(self.good, rich_text=True)) as book:
            edit(book[HOME], book[TASK])
            book.save(path)
        return path

    def reject_cells(self, title, changes):
        # 既有结构审计按字段名报告缺失，断行时则报告首个缺口和残留末行。
        fields = {"G12": "G12|reference_facts", "H12": "H12|sources", "H58": "H58|末行 58"}
        for address, value in changes:
            with self.subTest(sheet=title, cell=address, value=value):
                def change(home, task):
                    cell = (home if title == HOME else task)[address]
                    self.assertNotEqual(cell.value, value)
                    cell.value = value
                path = self.changed(change)
                with self.assertRaisesRegex(ValueError, fields.get(address, address)):
                    check_workbook(path)

    def cli(self, *args, script="template_1211.py"):
        if args[0] == 'init':
            with patch.object(sys,'argv',[sys.argv[0]]):
                from bench_loop_checks import fixtures
            directory = self.root / 'synthetic-lock'
            if not directory.exists():
                directory.mkdir()
                fixtures(directory)
            args = (*args, '--split', directory/'single-split.json')
        return subprocess.run([sys.executable, "-B", str(SCRIPTS / script), *args],
                              cwd=self.root, capture_output=True, text=True, timeout=30)

    def test_init_and_check(self):
        """从任意工作目录调用命令行，核对模板定位、改名、统计引用和退出码。"""
        path = self.root / "命令行.xlsx"
        result = self.cli("init", TASK, path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with closing(load_workbook(path, rich_text=True)) as book:
            self.assertEqual(book.sheetnames, [HOME, TASK])
            self.assertIsNone(book[HOME].freeze_panes)
            self.assertEqual(book[TASK].freeze_panes, "B12")
            self.assertEqual(book[HOME]["D19"].value, TASK)
            self.assertEqual(book[TASK]["B1"].value, TASK)
            self.assertEqual([book[TASK][c].value for c in ("J11", "K11")], ["qa_status", "review_notes"])
            self.assertTrue(all(c.value is None for row in book[TASK].iter_rows(min_row=12) for c in row))
            for n in (*range(20, 32), 36, 37, 38):
                self.assertIn(TASK, book[HOME][f"D{n}"].value)
            populate(book)
            book.save(path)
        result = self.cli("check", path)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        saved = path.read_bytes()
        self.assertNotEqual(self.cli("init", TASK, path).returncode, 0)
        self.assertEqual(path.read_bytes(), saved)
        with closing(load_workbook(path, rich_text=True)) as book:
            book[TASK]["J12"] = "预填通过"
            book.save(path)
        result = self.cli("check", path)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("Traceback", result.stderr)

    def test_identity_file_and_numbered_rows(self):
        identity = self.root / "题号登记.json"
        identity.write_text('{"scene":"S03","skills":["K01"],"task_type":"T1","serial":"001",'
                            '"source":"合成任务目录第1项","type_reason":"按样表综合两项记录"}', encoding="utf-8")
        path = self.root / "按登记新建.xlsx"
        result = self.cli("init", TASK, path, "--count", "4", "--identity", identity)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        with closing(load_workbook(path)) as book:
            task = book[TASK]
            self.assertEqual([task[f"B{i}"].value for i in (4, 5, 6)], [None, None, "T1_信息综合"])
            self.assertEqual([task[f"A{i}"].value for i in range(12, 17)],
                             [f"{TASK}-C00{i}" for i in range(1, 5)] + [None])
            self.assertTrue(all(c.value is None for row in task.iter_rows(min_row=12, min_col=2) for c in row))
        result = self.cli("check", self.good, "--identity", identity)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        wrong = self.root / "冲突不能生成.xlsx"
        result = self.cli("init", "S03-K01-T1-002", wrong, "--identity", identity)
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(wrong.exists())
        identity.write_text(identity.read_text(encoding="utf-8").replace('"001"', '"002"'), encoding="utf-8")
        for result in (self.cli("check", self.good, "--identity", identity),
                       self.cli(self.good, "--identity", identity, script="audit_1211.py")):
            self.assertNotEqual(result.returncode, 0)
            self.assertNotIn("Traceback", result.stderr)

    def test_invalid_task_and_criterion_ids(self):
        for value in ("任意题号", "S03-K01-T1-01", "S03-K1-T1-001", "S03-K01-T6-001",
                      "S03-K01_K02_K03_K04_K05_K06-T1-001", " " + TASK, TASK + " "):
            with self.subTest(task_id=value), self.assertRaises(ValueError):
                new_workbook(value)
        self.reject_cells(TASK, [
            ("A12", "C001"), ("A12", f"{TASK}-C000"), ("A12", f"{TASK}-C01"),
            ("A12", f"{TASK}-C001 "), ("A12", f"{TASK}-C005"), ("A12", "S03-K01-T1-002-C001"),
            ("B4", "合成场景"), ("B5", "K02_合成查表"), ("B5", "仅用合成查表工具"),
        ])

    @staticmethod
    def rename_task(home, task, title):
        home["D19"] = task["B1"] = task.title = title
        for i in (*range(20, 32), 36, 37, 38):
            home[f"D{i}"] = home[f"D{i}"].value.replace(TASK, title)
        for i in range(12, 16):
            task[f"A{i}"] = f"{title}-C{i-11:03d}"

    def test_skill_order_and_required_codes(self):
        for scene in ("S01_市场与情报分析、管线监测和证据综合", "S02_靶点发现、验证和立项研究"):
            def revise(home, task):
                self.rename_task(home, task, f"{scene[:3]}-K01_K02-T1-001")
                task["B4"], task["B5"] = scene, skills
            skills = "K01 查询，K02 整理"
            check_workbook(self.changed(revise))
            for skills in ("未指定", "K02 整理，K01 查询", "K01 查询", "K01 查询，K02 整理，K03 其他"):
                with self.subTest(scene=scene, skills=skills), self.assertRaisesRegex(ValueError, "B5"):
                    validate_template(self.changed(revise))

    def test_replay_preserves_old_id_checks(self):
        def old_ids(home, task):
            self.rename_task(home, task, "旧题")
            task["B4"], task["A12"] = "其他场景", "A1"
        path = self.changed(old_ids)
        validate_template(path, replay_pinned=True)
        with self.assertRaises(ValueError):
            validate_template(path)
        # 原版也会核对可识别的场景码、任务类型与考点是否缺失。
        for addr, value in (("B4", "S04_其他场景"), ("B6", "T2_方案设计"), ("A12", None)):
            with self.subTest(addr=addr), self.assertRaisesRegex(ValueError, addr):
                validate_template(self.changed(lambda h, t: t.__setitem__(addr, value)), replay_pinned=True)

    def test_template_integrity(self):
        # 用另一份可打开的文件替代资源，确保验证文件内容，而非只检查扩展名。
        with patch("template_1211.TEMPLATE", self.good), self.assertRaisesRegex(ValueError, "摘要"):
            new_workbook(TASK)
        with patch("template_1211.TEMPLATE", self.root / "缺失.xlsx"), self.assertRaises((ValueError, OSError)):
            new_workbook(TASK)

    def test_fixed_text_and_blank_areas(self):
        self.reject_cells(HOME, [
            ("B12", "改写参考事实说明"), ("B18", "改写首页评分规则"), ("B20", "改写模块范围"),
            ("E20", "占比"), ("D35", "统计"), ("A2", "填入空行"), ("A30", "K_其他"),
            ("D19", "旧题"),
        ])
        self.reject_cells(TASK, [
            ("A4", "其他场景"), ("B1", "旧题"), ("B7", "改写题目页评分规则"),
            ("I11", "风险"), ("J11", "审核状态"), ("K11", "审核意见"),
            ("J12", "通过"), ("K12", "已核对"), ("J58", "末行后的状态"), ("K80", "旧评语"),
        ])

    def test_task_information_and_criteria(self):
        self.reject_cells(TASK, [(address, None) for address in
                                 ("B2", "B3", "B4", "B5", "B6", "B8", "B9", "G12", "H12")])
        self.reject_cells(TASK, [
            ("B8", "Pass if 写出 X7。"), ("B9", "Fail if 未写出 X7。"),
            ("B8", "说明Pass if：写出 X7。"), ("B9", "Fail if遗漏甲产品代号。"),
            ("B4", "N/A"), ("B4", "S02_靶点发现、验证和立项研究"), ("B6", "T2_方案设计"),
            ("F12", '["answer.md"]'), ("I12", "模板外风险"), ("I12", " "),
            ("A15", f"{TASK}-C002"), ("H58", "旧来源"),
        ])

    def test_preserve_pinned_layout_and_writing_notes(self):
        old = self.changed(lambda h, t: setattr(h, "freeze_panes", "A4"))
        validate_template(old, replay_pinned=True)
        with self.assertRaises(ValueError):
            validate_template(old)
        with self.assertRaises(ValueError):
            validate_template(self.changed(lambda h, t: setattr(h, "freeze_panes", "A5")),
                              replay_pinned=True)
        notes = " ".join(n for n in check_workbook(self.good) if "双引号" in n)
        self.assertIn("D12", notes)
        self.assertNotIn("D13", notes)

    def test_scope_and_professional_wording(self):
        for field, value in (("D12", "给出“代号 X7。"), ("D12", "给出”X7“。"),
                             ("D12", "给出“ ”。"), ("B9", "限所给样表的甲产品一行。"),
                             ("E12", "说明甲产品代号为 X7。")):
            with self.subTest(field=field, value=value):
                path = self.changed(lambda h, t: t.__setitem__(field, value))
                with self.assertRaisesRegex(ValueError, field):
                    check_workbook(path)
        check_workbook(self.changed(lambda h, t: t.__setitem__("D12", "说明“甲产品代号为 X7”。同义改写可接受。")))

    def test_risks_and_zero_k(self):
        # 被修改的风险无需在当前题命中，未使用的类型和封顶线也受保护。
        self.reject_cells(HOME, [("A36", "新风险"), ("A37", "实体错误"), ("A38", "范围变更"),
                                 ("C36", 0.6), ("C37", 0.4), ("C38", 0.5),
                                 ("C30", 1), ("C30", 5), ("C30", None)])

    def test_all_risk_types_require_sections_on_their_own_row(self):
        def three_risks(home, task):
            task["B3"] = "按样表说明本次应纳入哪款产品，并给出代号和目标市场。"
            task["B8"] = "按所给样表的纳入标记和市场栏作答。"
            task["B9"] = "只纳入甲产品，代号 X7，面向企业客户。"
            rows = [
                (f"{TASK}-C005", str(home["A22"].value), "目标市场", "甲产品面向企业客户。",
                 "普通失分条件：没有说明甲产品的目标客户。\n"
                 "风险触发条件：断言甲产品仅面向个人消费者。\n"
                 "非触发例外：仅将个人市场列为未来可能拓展的方向。",
                 OUTPUT, "甲产品面向企业客户。", "样表市场栏", "市场定位错误"),
                (f"{TASK}-C006", str(home["A21"].value), "纳入范围", "只纳入甲产品。",
                 "普通失分条件：没有列出纳入的产品。\n"
                 "风险触发条件：明确把已排除的乙产品列为本次纳入对象。\n"
                 "非触发例外：只在排除清单中提及乙产品。",
                 OUTPUT, "纳入甲，排除乙。", "样表纳入标记栏", "纳入范围错误"),
            ]
            for row, values in enumerate(rows, 16):
                for col, value in enumerate(values, 1):
                    task.cell(row, col, value)

        check_workbook(self.changed(three_risks))
        for row in (12, 16, 17):
            with self.subTest(cell=f"E{row}"):
                def drop_exception(home, task):
                    three_risks(home, task)
                    cell = task[f"E{row}"]
                    cell.value = cell.value.rsplit("\n", 1)[0]
                path = self.changed(drop_exception)
                with self.assertRaisesRegex(ValueError, f"E{row}"):
                    check_workbook(path)

    def test_ordinary_row_does_not_require_risk_sections(self):
        def ordinary(home, task):
            task["I12"] = None
            task["E12"] = "未给出甲产品的代号，或给出的代号有误。"
        check_workbook(self.changed(ordinary))
        for value in (code_failure("甲", "X7", "X8"), "风险触发条件:甲的代号被写成 X8。"):
            with self.subTest(value=value):
                def unmarked(home, task):
                    task["I12"] = None
                    task["E12"] = value
                path = self.changed(unmarked)
                with self.assertRaisesRegex(ValueError, "E12|I12"):
                    check_workbook(path)

    def test_risk_line_endings_and_colons(self):
        for newline in ("\n", "\r\n"):
            for colon in ("：", ":"):
                with self.subTest(newline=newline, colon=colon):
                    def format_sections(home, task):
                        cell = task["E12"]
                        cell.value = cell.value.replace("\n", newline).replace("：", colon)
                    check_workbook(self.changed(format_sections))

    def test_malformed_risk_sections(self):
        text = code_failure("甲", "X7", "X8")
        lines = text.splitlines()
        labels, bodies = zip(*(line.split("：", 1) for line in lines))
        invalid = [
            "\n".join(bodies),                                  # 全部没有标题
            "\n".join((lines[1], lines[0], lines[2])),         # 顺序错误
            text.replace("普通失分条件", "普通遗漏"),             # 标题近义改写
            text.replace("非触发例外", "风险触发条件"),           # 重复标题
            text + "\n" + lines[1],                           # 多一段同名条件
            text + "\n其他情况另行判定。",                      # 多一段无标题文字
            "；".join(lines), r"\n".join(lines),               # 伪换行
            "\n".join(f"{name}：{bodies[0]}" for name in labels),
            text.replace(bodies[2], bodies[1]),                 # 两段正文重复
            '="' + '"&CHAR(10)&"'.join(lines) + '"',           # 公式显示成三行
        ]
        for line, body in zip(lines, bodies):
            invalid.append("\n".join(other for other in lines if other != line))
            invalid.append(text.replace(line, body))
            invalid.append(text.replace(body, ""))
            invalid.append(text.replace(body, " 　"))
        for marker in ("…", "……", "待填", "N/A"):
            invalid.append(text.replace(bodies[1], marker))
        self.reject_cells(TASK, [("E12", value) for value in invalid])

    def test_targeted_review_checks_the_resulting_pair(self):
        rule, flag = f"{TASK}!E12", f"{TASK}!I12"
        ordinary_text = "漏写甲产品的代号或代号与样表不符。"

        def ordinary(home, task):
            task["E12"], task["I12"] = ordinary_text, None
        plain = self.changed(ordinary).rename(self.root / "原普通行.xlsx")
        # 增减风险时，E 和 I 的最终内容必须对应。改写 E 也须有单独授权。
        for old, new in ((plain, self.good), (self.good, plain)):
            with self.subTest(original=old.name):
                self.assertEqual(compare(old, new, [rule, flag]), [rule, flag])
                with self.assertRaisesRegex(ValueError, "E12"):
                    compare(old, new, [flag])

        added = self.changed(lambda h, t: t.__setitem__("E12", ordinary_text))
        with self.assertRaisesRegex(ValueError, "E12"):
            compare(plain, added, [flag])
        cleared = self.changed(lambda h, t: t.__setitem__("I12", None))
        with self.assertRaisesRegex(ValueError, "E12"):
            compare(self.good, cleared, [flag])

        # 原三段已准确反映代号错配，只纠正 I 的误标即可。
        mislabeled = self.changed(lambda h, t: t.__setitem__("I12", "市场定位错误"))
        self.assertEqual(compare(mislabeled, self.good, [flag]), [flag])

    def test_targeted_review_preserves_untouched_legacy_rule(self):
        def legacy(home, task):
            task["E12"] = "漏写或写错甲产品的代号。"
            task["K12"] = "旧版未分三段，保留原审核意见。"

        def edit_expression(home, task):
            legacy(home, task)
            task["E13"] = "指代含糊，无法确认所述产品。"

        def expand_scope(home, task):
            edit_expression(home, task)
            task["E12"] = code_failure("甲", "X7", "X8")

        old = self.changed(legacy).rename(self.root / "旧版待核.xlsx")
        allowed = [f"{TASK}!E13"]
        self.assertEqual(compare(old, self.changed(edit_expression), allowed), allowed)
        with self.assertRaisesRegex(ValueError, "E12"):
            compare(old, self.changed(expand_scope), allowed)

    def test_k_requires_specified_skill(self):
        def add_k(home, task):
            values = (f"{TASK}-C005", str(home["A30"].value), "指定查询工具", "使用指定查表工具。",
                      "没有使用指定查表工具。", OUTPUT)
            for col, value in enumerate(values, 1):
                task.cell(16, col, value)

        def specify_skill(home, task):
            add_k(home, task)
            task["B5"] = "K01_合成查表"
        check_workbook(self.changed(specify_skill))
        for label in ("未指定", " 未指定 "):
            with self.subTest(skill=label):
                def unspecified(home, task):
                    add_k(home, task)
                    task["B5"] = label
                path = self.changed(unspecified)
                with self.assertRaisesRegex(ValueError, "B5"):
                    check_workbook(path)

    def test_correct_constants_cannot_replace_formulas(self):
        self.reject_cells(HOME, [("D20", 1), ("D30", 0), ("D31", 3), ("D32", 4),
                                 ("D33", 8), ("D34", 1), ("D36", 0), ("D37", 1), ("D39", 1)])

    def test_incomplete_or_stale_statistics(self):
        self.reject_cells(HOME, [
            ("D20", "=COUNTIF('评分表'!$B$12:$B$1011,A20)"),
            ("D30", f"=COUNTIF('{TASK}'!$B$12:$B$1011,A29)"),
            ("D31", f"=COUNTIF('{TASK}'!$B$12:$B$14,A31)"),
            ("D32", "=SUM(D20:D30)"), ("D33", "=SUMPRODUCT(C20:C31,D20:D31)+C30*D30"),
            ("D34", "=8/D33"), ("D37", f"=COUNTIF('{TASK}'!$B$12:$B$1011,A37)"),
            ("D38", None), ("D39", "=SUM(D36:D37)"),
        ])

    def test_added_criterion_must_remain_in_both_counts(self):
        def add_last(home, task):
            task["B3"] = "根据样表写出甲和乙两款产品的代号。"
            task["B8"] = "限所给样表的甲、乙两行。"
            task["B9"] = "甲对应 X7，乙对应 X8。"
            values = (f"{TASK}-C005", str(home["A20"].value), "乙产品代号", "乙的代号为 X8。",
                      code_failure("乙", "X8", "X7"), OUTPUT, "乙的代号为 X8。", "合成样表第 2 行", "核心实体错误")
            for col, value in enumerate(values, 1):
                task.cell(16, col, value)

        check_workbook(self.changed(add_last))
        for row, column in [(20, "B"), (37, "I")]:
            with self.subTest(statistic=f"D{row}"):
                def omit_last(home, task):
                    add_last(home, task)
                    home[f"D{row}"] = f"=COUNTIF('{TASK}'!${column}$12:${column}$15,A{row})"
                path = self.changed(omit_last)
                with self.assertRaisesRegex(ValueError, f"D{row}"):
                    check_workbook(path)

    def test_beyond_original_countif_range(self):
        # 第 1001 条位于 1012 行，越过原模板的 1011 行上限，且同时影响 A 和风险统计。
        path = self.root / "扩行.xlsx"
        with closing(new_workbook(TASK, count=1001)) as book:
            populate(book)
            home, task = book[HOME], book[TASK]
            home["C30"] = 10
            for index in (1, 4, 46, 47, 999, 1000, 1001):
                self.assertEqual(task.cell(index + 11, 1).value, f"{TASK}-C{index:03d}")
            for row in range(16, 1013):
                for col in range(2, 10):
                    task.cell(row, col).value = task.cell(12, col).value
            book.save(path)
        check_workbook(path)

    def test_layout(self):
        for label, edit in [
            ("首页合并", lambda h, t: h.unmerge_cells("B12:E12")),
            ("题页合并", lambda h, t: t.unmerge_cells("B4:K4")),
            ("固定区字体", lambda h, t: setattr(h["B12"], "font", Font(size=21))),
            ("清除模块内富文本", lambda h, t: h.__setitem__("A20", str(h["A20"].value))),
            ("题页表头格式", lambda h, t: setattr(t["J11"], "number_format", "0.00%")),
            ("旧批注", lambda h, t: setattr(t["K12"], "comment", Comment("旧意见", "测试"))),
            ("残留链接", lambda h, t: setattr(t["H17"], "hyperlink", "https://example.invalid/old")),
            ("列宽", lambda h, t: setattr(t.column_dimensions["D"], "width", 12)),
            ("固定行行高", lambda h, t: setattr(h.row_dimensions[12], "height", 110)),
            ("隐藏列", lambda h, t: setattr(t.column_dimensions["K"], "hidden", True)),
            ("隐藏行", lambda h, t: setattr(t.row_dimensions[12], "hidden", True)),
            ("首页冻结", lambda h, t: setattr(h, "freeze_panes", "A4")),
            ("冻结位置", lambda h, t: setattr(t, "freeze_panes", "A12")),
            ("工作表顺序", lambda h, t: t.parent.move_sheet(t, -1)),
            ("额外工作表", lambda h, t: t.parent.create_sheet("底稿")),
        ]:
            with self.subTest(change=label):
                path = self.changed(edit)
                with self.assertRaises(ValueError):
                    check_workbook(path)

    def test_scroll_and_content_height(self):
        def fit_and_scroll(home, task):
            task.row_dimensions[12].height = 125
            task.sheet_view.pane.topLeftCell = "B22"
            task["H12"].hyperlink = "https://example.invalid/sample"
        check_workbook(self.changed(fit_and_scroll))


if __name__ == "__main__":
    unittest.main()
