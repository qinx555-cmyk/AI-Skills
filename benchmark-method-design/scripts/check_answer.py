"""Check the final text and the independent answer review record, without grading."""
import argparse
import hashlib
import json
import sys
from pathlib import Path


def check(ok, reason):
    if not ok:
        raise ValueError(reason)


def text(value):
    return isinstance(value, str) and value.strip().casefold() not in {
        "", "/", "-", "?", "未核", "待核", "未实测", "todo", "tbd", "n/a"}


def unique(pairs):
    result = {}
    for key, value in pairs:
        check(key not in result, f"重复字段或主张编号 {key}")
        result[key] = value
    return result


from evidence_trace import verify_answer


def validate(data, material, root=None):
    verify_answer(data, material, root or material.parent)
    check(text(data["revision"]) and data["issues"] == [], "版本不明或仍有未解决缺陷")
    review = data["review"]
    raw = material.read_bytes()
    check(review["sha256"] == hashlib.sha256(raw).hexdigest(), "交接内容变化，重新终审")
    authors = data["authors"]
    check(isinstance(authors, list) and authors and all(map(text, authors)), "缺制作人员记录")
    who = review["reviewer"]
    check(text(who) and who.strip() not in {a.strip() for a in authors}, "须由独立审阅者终审")
    check(review["approved"] is True and text(review["evidence"]), "独立终审未完成或未通过")
    content = raw.decode("utf-8-sig").replace("\r\n", "\n")
    question = data["question"]
    check(text(question) and question in content, "题面与核验记录不一致")
    body = content.split(question, 1)[1]
    claims, requirements = data["claims"], data["requirements"]
    check(isinstance(requirements, dict) and requirements, "没有逐问核验记录")
    check(isinstance(claims, dict) and claims, "没有可核验主张")
    for need, ids in requirements.items():
        check(text(need) and isinstance(ids, list) and ids and set(ids) <= claims.keys(),
              f"题面要求未覆盖 {need}")
    for key, claim in claims.items():
        check(text(key) and claim["verified"] is True, f"{key} 未核实")
        check(text(claim["quote"]) and claim["quote"] in body, f"{key} 答案原句缺失或改变")
        check(text(claim["source"]) and text(claim["boundary"]), f"{key} 缺少证据位置或限定条件")
        check(type(claim["numeric"]) is bool, f"{key} 未判定是否需复算")
        if claim["numeric"]:
            check(isinstance(claim["calculation"],dict), f"{key} 缺独立复算依据")
    print(f"交接记录校验通过：{len(requirements)} 项题面要求，{len(claims)} 项主张。")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("record", type=Path)
    parser.add_argument("material", type=Path)
    args = parser.parse_args()
    try:
        validate(json.loads(args.record.read_text(encoding="utf-8-sig"), object_pairs_hook=unique),
                 args.material, args.record.parent)
    except (OSError, LookupError, TypeError, AttributeError, ValueError) as exc:
        print(f"禁止交接，退回核查：{exc}", file=sys.stderr)
        sys.exit(1)
