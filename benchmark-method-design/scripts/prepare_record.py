"""生成未审草稿或文件凭据，输出至标准输出。永不修改记录、签署或代填判断。"""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from check_question import CHECKS, material
from evidence_trace import local, meaningful
from task_identity import read_identity


def question_record(role, original, candidate, baseline):
    hashes = {k + "_sha256": material(p)[0] for k, p in
              (("original", original), ("question", candidate), ("baseline", baseline))}
    row = dict(role=role, reviewer="", **hashes, issues=[], approved=False,
               checks={k: dict(status="待核", reason="") for k in CHECKS[role]})
    if role == "intent":
        row["equivalence"] = [dict(original_quote="", question_quote="", minimal_path="",
                                   reverse_reason="", covers_original=None, accepts_original=None)]
    return row


def answer_record(task_id, revision, original, candidate, mode, needs, *, identity=None):
    if not all(map(meaningful, [task_id, revision, *needs])) or len(set(needs)) != len(needs):
        raise ValueError("题号、版本或小问编号缺失或重复")
    for file in (original, candidate):
        material(file)
    plan = dict(schema="bench-handoff-v1", original=original.read_bytes().decode("utf-8-sig"),
                ability="", difficulty_source="", mode="", materials="", retrieval="pending",
                minimum_answer="", minimum_by_need=dict.fromkeys(needs, ""))
    registration = read_identity(identity or original.with_name("task_identity.json"),
                                 task_id, plan["original"])
    row = dict(task_id=task_id, task_identity=registration, revision=revision, mode=mode, cutoff="", authors=[],
               question=candidate.read_bytes().decode("utf-8-sig"), issues=[], handoff=plan,
               requirements={q: [] for q in needs},
               openness={q: dict(access="", alternatives=[]) for q in needs},
               sources={}, evidence={}, claims={},
               review=dict(reviewer="", approved=False, evidence="", evidence_sha256="",
                           sha256="", trace_sha256=""))
    if mode == "synthesis":
        row["production"] = dict(drafts={}, research={}, judge="", initial={}, supplements={}, ruling={})
    return row


def receipt(root, path):
    file = local(root, path)
    return dict(path=path, sha256=sha256(file.read_bytes()).hexdigest())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="stage", required=True)
    q = sub.add_parser("question", help="初判封存后，各角色单独生成未审表")
    q.add_argument("role", choices=CHECKS)
    a = sub.add_parser("answer", help="生成空白制答及交接记录")
    a.add_argument("task_id")
    a.add_argument("revision")
    a.add_argument("mode", choices=("direct", "synthesis", "reuse"))
    for cmd in (q, a):
        cmd.add_argument("original", type=Path)
        cmd.add_argument("candidate", type=Path)
    q.add_argument("baseline", type=Path)
    a.add_argument("needs", nargs="+")
    a.add_argument("--identity", type=Path, help="默认用原问同目录下的 task_identity.json")
    f = sub.add_parser("receipt", help="实存文件的相对路径和 SHA-256")
    f.add_argument("root", type=Path)
    f.add_argument("path")
    options = vars(parser.parse_args())
    factory = {"question": question_record, "answer": answer_record, "receipt": receipt}
    func = factory[options.pop("stage")]
    try:
        print(json.dumps(func(**options), ensure_ascii=False, indent=2))
    except (OSError, ValueError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
