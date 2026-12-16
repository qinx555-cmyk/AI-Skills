"""用临时登记表验证题号来源、交接和试答前的拦截，不查询真实答卷或联网。"""
from contextlib import closing
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from openpyxl import Workbook, load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import task_identity as ti
with patch.object(sys, "argv", [sys.argv[0]]):
    import bench_loop_checks as fx
from template_1211 import new_workbook
import pilot_api


TASK = "S02-K04_K07-T3-042"
QUESTION = "甲系统何处出错？能区分接口与输入吗？"
REASON = "主要任务是诊断系统错误并比较两种原因。"
SKILLS = "主：K04 甲\nlifescience-one-zh\n辅：K07 乙\nlifescience-two-zh"


class TaskIdentity(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.path = self.root / "Documents" / ti.REGISTRY.name
        self.path.parent.mkdir()
        registry = patch.object(ti, "REGISTRY", self.path)
        registry.start()
        self.addCleanup(registry.stop)
        self.write_registry()

    def write_registry(self, *, duplicate=False, code=42, skills=SKILLS, scene="S02"):
        with closing(Workbook()) as book:
            book.active.title = "S01"
            book.create_sheet("S02")
            for sheet in book:
                sheet.append(ti.HEADERS)
            # 故意使行号、C 列编号和 A 列序号不同。
            book["S02"].append((code, scene + "\n合成场景", "12 合成分类", skills, QUESTION, "分析"))
            if duplicate:
                book["S01"].append((2, "S01\n其他", "02", skills, QUESTION, "分析"))
            book.save(self.path)

    def test_registration_to_workbook(self):
        original = self.root / "原问.txt"
        original.write_text(QUESTION + "\n", encoding="utf-8-sig")
        path = self.root / "task_identity.json"
        command = [sys.executable, "-B", ROOT / "task_identity.py", original,
                   "--task-type", "T3", "--reason", REASON, "--out", path]
        result = subprocess.run(command, capture_output=True, text=True, env=dict(os.environ, HOME=str(self.root)))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), TASK)
        record = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(record["original"], QUESTION)
        self.assertTrue(record["source"].endswith("#S02!A2:F2"))
        self.assertEqual(record["type_reason"], REASON)
        self.assertEqual(record["skills"], ["K04", "K07"])
        with closing(new_workbook(TASK, 11, identity=path)) as book:
            home, task = book.worksheets
            self.assertEqual([home["D19"].value, task.title, task["B1"].value], [TASK]*3)
            self.assertEqual([task[f"B{i}"].value for i in (4,5,6)],
                             ["S02_合成场景", SKILLS, "T3_问题诊断"])
            self.assertEqual([task[f"A{i}"].value for i in range(12,23)],
                             [f"{TASK}-C{i:03d}" for i in range(1,12)])

    def test_strict_ranges_and_order(self):
        for value in ("S01-K01-T1-001", "S08-K26-T5-100", "S02-K07_K04-T3-042"):
            self.assertEqual(ti.build_task_id(**ti.parse_task_id(value)), value)
        for value in ("SAMPLE-000000-N1", TASK+"-C001", "S00-K01-T1-001", "S09-K01-T1-001",
                      "S01-K00-T1-001", "S01-K27-T1-001", "S01-K01_K01-T1-001",
                      "S01-K01-T0-001", "S01-K01-T6-001", "S01-K01-T1-000",
                      "S01-K01-T1-101", "S01-K01-T1-００１", "S01-K01-T1-001\n"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                ti.parse_task_id(value)

    def test_no_guessing(self):
        for text in (QUESTION[:-1], "改写后的问题", QUESTION.replace("接口", "接 口")):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "匹配 0 行"):
                ti.resolve(text, "T1", REASON)
        with self.assertRaisesRegex(ValueError, "依据"):
            ti.resolve(QUESTION, "T1", "待核")
        self.write_registry(duplicate=True)
        with self.assertRaisesRegex(ValueError, "匹配 2 行"):
            ti.resolve(QUESTION, "T3", REASON)
        for change in [dict(code=0), dict(code=True), dict(code=101), dict(scene="S01"),
                       dict(skills=""), dict(skills=SKILLS.replace("K07","K04"))]:
            self.write_registry(**change)
            with self.subTest(change=change), self.assertRaises(ValueError):
                ti.resolve(QUESTION, "T3", REASON)

    def test_recheck_source_and_pinned_snapshot(self):
        registration = ti.resolve(QUESTION, "T3", REASON)
        data = dict(task_id=TASK, task_identity=registration, handoff=dict(original=QUESTION))
        ti.verify_upstream(data)
        for key, value in (("serial", "008"), ("source", "其他行"), ("skill_text", "K04 K07"),
                           ("original", "新原问"), ("skills", ["K07", "K04"])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                ti.verify_upstream(dict(data, task_identity=dict(registration, **{key:value})))
        with self.assertRaisesRegex(ValueError, "不能改用其他场景"):
            ti.verify_upstream(dict(data, task_id=fx.TASK, task_identity=dict(
                ti.parse_task_id(fx.TASK), source="另一目录", type_reason=REASON)))
        self.write_registry(code=8)
        with self.assertRaisesRegex(ValueError, "008"):
            ti.verify_upstream(data)
        self.path.unlink()
        with self.assertRaisesRegex(ValueError, "无法读取"):
            ti.verify_upstream(data)
        self.assertEqual(ti.verify_upstream(data, pinned=True), registration)

    def test_role_names_and_k_criterion(self):
        info = ti.resolve(QUESTION, "T3", REASON)
        b4, b5, b6 = ti.metadata_fields(info)
        for changed in (b5.replace("主", "辅"), b5.replace("甲", "丙"), b5.replace("one", "two")):
            with self.assertRaisesRegex(ValueError, "B5"):
                ti.validate_metadata(TASK, b4, changed, b6, identity=info)
        key = ti.criterion_id(TASK, 1)
        slugs = ["lifescience-two-zh", "lifescience-one-zh"]
        ti.verify_required_skills(info, {key:dict(required_skills=slugs)}, {key})
        for bad in (slugs[:1], slugs+[slugs[0]], ["其他调用"]):
            with self.assertRaisesRegex(ValueError, "required_skills"):
                ti.verify_required_skills(info, {key:dict(required_skills=bad)}, {key})
        with self.assertRaisesRegex(ValueError, "一条 K"):
            ti.verify_required_skills(info, {}, set())

    def test_bad_rubric_blocked_before_any_api_call(self):
        fx.fixtures(self.root)
        path = self.root / "table.xlsx"
        clean = path.read_bytes()
        (self.root / "可答性.json").write_text("{}", encoding="utf-8")
        for address, wrong in (("A12", TASK + "-C001"), ("B3", "同一题号的另一版题面")):
            path.write_bytes(clean)
            with closing(load_workbook(path, rich_text=True)) as book:
                book[fx.TASK][address] = wrong
                book.save(path)
            with patch.object(pilot_api, "search_provider", side_effect=AssertionError("不能请求检索工具")), \
                 self.assertRaisesRegex(ValueError, address):
                pilot_api.run(None, self.root, fx.TASK, "v1", fx.Q, self.root/"answer.md", path, "离线")
            self.assertFalse((self.root / "抽签.json").exists())


if __name__ == "__main__":
    unittest.main()
