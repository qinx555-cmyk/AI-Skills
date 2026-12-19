"""从内置 1211 空白表新建副本，独立核对新表的固定区、可填区、格式和统计。"""
import argparse
from contextlib import closing, redirect_stdout
from copy import copy
import hashlib
from io import BytesIO, StringIO
from pathlib import Path
import re
import sys
from zipfile import BadZipFile, ZipFile

from openpyxl import load_workbook
from openpyxl.cell.rich_text import CellRichText
from openpyxl.utils.cell import quote_sheetname
from openpyxl.utils.exceptions import InvalidFileException

from audit_1211 import HOME, audit, normalized_formula
from module_weight import ALLOWED_WEIGHTS
from risk_rules import parse_rule

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from task_identity import TYPES, criterion_id, metadata_fields, parse_task_id, read_identity, validate_metadata

TEMPLATE = Path(__file__).resolve().parents[1] / "assets" / "1211-blank.xlsx"
TEMPLATE_SHA256 = "5fa48204c149fe291b1ff96cd9b7facbc3b35ec00bfc3ee6edd63f8e9cbefe87"
DELIVERABLE = '["output.md"]'
LEGACY_ID = re.compile(r"(S\d\d)-K\d\d(?:_K\d\d)*-(T\d)-\d{3}")
EMPTY_MARKS = {"", "/", "-", "—", "n/a", "na", "null", "tbd", "待填", "待补", "占位", "待定"}
STATS = (*range(20, 35), *range(36, 40))
SCORE_TEXT = re.compile(
    r"(?i)(?<![a-z0-9])(?:pass|fail)[\s_]+if(?![a-z0-9])|(?:得分|失分|判分|加分|扣分)条件|"
    r"(?:判为|计为|记为|判定为)\s*(?:通过|失败|不通过|pass|fail)|"
    r"(?:通过|未通过|失败|不通过|pass|fail)\s*(?:得|记|计|扣|加)\s*[零一二三四五六七八九十\d.]+\s*分"
)


def template_book():
    raw = TEMPLATE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_SHA256:
        raise ValueError("内置空白表摘要不符，请恢复本版核准的原始资源")
    return load_workbook(BytesIO(raw), rich_text=True)


def _legacy_task_id(value):
    """仅用于已冻结工作簿的原版回放。"""
    if (not isinstance(value, str) or not value.strip() or value != value.strip()
            or len(value) > 31 or value.casefold() in {HOME.casefold(), "history"}
            or value.startswith(("=", "'")) or value.endswith("'")
            or re.search(r"[\\/*?:\[\]\x00-\x1f]", value)):
        raise ValueError("题号须能直接用作 Excel 工作表名，非空、至多 31 字且无保留字符")
    return value


def new_workbook(task_id, count=0, *, identity=None):
    """新建副本。按登记文件预填已知元数据，按实际考点数预填连续编号。"""
    parse_task_id(task_id)
    title = task_id
    if type(count) is not int or not 0 <= count <= 1048576 - 11:
        raise ValueError("考点数超出题目页可用行数")
    fields = metadata_fields(read_identity(identity, title)) if identity is not None else ()
    book = template_book()
    home, task = book.worksheets
    original = quote_sheetname(task.title) + "!"
    task.title = title
    if task.title != title:
        raise ValueError("题页名称与现有名称冲突")
    home["D19"] = task["B1"] = title
    for r, value in enumerate(fields, 4):
        if value is not None:
            task.cell(r, 2, value)
    last = 11 + count
    for i in (*range(20, 32), *range(36, 39)):
        ref = home[f"D{i}"]
        ref.value = ref.value.replace(original, quote_sheetname(title) + "!")
        if last > 1011:
            ref.value = ref.value.replace("$1011,", f"${last},")
    end = task.max_row
    for r in range(end + 1, last + 1):
        for col in range(1, 12):
            task.cell(r, col)._style = copy(task.cell(end, col)._style)
        if end in task.row_dimensions:
            dim = copy(task.row_dimensions[end])
            dim.index = r
            task.row_dimensions[r] = dim
    for index in range(1, count + 1):
        task.cell(index + 11, 1, criterion_id(title, index))
    book.calculation.fullCalcOnLoad = True
    return book


