"""制答前核对两份独立审题记录与实际原问、题面，不裁定科学结论。"""
import argparse
import hashlib
import json
import subprocess
import sys
from pathlib import Path

from evidence_trace import ensure, local, meaningful, read
from review_checks import content_key, identity
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from loop_guard import Gate, sha
from task_identity import parse_task_id, read_identity


CHECKS = {
    "intent": ("原问覆盖", "限定条件", "原问等价性", "任务增减", "真实需求保留"),
    "science": ("可比性", "推断强度", "代表性", "数值依据", "选材偏倚",
                "评测目标有效性", "潜在捷径", "非目标因素干扰"),
}


def material(path):
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig")
    ensure(meaningful(text), f"{path.name} 为空或占位")
    return hashlib.sha256(raw).hexdigest(), content_key(text)


def reason(text):
    return meaningful(text) and content_key(text).casefold().strip("。.!！") not in {
        "", "无", "同上", "不适用", "符合", "通过", "ok", "略", "已核"}


def validate(original, question, root, authors, *, task, revision=None, identity_path=None):
    parse_task_id(task)
    identity_path = identity_path or root / "task_identity.json"
    reports, missing = {}, []
    for role in CHECKS:
        try:
            reports[role] = read(local(root, f"{role}/review.json"))
        except (OSError, ValueError) as exc:
            missing.append((role + '.review', f'{role} 审题原件不可用 {exc}'))
    gate = Gate(root, 'question', task, revision or sha(question.read_bytes()),
                [original, question, identity_path], reports,
                [r.get('reviewer') for r in reports.values() if isinstance(r, dict)],
                question.read_text(encoding='utf-8-sig'))
    with gate.capture():
        if missing:
            gate.reports.extend(missing)
            raise ValueError('、'.join(reason for _, reason in missing))
        read_identity(identity_path, task, original.read_text(encoding="utf-8-sig"))
        result = _validate(original, question, root, authors, reports)
        gate.approve()
    return result


def _validate(original, question, root, authors, reports):
    ensure(authors and all(map(meaningful, authors)), "缺制题者或修订者标识")
    people = {identity(name) for name in authors}
    original_hash, source = material(original)
    question_hash, candidate = material(question)
    baselines = set()
    blockers = []
    for role, required in CHECKS.items():
        review = reports[role]
        ensure(isinstance(review, dict) and review.get("role") == role, f"{role} 角色不符")
        ensure(meaningful(review.get("reviewer")), f"{role} 缺审查人标识")
        who = identity(review["reviewer"])
        ensure(who not in people, "审题者须与制题者、修订者及另一名审题者独立")
        people.add(who)
        baseline_hash, baseline = material(local(root, f"{role}/baseline.txt"))
        ensure(baseline not in baselines, "两份初判内容重复")
        baselines.add(baseline)
        for key, expected in (("original", original_hash), ("question", question_hash),
                              ("baseline", baseline_hash)):
            ensure(review.get(key + "_sha256") == expected, f"{role} 的 {key} 版本不符")
        checks = review.get("checks")
        ensure(isinstance(checks, dict) and set(checks) == set(required),
               f"{role} 检查项不符，应包含 {'、'.join(required)}")
        for name in required:
            item = checks[name]
            ensure(isinstance(item, dict) and reason(item.get("reason")), f"{name} 缺依据")
            status = item.get("status")
            ensure(status in ("通过", "退回", "待核"), f"{name} 缺明确判定")
            if status != "通过":
                blockers.append(f"{name} {status}")
        if role == "intent" and checks["原问等价性"]["status"] == "通过":
            # 只描述答题路径，审题时不向审查者提供候选答案。
            routes = review.get("equivalence")
            ensure(isinstance(routes, list) and routes, "缺双向等价性核查")
            for row in routes:
                ensure(isinstance(row, dict) and meaningful(row.get("original_quote"))
                       and meaningful(row.get("question_quote")) and reason(row.get("minimal_path"))
                       and reason(row.get("reverse_reason")),
                       "缺少原问最简路径或反向检查依据")
                ensure(content_key(row["original_quote"]) in source
                       and content_key(row["question_quote"]) in candidate, "等价性引文与原问或题面不符")
                ensure(row.get("covers_original") is True and row.get("accepts_original") is True,
                       "正向漏答或反向增加必答任务，退回审题")
        if review.get("issues") != [] or review.get("approved") is not True:
            blockers.append(f"{role} 未通过或仍有未决问题")
    ensure(not blockers, "，".join(blockers))
    return question_hash


def pilot_prompt(args, digest):
    """含评分的任务通过双审后，仅把本题的输入提示交给用户。"""
    tool = Path(__file__).resolve().parents[2] / "ls-research-rubric/scripts/pilot_manual.py"
    ensure(sha(args.question.read_bytes()) == digest, "审题后题面变动，须重新审题")
    result = subprocess.run(
        [sys.executable, "-B", tool, args.question, args.pilot_directory,
         "--task", args.task, "--conditions-file", args.conditions_file],
        capture_output=True, text=True, encoding="utf-8")
    ensure(result.returncode == 0, result.stderr.strip() or "请核对本题私有目录及作答条件")
    status = json.loads(result.stdout)
    ensure(isinstance(status, dict) and meaningful(status.get("prompt")), "缺少本题收卷提示")
    return status["prompt"]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("question", type=Path)
    parser.add_argument("root", type=Path)
    parser.add_argument("--author", action="append", required=True)
    parser.add_argument("--task", required=True, help="与答案和评分端相同的固定题号")
    parser.add_argument("--identity", type=Path, help="默认用审题目录下的 task_identity.json")
    parser.add_argument("--revision", help="题面版本，默认取题面文件摘要")
    parser.add_argument("--pilot-directory", type=Path, help="含评分任务的本题私有收卷目录")
    parser.add_argument("--conditions-file", type=Path, help="与 --pilot-directory 同用，提供已确定的作答条件")
    args = parser.parse_args()
    if (args.pilot_directory is None) != (args.conditions_file is None):
        parser.error("--pilot-directory 和 --conditions-file 必须同时提供")
    try:
        digest = validate(args.original, args.question, args.root, args.author,
                          task=args.task, revision=args.revision, identity_path=args.identity)
    except (OSError, ValueError) as exc:
        sys.exit(f"暂停制答或题面交付，核查审题记录。{exc}")
    if args.pilot_directory is None:
        print(f"两份审题记录与版本一致。题面 SHA-256 {digest}")
    else:
        try:
            print(pilot_prompt(args, digest))
        except (OSError, ValueError) as exc:
            sys.exit(f"双审通过，但未能取得试答提示。{exc}")
