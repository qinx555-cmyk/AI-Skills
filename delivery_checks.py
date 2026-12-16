"""新交付的离线核对。内容、证据强度和网页可用性仍由独立审阅者核实。"""
from collections import defaultdict
from contextlib import closing
from datetime import date
import re
from urllib.parse import urldefrag, urlsplit


def _require(ok, message):
    if not ok:
        raise ValueError(message)


def _note(value):
    return isinstance(value, str) and value.strip().casefold().strip('。') not in {
        '', '-', '/', '待核', '未核', '无', '同上', '略', '已核', '可打开', '通过', 'ok', 'todo', 'n/a'}


def _url_key(url):
    """只允许同一 PDF 更换页码。保留检索参数、文章 ID 和站内路由。"""
    parts = urlsplit(url)
    _require(parts.scheme.lower() in ('http', 'https') and parts.hostname
             and not re.search(r'\s', url), '来源网址无效 ' + url)
    base, fragment = urldefrag(url)
    return base if re.fullmatch(r'page=\d+', fragment, re.I) else url


_WEB = re.compile(r"""https?://[^\s<>"'“”‘’，。；、！）】|\x60]*""", re.I)


def _urls(text):
    result = set()
    for match in _WEB.finditer(text):
        url = match.group().rstrip('.,;!')
        while url.endswith((')', ']')) and url.count(url[-1]) > url.count({')': '(', ']': '['}[url[-1]]):
            url = url[:-1]
        result.add(_url_key(url))
    return result


def _sources(upstream):
    return {sid: _url_key(item['url']) for sid, item in upstream['sources'].items()
            if _WEB.match(item['url'])}


def _check_receipts(review, upstream, needed):
    checks = review.get('source_checks', {})
    _require(isinstance(checks, dict) and set(checks) == set(needed),
             'source_checks 与交付链接来源不一致，应核对 ' + '、'.join(sorted(needed)))
    for sid, ids in needed.items():
        check = checks[sid]
        _require(isinstance(check, dict) and _note(check.get('finding')),
                 sid + ' 未记录落地页具体内容和核对结论')
        listed = check.get('evidence_ids')
        _require(isinstance(listed, list) and all(isinstance(i, str) for i in listed)
                 and len(listed) == len(ids) and set(listed) == ids,
                 sid + ' 网页复核未逐一对应实际使用的证据')
        checked = check.get('checked')
        try:
            day = date.fromisoformat(checked)
        except (TypeError, ValueError) as exc:
            raise ValueError(sid + ' 链接复核日期无效') from exc
        _require(day.isoformat() == checked and
                 date.fromisoformat(upstream['sources'][sid]['accessed']) <= day <= date.today(),
                 sid + ' 链接复核日期无效或早于取证日期')


def verify_answer_delivery(upstream, body, receipt):
    """仅核定稿中的链接，不把题干网址或未采用的候选材料当成交付出处。"""
    visible = _urls(body.replace("&amp;", "&"))
    sources = _sources(upstream)
    unknown = visible - set(sources.values())
    _require(not unknown, '答案链接未登记或与来源不符 ' + '、'.join(sorted(unknown)))
    needed = defaultdict(set)
    for eid, ev in upstream['evidence'].items():
        sid = ev['source_id']
        if sources.get(sid) in visible:
            needed[sid].add(eid)
    _check_receipts(receipt, upstream, needed)
    return visible