def _text(value):
    return str(value) if isinstance(value, CellRichText) else value


def _fixed_errors(base, sheet, editable):
    for key in sorted(base._cells.keys() | sheet._cells.keys()):
        if editable(*key):
            continue
        ref, cell = base._cells.get(key), sheet._cells.get(key)
        old = _text(ref.value) if ref is not None else None
        new = _text(cell.value) if cell is not None else None
        if type(old) != type(new) or old != new:
            where = (cell if cell is not None else ref).coordinate
            yield f"{sheet.title}!{where} 固定区或保留空白已变更"


def _content_errors(tpl, book, last, *, replay_pinned=False, identity=None):
    home, task = book.worksheets
    base, blank = tpl.worksheets
    title = task.title
    yield from _fixed_errors(base, home, lambda r, c: (
        (c == 3 and 20 <= r <= 31) or (c == 4 and (r == 19 or r in STATS))))
    yield from _fixed_errors(blank, task, lambda r, c: (
        (c == 2 and r in (1, 2, 3, 4, 5, 6, 8, 9)) or (12 <= r <= last and 1 <= c <= 9)))
    if home["D19"].value != title or task["B1"].value != title:
        yield "首页 D19、题页名和 B1 必须为同一题号"
    for i in range(20, 32):
        weight = home[f"C{i}"].value
        if type(weight) not in (int, float) or weight not in ALLOWED_WEIGHTS:
            yield f"{HOME}!C{i} 须填写有效的数值权重"
    for i in STATS:
        cell = home[f"D{i}"]
        if cell.data_type != "f" or not isinstance(cell.value, str):
            yield f"{HOME}!D{i} 必须为动态公式，不能用常量替代"
            continue
        if i in (32, 33, 34, 39):
            # 成表保留内置汇总公式，避免把示例满分或临时分母带入新题。
            if normalized_formula(cell.value) != normalized_formula(base[f"D{i}"].value):
                yield f"{HOME}!D{i} 不符合内置汇总公式"
        else:
            col = "B" if i < 32 else "I"
            prefix = "COUNTIF(" + quote_sheetname(title).upper() + f"!{col}12:{col}"
            expr = normalized_formula(cell.value)
            match = re.fullmatch(re.escape(prefix) + r"(\d+),A" + str(i) + r"\)", expr)
            if not match or not last <= int(match[1]) <= 1048576:
                yield f"{HOME}!D{i} 计数公式须指向本题 {col}12 至末项，并匹配 A{i}"
    coded = LEGACY_ID.fullmatch(title) if replay_pinned else None
    if not replay_pinned:
        try:
            validate_metadata(title, *(_text(task[f"B{i}"].value) for i in (4, 5, 6)), identity=identity)
        except ValueError as exc:
            yield str(exc)
    for i in (1, 2, 3, 4, 5, 6, 8, 9):
        cell = task[f"B{i}"]
        value = _text(cell.value)
        if (cell.data_type in ("e", "f") or not isinstance(value, str)
                or value.strip().casefold() in EMPTY_MARKS):
            yield f"{title}!B{i} 需要填写{task[f'A{i}'].value}原文"
            continue
        if i == 4 and coded and re.match(r"S\d{2}", value.strip()) and not value.strip().startswith(coded[1]):
            yield f"{title}!B4 场景与题号不符"
        if replay_pinned and i == 6 and re.sub(r"\s+", "", value) not in TYPES:
            yield f"{title}!B6 请填写模板规定的任务类型和名称"
        elif i == 6 and coded and not value.strip().startswith(coded[2]):
            yield f"{title}!B6 任务类型与题号不符"
        if i in (8, 9) and SCORE_TEXT.search(value):
            yield f"{title}!B{i} 混入判分条件，请移至明细 D/E"
    scope, outline = (re.sub(r"\s+", "", str(task[key].value or "")) for key in ("B8", "B9"))
    if not replay_pinned and scope and scope == outline:
        yield f"{title}!B8 与 B9 相同，应分别写出范围和结论"
    if last < 12:
        yield f"{title}!A12 尚未填写考点"
    valid_risks = {base.cell(r, 1).value for r in (36, 37, 38)}
    for i in range(12, last + 1):
        rid = task.cell(i, 1).value
        if not replay_pinned:
            expected = criterion_id(title, i - 11)
            if rid != expected:
                yield f"{title}!A{i} 考点编号应为 {expected}"
        elif not isinstance(rid, str) or rid != rid.strip() or rid.strip().casefold() in EMPTY_MARKS:
            yield f"{title}!A{i} 考点编号须为非空文本，评分行须连续"
        if task.cell(i, 6).value != DELIVERABLE:
            yield f"{title}!F{i} 必须为 {DELIVERABLE}"
        passed, failed = (str(task.cell(i, j).value or "").strip() for j in (4, 5))
        if not replay_pinned and passed and passed == failed:
            yield f"{title}!D{i} 与 E{i} 相同，无法区分通过和失分"
        if not replay_pinned and not str(task.cell(i, 2).value).startswith(("K_", "L_")):
            rest = re.sub(r"“[^“”]+”", "", passed)
            if "“" in rest or "”" in rest or re.search(r"“\s*”", passed):
                yield f"{title}!D{i} 事实引号未成对或为空"
        risk = _text(task.cell(i, 9).value)
        try:
            parse_rule(_text(task.cell(i, 5).value), risk, f"{title}!E{i}（I{i}）")
        except ValueError as exc:
            yield str(exc)
        if risk is not None and (not isinstance(risk, str) or risk not in valid_risks):
            yield f"{title}!I{i} 只能留空或逐字选择既有风险类型"
        for col in range(1, 10):
            cell = task.cell(i, col)
            value = _text(cell.value)
            if cell.data_type == "f":
                if col == 8 and isinstance(value, str) and re.match(r"^=HYPERLINK\(", value, re.I):
                    continue
                yield f"{title}!{cell.coordinate} 仅 H 列允许来源超链接公式"
            elif cell.data_type == "e" or (value is not None and not isinstance(value, str)):
                yield f"{title}!{cell.coordinate} 请写明文本内容"
        if _text(task.cell(i, 2).value) == _text(base["A30"].value) and str(task["B5"].value).strip() == "未指定":
            yield f"{title}!B5 未指定调用，不能设置 K 考点"


