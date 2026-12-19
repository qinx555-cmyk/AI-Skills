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


def _url_strings(text):
    for match in _WEB.finditer(text):
        url = match.group().rstrip('.,;!')
        while url.endswith((')', ']')) and url.count(url[-1]) > url.count({')': '(', ']': '['}[url[-1]]):
            url = url[:-1]
        yield url


def _urls(text):
    return {_url_key(url) for url in _url_strings(text)}


def _sources(upstream):
    return {sid: _url_key(item['url']) for sid, item in upstream['sources'].items()
            if _WEB.match(item['url'])}


def source_basis(upstream, sid):
    """只复用同一题、同一来源、同一取证内容的既有核查。"""
    from bench_shared.evidence_trace import canonical
    return canonical([upstream["task_id"], upstream["question"], upstream["cutoff"], sid,
                      upstream["sources"][sid], {k: e for k, e in upstream["evidence"].items()
                                                 if e["source_id"] == sid}])


def _check_receipts(review, upstream, needed, root=None):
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
        if 'source_basis' in check or 'reuse' in check:
            basis = source_basis(upstream, sid)
            _require(check.get('source_basis') == basis, sid + ' 原件或证据已变动，须重新核实')
        if 'reuse' in check:
            from bench_shared.review_checks import attachment
            from bench_shared.evidence_trace import read
            _require(root is not None, '复用缺原件目录')
            old = read(attachment(root, check['reuse'], sid + ' 原始核查记录'))
            prior = old.get('review', old)
            original = prior['source_checks'][sid]
            _require(old.get('task_id') == upstream['task_id'] and old.get('issues') == []
                     and _note(prior.get('reviewer')) and 'reuse' not in original
                     and original.get('source_basis') == basis and ids <= set(original['evidence_ids'])
                     and original.get('checked') == check.get('checked') and _note(original.get('finding'))
                     and _note(check.get('reuse_reason')), sid + ' 缺可复用的同版实查依据或本轮复核理由')
        checked = check.get('checked')
        try:
            day = date.fromisoformat(checked)
        except (TypeError, ValueError) as exc:
            raise ValueError(sid + ' 链接复核日期无效') from exc
        _require(day.isoformat() == checked and
                 date.fromisoformat(upstream['sources'][sid]['accessed']) <= day <= date.today(),
                 sid + ' 链接复核日期无效或早于取证日期')


def verify_answer_delivery(upstream, body, receipt, *, portable=False, root=None):
    """仅核定稿中的链接，不把题干网址或未采用的候选材料当成交付出处。"""
    visible = _urls(body.replace("&amp;", "&"))
    sources = _sources(upstream)
    unknown = visible - set(sources.values())
    _require(not unknown, '答案链接未登记或与来源不符 ' + '、'.join(sorted(unknown)))
    if portable and upstream['handoff']['mode'] == 'open':
        # 仅约束成稿主张，不把舍弃证据和未采用的替代路线塞进交付件。
        for claim in upstream['claims'].values():
            for eid in claim['evidence_ids']:
                sid = upstream['evidence'][eid]['source_id']
                _require(sid in sources and sources[sid] in visible,
                         f'{sid} 答案缺少该主张的原始公开网址')
                source_urls(upstream['sources'][sid]['url'])
    needed = defaultdict(set)
    for eid, ev in upstream['evidence'].items():
        sid = ev['source_id']
        if sources.get(sid) in visible:
            needed[sid].add(eid)
    _check_receipts(receipt, upstream, needed, root)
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


# 新交付必须脱离制表机器与答案索引使用。冻结重放保留原版本语义。
_LOCAL = re.compile(r"(?i)(?:file:|sandbox:|vscode:|[a-z]:[\\/]|~[/\\]|/(?:Users|home|private|var|tmp|mnt|Volumes)/|\\\\[^\\]+\\)")


