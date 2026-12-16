"""Fixed, non-generative extraction worker. Executed by Codex command/exec in read-only mode."""
import hashlib
from http.client import HTTPSConnection, HTTPException
from ipaddress import ip_address
import json
import re
import socket
import ssl
import sys
from urllib.parse import urljoin, urlsplit, urldefrag, unquote, quote

CAP = 7200
MAX_BYTES = 24 * 1024 * 1024
PRIVATE = re.compile(r'(?i)(api[_-]?key|access[_-]?token|signature|password|session|secret|auth|token|credential)=')


def public(url):
    if (not isinstance(url, str) or len(url) > 1800 or not url.isascii()
            or re.search(r'[\s\\\x00-\x1f\x7f]', url) or PRIVATE.search(unquote(url))):
        return False
    try:
        u = urlsplit(url)
        return (u.scheme == 'https' and u.username is None and u.password is None and u.port in (443, None)
                and bool(re.fullmatch(r'[a-z0-9.-]+\.[a-z]{2,}', u.hostname or ''))
                and not u.hostname.endswith(('.local', '.internal', '.localhost', '.invalid', '.test')))
    except ValueError:
        return False


class Unavailable(Exception):
    pass


def _connect(host):
    # Resolve once, reject mixed/private address sets, then use a validated numeric IP
    # while retaining TLS hostname verification. No proxy, browser cookies or credentials.
    records = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    for _, _, _, _, address in records:
        ip = ip_address(address[0])
        if (not ip.is_global or ip.is_multicast or ip.is_reserved or
                (ip.version == 6 and (ip.ipv4_mapped or ip.sixtofour or ip.teredo))):
            raise Unavailable('non_public_address')
    context = ssl.create_default_context()
    for family, kind, proto, _, address in records[:4]:
        raw = socket.socket(family, kind, proto)
        try:
            raw.settimeout(12)
            raw.connect(address)
            conn = HTTPSConnection(host, timeout=12, context=context)
            conn.sock = context.wrap_socket(raw, server_hostname=host)
            return conn
        except OSError:
            raw.close()
    raise Unavailable('connection_or_tls')


def fetch(url):
    for _ in range(6):
        url = urldefrag(url).url
        if not public(url):
            raise Unavailable('non_public_url')
        parts = urlsplit(url)
        conn = _connect(parts.hostname)
        try:
            path = (parts.path or '/') + ('?' + parts.query if parts.query else '')
            conn.request('GET', path, headers={'User-Agent': 'Bench-Reader/1.0', 'Accept-Encoding':'identity',
                                             'Accept':'text/html,application/xhtml+xml,text/plain,application/pdf'})
            with conn.getresponse() as response:
                if response.status in (301, 302, 303, 307, 308):
                    location = response.getheader('Location')
                    if not location:
                        raise Unavailable('missing_redirect')
                    url = urljoin(url, location)
                    continue
                if response.status != 200:
                    raise Unavailable('http_' + str(response.status))
                if response.length and response.length > MAX_BYTES:
                    raise Unavailable('file_too_large')
                data = response.read(MAX_BYTES+1)
                if not data or len(data) > MAX_BYTES or response.length:
                    raise Unavailable('empty_or_oversize')
                return url, data, response.headers.get_content_type(), response.headers.get_content_charset()
        finally:
            conn.close()
    raise Unavailable('redirect_limit')


def html_text(data, url, charset):
    from lxml import html
    # lxml's HTML parser does not execute scripts or fetch subresources.
    if not charset:
        try:
            data.decode('utf-8')
            charset = 'UTF-8'
        except UnicodeDecodeError:
            pass
    parser = html.HTMLParser(no_network=True, encoding=charset)
    doc = html.document_fromstring(data, parser=parser)
    for el in doc.xpath('//script|//style|//template|//svg|//noscript|//iframe|//form|//nav|//*[@hidden]'):
        if el.getparent() is not None:
            el.drop_tree()
    for el in doc.xpath('//a[@href]'):
        link = urljoin(url, quote(el.get('href'), safe=":/?#[]@!$&'()*+,;=%-._~"))
        if public(link):
            el.tail = ' <' + link + '> ' + (el.tail or '')
    for el in doc.xpath('//th|//td'):
        el.tail = ' | ' + (el.tail or '')
    for el in doc.xpath('//title|//p|//div|//tr|//h1|//h2|//h3|//h4|//br|//li|//section|//article|//pre'):
        el.tail = '\n' + (el.tail or '')
    return '\n'.join(line for raw in doc.text_content().splitlines() if (line := ' '.join(raw.split())))


def excerpt(text, args):
    if not text.strip():
        raise Unavailable('no_selectable_text')
    start = args.get('offset', 0)
    if 'keyword' in args:
        match = re.search(re.escape(args['keyword']), text[start:], re.I)
        if not match:
            return None
        start += max(0, match.start()-400)
    if start >= len(text):
        raise Unavailable('offset_out_of_range')
    chunk = text[start:start+CAP]
    end = start + len(chunk)
    return dict(text=chunk, offset=start, next_offset=end if end < len(text) else None,
                truncated=end < len(text))


def pdf_excerpt(data, args):
    import pypdfium2 as pdf
    doc = pdf.PdfDocument(data)
    try:
        pages = len(doc)
        start = args.get('page', 1)
        if not 1 <= start <= pages:
            raise Unavailable('page_out_of_range')
        end = min(pages, start+99) if 'keyword' in args and 'page' not in args else start
        unreadable = False
        for number in range(start, end+1):
            page = doc[number-1]
            try:
                textpage = page.get_textpage()
                try:
                    text = textpage.get_text_bounded().replace('\r\n','\n')
                finally:
                    textpage.close()
            finally:
                page.close()
            if not text.strip():
                unreadable = True
                continue
            found = excerpt(text, args)
            if found:
                return dict(found, page=number, pages=pages)
        if unreadable:
            raise Unavailable('no_selectable_text')
        return dict(status='no_results', page=start, last_page=end, pages=pages)
    finally:
        doc.close()


def read(name, args):
    url, data, mime, charset = fetch(args['url'])
    meta = dict(final_url=url, content_sha256=hashlib.sha256(data).hexdigest(), mime=mime)
    is_pdf = b'%PDF-' in data[:1024]
    if name == 'read_pdf':
        if not is_pdf:
            raise Unavailable('not_pdf')
        part = pdf_excerpt(data, args)
    elif name == 'read_webpage':
        if is_pdf:
            raise Unavailable('use_read_pdf')
        if mime == 'text/plain':
            text = data.decode(charset or 'utf-8', errors='replace')
        elif mime in ('text/html', 'application/xhtml+xml'):
            text = html_text(data, url, charset)
        else:
            raise Unavailable('unsupported_content')
        part = excerpt(text, args) or dict(status='no_results')
    else:
        raise Unavailable('invalid_tool')
    return dict({'status':'ok'}, **meta, **part)


if __name__ == '__main__':
    try:
        if sys.argv[1] == 'check':
            import lxml.html
            import pypdfium2
            result = dict(status='ready')
        else:
            result = read(sys.argv[1], json.loads(sys.argv[2]))
    except Unavailable as exc:
        result = dict(status='unavailable', reason=str(exc))
    except (HTTPException, OSError):
        result = dict(status='error', reason='network')
    except Exception:
        result = dict(status='error', reason='extraction')
    print(json.dumps(result, ensure_ascii=False))
