"""1211 风险标记、可见 E 栏和判卷凭据之间的共用检查。"""
import re
import unicodedata

HEADINGS = ("普通失分条件", "风险触发条件", "非触发例外")
HEADER = re.compile(r"(" + "|".join(HEADINGS) + r")[ \t]*[:：]")
EMPTY = {"", "同上", "略", "无", "无例外", "不适用", "不涉及", "待定", "待核", "待补",
         "待填", "占位", "待填写", "待补充", "见上", "见上文", "见下文", "见g列", "见参考事实",
         "无内容", "未测试", "未实测", "暂无", "示例", "na", "null", "none", "todo", "tbd",
         "xxx", "unknown", "是", "否", "通过", "不通过", "触发", "不触发", "错误", "漏答或错误",
         "同前", *HEADINGS}


def substantive(value, label):
    if not isinstance(value, str):
        raise ValueError(f"{label} 缺少具体文字")
    cleaned = unicodedata.normalize("NFKC", value).casefold()
    key = "".join(c for c in cleaned if c.isalnum())
    if key in EMPTY or key.isdigit():
        raise ValueError(f"{label} 内容为空或只有占位文字")
    return key


def parse_rule(text, risk, label):
    """有标记时只接收三行，输出去除标题的三个正文。无标记时不改变普通判据格式。"""
    if not risk:
        if isinstance(text, str) and re.search(r"(?:风险触发条件|非触发例外)[ \t]*[:：]", text):
            raise ValueError(f"{label} 未标注风险类型，不能另设触发条件或例外")
        return None
    if not isinstance(text, str) or text.lstrip().startswith("="):
        raise ValueError(f"{label} 标记风险的失分条件须为三段正文")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if len(lines) != 3 or HEADER.findall(text) != list(HEADINGS):
        raise ValueError(f"{label} 须按顺序各写一行普通失分条件、风险触发条件、非触发例外")
    sections, seen = [], set()
    for title, line in zip(HEADINGS, lines):
        line = line.strip()
        match = HEADER.match(line)
        if match is None or match[1] != title:
            raise ValueError(f"{label} 本段须以“{title}：”开头")
        value = line[match.end():].strip()
        key = substantive(value, f"{label} {title}")
        if key in seen:
            raise ValueError(f"{label} 三段内容不能互相重复")
        seen.add(key)
        sections.append(value)
    return tuple(sections)


def split_links(links, rid):
    """每段首片段包含标题，后续片段沿用原有证据映射。禁止跨段或让标题单占一条。"""
    groups = []
    for link in links:
        fragment = link["fragment"].strip()
        start = HEADER.match(fragment)
        if "\n" in fragment or "\r" in fragment or len(HEADER.findall(fragment)) != int(bool(start)):
            raise ValueError(f"{rid} E 证据片段不得跨段或混入标题")
        if start:
            if (len(groups) >= 3 or start[1] != HEADINGS[len(groups)]
                    or link.get("join_before") or link.get("logic_before")):
                raise ValueError(f"{rid} E 证据分段顺序或连接词错误")
            substantive(fragment[start.end():], f"{rid} E {start[1]}首片段")
            groups.append([])
        if not groups:
            raise ValueError(f"{rid} E 首个证据片段须带普通失分条件标题")
        groups[-1].append(link)
    if len(groups) != 3:
        raise ValueError(f"{rid} E 三段必须分别回查证据")
    return tuple(groups)
