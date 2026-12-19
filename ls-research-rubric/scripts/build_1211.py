"""按结构化输入生成 1211 新表草稿，复用原模板和全套结构检查。"""
import argparse
import os
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import json

from evidence_trace import read
from delivery_checks import source_urls
from module_weight import ALLOWED_WEIGHTS, default_k_weight
from template_1211 import DELIVERABLE, check_workbook, new_workbook
from weight_review import TIERS

INFO = {"title": 2, "question": 3, "scenario": 4, "skill": 5, "type": 6,
        "scope": 8, "outline": 9}
COLUMNS = {"id": 1, "title": 3, "pass": 4, "fail": 5, "facts": 7, "sources": 8, "risk": 9}
LANGUAGE = (
    ('表达清晰度和条理性', '前后句衔接清楚，读者能辨认正在谈论的对象。', '句间关系或指代含混，以致读者无法确定句意。'),
    ('缩写和术语解释', '理解正文所需的缩写或术语首次出现时有全称、释义或简明解释。全文使用通俗说法也通过。', '有关键缩写或术语首次出现时缺少说明，读者需要猜测含义。'),
    ('结构化文字表达', '各主题用自然段、小标题、列表、表格或等效形式分开，读者能辨认各部分的起止。', '多个主题混在同一块文字中，排版上无法辨认各部分的起止。'),
)


def blank():
    return {"task_id": "", **dict.fromkeys(INFO, ""), "weights": {"A": None, "L": None},
            "rows": [{"module": "A", **dict.fromkeys(COLUMNS, "")}]}


def put(cell, text):
    if not isinstance(text, str) or len(text) > 32767:
        raise ValueError(f"{cell.coordinate} 需要长度不超过 32767 的文本")
    if text:
        cell.value = text
        cell.data_type = "s"


def format_sources(text):
    """来源标记与定位在上，完整网址在下一行。无法无损分行时请核对原文。"""
    if not isinstance(text, str):
        raise ValueError("sources 须为文本")
    lines = []
    for line in text.splitlines():
        urls = source_urls(line)
        if urls:
            prefix, url, suffix = line.partition(urls[0])
            if suffix.strip():
                raise ValueError("请把定位放在网址之前，网址末尾不加标点或备注")
            if prefix.strip():
                lines.append(prefix.rstrip())
            lines.append(url)
        elif line.strip():
            lines.append(line)
    return "\n".join(lines)


def fit_height(task, index, columns):
    """在模板原有列宽内自动换行，不拆分或截断网址字符串。"""
    from math import ceil
    from unicodedata import east_asian_width

    height = task.row_dimensions[index]
    if height.height is None:
        return
    count = 1
    for column in columns:
        cell = task.cell(index, column)
        width = task.sheet_format.defaultColWidth or 10
        for dim in task.column_dimensions.values():
            if dim.min and dim.max and dim.min <= column <= dim.max:
                width = dim.width
                break
        wrapped = 0
        for line in str(cell.value or "").splitlines():
            units = sum(2 if east_asian_width(c) in "WF" else 1 for c in line)
            wrapped += max(1, ceil(units / max(1, width * .80)))
        count = max(count, wrapped)
    height.height = max(height.height, min(409, count * 17 + 12))


def build(data, out, *, identity=None, split=None):
    from granularity_review import align, load_split
    approved = load_split(split, task=data['task_id'], question=data['question'])
    align(approved, [(None, row['title']) for row in data['rows'] if row['module'] not in ('K', 'L')])
    return _render(data, out, identity=identity)


