"""三个离线回归例。只写临时目录，独立运行，stdout 可跨版本逐字比较。"""
from contextlib import redirect_stdout
from copy import deepcopy
from io import StringIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

with patch.object(sys, "argv", [sys.argv[0]]):
    import bench_loop_checks as fx

from check_release import validate as release, freeze_id
from evidence_trace import fields
from review_checks import calculate
sys.path.insert(0, str(fx.up))
from check_question import validate as review


def reject(fn, message):
    try:
        fn()
    except ValueError as exc:
        if message in str(exc):
            return str(exc)
        raise
    raise AssertionError(f"未拒绝 {message}")


def question():
    # 原问的合法最简作答不能被改写排除。沿用合成题的双人审查格式。
    from check_question_review import TestQuestionReview
    sample = TestQuestionReview()
    try:
        sample.setUp()
        sample.original.write_text("样表两组各有多少件？差异能否归因？", encoding="utf-8")
        sample.question.write_text("按样表列出两组件数，判断能否归因并说明局限。", encoding="utf-8")
        for i, (a, b, path, reason) in enumerate([
                ("两组各有多少件", "两组件数", "逐组抄录件数", "原问要求两组各自的数量"),
                ("差异能否归因", "判断能否归因并说明局限", "指出缺少对照", "说明局限足以回答归因问题")]):
            sample.records["intent"]["equivalence"][i].update(
                original_quote=a, question_quote=b, minimal_path=path, reverse_reason=reason)
        for role, row in sample.records.items():
            row.update(original_sha256=fx.sha(sample.original), question_sha256=fx.sha(sample.question))
            sample.save(role)
        result = sample.check()
        if result != fx.sha(sample.question):
            raise AssertionError("返回的题面摘要错误")
        with fx.probe_dir(sample.root) as d:
            sample.records["intent"]["equivalence"][1]["accepts_original"] = False
            fx.put(d/"intent/review.json", sample.records["intent"], seal=False)
            fail = reject(lambda: review(d/"original.txt", d/"question.txt", d, ["test-a"],
                                         task=sample.task), "反向增加")
        return [result, fail]
    finally:
        sample.doCleanups()


def numbers(root):
    def verify(raw, denominator, result):
        quote = f"甲组占 {result}%"
        calc = dict(op="percent", inputs=[dict(evidence_id="E", value=v) for v in ("9", denominator)],
                    result=result, places=len(result.partition(".")[2]), unit="%")
        calculate(dict(quote=quote, calculation=calc, evidence_ids=["E"]), {"E": {"excerpt": raw}},
                  root, fields, captures={"E": raw}, body=quote)
        return quote
    return [verify("9/40", "40", "22.5"),
            reject(lambda: verify("9/40,000", "40", "22.5"), "复算原数"),
            verify("9/40,000", "40000", "0.0225"),
            reject(lambda: verify("9/40,000", "40000", "0.0224"), "独立复算不符")]


def rubric(root):
    _, sample = fx.fixtures(root)
    sample = fx.two_risks(root, sample)
    def run(d, item, **kwargs):
        item["review"]["trace_sha256"] = fx.digest(item)
        buf = StringIO()
        with redirect_stdout(buf):
            release(item, d/"answer.md", d/"table.xlsx", root=d, **kwargs)
        return next(s for s in buf.getvalue().splitlines() if "验收记录校验通过" in s)
    path = root / "frozen.json"
    valid = run(root, deepcopy(sample), write_manifest=path)
    replay = dict(deepcopy(sample), scope="score")
    replayed = run(root, replay, manifest=path, expect_manifest=fx.sha(path), expect_freeze=freeze_id(sample))
    with fx.probe_dir(root) as d:
        wrong = deepcopy(sample)
        wrong["multi_risk"][0]["final"] = 0.6
        bad = reject(lambda: run(d, wrong), "封顶错误")
    return [valid, replayed, bad]


if __name__ == "__main__":
    with TemporaryDirectory(prefix="skill-example-") as tmp:
        for key, data in [("审题", question()), ("原数", numbers(Path(tmp))), ("评分", rubric(Path(tmp)))]:
            print(json.dumps({key: data}, ensure_ascii=False))
