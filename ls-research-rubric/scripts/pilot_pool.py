"""转换并筛选当次平台模型目录。不读取密钥或发起请求。"""
import re

from review_checks import identity, require


SOURCE = 'approved-model-platform'  # 旧版冻结记录
API_SOURCE = 'approved-model-api'
MODEL_TYPES = {'chat', 'image', 'embedding', 'video', 'ocr', 'decisions', 'rerank', 'audio'}

# 只在建立新目录时推断能力，历史验签始终复用原目录和排除依据。
TEXT_FAMILY = re.compile(
    r'^(?:claude|gemini|grok|(?:chat)?glm|kimi|moonshot|deepseek|minimax|qwen|qwq|'
    r'doubao|hunyuan|hy(?=\d)|llama|mistral|mixtral|ernie)(?![a-z])')
NON_CHAT = re.compile(
    r'(?<![a-z])(?:auto(?:matic|router)?|router|routing|route|default|fallback|embeddings?|rerank(?:er)?|'
    r'images?|imagegen|imagen|banana|video|audio|tts|asr|speech|transcri(?:be|ption)|ocr|'
    r'mt|translat(?:e|or|ion)|moderation|sql)(?![a-z])|自动路由|自动选择|图像生成|翻译专用')


def api_catalog(payload, *, include=None, exclude=None):
    """保留 /v1/models 全部条目。可用本机审核的对话 ID 清单代替族名推断。"""
    require(isinstance(payload, dict) and not payload.get('error') and not payload.get('errors')
            and payload.get('success') is not False and payload.get('object') != 'error'
            and all(str(payload.get(k, 200)).lower() in ('0', '200', 'ok', 'success')
                    for k in ('code', 'status')),
            '平台返回模型目录错误')
    data = payload.get('data')
    require(isinstance(data, list) and data, '平台未返回非空模型目录')
    for meta in (payload, payload.get('meta') or {}, payload.get('links') or {}):
        require(isinstance(meta, dict) and not any(meta.get(k) for k in (
            'pagination', 'page', 'offset', 'has_more', 'hasMore', 'next', 'next_page', 'nextPage',
            'next_cursor', 'nextCursor', 'next_page_token', 'nextPageToken', 'truncated'))
            and all(meta.get(k, len(data)) == len(data) for k in ('total', 'total_count', 'totalCount')),
            '模型目录可能分页或不完整，先取得完整目录')
    exclude = {} if exclude is None else exclude
    require(include is None or isinstance(include, list)
            and all(isinstance(i, str) and i.strip() for i in include),
            'include 应为已核实的对话模型 ID 数组')
    require(isinstance(exclude, dict) and all(isinstance(v, str) and v.strip()
            for pair in exclude.items() for v in pair), 'exclude 应为模型 ID 到排除理由的映射')
    rows, reasons = [], {}
    for item in data:
        require(isinstance(item, dict) and isinstance(item.get('id'), str), '模型目录缺 ID')
        mid = item['id']
        require(all(isinstance(item.get(k) or '', str) for k in ('label', 'owned_by')),
                '模型名称或厂商格式不符')
        label = (item.get('label') or '').strip()
        category = label.casefold() if label.casefold() in MODEL_TYPES else None
        name = mid if category or not label else label
        vendor = (item.get('owned_by') or '').strip() or 'unknown'
        rows.append(dict(id=mid, name=name, vendor=vendor))
        if category and category != 'chat':
            reasons[mid] = f'平台标注为 {category}，不支持文本对话试答'
        elif mid in exclude:
            reasons[mid] = exclude[mid]
        elif identity(vendor) in ('unknown', 'n/a', 'null'):
            reasons[mid] = '无法确认模型厂商'
        elif NON_CHAT.search(identity(f'{mid} {name} {vendor}')):
            reasons[mid] = '专用模型或无法确认实际模型的路由入口'
        elif any(item.get(k) is False for k in ('supports_tools', 'supports_function_calling')):
            reasons[mid] = '平台明确不支持工具调用'
        elif any(item.get(k) is False for k in ('enabled', 'available', 'supports_chat')) or any(
                not isinstance(item[k], list) or 'text' not in item[k]
                for k in ('input_modalities', 'output_modalities') if k in item):
            reasons[mid] = '平台未开放通用文本对话'
        elif include is not None and mid not in include:
            reasons[mid] = '不在本机已核实的对话模型清单'
        elif include is None and not TEXT_FAMILY.match(identity(mid).rsplit('/', 1)[-1]):
            reasons[mid] = '无法按模型 ID 确认通用文本对话能力'
    catalog = dict(source=API_SOURCE, models=rows, exclude=reasons)
    # API 不提供显示名时，两种版本号顺序不能靠同名去重。只在另一入口合格时排除别名。
    approved = {identity(mid): mid for mid in eligible_models(catalog)}
    for row in rows:
        mid = row['id']
        match = re.fullmatch(r'claude-(opus|sonnet|haiku)-(\d+)-(\d+)(?:-highspeed)?', identity(mid))
        if match:
            series, major, minor = match.groups()
            preferred = approved.get(f'claude-{major}.{minor}-{series}')
            if preferred:
                reasons.setdefault(mid, f'与 {preferred} 仅版本号写法和位置不同，合并同一模型入口')
    eligible_models(catalog)
    return catalog