def validate_template(path, *, replay_pinned=False, identity=None, question=None):
    """逐格比较模板。计分、判据、K 分档等仍由既有审计独立处理。"""
    from template_layout import layout_errors
    # 这些部件可能在读取工作簿时被忽略。模板无任何此类附件。
    with ZipFile(path) as package:
        extra = [n for n in package.namelist() if n.lower().startswith((
            "xl/embeddings/", "xl/activex/", "xl/vba", "xl/threadedcomments/",
            "xl/persons/", "xl/drawings/", "xl/media/", "xl/externallinks/",
            "xl/comments", "xl/connections.", "xl/querytables/"))]
        if extra:
            raise ValueError("非模板附加对象或批注：" + "、".join(extra[:3]))
    with closing(template_book()) as tpl, closing(load_workbook(path, rich_text=True)) as book:
        if len(book.sheetnames) != 2 or len(book.worksheets) != 2 or book.sheetnames[0] != HOME:
            raise ValueError("只能依次保留 Rubrics说明 和题号两页")
        home, task = book.worksheets
        if question is not None and str(task["B3"].value).strip() != question.strip():
            raise ValueError("B3 题面与上游交接版本不符")
        if replay_pinned:
            _legacy_task_id(task.title)
        else:
            parse_task_id(task.title)
            if isinstance(identity, (str, Path)):
                identity = read_identity(identity, task.title)
        used = {r for (r, c), cell in task._cells.items()
                if r >= 12 and c <= 9 and cell.value is not None}
        last = max(used, default=11)
        if len(used) != last - 11:
            gap = next(r for r in range(12, last) if r not in used)
            raise ValueError(f"{task.title}!A{gap} 不是有效考点，评分行须连续。请检查末行 {last} 的残留内容。")
        # 历史清单还会独立校验整表摘要。仅在内存中匹配旧模板的首页分隔位置。
        if replay_pinned and home.freeze_panes == "A4":
            tpl.worksheets[0].freeze_panes = "A4"
        errors = list(_content_errors(tpl, book, last, replay_pinned=replay_pinned, identity=identity))
        errors.extend(layout_errors(tpl, book, last))
        if errors:
            raise ValueError("1211 白名单检查未通过\n" + "\n".join(errors[:25]) +
                             (f"\n共 {len(errors)} 项" if len(errors) > 25 else ""))


