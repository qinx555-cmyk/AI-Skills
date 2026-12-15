"""按指定评测平台本次可用的文本模型目录筛选，不读取凭据。"""
import re

from review_checks import identity, require


SOURCE = 'approved-model-platform'


def key(value):
    """兼容大小写、全角、分隔符及同一款模型的加速入口。"""
    return ''.join(c for c in identity(value) if c.isalnum()).removesuffix('highspeed')


def eligible_models(catalog):
    require(isinstance(catalog, dict) and catalog.get('source') == SOURCE
            and catalog.keys() <= {'source', 'models', 'exclude'},
            '新试答须提供指定评测平台的模型目录')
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