def verified_model(catalog, requested, returned):
    if requested == returned:
        return True
    if not catalog or not isinstance(returned, str):
        return False
    pair = re.fullmatch(r'claude-(\d+)\.(\d+)-(opus|sonnet|haiku)', requested)
    if not pair:
        return False
    major, minor, series = pair.groups()
    vendors = {r['id']: identity(r['vendor']) for r in catalog['models']}
    return (returned == f'claude-{series}-{major}-{minor}'
            and vendors.get(requested) == vendors.get(returned) == 'anthropic'
            and requested in catalog.get('exclude', {}).get(returned, ''))


def key(value):
    """兼容大小写、全角、分隔符及同一款模型的加速入口。"""
    return ''.join(c for c in identity(value) if c.isalnum()).removesuffix('highspeed')


def eligible_models(catalog):
    require(isinstance(catalog, dict) and catalog.get('source') in (SOURCE, API_SOURCE)
            and catalog.keys() <= {'source', 'models', 'exclude', 'retrieval'}
            and ('retrieval' not in catalog or (catalog['source'] == API_SOURCE
                                                and isinstance(catalog['retrieval'], dict))),
            '须提供指定平台模型目录')
    rows, exclusions = catalog.get('models'), catalog.get('exclude', {})
    require(isinstance(rows, list) and rows and isinstance(exclusions, dict),
            '缺少平台文本模型清单或排除理由格式不符')
    by_id, blocked, seen = {}, set(), set()
    for row in rows:
        require(isinstance(row, dict) and row.keys() == {'vendor', 'name', 'id'},
                '目录每项只填厂商 vendor、显示名 name 和模型 id')
        mid = row['id']
        require(isinstance(mid, str) and re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9._:/+-]*', mid)
                and mid not in by_id, '模型 ID 重复或不规范')
        keys = {key(mid), key(row['name'])}
        require(all(keys) and key(row['vendor']), '缺少可识别的模型名称或厂商')
        by_id[mid] = keys
        if any('gpt' in token for token in keys | {key(row['vendor'])}):
            blocked.update(keys)
    require(exclusions.keys() <= by_id.keys()
            and all(isinstance(reason, str) and reason.strip() for reason in exclusions.values()),
            '能力不符、身份不清及其他手工排除项须逐项说明理由')
    # 同一显示名下的多个版本别名只保留一个。排序后去重，避免菜单顺序影响抽签。
    candidates = []
    for mid in sorted(by_id):
        keys = by_id[mid]
        if mid in exclusions or keys & blocked or keys & seen:
            continue
        candidates.append(mid)
        seen.update(keys)
    require(len(candidates) >= 3, '至少需要 3 个不同的可用非 GPT 模型，试答未完成')
    return candidates