def source_urls(text):
    """逐行提取完整地址，保留页码、查询参数、哈希路由。仅做离线检查。"""
    from ipaddress import ip_address
    found = []
    for line in text.splitlines():
        _require(not _LOCAL.search(_WEB.sub('', line)), 'H 栏不得使用本机路径或本地文件链接')
        urls = list(_url_strings(line))
        _require(len(urls) <= 1, 'H 栏每个来源网址须单独一行')
        for url in urls:
            _url_key(url)
            u = urlsplit(url)
            host = u.hostname.rstrip('.').lower()
            _require(u.username is None and u.password is None and '\\' not in url and
                     not host.endswith(('.localhost', '.local', '.internal', '.lan'))
                     and host != 'localhost', '来源网址须为无凭据的公开链接')
            try:
                ip = ip_address(host)
            except ValueError:
                _require('.' in host and not re.fullmatch(r'[\d.]+', host), '来源网址不能是本机地址')
            else:
                _require(ip.is_global, '来源网址不能是本机或内网地址')
            found.append(url)
    return found


def _portable_cell(cell, rid):
    """验收实际可复制的显示文本。选填的原生链接不能代替明文网址。"""
    text = str(cell.value or '')
    target = cell.hyperlink.target if cell.hyperlink else None
    if cell.data_type == 'f':
        match = re.fullmatch(r'=HYPERLINK\(\s*"([^"]+)"(?:\s*[,;]\s*"([^"]*)")?\s*\)', text, re.I)
        _require(match and not cell.hyperlink, f'{rid} H 栏公式须使用固定网址和可见原文')
        target = match[1]
        text = match[2] if match[2] is not None else target
    urls = source_urls(text)
    if target or cell.hyperlink:
        _require(target in urls and not (cell.hyperlink and cell.hyperlink.location),
                 f'{rid} H 栏链接须与明文公开网址一致，不得依赖本机或其他文件')
    return text


def _portable_evidence(text, rid, used, sources, upstream):
    # 同行或紧邻上一行的标记与 URL 成对。逐个对照，不能借用答案索引。
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    pairs = []
    for i, line in enumerate(lines):
        urls = _urls(line)
        if urls:
            note = _WEB.sub('', line).strip()
            if not note and i and not _urls(lines[i-1]):
                note = lines[i-1]
            pairs.append((note, urls))
    for sid in used:
        label = upstream['sources'][sid].get('label', sid)
        tag = r'(?<![A-Za-z0-9])' + re.escape(label) + r'(?![A-Za-z0-9])'
        matches = [urls for note, urls in pairs if re.search(tag, note)]
        _require(matches and all(urls == {sources[sid]} for urls in matches),
                 f'{rid} H 栏须为 {sid} 标记逐一列出对应完整公开网址，不能只指向答案索引')


def verify_rubric_delivery(record, upstream, workbook, answer_urls, *, portable=False, root=None):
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
            if portable:
                displayed = _portable_cell(cell, rid)
            if str(row[1].value).startswith(('K_', 'L_')):
                _require(visible <= _urls(item['task_basis']), rid + ' H 栏链接未对应任务或轨迹依据')
                continue
            used = defaultdict(set)
            for branches in item['links'].values():
                for part in branches:
                    for eid in part['evidence_ids']:
                        sid = upstream['evidence'][eid]['source_id']
                        if portable and upstream['handoff']['mode'] == 'open':
                            _require(sid in sources, f'{rid} {sid} 缺原始公开网址')
                        if sid in sources:
                            used[sid].add(eid)
            _require(visible <= {sources[s] for s in used}, rid + ' H 栏链接未对应本行证据')
            _check_source_lines(str(cell.value or ''), used, sources, upstream, rid)
            if portable:
                # 题内自足的原表已随 B3 交付。若引用外部依据，仍须显示原始网址。
                prompt = str(sheet['B3'].value or '') if upstream['handoff']['mode'] == 'prompt' else ''
                external = [sid for sid, ids in used.items()
                            if not prompt or sources[sid] in visible | answer_urls
                            or not all(upstream['evidence'][eid].get('excerpt')
                                       and upstream['evidence'][eid]['excerpt'] in prompt for eid in ids)]
                _portable_evidence(displayed, rid, external, sources, upstream)
            for sid, ids in used.items():
                if sources[sid] in visible or (not portable and sources[sid] in answer_urls):
                    needed[sid].update(ids)
                elif upstream['handoff']['mode'] == 'open':
                    raise ValueError(f'{rid} {sid} 的公开网址未出现在 H 栏或配套答案索引')
    _check_receipts(record['review'], upstream, needed, root)
