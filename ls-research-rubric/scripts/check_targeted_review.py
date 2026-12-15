"""只读对比两份同布局 1211 工作簿，核对定向修订是否超出授权单元格。"""
import argparse
from contextlib import closing
from copy import copy
from pathlib import Path
import re
import sys
from zipfile import BadZipFile

from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException

from audit_1211 import FIELDS, HOME
from openpyxl.cell.rich_text import CellRichText
from risk_rules import parse_rule


def allowed_cell(book, token):
    name, _, ref = token.rpartition("!")
    if name not in book.sheetnames or not re.fullmatch(r"[A-I][1-9][0-9]{0,6}", ref):
        raise ValueError(f"需给出已存在的工作表及单个地址 {token}")
    page = book[name]
    col, row = ref[0], int(ref[1:])
    if name == HOME:
        end = next((r for (r, c), cell in page._cells.items()
                    if c == 1 and cell.value == "风险标记criteria总数"), 0)
        valid = ((col == "C" and 20 <= row <= 31)
                 or (col == "D" and (20 <= row <= 34 or 36 <= row <= end)))
    else:
        header = tuple(page.cell(11, i).value for i in range(1, 10))
        valid = header == FIELDS and (ref in {"B8", "B9"} or
                                      (12 <= row <= page.max_row and col in "BCDEGHI"
                                       and page.cell(row, 1).value))
    if not valid:
        raise ValueError(f"只允许定向修订现有评分行、范围提纲或对应统计，受保护或无效的地址 {token}")
    return name, ref


def style(obj, cache):
    # 同一个样式的数字 ID 在两份文件中可能不同，按实际属性跨文件比较。
    sid = obj.style_id
    if sid not in cache:
        cache[sid] = tuple(copy(getattr(obj, key)) for key in
                           ("number_format", "font", "fill", "border", "alignment",
                            "protection", "quotePrefix", "pivotButton"))
    return cache[sid]


def dimensions(items, cache, fitted=()):
    result = {}
    for key, dim in items.items():
        values = dict(dim)
        for field in ("s", "style"):
            values.pop(field, None)
        if key in fitted:
            values.pop("ht", None)
            values.pop("customHeight", None)
        if values or dim.has_style:
            result[key] = (values, style(dim, cache))
    return result


def content(cell):
    link = cell.hyperlink
    target = link and (link.target, link.location, link.display, link.tooltip)
    value = cell.value
    if cell.data_type == "f" and not isinstance(value, str):
        value = vars(value)  # 数组公式和数据表公式
    return cell.data_type if value is not None else None, value, target


def note(cell):
    comment = cell.comment
    return (comment.author, comment.text) if comment is not None else None


def compare(original, revised, allowed=(), fit_target_rows=False):
    if Path(original).samefile(revised):
        raise ValueError("原件与修订副本必须分别保留")
    with closing(load_workbook(original, rich_text=True)) as before, \
            closing(load_workbook(revised, rich_text=True)) as after:
        if before.sheetnames != after.sheetnames or HOME not in before.sheetnames:
            raise ValueError("工作表名称、顺序或说明页有误")
        if before.defined_names != after.defined_names:
            raise ValueError("工作簿定义名称发生变化")
        permits = {allowed_cell(before, token) for token in allowed}
        changes, errors = [], []
        old_styles, new_styles = {}, {}
        for name in before.sheetnames:
            a, b = before[name], after[name]
            for key in ("sheet_state", "freeze_panes", "merged_cells", "sheet_format",
                        "auto_filter", "protection", "data_validations", "defined_names"):
                if getattr(a, key) != getattr(b, key):
                    errors.append(f"{name} 工作表设置变动 {key}")
            fitted, revised_rows = set(), set()
            # 只遍历两份文件实际存储的坐标，避免稀疏表末行造成巨大空矩阵。
            for r, c in sorted(a._cells.keys() | b._cells.keys()):
                old, new = a.cell(r, c), b.cell(r, c)
                ref = old.coordinate
                label = f"{name}!{ref}"
                if note(old) != note(new):
                    errors.append(f"{label} 批注变动")
                if style(old, old_styles) != style(new, new_styles):
                    errors.append(f"{label} 样式变动")
                if content(old) != content(new):
                    if (name, ref) not in permits:
                        errors.append(f"{label} 未授权的值、公式或链接变动")
                    else:
                        changes.append(label)
                        if name != HOME and r >= 12:
                            revised_rows.add(r)
                        if fit_target_rows and name != HOME:
                            fitted.add(r)
            for r in sorted(revised_rows):
                risk, rule = b.cell(r, 9).value, b.cell(r, 5).value
                risk = str(risk) if isinstance(risk, CellRichText) else risk
                rule = str(rule) if isinstance(rule, CellRichText) else rule
                if risk is not None and risk not in [before[HOME].cell(i, 1).value for i in (36, 37, 38)]:
                    errors.append(f"{name}!I{r} 只能留空或选用既有风险类型")
                try:
                    parse_rule(rule, risk, f"{name}!E{r}（I{r}）")
                except ValueError as exc:
                    errors.append(str(exc))
            if dimensions(a.row_dimensions, old_styles, fitted) != dimensions(b.row_dimensions, new_styles, fitted):
                errors.append(f"{name} 行高、行样式或隐藏状态变动")
            if dimensions(a.column_dimensions, old_styles) != dimensions(b.column_dimensions, new_styles):
                errors.append(f"{name} 列宽、列样式或隐藏状态变动")
        if errors:
            raise ValueError("\n".join(errors))
        return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("original", type=Path)
    parser.add_argument("revised", type=Path)
    parser.add_argument("--allow", action="append", default=[], help="一次一个 工作表名!D12，可重复")
    parser.add_argument("--fit-target-rows", action="store_true", help="允许调整实际改动的题目行的行高")
    args = parser.parse_args()
    try:
        changes = compare(args.original, args.revised, args.allow, args.fit_target_rows)
    except (OSError, BadZipFile, InvalidFileException, LookupError, AttributeError,
            TypeError, ValueError, SyntaxError) as exc:
        print(f"定向修订须复核，{exc}", file=sys.stderr)
        return 1
    print("已核范围内未发现越界改动。实际改动", "、".join(changes) or "无")
    print("仍需核对原意见是否解决、判据语义、公式结果及最终交付版本。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
