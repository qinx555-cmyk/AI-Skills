"""Bench 与 1211 共用的题号、登记来源和考点编号校验。"""
import argparse
from contextlib import closing
import json
from pathlib import Path
import re
from zipfile import BadZipFile

from loop_guard import unique, valid


TYPES = ("T1_信息综合", "T2_方案设计", "T3_问题诊断", "T4_预测推断", "T5_决策支持")
REGISTRY = Path.home() / "Documents" / "LS_Research_S01_S02_纳入任务汇总.xlsx"
SHEETS = ("S01", "S02")
HEADERS = ("序号", "场景名称", "任务类型", "对应Skill", "输入任务", "输出类型")
CODE = re.compile(r"(?<![A-Za-z0-9])K[0-9]+(?![A-Za-z0-9])")
SLUG = re.compile(r"(?m)^[ \t]*(lifescience-[a-z0-9-]+)[ \t]*$")
TASK = re.compile(r"(S0[1-8])-(K[0-9]{2}(?:_K[0-9]{2})*)-(T[1-5])-([0-9]{3})")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def parse_task_id(value):
    match = isinstance(value, str) and TASK.fullmatch(value)
    require(match, "题号必须为 场景编号-技能编号-任务类型-任务序号，范围 S01–S08、"
                   "K01–K26、T1–T5、001–100，多技能用下划线连接")
    scene, codes, kind, serial = match.groups()
    skills = codes.split("_")
    require(all(1 <= int(code[1:]) <= 26 for code in skills), "题号技能编号须在 K01–K26")
    require(len(set(skills)) == len(skills), "题号技能编号重复")
    require(1 <= int(serial) <= 100, "题号任务序号须在 001–100")
    require(len(value) <= 31, "完整题号超过 Excel 页名 31 字上限，须核实登记，禁止截断")
    return dict(scene=scene, skills=skills, task_type=kind, serial=serial)


def build_task_id(scene, skills, task_type, serial):
    require(isinstance(skills, list) and all(isinstance(k, str) for k in skills),
            "须按登记顺序列出技能编号")
    if type(serial) is int:
        serial = f"{serial:03d}"
    value = f"{scene}-{'_'.join(skills)}-{task_type}-{serial}"
    require(parse_task_id(value) == dict(scene=scene, skills=skills, task_type=task_type,
                                         serial=serial), "题号各段不应夹带分隔符")
    return value


def criterion_id(title, index):
    parse_task_id(title)
    require(type(index) is int and index > 0, "考点序号须从 1 开始")
    return f"{title}-C{index:03d}"


def _original(text):
    require(isinstance(text, str) and text.strip(), "缺改写前完整原问")
    return text.strip()


def _matches(original):
    """只读两张登记表，匹配时不改写内部空格、标点、大小写或连字符。"""
    from openpyxl import load_workbook
    from openpyxl.utils.exceptions import InvalidFileException
    found = []
    try:
        with closing(load_workbook(REGISTRY, read_only=True, data_only=True)) as book:
            for name in SHEETS:
                require(name in book.sheetnames, f"任务汇总缺少 {name} 工作表")
                rows = book[name].iter_rows(max_col=6, values_only=True)
                require(next(rows, None) == HEADERS, f"任务汇总 {name} 的 A–F 列表头不符")
                for n, row in enumerate(rows, 2):
                    if isinstance(row[4], str) and row[4].strip() == original:
                        found.append((name, n, row))
    except (OSError, BadZipFile, InvalidFileException, KeyError) as exc:
        raise ValueError(f"无法读取任务汇总 {REGISTRY}，请核实原件") from exc
    return found


def resolve(original, task_type, type_reason):
    original = _original(original)
    require(valid(type_reason), "须写明按题面主要目标选择 T 类型的依据")
    found = _matches(original)
    require(len(found) == 1, f"完整原问在 S01、S02 的 E 列匹配 {len(found)} 行，须唯一定位")
    scene, n, (number, label, category, description, _, output) = found[0]
    require(type(number) is int or (isinstance(number, str) and re.fullmatch("[0-9]{1,3}", number)),
            f"{scene}!A{n} 缺有效任务序号")
    require(1 <= int(number) <= 100, f"{scene}!A{n} 任务序号超出 001–100")
    match = isinstance(label, str) and re.fullmatch(r"(S0[1-8])[\s_]+(.+)", label.strip())
    require(match and match[1] == scene, f"{scene}!B{n} 场景编号或名称与工作表不符")
    require(isinstance(description, str), f"{scene}!D{n} 缺对应技能")
    skills = CODE.findall(description)
    slugs = SLUG.findall(description)
    require(skills and len(skills) == len(slugs) == len(set(slugs)),
            f"{scene}!D{n} 须逐项保留技能编号和英文标识")
    task = build_task_id(scene, skills, task_type, int(number))
    return dict(**parse_task_id(task), task_id=task, type_reason=type_reason,
                source=f"{REGISTRY.name}#{scene}!A{n}:F{n}", original=original,
                scene_name=match[2], skill_text=description, category=category, output_type=output)