def _writing_notes(task):
    """汇总供制表者回看的位置。方法题、条件项、可选分支仍须按原问判断。"""
    quotes, omissions = [], []
    for i, row in enumerate(task.iter_rows(min_row=12, max_col=5, values_only=True), 12):
        if not row[0] or str(row[1]).startswith(("K_", "L_")):
            continue
        if "“" not in str(row[3]):
            quotes.append(f"D{i}")
        if not re.search(r"漏|缺|未|无|不含|没有|只写|仅写|未能", str(row[4])):
            omissions.append(f"E{i}")
    if quotes:
        yield "核对专业项中的事实是否已用双引号标明，方法或开放方案按题意判断 " + "、".join(quotes)
    if omissions:
        yield "核对必要事实漏答时是否可判，避免误伤任选项 " + "、".join(omissions)

def check_workbook(path, k_weight=None, *, identity=None):
    """新表白名单和数值审计，不执行公式或代替独立终审。"""
    validate_template(path, identity=identity)
    report = StringIO()
    review = []
    with closing(load_workbook(path, read_only=True)) as book, \
            closing(load_workbook(path, read_only=True, data_only=True)) as cache, \
            redirect_stdout(report):
        status = audit(book, cache, None, review_log=review, k_weight=k_weight)
        if not status:
            review.extend(_writing_notes(book.worksheets[1]))
    if status:
        raise ValueError("\n".join(line for line in report.getvalue().splitlines()
                                   if line.startswith("错误")) or "工作簿结构或数据错误")
    return review


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    init = sub.add_parser("init", help="初始化新题，不覆盖已有文件")
    init.add_argument("task_id")
    init.add_argument("output", type=Path)
    init.add_argument("--split", required=True, type=Path)
    init.add_argument("--count", type=int, default=0, help="预填连续考点编号的行数，默认不填")
    init.add_argument("--identity", type=Path, help="按本题的题号登记文件预填已知的 B4 至 B6")
    check = sub.add_parser("check", help="按内置模板检查导出结果")
    check.add_argument("path", type=Path)
    check.add_argument("--identity", type=Path, help="核对成表与本题的题号登记文件")
    check.add_argument("--k-weight", type=int, choices=ALLOWED_WEIGHTS, help="仅用于有明确指定依据的权重")
    args = parser.parse_args()
    try:
        if args.action == "init":
            if args.output.suffix.lower() != ".xlsx":
                raise ValueError("副本须使用 .xlsx 扩展名")
            from granularity_review import load_split, titles
            count = len(titles(load_split(args.split, task=args.task_id)))
            if args.count and args.count < count:
                raise ValueError('预填行数少于已锁专业成果')
            with closing(new_workbook(args.task_id, args.count, identity=args.identity)) as book:
                out = BytesIO()
                book.save(out)
                with args.output.open("xb") as file:
                    file.write(out.getvalue())
            if args.identity is None:
                print("仅核对题号格式，未核验题号登记来源")
            print(f"已生成待填副本 {args.output}，尚未验收")
        else:
            review = check_workbook(args.path, args.k_weight, identity=args.identity)
            for message in review:
                print("待复核", message)
            if args.identity is None:
                print("仅核对表内题号与字段一致性，未核验题号登记来源")
            print("1211 白名单及结构检查通过，未执行 Excel 重算或正式验收")
    except (OSError, ValueError, TypeError, LookupError, BadZipFile, InvalidFileException,
            AttributeError, OverflowError, StopIteration) as exc:
        print(f"1211 检查或初始化失败：{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
