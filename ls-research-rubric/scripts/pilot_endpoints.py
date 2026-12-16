"""Load verified endpoints only from the current user's private configuration."""
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import stat
from urllib.parse import urlsplit

PRIVATE = Path.home() / '.config' / 'bench-skills'


def _secure(path, directory=False):
    info = path.lstat()
    kind = stat.S_ISDIR if directory else stat.S_ISREG
    if not kind(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise ValueError('配置目录及文件须由本人独占，禁止符号链接')


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError('配置中存在重复字段')
    return dict(pairs)


def _parse(value, *, gateway):
    if not isinstance(value, str) or not re.fullmatch(r'https://[A-Za-z0-9./_-]+', value):
        raise ValueError('请使用不含凭据的 HTTPS 地址')
    url = urlsplit(value)
    labels = url.netloc.lower().split('.')
    if (len(labels) < 2 or not labels[-1].isalpha()
            or any(not re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?', s) for s in labels)):
        raise ValueError('服务主机须为完整域名')
    if gateway:
        if url.path not in ('', '/'):
            raise ValueError('模型网关只填写源站')
    elif not url.path or any(p in ('', '.', '..') for p in url.path.split('/')[1:]):
        raise ValueError('检索服务须指定有效的路径')
    return url.hostname, url.path


@lru_cache(maxsize=1)
def endpoints():
    """Pin the two endpoints for the lifetime of this command."""
    file = PRIVATE / 'endpoints.json'
    try:
        _secure(PRIVATE, directory=True)
        _secure(file)
        data = json.loads(file.read_text(encoding='utf-8'), object_pairs_hook=_unique)
        if not isinstance(data, dict) or set(data) != {'gateway', 'mcp'}:
            raise ValueError
        gateway, _ = _parse(data['gateway'], gateway=True)
        host, path = _parse(data['mcp'], gateway=False)
        if gateway == host:
            raise ValueError
        return gateway, host, path
    except (ValueError, OSError, RecursionError):
        raise ValueError('请核实本机 endpoints.json 的地址、归属及私有权限') from None