def _render(data, out, *, identity=None):
    if not isinstance(data, dict) or set(data) != set(blank()):
        raise ValueError("请用 --blank 获取完整字段，不可漏填或增加字段")
    rows, weights = data["rows"], data["weights"]
    if not isinstance(rows, list) or not rows or not all(isinstance(r, dict) for r in rows):
        raise ValueError("rows 需要逐项填写对象")
    modules = "ABCDEFGHIJKL"
    if not isinstance(weights, dict) or set(weights) - set(modules.replace("K", "")):
        raise ValueError("weights 只接受 A–J、L，K 按默认规则计算。指定权重请用原流程")
    weights = {code: TIERS.get(value) if isinstance(value, str) and code != "L" else value
               for code, value in weights.items()}
    if any(type(w) is not int or w not in ALLOWED_WEIGHTS for w in weights.values()):
        raise ValueError("A–J 填核心、分析、支撑或有效整数权重，L 填整数权重")
    rows = list(rows)
    if not any(row.get("module") == "L" for row in rows):
        rows.extend({"module": "L", "title": title, "pass": yes, "fail": no}
                    for title, yes, no in LANGUAGE)
    options = {"identity": identity} if identity is not None else {}
    with closing(new_workbook(data["task_id"], len(rows), **options)) as book:
        home, task = book.worksheets
        for name, i in INFO.items():
            cell = task[f"B{i}"]
            if cell.value and data[name] and str(cell.value) != data[name]:
                raise ValueError(f"{cell.coordinate} 与登记信息冲突")
            put(cell, data[name])
        subtotal = k_count = 0
        for i, row in enumerate(rows, 12):
            m = row.get("module")
            if not isinstance(m, str) or len(m) != 1 or m not in modules or set(row) - (set(COLUMNS) | {"module"}):
                raise ValueError(f"第 {i} 行模块或列名无效")
            if m == "K":
                k_count += 1
            elif m in weights:
                subtotal += weights[m]
            else:
                raise ValueError(f"缺少模块 {m} 的人工定档")
            put(task.cell(i, 2), str(home.cell(20 + modules.index(m), 1).value))
            put(task.cell(i, 6), DELIVERABLE)
            for key, j in COLUMNS.items():
                value = row.get(key, "")
                if key == "id":
                    # new_workbook 已按表序统一编号，手填值只能用于核对。
                    registered = task.cell(i, j).value
                    if value != "" and value != registered:
                        raise ValueError(f"A{i} 考点编号与模板预填的 {registered} 不一致")
                    continue
                put(task.cell(i, j), format_sources(value) if key == "sources" else value)
            fit_height(task, i, [3, 4, 5, 7, 8])
        k = default_k_weight(subtotal)
        for i, m in enumerate(modules, 20):
            home.cell(i, 3).value = k if m == "K" else weights.get(m, 1)
        if out.suffix.lower() != ".xlsx":
            raise ValueError("输出须为 .xlsx")
        with TemporaryDirectory(dir=out.parent) as tmp:
            path = Path(tmp) / "draft.xlsx"
            book.save(path)
            notes = check_workbook(path, **options)
            # 只发布已写完的文件，硬链接在同一目录树内原子拒绝已有目标。
            os.link(path, out)
    return {"non_k": subtotal, "k_weight": k, "k_count": k_count, "total": subtotal + k*k_count,
            "rows": len(rows), "review_notes": notes, "approved": False}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--identity", type=Path, help="按本题的登记文件核对模板元数据")
    p.add_argument("--split", type=Path, help="Rubric 拆项记录")
    p.add_argument("--blank", action="store_true", help="输出空白 JSON 格式")
    p.add_argument("source", nargs="?", type=Path)
    p.add_argument("output", nargs="?", type=Path)
    a = p.parse_args()
    if (a.blank and (a.source or a.output or a.identity or a.split)) or (not a.blank and not (a.source and a.output)):
        p.error("使用 --blank 或 输入.json 草稿.xlsx")
    try:
        print(json.dumps(blank() if a.blank else build(read(a.source), a.output, identity=a.identity, split=a.split),
                         ensure_ascii=False, indent=2))
    except (OSError, ValueError, TypeError, KeyError) as exc:
        p.error(str(exc))


if __name__ == "__main__":
    main()
