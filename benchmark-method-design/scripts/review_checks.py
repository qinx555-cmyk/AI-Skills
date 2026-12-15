"""检查独立复核材料与本版交付的对应关系。凭据内容及人员身份仍需独立实查。"""
from decimal import Decimal, InvalidOperation, localcontext
import hashlib
from pathlib import Path
import re
import unicodedata


def identity(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("缺少参与者标识")
    return unicodedata.normalize("NFKC", value).strip().casefold()


def require(ok, message):
    if not ok:
        raise ValueError(message)


def attachment(root, ref, name):
    root = Path(root).resolve()
    filename = ref['path']
    require(isinstance(filename, str) and filename.strip() and not Path(filename).is_absolute(),
            name + ' 缺本题相对路径')
    path = (root / filename).resolve()
    require(root in path.parents and path.is_file(), name + ' 文件缺失或不在本题目录内')
    data = path.read_bytes()
    require(data.strip() and hashlib.sha256(data).hexdigest() == ref['sha256'],
            name + ' 空白或摘要不符')
    return path


def content_key(text):
    return ''.join(unicodedata.normalize('NFKC', text).split())


def adjudication(a, att, draft_paths, ruling_path, review_path, read, fields):
    """将独立裁决逐项对到三稿、定稿及终审者另列的争议。"""
    prod = a['production']
    hashes = {writer: ref['sha256'] for writer, ref in prod['drafts'].items()}
    paths = [*draft_paths.values(), ruling_path, review_path]
    require(len({(p.stat().st_dev, p.stat().st_ino) for p in paths}) == 5,
            '三稿、裁决与终审不可共用同一文件')
    texts = {p: p.read_text(encoding='utf-8-sig') for p in paths}
    fingerprints = {content_key(t) for t in texts.values()}
    require('' not in fingerprints and len(fingerprints) == 5,
            '三稿、裁决与终审内容为空或重复，不能另存同一材料')
    drafts = {writer: texts[path] for writer, path in draft_paths.items()}
    try:
        ruling = read(ruling_path)
    except ValueError as exc:
        raise ValueError('裁决须为含逐项取舍理由的独立 JSON 记录') from exc
    require(isinstance(ruling, dict) and ruling.get('task_id') == a['task_id']
            and ruling.get('revision') == a['revision'] and ruling.get('judge') == prod['judge']
            and ruling.get('draft_sha256') == hashes, '裁决与题号、版本、裁决者或三稿摘要不符')
    decisions = ruling.get('claims')
    require(isinstance(decisions, dict) and decisions.keys() == a['claims'].keys(),
            '裁决未逐项覆盖定稿主张')
    disputes = ruling.get('disputes')
    require(isinstance(disputes, dict) and isinstance(att.get('disputes'), dict)
            and disputes.keys() == att['disputes'].keys(), '裁决与终审的争议清单不一致')

    def decision(row, allowed, key, evidence):
        require(isinstance(row, dict), key + ' 缺裁决记录')
        fields(row, 'action reason')
        require(row['action'] in allowed, key + ' 缺明确取舍或仍未裁决')
        reason = content_key(row['reason'])
        require(reason not in fingerprints and reason not in {row['action'], key, '同上', '无'},
                key + ' 取舍理由不能照抄稿件或只列结论')
        refs = row.get('evidence_ids')
        require(isinstance(refs, list) and refs and len(set(refs)) == len(refs)
                and set(refs) <= set(evidence), key + ' 裁决依据未关联对应证据')

    for key, claim in a['claims'].items():
        decision(decisions[key], ('保留', '修正', '补入'), key, claim['evidence_ids'])
        require(content_key(decisions[key]['reason']) != content_key(claim['quote']),
                key + ' 裁决理由不能只抄定稿原句')
    for key, row in disputes.items():
        require(key.strip() and isinstance(row, dict), '争议缺编号或裁决记录')
        fields(row, 'writer quote')
        require(row['writer'] in drafts and row['quote'] in drafts[row['writer']]
                and row['quote'] == att['disputes'][key], key + ' 争议与原稿或独立终审不符')
        claim = row.get('claim_id')
        require(claim in a['claims'] or (claim is None and row.get('action') == '舍弃'),
                key + ' 未关联裁决后的主张')
        decision(row, ('保留', '修正', '舍弃'), key,
                 a['claims'][claim]['evidence_ids'] if claim is not None else a['evidence'])
        require(content_key(row['reason']) != content_key(row['quote']),
                key + ' 缺争议原句的取舍理由')


def independent(a, root, read, fields, basis):
    review = a['review']
    fields(review, 'evidence evidence_sha256')
    path = attachment(root, {'path': review['evidence'], 'sha256': review['evidence_sha256']},
                      '独立终审记录')
    att = read(path)
    fields(att, 'reviewer challenger challenge rebuttal')
    require(att['task_id'] == a['task_id'] and att['revision'] == a['revision']
            and att['reviewer'] == review['reviewer'] and att['sha256'] == review['sha256'],
            '终审记录与题号、版本、审阅人或最终文本不符，须回查当前全文')
    people = [identity(p) for p in [*a['authors'], att['reviewer'], att['challenger']]]
    require(len(people) == len(set(people)), '制作、找错和终审须由不同人员承担')
    require(att['issues'] == [], '终审仍有未决问题')
    require(set(att['requirements']) == set(a['requirements']), '独立拆题与题面要求未对齐')
    for key, quote in att['requirements'].items():
        require(isinstance(quote, str) and quote.strip() and quote in a['question'],
                key + ' 独立拆题缺题面原句')
    require(att['claims'] == {k: v['quote'] for k, v in a['claims'].items()},
            '终审逐条反查的主张与交接内容不一致')
    require(a.get('mode') in ('direct', 'synthesis', 'reuse'), '须明确直接解答、三答一裁或复用')
    if a['mode'] == 'synthesis':
        fields(att, 'counter_search')
        prod = a['production']
        drafts = prod['drafts']
        require(isinstance(drafts, dict) and len(drafts) == 3, '须有三份独立完整稿')
        authors = {identity(x) for x in a['authors']}
        judge = identity(prod['judge'])
        writers = {identity(x) for x in drafts}
        require(len(writers) == 3 and writers <= authors and judge in authors - writers,
                '三稿作者、裁决者必须列入制作方且互异')
        paths = {x: attachment(root, ref, '独立稿 ' + x) for x, ref in drafts.items()}
        require(len({ref['sha256'] for ref in drafts.values()}) == 3,
                '三份独立稿重复，请核对含各自身份和来源的原始交卷记录')
        ruling = attachment(root, prod['ruling'], '裁决')
        adjudication(a, att, paths, ruling, path, read, fields)
    elif a['mode'] == 'reuse':
        fields(att, 'prior_version reuse_check')
    require(att.get('basis_sha256') == basis, '终审依据缺失或已变更，须回查证据版本、主张映射和复算输入后重审')


NUMBER = re.compile(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|\.[0-9]+)')


def number(s):
    require(isinstance(s, str) and len(s) <= 80 and NUMBER.fullmatch(s), '用十进制字符串保存数值')
    return Decimal(s)


# 先识别完整数，再去掉合法的千分位。普通空格可能是列界，三位分组有歧义时退回。
PRINTED = re.compile(
    r'(?<![\d.+-])(?<!\d,)(?<!\d[eE])(?!(?<=\d )\d{3}(?!\d))'
    r'[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)'
    r'(?!\d|[.,]\d|[eE][+-]?\d| \d{3}(?!\d))')


def normalized(text):
    text = text.translate(str.maketrans('−－＋．，％／０１２３４５６７８９', '--+.,%/0123456789'))
    text = re.sub(r'(?<=\d)(?:, +|[\u00a0\u2009\u202f])(?=\d{3}(?!\d))', ',', text)
    text = re.sub(r'[^\S\r\n]+', ' ', text)
    return re.sub(r'([+-]) (?=\d|\.\d)', r'\1', text)


def located_numbers(token, text, *, context=None, unit=None, unique_line=False):
    """返回摘录内与完整原文一致的数字位置，保留单位和符号边界。"""
    fragment = normalized(text).strip()
    source = normalized(context) if context is not None else fragment
    start = source.find(fragment)
    if not fragment or start < 0:
        return set()
    if unique_line and (len(fragment.splitlines()) != 1 or source.find(fragment, start + 1) >= 0):
        return set()
    found = set()
    while start >= 0:
        end = start + len(fragment)
        # 在完整原件上检查两端，防止截掉负号、小数或千分位。
        for match in PRINTED.finditer(source, start):
            if match.start() >= end:
                break
            if match.end() > end or match.group().replace(',', '') != token:
                continue
            if unit is not None:
                suffix = normalized(unit).strip()
                tail = source[match.end():]
                value = re.match(r' *' + re.escape(suffix), tail)
                if not value or (suffix and match.end() + value.end() > end):
                    continue
                rest = tail[value.end():]
                # 区分“8 mg / 40 mg”与“8 mg / kg”，不允许把派生单位截短。
                if re.match(r' *(?:[%‰‱·^⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺]|/ *[^\s\d.+-]|[×*] *10\b|× *10[⁰¹²³⁴⁵⁶⁷⁸⁹])', rest):
                    continue
                if re.match(r'[a-zA-Zµμ]', rest) or (suffix and re.match(r'\d', rest)):
                    continue
                # 空格也可连接复合单位，如 mg kg⁻¹。不要将整句后续英文误作单位。
                if re.match(r' +[a-zA-Zµμ]+ *(?:[⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁺^]|[+-]?\d)', rest):
                    continue
                if suffix in ('人', '例', '件') and rest.startswith('次'):
                    continue
            found.add((match.start() - start, match.end() - start))
        if unique_line or found:
            break
        start = source.find(fragment, start + 1)
    return found


def check_fraction(excerpt, positions, label):
    """原文以 a/b 表达时按斜线两侧的实际数值核对，不能从旁边补一个分母。"""
    text = normalized(excerpt).strip()
    numbers = list(PRINTED.finditer(text))
    pairs = [(x.span(), y.span()) for x, y in zip(numbers, numbers[1:])
             if text[x.end():y.start()].strip().endswith('/')]
    require(len(pairs) <= 1, label + ' 摘录含多组分数，请分别定位到目标组')
    if pairs:
        top, bottom = pairs[0]
        require(top in positions[0] and bottom in positions[1],
                label + ' 复算原数不在留证摘录中的对应分子、分母位置')
    else:
        require(len(positions[0] | positions[1]) >= 2, label + ' 分子和分母不能共用同一个数字位置')


def calculate(item, evidence, root, fields, *, captures=None, body=None):
    calc = item['calculation']
    require(isinstance(calc, dict), '独立复算须记录原数、算法与结果')
    fields(calc, 'op result unit')
    result = calc['result']
    if calc['op'] == 'percent':
        require(calc['unit'] == '%' and located_numbers(result, item['quote'], unit='%', context=body),
                '百分数与单位不符')
    else:
        unit = '' if calc['unit'] in ('1', '无量纲', '无单位', '无', 'unitless') else calc['unit']
        require(located_numbers(result, item['quote'], context=body, unit=unit),
                '复算结果或单位与答案原句不符')
    if calc['op'] == 'external':
        fields(calc, 'method reason')
        path = attachment(root, calc, '独立复算底稿')
        require(located_numbers(result, path.read_text(encoding='utf-8-sig')), '复算底稿缺对应结果')
        return
    inputs = calc['inputs']
    require(isinstance(inputs, list) and len(inputs) >= 2, '缺少复算原数')
    values, positions = [], []
    for row in inputs:
        ev = row['evidence_id']
        require(ev in item['evidence_ids'], '原数不在本主张证据内')
        values.append(number(row['value']))
        if 'unit' in row:
            fields(row, 'unit')
        excerpt = evidence[ev]['excerpt']
        spans = located_numbers(row['value'], excerpt, unit=row.get('unit', ''), unique_line=True,
                                context=captures[ev] if captures is not None else None)
        require(spans, ev + ' 复算原数不在留证摘录中或数值、单位、行定位不符')
        positions.append(spans)
    op = calc['op']
    require(op in ('sum', 'product', 'difference', 'ratio', 'percent'), '不支持的计算类型')
    require(len(values) == 2 or op in ('sum', 'product'), '差值及比例须有两个原数')
    if op in ('percent', 'ratio'):
        a, b = (entry['evidence_id'] for entry in inputs)
        if a == b or (evidence[a].get('sha256') and evidence[a].get('sha256') == evidence[b].get('sha256')
                      and evidence[a]['excerpt'] == evidence[b]['excerpt']):
            check_fraction(evidence[a]['excerpt'], positions, a)
    if op in ('percent', 'sum', 'difference'):
        declared = {normalized(row['unit']).strip() for row in inputs if 'unit' in row}
        require(len(declared) <= 1, '原数单位不同，须先核实换算关系并独立复算')
        if op != 'percent' and declared:
            require(normalized(calc['unit']).strip() in declared, '计算输入和输出单位不一致')
    places = calc['places']
    require(type(places) is int and 0 <= places <= 20, '复算精度无效')
    try:
        with localcontext() as ctx:
            ctx.prec = 200
            if op == 'sum':
                expected = sum(values)
            elif op == 'product':
                expected = Decimal(1)
                for n in values:
                    expected *= n
            elif op == 'difference':
                expected = values[0] - values[1]
            else:
                require(values[1] != 0, '分母为零')
                expected = values[0] / values[1]
                if op == 'percent':
                    expected *= 100
            expected = expected.quantize(Decimal(1).scaleb(-places), rounding='ROUND_HALF_UP')
            require(number(result) == expected, '独立复算不符，应为 ' + str(expected))
    except (InvalidOperation, OverflowError) as exc:
        raise ValueError('复算精度超出可核范围') from exc
