"""指定平台的官方 HTTPS 接口。每次调用独立连接，不跟随重定向或自行重发。"""
from contextlib import suppress
from copy import copy
from http.client import HTTPException, HTTPSConnection
import json
import socket
from threading import TIMEOUT_MAX, Timer
from time import monotonic

from pilot_pool import eligible_models, verified_model
from pilot_literature import TOOLS


class GatewayError(Exception):
    """仅明确未产生原卷的模型或平台故障才带 kind。"""

    def __init__(self, reason, kind=None):
        super().__init__(reason)
        self.reason = reason
        self.kind = kind


def _shutdown(sock):
    # 仅设置 socket 超时无法阻止服务器持续返回少量数据。
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _decode(status, raw):
    """只摘录状态码和已知错误码，防止网关响应回显凭据或请求正文。"""
    code = 'HTTP %d' % status
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, RecursionError):
        if raw.lstrip().startswith((b'{', b'[')):
            raise GatewayError(code + ' 回包 JSON 不完整或无法解析') from None
        data = None
    if status == 200 and isinstance(data, dict) and not data.get('error'):
        return data
    error = data.get('error') if isinstance(data, dict) else None
    if isinstance(data, dict) and any(data.get(k) for k in ('choices', 'output', 'content', 'refusal')):
        raise GatewayError(code + ' 同时返回错误和可能的答卷，须核查原调用')
    if status in (401, 403):
        raise GatewayError(code + ' 平台密钥无效或缺少授权')
    if status == 429:
        raise GatewayError(code + ' 平台限流或额度不足')
    if 300 <= status < 400:
        raise GatewayError(code + ' 拒绝重定向')
    detail = (error.get('code') or error.get('type')) if isinstance(error, dict) else None
    if (status in (200, 400, 404, 503)
            and detail in ('model_not_found', 'model_unavailable', 'model_not_available')):
        raise GatewayError(code + ' ' + detail, 'model_unavailable')
    if (status in (502, 503)
            and detail in (None, 'bad_gateway', 'service_unavailable', 'server_error')):
        raise GatewayError(code + ' 网关暂不可用', 'platform_error')
    raise GatewayError(code + ' 平台请求失败或回包格式异常')


def _submission(data, model):
    if data.get('model') != model:
        raise GatewayError('回包模型身份缺失或与抽签不符')
    rid, choices = data.get('id'), data.get('choices')
    if not isinstance(rid, str) or not rid.strip():
        raise GatewayError('缺少平台响应 ID')
    if not (isinstance(choices, list) and len(choices) == 1 and isinstance(choices[0], dict)):
        raise GatewayError('无法识别唯一的模型答卷')
    choice = choices[0]
    message, finish = choice.get('message'), choice.get('finish_reason')
    if not isinstance(message, dict) or message.get('role') != 'assistant':
        raise GatewayError('回包消息格式异常')
    if not isinstance(finish, str) or not finish.strip():
        raise GatewayError('无法确认生成是否结束')
    content, refusal = message.get('content'), message.get('refusal')
    if any(v is not None and not isinstance(v, str) for v in (content, refusal)):
        raise GatewayError('回包包含未识别的内容类型')
    # Gemini 也可能以 stop 返回工具请求。只看 finish_reason 会漏掉它。
    calls = message.get('tool_calls')
    if calls and not refusal:
        if (not isinstance(calls, list) or len(calls) > 64
                or any(not isinstance(c, dict) or c.get('type') != 'function'
                       or not isinstance(c.get('function'), dict) for c in calls)):
            raise GatewayError('工具请求格式异常')
        return dict(model=model, id=rid, content=content or '', finish_reason=finish,
                    tool_calls=calls)
    if not content or not content.strip():
        if refusal and refusal.strip():
            content = refusal
        elif (finish == 'stop' and 'content' in message
              and not any(message.get(k) for k in ('tool_calls', 'function_call', 'audio'))):
            raise GatewayError('HTTP 200 finish_reason=stop，正文及拒答均为空', 'platform_error')
        else:
            raise GatewayError('未取得可评分正文，须核查截断、过滤或工具调用')
    usage = data.get('usage')
    counts = {k: usage[k] for k in ('prompt_tokens', 'completion_tokens', 'total_tokens')
              if isinstance(usage, dict) and type(usage.get(k)) is int and usage[k] >= 0}
    return dict(model=model, id=rid, content=content, finish_reason=finish, usage=counts)


