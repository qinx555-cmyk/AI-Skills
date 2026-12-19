"""评分侧的全文盲读与双向比对。程序核验留证，完整性、独立性和语义仍由终审实查。"""
import argparse
import json
import re
from pathlib import Path

from evidence_trace import canonical, local, original, read
from review_checks import attachment, content_key, exact_keys, identity, require, research_note


def blind_packet(upstream):
    """主控只交付题面、作答限制和原件入口，不向盲读者开放上游文件。"""
    plan = upstream['handoff']
    return dict(task_id=upstream['task_id'], question=upstream['question'], cutoff=upstream['cutoff'],
                mode=plan['mode'], retrieval=plan['retrieval'],
                sources={sid: dict(url=re.sub(r'#(?:page=|:~:text=).*$', '', s['url'], flags=re.I),
                                   version=s['version'],
                                   **{k: s[k] for k in ('document_id', 'document_sha256') if k in s})
                         for sid, s in upstream['sources'].items()})


def notes(row, fields, label):
    require(isinstance(row, dict), label + ' 记录须为对象')
    for key in fields.split():
        require(research_note(row.get(key)), label + ' 缺具体记录 ' + key)


def checked_file(root, ref, label):
    require(isinstance(ref, dict) and 'path' in ref and 'sha256' in ref, label + ' 缺文件或摘要')
    return attachment(root, ref, label)


def check_reading(root, sid, source, evidence, mode):
    require(isinstance(source, dict) and source.get('reading_mode', 'full') in ('full', 'focused'),
            sid + ' 无效的原件审阅方式')
    focused = source.get('reading_mode') == 'focused'
    if focused:
        require(source.get('kind') in ('annual_report', 'patent', 'protocol', 'long_appendix')
                and source.get('complete') is False and source.get('scope_complete') is True,
                sid + ' 仅超长资料允许重点读，不得标作完整通读')
        notes(source, 'selection_basis counter_search counter_result', sid + ' 重点复核')
    else:
        require(source.get('complete') is True, sid + ' 原件未完整通读')
    path = checked_file(root, source.get('fulltext'), sid + ' 全文')
    text = path.read_text(encoding='utf-8-sig')
    lines = text.splitlines()
    for key, ev in evidence.items():
        require(original(text, ev['excerpt']), sid + '/' + key + ' 上游原句与独立获取的全文不符')
    if mode == 'open':
        quotes = {content_key(ev['excerpt']) for ev in evidence.values()}
        require(not all(content_key(line) in quotes for line in lines if line.strip())
                and content_key(text) != ''.join(content_key(e['excerpt']) for e in evidence.values()),
                sid + ' 只有上游摘录，须提供完整原件')
    sections = source.get('sections')
    require(isinstance(sections, list) and sections, sid + ' 缺逐段阅读记录')
    end, spans = 0, []
    for section in sections:
        notes(section, 'locator finding', sid + ' 阅读区段')
        start, stop = section.get('from_line'), section.get('through_line')
        require(type(start) is int and type(stop) is int and start == end + 1 and start <= stop <= len(lines),
                sid + ' 阅读区段断档、重复或越界')
        reviewed = section.get('reviewed', not focused)
        require(type(reviewed) is bool and (focused or reviewed), sid + ' 区段须明确是否实际阅读')
        if reviewed:
            if spans and spans[-1][1] == start - 1:
                spans[-1][1] = stop
            else:
                spans.append([start - 1, stop])
        end = stop
    require(end == len(lines), sid + ' 全文未读至末行')
    if focused:
        require(spans and any(not part['reviewed'] for part in sections), sid + ' 须区分精读区段与略过区段')
        passages = ['\n'.join(lines[start:stop]) for start, stop in spans]
        for key, ev in evidence.items():
            require(any(original(part, ev['excerpt']) for part in passages),
                    sid + '/' + key + ' 证据不在精读区段，须补读')
    else:
        passages = [text]
    items = source.get('items')
    require(isinstance(items, dict) and items, sid + ' 缺独立提取的证据')
    for key, item in items.items():
        label = sid + '/' + key
        require(key.strip(), sid + ' 独立证据缺编号')
        notes(item, 'locator observation scope', label)
        require(item.get('polarity') in ('support', 'limit', 'counter', 'inconclusive'),
                label + ' 需标明支持、限制、相反或无法定论')
        quote = item.get('quote')
        require(isinstance(quote, str) and any(original(part, quote) for part in passages), label + ' 独立摘录无法在对应全文中定位')
    return items


