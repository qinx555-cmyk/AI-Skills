"""只读比对 1211 空表与成品的布局。单元格内容和公式由调用方核对。"""

from copy import copy

from openpyxl.cell.rich_text import CellRichText
from openpyxl.utils import get_column_letter

_LAST_PRESET = 57


def _style(obj, cache):
    """样式编号只在本工作簿内有意义。跨文件比较实际属性。"""
    if obj is None or not obj.has_style:
        return None
    key = tuple(obj._style)
    if key not in cache:
        cache[key] = tuple(copy(getattr(obj, name)) for name in (
            "number_format", "font", "fill", "border", "alignment",
            "protection", "quotePrefix", "pivotButton",
        ))
    return cache[key]


def _views(sheet):
    # topLeftCell 是滚动位置。冻结范围取实际分隔行列数，忽略选区。
    result = []
    for view in sheet.views.sheetView:
        pane = view.pane
        split = (pane.state, pane.xSplit or 0, pane.ySplit or 0) if pane else None
        settings = {name: getattr(view, name) for name in view.__attrs__
                    if name not in ("topLeftCell", "tabSelected")}
        result.append((split, settings))
    return result


def _headers(sheet):
    hf = sheet.HeaderFooter
    return dict(hf), tuple(str(getattr(hf, field)) for field in hf.__elements__)


def _columns(sheet, cache):
    return {key: (col.min, col.max, col.width, col.bestFit, col.hidden,
                  col.outlineLevel, col.collapsed, _style(col, cache))
            for key, col in sheet.column_dimensions.items()}


def _row_format(dim, cache):
    if dim is None:
        return None
    return (dim.hidden, dim.outlineLevel, dim.collapsed, dim.thickTop,
            dim.thickBot, _style(dim, cache))


def _filled(sheet, row, col):
    cell = sheet._cells.get((row, col))
    return cell is not None and cell.value is not None and bool(str(cell.value).strip())


def _rows(base, page, extra, last, caches, errors):
    original, actual = base.row_dimensions, page.row_dimensions
    if len(extra) != max(0, last - _LAST_PRESET):
        errors.append(f"{page.title} 新增考点行不连续或缺少预设格式")
    for row in sorted(original.keys() | actual.keys() | extra):
        before = original.get(_LAST_PRESET if row in extra else row)
        after = actual.get(row)
        if _row_format(before, caches[0]) != _row_format(after, caches[1]):
            errors.append(f"{page.title} 第 {row} 行的格式、隐藏状态或分组变化")
            continue
        if before is None or before.height == after.height:
            continue
        # 仅题目页已填写的题头或实际考点允许调高。空白预留行不能改。
        allowed = last and (
            (row in (1, 2, 3, 4, 5, 6, 8, 9) and _filled(page, row, 2))
            or (12 <= row <= last and _filled(page, row, 1))
        )
        if not (allowed and before.height is not None and after.height is not None
                and after.height > before.height):
            errors.append(f"{page.title} 第 {row} 行行高变化，原值 {before.height}")


def _cells(base, page, extra, last, caches, errors):
    # 仅遍历已存坐标，避免为远端单元格分配整张矩形表。
    expected = set(base._cells)
    expected.update((row, col) for row in extra for col in range(1, 12))
    for row, col in sorted(expected | page._cells.keys()):
        ref = f"{get_column_letter(col)}{row}"
        label = f"{page.title}!{ref}"
        cell = page._cells.get((row, col))
        if cell is not None:
            if cell.comment is not None:
                errors.append(f"{label} 新增批注")
            link = cell.hyperlink
            if link and not (col == 8 and 12 <= row <= last and link.ref == ref
                             and _filled(page, row, 1) and _filled(page, row, 8)):
                errors.append(f"{label} 未授权的超链接")
            if (row, col) not in expected:
                if cell.value is not None or cell.has_style:
                    errors.append(f"{label} 超出模板区域")
                continue
        before = base._cells.get((_LAST_PRESET if row in extra else row, col))
        if _style(before, caches[0]) != _style(cell, caches[1]):
            errors.append(f"{label} 样式与模板不符")
        original = before.value if before is not None else None
        actual = cell.value if cell is not None else None
        if ((isinstance(original, CellRichText) or isinstance(actual, CellRichText))
                and (type(original) != type(actual) or original != actual)):
            errors.append(f"{label} 富文本样式与模板不符")


def layout_errors(template, book, last):
    """两个普通模式工作簿，last 为最后一个实际考点行号。只允许题目页改名。"""
    if len(template.worksheets) != 2 or len(book.sheetnames) != 2 or len(book.worksheets) != 2:
        return ["工作簿须依次仅含说明页、题目页"]
    if book.sheetnames[0] != template.sheetnames[0]:
        return ["说明页名称或工作表顺序变化"]
    errors = []
    for key in ("defined_names", "security", "loaded_theme", "_named_styles",
                "_differential_styles"):
        if getattr(template, key) != getattr(book, key):
            errors.append(f"工作簿设置或样式变化 {key}")
    if tuple(template._colors) != tuple(book._colors):
        errors.append("工作簿调色板变化")
    if any(view.visibility != "visible" for view in book.views):
        errors.append("工作簿窗口隐藏")
    if (book._external_links or book._pivots or book.vba_archive
            or list(book.custom_doc_props)):
        errors.append("工作簿含附加外部引用、透视表、宏或自定义属性")
    caches = {}, {}
    for index, (base, page) in enumerate(zip(template.worksheets, book.worksheets)):
        for key in ("sheet_state", "merged_cells", "sheet_format", "sheet_properties",
                    "auto_filter", "protection", "data_validations", "defined_names",
                    "page_setup", "page_margins", "print_options", "print_area",
                    "print_title_cols", "print_title_rows", "row_breaks", "col_breaks",
                    "scenarios"):
            if getattr(base, key) != getattr(page, key):
                errors.append(f"{page.title} 工作表设置变化 {key}")
        if _views(base) != _views(page):
            errors.append(f"{page.title} 冻结范围或视图设置变化")
        if _headers(base) != _headers(page):
            errors.append(f"{page.title} 页眉或页脚变化")
        if (page.tables or page._charts or page._images or page._pivots
                or page.conditional_formatting or page.legacy_drawing):
            errors.append(f"{page.title} 新增表格、图形、透视表或条件格式")
        if _columns(base, caches[0]) != _columns(page, caches[1]):
            errors.append(f"{page.title} 列宽、列样式、隐藏状态或分组变化")
        end = last if index else 0
        extra = {row for row, _ in page._cells if _LAST_PRESET < row <= end}
        _rows(base, page, extra, end, caches, errors)
        _cells(base, page, extra, end, caches, errors)
    return errors
