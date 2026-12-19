"""生成 1211 内部验收草稿片段。只读工作簿或锁票材料，不填写审阅意见与判定。"""
import argparse
from contextlib import closing
from hashlib import sha256
import json
from pathlib import Path

from openpyxl import load_workbook

from calibration_scope import draft as stage_draft
from evidence_trace import read
from focused_review import seed
from calibration_bundles import draft as bundle_draft
from fair_review import VARIANTS
from inspect_pilot import inspect
from template_1211 import check_workbook
from weight_review import draft, profile


def trial():
    return dict(edit="", submission="", evidence="", expected="", actual="",
                expected_hits=[], hits=[], hit_quotes={}, final=None)


def isolation():
    """只给制卷人预留相邻项证据，不填写预期或复核结论。"""
    return dict(basis_sha256="", kept=[])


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
        home, page = book.worksheets
        weights = {name: value for name, _, value in home.iter_rows(
            min_row=20, max_row=31, max_col=3, values_only=True)}
        plan, review = draft(profile(page.iter_rows(min_row=12, max_col=2, values_only=True), weights))
        for row in page.iter_rows(min_row=12, max_col=8):
            key, module = row[0].value, row[1].value
            if not key:
                continue
            if key in checks:
                raise ValueError("考点 ID 重复")
            cell = row[7]
            entry = dict(basis="", source=cell.value or "", aligned=False, negative=dict(trial(), scope=[key]))
            if module.startswith(("K_", "L_")):
                entry["task_basis"] = ""
                entry["negative"]["isolation"] = isolation()
                if module.startswith("K_"):
                    entry.update(missing=dict(trial(), scope=[key]), required_skills=[])
                    entry["negative"]["simulation"] = ""
            else:
                if cell.hyperlink:
                    entry["target"] = cell.hyperlink.target
                entry["links"] = {k: [] for k in "DEG"}
                entry["fact_relations"] = {}
                fair[key] = dict(basis="", tests={}, skip={},
                                 wrong=dict(trial(), scope=[key], isolation=isolation()))
            checks[key] = entry
        return dict(task_id=page.title, checks=checks, weight_plan=plan, question=page["B3"].value,
                    judge_plan=dict(stages=dict(stage_draft(book), **seed(book), bundles=bundle_draft(),
                                                calibration_round=1, loss_reviews={}),
                                    integrated=dict(trial(), targets=[])),
                    boundaries=dict(groups=[], paths=[]),
                    fairness=dict(handoff_check="", rows=fair, cases={}, alternatives={}, minimum=trial()),
                    review=dict(approved=False, focus={}, weight_check=review, split_check="",
                                fulltext_review=dict(extraction=dict(path="", sha256=""), sources={}, issues=[]),
                                rubric_sha256=sha256(path.read_bytes()).hexdigest()))


def locked(record):
    work = inspect(read(record), record.parent)
    if work.get('workflow') == 'pilot-focus-v1':
        from pilot_focus import cross_template
        return dict(pilot_round=work['pilot_round'],
                    crosscheck=cross_template(work['signals']))
    return dict(crosscheck={key: dict(signals=value, flags=[], finding="")
                            for key, value in work["signals"].items()},
                by_paper={str(item["paper"]): dict(losses={
                    key: dict(cause="", evidence="", reason="") for key in item["losses"]},
                    fact_checks={rid: [] for rid in item.get("fact_rows", [])},
                    retest_needed=item.get("unanimous_misses", []), events=item["environment"]) for item in work["trials"]})


def main():
    p = argparse.ArgumentParser(description=__doc__)
    modes = p.add_mutually_exclusive_group(required=True)
    p.add_argument("--split", type=Path, help="本题目录内的拆项记录")
    modes.add_argument("--policy", type=Path, help="仅输出新版局部校准设置，供现有草稿合并")
    modes.add_argument("--table", type=Path, help="本版默认权重新表")
    modes.add_argument("--boundary", choices=("group", "choice", "unknown"))
    modes.add_argument("--variant", choices=sorted(VARIANTS))
    modes.add_argument("--locked", type=Path, help="已有九张锁票的验收记录")
    args = p.parse_args()
    try:
        if args.policy:
            with closing(load_workbook(args.policy)) as book:
                out = dict(seed(book), bundles=bundle_draft(), calibration_round=1, loss_reviews={})
        elif args.table:
            from granularity_review import load_split, align_book, signals
            out = table(args.table)
            approved = load_split(args.split, task=out['task_id'], question=out.pop('question'))
            align_book(approved, args.table)
            out['split'] = approved
            out['split_links'] = {k:dict(D='',E='') for k,d in approved['decisions'].items()
                                  if d['action']!='background'}
            out['split_alerts'] = {k:dict(basis=v,reason='') for k,v in signals(out).items()}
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