def verify_identity(identity, task_id, original=None, *, pinned=False):
    parts = parse_task_id(task_id)
    require(isinstance(identity, dict), "缺 task_identity 题号登记依据")
    require(all(identity.get(k) == v for k, v in parts.items())
            and identity.get("task_id", task_id) == task_id, "题号与 task_identity 登记的四段不符")
    require(valid(identity.get("source")), "缺任务登记来源")
    require(valid(identity.get("type_reason")), "缺 Task_type 选择依据")
    if original is not None:
        original = _original(original)
        require(identity.get("original", original) == original, "题号所用原问与交接原问版本不符")
    if parts["scene"] in SHEETS:
        text = _original(identity.get("original"))
        if not pinned:
            expected = resolve(text, parts["task_type"], identity["type_reason"])
            require(identity == expected, f"题号或登记内容与原问对应行不符，应为 {expected['task_id']}")
    elif original and not pinned and REGISTRY.is_file():
        require(not _matches(original), "原问已在 S01 或 S02 登记，不能改用其他场景")
    return identity


def read_identity(path, task_id, original=None):
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"), object_pairs_hook=unique)
    return verify_identity(data, task_id, original)


def verify_upstream(data, *, pinned=False):
    require(isinstance(data.get("handoff"), dict), "缺少新版任务交接 handoff")
    original = _original(data["handoff"].get("original"))
    return verify_identity(data.get("task_identity"), data.get("task_id"), original, pinned=pinned)


def metadata_fields(identity):
    """其他场景可由制表者照登记材料填写场景全称与技能说明。"""
    scene = identity["scene"] + "_" + identity["scene_name"] if identity.get("scene_name") else None
    return scene, identity.get("skill_text"), TYPES[int(identity["task_type"][1]) - 1]


def validate_metadata(title, scene, skills, task_type, *, identity=None):
    parts = parse_task_id(title)
    if identity is not None:
        verify_identity(identity, title, pinned=True)
    b4, b5, b6 = metadata_fields(identity if identity is not None else parts)
    require(isinstance(scene, str) and re.fullmatch(parts["scene"] + r"[_\s]+\S.*", scene)
            and (not b4 or scene == b4), "B4 场景编号或名称与题号、登记不符")
    unspecified = parts["scene"] not in SHEETS and skills == "未指定"
    require(isinstance(skills, str) and (unspecified or CODE.findall(skills) == parts["skills"])
            and (not b5 or skills == b5), "B5 技能编号、顺序或对应 Skill 原文与题号、登记不符")
    require(task_type == b6, "B6 任务类型或名称与题号不符")


def verify_required_skills(identity, checks, process):
    if identity["scene"] in SHEETS:
        expected = SLUG.findall(identity["skill_text"])
        require(len(process) == 1, "登记表 D 列指定的主辅调用须合为一条 K 考点")
        actual = checks[next(iter(process))].get("required_skills")
        require(isinstance(actual, list) and all(isinstance(x, str) for x in actual)
                and set(actual) == set(expected) and len(actual) == len(expected),
                "K 考点 required_skills 与登记表 D 列指定的英文标识不符")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path, help="改写前的完整原问文件")
    parser.add_argument("--task-type", choices=[t[:2] for t in TYPES], required=True)
    parser.add_argument("--reason", required=True, help="按题面主要目标归类的依据")
    parser.add_argument("--out", type=Path, help="私有 task_identity.json，不覆盖已有文件")
    args = parser.parse_args()
    try:
        data = resolve(args.original.read_text(encoding="utf-8-sig"), args.task_type, args.reason)
        if args.out:
            with args.out.open("x", encoding="utf-8") as file:
                json.dump(data, file, ensure_ascii=False, indent=2)
                file.write("\n")
        print(data["task_id"])
    except (ValueError, OSError) as exc:
        parser.exit(1, f"暂停编号。{exc}\n")


if __name__ == "__main__":
    main()