def compare(sid, items, evidence, review):
    notes(review, 'omissions selectivity counterevidence', sid)
    checks = {content_key(review[k]).strip('。.!！') for k in ('omissions', 'selectivity', 'counterevidence')}
    require(len(checks) == 3 and not any(re.fullmatch(
        r'(?:未见|没有|无|未发现|不存在|未找到)(?:遗漏|漏引|选择性引用|断章取义|相反证据|反证|冲突|问题)', text)
        for text in checks),
            sid + ' 需分别说明遗漏、选择性引用和相反证据')
    require(review.get('status') in ('clear', 'resolved'), sid + ' 证据复核未解决')
    if review['status'] == 'resolved':
        notes(review, 'resolution', sid)
    links = review.get('items')
    exact_keys(links, items, sid + ' 未逐条处置独立提取的证据')
    covered = set()
    for key, link in links.items():
        label = sid + '/' + key
        notes(link, 'reason', label)
        action, ids = link.get('outcome'), link.get('evidence_ids')
        require(action in ('matched', 'reconciled', 'excluded'), label + ' 证据差异未解决')
        require(isinstance(ids, list) and all(isinstance(i, str) and i in evidence for i in ids)
                and len(set(ids)) == len(ids) and bool(ids) == (action != 'excluded'),
                label + ' 上游证据编号缺失、重复、跨来源或误作排除')
        if action == 'reconciled':
            require(review['status'] == 'resolved', label + ' 需记录差异的处置和复验')
        if items[key]['polarity'] != 'support':
            notes(link, 'impact', label + ' 需说明对结论及判分的影响')
        covered.update(ids)
    require(covered == set(evidence), sid + ' 上游证据未反查至独立提取结果 ' + str(sorted(set(evidence) - covered)))


def verify_fulltext(record, root, upstream):
    review = record['review'].get('fulltext_review')
    require(isinstance(review, dict), '缺独立全文复核 review.fulltext_review')
    require(review.get('issues') == [], '全文复核存在未决问题或未记录问题状态')
    path = checked_file(root, review.get('extraction'), '揭盲前的独立提取记录')
    extraction = read(path)
    packet = blind_packet(upstream)
    require(isinstance(extraction, dict) and extraction.get('packet_sha256') == canonical(packet),
            '独立提取与本题、检索限制或原件版本不符')
    notes(extraction, 'reader', '全文复核')
    up_root = local(root, record['upstream_review']).parent
    receipt = read(local(up_root, upstream['review']['evidence']))
    excluded = [*upstream['authors'], upstream['review']['reviewer'], receipt['challenger'],
                *record['authors'], *record['judges']]
    excluded.extend(t['solver'] for t in record.get('pilot', {}).get('trials', []) if 'solver' in t)
    require(identity(extraction['reader']) not in {identity(p) for p in excluded}, '全文复核人不独立')
    exact_keys(extraction.get('sources'), packet['sources'], '独立阅读全文未覆盖全部原件')
    exact_keys(review.get('sources'), packet['sources'], '双向比对未覆盖全部原件')
    if packet['mode'] == 'open' and packet['retrieval'] in ('combined', 'mcp-only'):
        search = extraction.get('search')
        require(isinstance(search, list) and search, '开放检索缺独立反向查证记录')
        for entry in search:
            notes(entry, 'tool query result', '反向查证')
    for sid in packet['sources']:
        evidence = {k: v for k, v in upstream['evidence'].items() if v['source_id'] == sid}
        items = check_reading(root, sid, extraction['sources'][sid], evidence, packet['mode'])
        compare(sid, items, evidence, review['sources'][sid])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--packet', type=Path, help='主控从上游台账导出盲读任务')
    group.add_argument('--check', type=Path, help='在试答前核对评分记录和全文复核附件')
    args = parser.parse_args()
    if args.packet:
        packet = blind_packet(read(args.packet))
        print(json.dumps(dict(packet=packet, packet_sha256=canonical(packet)), ensure_ascii=False, indent=2))
    else:
        root = args.check.resolve().parent
        record = read(args.check)
        verify_fulltext(record, root, read(local(root, record['upstream_review'])))
        print('全文复核留证结构校验通过，仍须独立终审核实原件、盲读过程与判断。')


if __name__ == '__main__':
    main()
