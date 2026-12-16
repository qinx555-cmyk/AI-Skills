"""生成 1211 内部验收草稿片段。只读工作簿或锁票材料，不填写审阅意见与判定。"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

from openpyxl import load_workbook

from evidence_trace import read
from fair_review import VARIANTS
from inspect_pilot import inspect
from template_1211 import check_workbook


def trial():
    return dict(edit="", submission="", evidence="", expected="", actual="",
                expected_hits=[], hits=[], hit_quotes={}, final=None)


def boundary(kind):
    if kind == "group":
        tests = {key: trial() for key in ("omit", "swap", "sort", "alias", "drop")}
        tests["omit"].update(object="", field="")
        tests["swap"].update(object="", other="", field="")
        tests["drop"].update(object="")
        for name in ("sort", "alias"):
            tests[name].update(targets=[])
        return dict(objects=[], fields=[], cells={}, tests=tests)
    if kind not in ("choice", "unknown"):
        raise ValueError("未知分支")
    tests = {}
    for key in ("minimum", "missing", "mismatch", "optional" if kind == "choice" else "plan"):
        case = trial()
        case["matches"] = {"D": "", "E": ""}
        if key in ("missing", "mismatch", "plan"):
            case["change"] = dict(before="", after="")
        tests[key] = case
    return dict(id="", kind=kind, minimum="", pass_quote="", fail_quote="", tests=tests)


def table(path):
    check_workbook(path)
    checks, fair = {}, {}
    with closing(load_workbook(path)) as book:
        page = book.worksheets[1]
        for row in page.iter_rows(min_row=12, max_col=8):
            key, module = row[0].value, row[1].value
            if not key:
                continue
            if key in checks:
                raise ValueError("考点 ID 重复")
            cell = row[7]
            entry = dict(basis="", source=cell.value or "", aligned=False, negative=trial())
            if module.startswith(("K_", "L_")):
                entry["task_basis"] = ""
                if module.startswith("K_"):
                    entry.update(missing=trial(), required_skills=[])
            else:
                if cell.hyperlink:
                    entry["target"] = cell.hyperlink.target
                entry["links"] = {k: [] for k in "DEG"}
                fair[key] = dict(basis="", tests={}, skip={}, wrong=trial())
            checks[key] = entry
        return dict(task_id=page.title, checks=checks,
                    boundaries=dict(groups=[], paths=[]),
                    fairness=dict(handoff_check="", rows=fair, cases={}, alternatives={}),
                    review=dict(approved=False, rubric_sha256=sha256(path.read_bytes()).hexdigest()))


def locked(record):
    work = inspect(read(record), record.parent)
    return dict(crosscheck={key: dict(signals=value, flags=[], finding="")
                            for key, value in work["signals"].items()},
                by_paper={str(item["paper"]): dict(losses={
                    key: dict(cause="", evidence="", reason="") for key in item["losses"]},
                    events=item["environment"]) for item in work["trials"]})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--table", type=Path, help="本版默认权重新表")
    modes.add_argument("--boundary", choices=("group", "choice", "unknown"))
    modes.add_argument("--variant", choices=sorted(VARIANTS))
    modes.add_argument("--locked", type=Path, help="已有九张锁票的验收记录")
    args = p.parse_args()
    try:
        if args.table:
            out = table(args.table)
        elif args.boundary:
            out = boundary(args.boundary)
        elif args.variant:
            out = dict(kind=args.variant, reason="", base=trial(), variant=trial())
            if args.variant == "source":
                out["locator"] = ""
            if args.variant == "context":
                out.update(scope="", application="")
        else:
            out = locked(args.locked)
        print(json.dumps(out, ensure_ascii=False, indent=2))
    except (LookupError, OSError, ValueError, TypeError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