class Gateway:
    def __init__(self, key, timeout=180):
        if not isinstance(key, str) or not key or any(not 33 <= ord(c) <= 126 for c in key):
            raise GatewayError('缺少有效的指定平台 API Key')
        if type(timeout) not in (int, float) or not 0 < timeout <= TIMEOUT_MAX:
            raise GatewayError('请求超时须为正数')
        self._key, self.timeout, self.catalog = key, timeout, None
        self.research = None
        self._trial = None

    def for_trial(self, model, question, max_tokens):
        """调度器为本次入选或补位的模型单独绑定原题，不共享并发卷的状态。"""
        if self._trial is not None or not self.catalog or model not in eligible_models(self.catalog):
            raise GatewayError('仅可为本次目录中的合格试答模型绑定原题')
        trial = copy(self)
        trial._trial = (model, question, max_tokens)
        return trial

    def _check_request(self, method, path, body):
        # 在建立连接前检查，历史判卷脚本即使直接调用 _request 也不能发出请求。
        if (method, path, body) == ('GET', '/v1/models', None):
            return
        if (method != 'POST' or path != '/v1/chat/completions' or self._trial is None
                or not isinstance(body, dict)):
            raise GatewayError('指定平台模型接口仅供查询目录和已绑定的试答，判卷请使用本机 Codex')
        model, question, limit = self._trial
        messages = body.get('messages')
        tools = self.research.tools if self.research is not None else TOOLS
        if (body.keys() - {'model', 'messages', 'max_tokens', 'stream', 'tools'}
                or body.get('model') != model or body.get('max_tokens') != limit
                or body.get('stream') is not False or not isinstance(messages, list)
                or not messages or messages[0] != dict(role='user', content=question)
                or ('tools' in body and body['tools'] != tools)
                or (len(messages) == 1 and 'tools' not in body)):
            raise GatewayError('试答请求与绑定的模型、原题或工具条件不符')
        for msg in messages[1:]:
            if not isinstance(msg, dict) or not (
                (msg.keys() == {'role', 'content', 'tool_calls'} and msg['role'] == 'assistant'
                 and msg['tool_calls']) or
                (msg.keys() == {'role', 'content', 'tool_call_id'} and msg['role'] == 'tool')
            ):
                raise GatewayError('试答后续消息仅允许本卷的工具请求和结果')

    def _request(self, method, path, body=None):
        self._check_request(method, path, body)
        headers = {'Authorization': 'Bearer ' + self._key, 'Accept': 'application/json'}
        if body is not None:
            headers['Content-Type'] = 'application/json'
            body = json.dumps(body, ensure_ascii=False).encode('utf-8')
        deadline = monotonic() + self.timeout
        from pilot_endpoints import endpoints
        conn = HTTPSConnection(endpoints()[0], timeout=self.timeout)
        try:
            conn.connect()
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError
            timer = Timer(remaining, _shutdown, (conn.sock,))
            timer.daemon = True
            timer.start()
            try:
                conn.request(method, path, body=body, headers=headers)
                with conn.getresponse() as response:
                    raw = response.read(8 * 1024 * 1024 + 1)
                    if monotonic() >= deadline:
                        raise TimeoutError
                    if len(raw) > 8 * 1024 * 1024 or response.length:
                        raise GatewayError('响应过长或不完整，须核查原调用')
                    result = _decode(response.status, raw)
            finally:
                timer.cancel()
        except (TimeoutError, socket.timeout):
            raise GatewayError('请求超时，调用结果待核') from None
        except (HTTPException, OSError):
            raise GatewayError('平台连接异常，调用结果待核') from None
        finally:
            conn.close()
        if json.dumps(self._key)[1:-1] in json.dumps(result, ensure_ascii=False):
            raise GatewayError('回包疑似包含密钥，已停止存档')
        return result

    def models(self):
        return self._request('GET', '/v1/models')

    def chat(self, model, question, max_tokens, *, history=(), tools_active=True):
        if not all(isinstance(v, str) and v.strip() for v in (model, question)):
            raise GatewayError('必须明确指定模型 ID 和纯文本题面')
        if type(max_tokens) is not int or max_tokens <= 0:
            raise GatewayError('最大输出长度须为正整数')
        body = dict(model=model, messages=[dict(role='user', content=question), *history],
                    stream=False, max_tokens=max_tokens)
        if tools_active:
            body['tools'] = self.research.tools if self.research is not None else TOOLS
        payload = self._request('POST', '/v1/chat/completions', body)
        returned = payload.get('model')
        if returned != model and verified_model(self.catalog, model, returned):
            answer = _submission(payload, returned)
            return dict(answer, model=model, returned_model=returned)
        return _submission(payload, model)
