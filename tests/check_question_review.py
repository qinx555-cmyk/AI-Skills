"""用临时合成数据检查审题凭据。测试文件不作为真实审题记录。"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1] / "benchmark-method-design" / "scripts"
sys.path.insert(0, str(SCRIPTS))
from check_question import validate


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class TestQuestionReview(unittest.TestCase):
    task = "S03-K01-T1-001"

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.registration = dict(scene="S03", skills=["K01"], task_type="T1", serial="001",
                                 type_reason="按样表综合两项记录", source="合成任务目录第1项")
        (self.root / "task_identity.json").write_text(
            json.dumps(self.registration, ensure_ascii=False), encoding="utf-8")
        self.original = self.root / "original.txt"
        self.question = self.root / "question.txt"
        self.original.write_text("两地报告率差多少，能否归因？", encoding="utf-8")
        self.question.write_text("按两地原定义计算报告率粗差，讨论归因限制。", encoding="utf-8")
        self.records = {}
        for role, items in (("intent", ("原问覆盖", "限定条件", "原问等价性", "任务增减", "真实需求保留")),
                            ("science", ("可比性", "推断强度", "代表性", "数值依据", "选材偏倚",
                                         "评测目标有效性", "潜在捷径", "非目标因素干扰"))):
            directory = self.root / role
            directory.mkdir()
            baseline = directory / "baseline.txt"
            baseline.write_text(f"测试用独立初判 {role}", encoding="utf-8")
            self.records[role] = dict(
                role=role, reviewer=f"test-{role}", original_sha256=digest(self.original),
                question_sha256=digest(self.question), baseline_sha256=digest(baseline),
                checks={k: dict(status="通过", reason=f"仅测试 {k}") for k in items},
                issues=[], approved=True)
            if role == "intent":
                self.records[role]["equivalence"] = [
                    dict(original_quote="报告率差多少", question_quote="报告率粗差",
                         minimal_path="按同一口径求差", reverse_reason="原问也要求给差值",
                         covers_original=True, accepts_original=True),
                    dict(original_quote="能否归因", question_quote="讨论归因限制",
                         minimal_path="列出影响归因的因素", reverse_reason="可给有据的否定",
                         covers_original=True, accepts_original=True)]
            self.save(role)

    def save(self, role):
        (self.root / role / "review.json").write_text(
            json.dumps(self.records[role], ensure_ascii=False), encoding="utf-8")

    def check(self):
        return validate(self.original, self.question, self.root, ["test-a", "test-b"], task=self.task)

    def test_matching_reviews(self):
        self.assertEqual(self.check(), digest(self.question))

    def run_cli(self, *options):
        return subprocess.run(
            [sys.executable, "-B", SCRIPTS / "check_question.py", self.original, self.question,
             self.root, "--author", "test-a", "--task", self.task, *options],
            cwd=self.root, capture_output=True, text=True, encoding="utf-8", timeout=30)

    def test_pilot_prompt_only_after_dual_review(self):
        conditions = self.root / "作答条件.txt"
        conditions.write_text("仅使用题内资料，不允许外部检索。", encoding="utf-8")
        private = self.root / "收卷"
        options = ("--pilot-directory", private, "--conditions-file", conditions)
        normal = self.run_cli()
        self.assertEqual(normal.returncode, 0, normal.stderr)
        self.assertIn(digest(self.question), normal.stdout)
        self.assertNotIn("试答", normal.stdout)
        for incomplete in (options[:2], options[2:]):
            proc = self.run_cli(*incomplete)
            self.assertEqual(proc.returncode, 2)
            self.assertIn("必须同时提供", proc.stderr)
        self.assertFalse(private.exists())
        proc = self.run_cli(*options)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        for part in ("题目已确定", self.task, self.question.read_text(encoding="utf-8"),
                     "0/3", "【模型 A】", "【模型 B】", "【模型 C】"):
            self.assertIn(part, proc.stdout)
        self.assertNotIn('"prompt"', proc.stdout)
        self.assertNotIn(self.original.read_text(encoding="utf-8"), proc.stdout)

    def test_failed_review_never_opens_pilot(self):
        self.records["science"]["approved"] = False
        self.save("science")
        private = self.root / "收卷"
        conditions = self.root / "作答条件.txt"
        conditions.write_text("只用题内资料。", encoding="utf-8")
        proc = self.run_cli("--pilot-directory", private, "--conditions-file", conditions)
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("science", proc.stderr)
        self.assertFalse(private.exists())
        self.assertNotIn("0/3", proc.stdout)

    def test_bidirectional_equivalence(self):
        record = self.records["intent"]
        rows = record["equivalence"]
        for bad in ([], [dict(rows[0], accepts_original=False)],
                    [dict(rows[1], covers_original=False)],
                    [dict(rows[0], question_quote="题外条件")],
                    [dict(rows[0], reverse_reason="同上")],
                    [dict(rows[0], minimal_path="待核")]):
            with self.subTest(rows=bad):
                record["equivalence"] = bad
                self.save("intent")
                with self.assertRaisesRegex(ValueError, "双向|反向|引文"):
                    self.check()

    def test_rejection_or_uncertainty_overrides_approval(self):
        for role, record in self.records.items():
            for name, item in record["checks"].items():
                for status in ("退回", "待核"):
                    with self.subTest(role=role, name=name, status=status):
                        item["status"] = status
                        self.save(role)
                        with self.assertRaisesRegex(ValueError, name):
                            self.check()
                item["status"] = "通过"
            self.save(role)

    def test_documents_bound_individually(self):
        for path in (self.original, self.question, *self.root.glob("*/baseline.txt")):
            with self.subTest(file=path):
                before = path.read_bytes()
                path.write_bytes(before + b"!")
                with self.assertRaisesRegex(ValueError, "版本不符"):
                    self.check()
                path.write_bytes(before)

    def test_incomplete_or_conflicted(self):
        for changes in (dict(reviewer=" TEST-B "), dict(reviewer="TEST-INTENT"),
                        dict(issues=["仍缺材料"]), dict(approved=1), dict(role="intent")):
            with self.subTest(changes=changes):
                self.records["science"] = dict(self.records["science"], **changes)
                self.save("science")
                with self.assertRaises(ValueError):
                    self.check()
                self.records["science"].update(reviewer="test-science", issues=[],
                                               approved=True, role="science")
        checks = self.records["science"]["checks"]
        checks["可比性"]["reason"] = " "
        self.save("science")
        with self.assertRaisesRegex(ValueError, "缺依据"):
            self.check()
        del checks["可比性"]
        self.save("science")
        with self.assertRaisesRegex(ValueError, "检查项不符"):
            self.check()
        (self.root / "science" / "review.json").unlink()
        with self.assertRaises(ValueError):
            self.check()

    def test_reused_initial_assessment(self):
        baseline = self.root / "science" / "baseline.txt"
        baseline.write_bytes((self.root / "intent" / "baseline.txt").read_bytes() + b"\n")
        self.records["science"]["baseline_sha256"] = digest(baseline)
        self.save("science")
        with self.assertRaisesRegex(ValueError, "初判内容重复"):
            self.check()


if __name__ == "__main__":
    unittest.main()