def _check_outline(record, upstream, scope, outline):
    rows = record['review'].get('scope_outline')
    _require(isinstance(rows, dict) and rows.keys() == upstream['requirements'].keys(),
             'scope_outline 未按原题逐问核对 B8 和 B9')
    for q, claims in upstream['requirements'].items():
        item = rows[q]
        _require(isinstance(item, dict) and _note(item.get('reason')), q + ' 缺范围和结论的核对理由')
        for key, cell, text in [('scope', 'B8', scope), ('outline', 'B9', outline)]:
            fragment = item.get(key)
            _require(_note(fragment) and fragment in text, f'{q} {cell} 引文与交付表不符')
        judged = {cid for rid in record['requirements'][q]
                  for branch in record['checks'][rid].get('links', {}).get('D', [])
                  for cid in branch['claim_ids']}
        core = {cid for cid in claims if not upstream['claims'][cid].get('supplement')}
        selected = item.get('claim_ids')
        _require(isinstance(selected, list) and selected and all(isinstance(c, str) for c in selected)
                 and len(set(selected)) == len(selected) and set(selected) <= core & judged,
                 q + ' B9 结论未对应本问已评分的非补充主张')


def _cell_urls(cell, rid, local_materials):
    text = str(cell.value or '')
    urls = _urls(text)

    def add_target(target, kind):
        if _WEB.match(target):
            urls.add(_url_key(target))
        else:
            # 题内资料可用工作簿定位符或随题文件，不能把它们当作需联网的出处。
            parts = urlsplit(target)
            _require(target.startswith('#') or (local_materials and parts.scheme in ('', 'file')
                     and not parts.netloc and parts.path), f'{rid} H 栏{kind}目标无效')

    if cell.data_type == 'f':
        # 离线核验不计算拼接公式，防止显示的来源与实际跳转地址不一致。
        target = re.match(r'^=HYPERLINK\(\s*"([^"]+)"\s*[,;)]', text, re.I)
        _require(target, rid + ' H 栏超链接公式须直接给出可核的目标地址')
        add_target(target[1], '公式')
    if cell.hyperlink and cell.hyperlink.target:
        add_target(cell.hyperlink.target, '原生链接')
    return urls


def _check_source_lines(text, used, sources, upstream, rid):
    if len(used) < 2:
        return
    # 同一行有多个出处时再按 H 内各行的唯一引用标记核对，防止两条网址互换。
    labels = {sid: upstream['sources'][sid].get('label', sid) for sid in used}
    for line in text.splitlines():
        plain = _WEB.sub('', line)
        marked = [sid for sid, label in labels.items()
                  if re.search(r'(?<![A-Za-z0-9])' + re.escape(label) + r'(?![A-Za-z0-9])', plain)]
        if len(marked) == 1:
            _require(_urls(line) <= {sources[marked[0]]}, rid + ' H 栏网址与标记不符 ' + marked[0])


def verify_rubric_delivery(record, upstream, workbook, answer_urls):
    from openpyxl import load_workbook

    sources = _sources(upstream)
    needed = defaultdict(set)
    with closing(load_workbook(workbook)) as book:
        sheet = book[record['task_id']]
        _check_outline(record, upstream, str(sheet['B8'].value), str(sheet['B9'].value))
        for row in sheet.iter_rows(min_row=12, max_col=8):
            rid = row[0].value
            if not rid:
                continue
            item = record['checks'][rid]
            cell = row[7]
            visible = _cell_urls(cell, rid, upstream['handoff']['mode'] != 'open')
            if str(row[1].value).startswith(('K_', 'L_')):
                _require(visible <= _urls(item['task_basis']), rid + ' H 栏链接未对应任务或轨迹依据')
                continue
            used = defaultdict(set)
            for branches in item['links'].values():
                for part in branches:
                    for eid in part['evidence_ids']:
                        sid = upstream['evidence'][eid]['source_id']
                        if sid in sources:
                            used[sid].add(eid)
            _require(visible <= {sources[s] for s in used}, rid + ' H 栏链接未对应本行证据')
            _check_source_lines(str(cell.value or ''), used, sources, upstream, rid)
            for sid, ids in used.items():
                if sources[sid] in visible | answer_urls:
                    needed[sid].update(ids)
                elif upstream['handoff']['mode'] == 'open':
                    raise ValueError(f'{rid} {sid} 的公开网址未出现在 H 栏或配套答案索引')
    _check_receipts(record['review'], upstream, needed)
