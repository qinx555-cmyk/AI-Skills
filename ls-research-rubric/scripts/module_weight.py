"""Calculate a 1211 module's points or reproduce a historical budget calculation."""

import argparse
from fractions import Fraction
import json


ALLOWED_WEIGHTS = (1, 2, 3, 5, 10)


def default_k_weight(non_k_total):
    """K 按其他模块的理论满分定档，只计算一次，不把 K 贡献回代。"""
    if type(non_k_total) is not int or non_k_total < 0:
        raise ValueError("非 K 满分须为非负整数")
    if non_k_total < 50:
        return 3
    return 10 if non_k_total > 100 else 5


def parse_budget(text):
    try:
        return Fraction(text)
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError("budget must be a finite number or fraction") from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("count", type=int, help="number of independent criteria")
    parser.add_argument("budget", nargs="?", type=parse_budget,
                        help="historical budget, e.g. 5 or 10/3")
    parser.add_argument("--weight", type=int, choices=ALLOWED_WEIGHTS,
                        help="use the weight specified for this task or version")
    parser.add_argument("--k-base", type=int, help="非 K 模块理论满分，count 为 K 条数")
    args = parser.parse_args()
    if args.count < 0 or (args.budget is not None and args.budget < 0):
        parser.error("count and budget must be non-negative")

    weight = args.weight
    if args.k_base is not None:
        if args.k_base < 0 or args.budget is not None or weight is not None:
            parser.error("--k-base 须非负，不能与手动权重或历史预算并用")
        weight = default_k_weight(args.k_base)
        points = args.count * weight
        print(json.dumps(dict(count=args.count, non_k_total=args.k_base, weight=weight,
                              points=points, total=args.k_base + points)))
        return
    if args.budget is None:
        if args.count and weight is None:
            parser.error("supply --weight for this module or a historical budget")
        points = args.count * weight if weight is not None else 0
        print(json.dumps({"count": args.count, "weight": weight, "points": points}))
        return

    if weight is None and args.count:
        # min retains the first weight in the ascending tuple on a tie.
        weight = min(ALLOWED_WEIGHTS,
                     key=lambda value: abs(args.count * value - args.budget))

    points = args.count * weight if weight is not None else 0
    print(json.dumps({
        "count": args.count, "budget": str(args.budget), "weight": weight,
        "points": points, "delta": str(points - args.budget)
    }))


if __name__ == "__main__":
    main()
