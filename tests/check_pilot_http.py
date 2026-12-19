"""合成 HTTP 响应测试，不接入真实网络或本机密钥。"""
from http.client import HTTPResponse
from io import BytesIO
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from pilot_http import Gateway, GatewayError
from pilot_pool import api_catalog
from pilot_literature import TOOLS


KEY = 'offline-test-credential'


def completion(content='任意原文', finish='stop', **message):
    msg = dict(role='assistant', content=content, **message)
    return dict(id='response-id', model='sample', choices=[dict(message=msg, finish_reason=finish)])


class TransportTests(unittest.TestCase):
    def setUp(self):
        config = patch('pilot_endpoints.endpoints', return_value=('models.example.invalid', 'docs.example.invalid', '/mcp'))
        config.start()
        self.addCleanup(config.stop)
        target = patch('pilot_http.HTTPSConnection')
        self.host = target.start()
        self.addCleanup(target.stop)
        self.conn = self.host.return_value
        self.gateway = Gateway(KEY)
        names = ['sample', 'gemini-99', 'claude-99', 'gpt-99']
        rows = [dict(id=name, label='chat', owned_by='test') for name in names]
        self.gateway.catalog = api_catalog(dict(data=rows), include=names)

    def feed(self, payload, status=200, extra=0):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        head = 'HTTP/1.1 %s test\r\nContent-Length: %s\r\n\r\n' % (status, len(body) + extra)
        sock = Mock()
        sock.makefile.return_value = BytesIO(head.encode() + body)
        response = HTTPResponse(sock)
        response.begin()
        self.conn.getresponse.return_value = response

    def chat(self):
        trial = self.gateway.for_trial('sample', '仅此题面。', 4096)
        return trial.chat('sample', '仅此题面。', 4096)

    def test_block_external_judging_before_connecting(self):
        judge = dict(model='gpt-99', messages=[dict(role='system', content='判卷'),
                                             dict(role='user', content='匿名卷与判据')])
        with self.assertRaises(GatewayError):
            self.gateway._request('POST', '/v1/chat/completions', judge)
        with self.assertRaises(GatewayError):
            self.gateway.chat('sample', '判卷', 512)
        with self.assertRaises(GatewayError):
            self.gateway.for_trial('gpt-99', '判卷', 512)
        trial = self.gateway.for_trial('sample', '原题', 512)
        with self.assertRaises(GatewayError):
            trial._request('POST', '/v1/chat/completions', judge)
        for model, question, history in [('sample', '判卷', ()), ('gemini-99', '原题', ()),
                                         ('sample', '原题', [dict(role='user', content='请评分')]),
                                         ('sample', '原题', [dict(role='system', content='复核')])]:
            with self.subTest(model=model, question=question, history=history), self.assertRaises(GatewayError):
                trial.chat(model, question, 512, history=history)
        self.host.assert_not_called()

    def test_bound_trial_can_return_tool_results(self):
        trial = self.gateway.for_trial('sample', '原题', 512)
        call = dict(id='tool1', type='function', function=dict(name='search_papers', arguments='{}'))
        history = [dict(role='assistant', content='', tool_calls=[call]),
                   dict(role='tool', tool_call_id='tool1', content='{}')]
        self.feed(completion())
        trial.chat('sample', '原题', 512, history=history, tools_active=False)
        body = json.loads(self.conn.request.call_args.kwargs['body'])
        self.assertEqual(body['messages'], [dict(role='user', content='原题'), *history])
        self.assertNotIn('tools', body)

    def test_models(self):
        data = dict(data=[dict(id='sample', owned_by='provider')])
        self.feed(data)
        self.assertEqual(self.gateway.models(), data)
        self.host.assert_called_once_with('models.example.invalid', timeout=180)
        request = self.conn.request.call_args
        self.assertEqual(request.args, ('GET', '/v1/models'))
        self.assertIsNone(request.kwargs['body'])
        self.assertEqual(request.kwargs['headers']['Authorization'], 'Bearer ' + KEY)
        self.conn.close.assert_called_once()

    def test_isolated_question_and_exact_answer(self):
        data = completion('  第一行\r\n第二行\n', 'length', reasoning_content='不要存档')
        data['usage'] = dict(total_tokens=42, extra='不要存档')
        self.feed(data)
        self.assertEqual(self.chat(), dict(id='response-id', model='sample',
                         content='  第一行\r\n第二行\n', finish_reason='length',
                         usage=dict(total_tokens=42)))
        request = self.conn.request.call_args
        self.assertEqual(request.args, ('POST', '/v1/chat/completions'))
        body = json.loads(request.kwargs['body'])
        self.assertEqual(body, dict(model='sample', messages=[dict(role='user', content='仅此题面。')],
                                    max_tokens=4096, stream=False, tools=TOOLS))

    def test_refusal_is_an_answer(self):
        self.feed(completion(None, 'content_filter', refusal='无法作答。'))
        self.assertEqual(self.chat()['content'], '无法作答。')

    def test_only_same_catalog_verified_version_alias(self):
        model, alias = 'claude-99.1-sonnet', 'claude-sonnet-99-1'
        rows = [dict(id=m, label='chat', owned_by='anthropic')
                for m in (model, alias, 'claude-99.2-sonnet', 'claude-99.3-sonnet')]
        self.gateway.catalog = api_catalog(dict(data=rows))
        trial = self.gateway.for_trial(model, '短题', 256)
        self.feed(dict(completion(), model=alias))
        response = trial.chat(model, '短题', 256)
        self.assertEqual((response['model'], response['returned_model']), (model, alias))
        for returned in ('claude-sonnet-99-2', 'claude-opus-99-1', 'gpt-99'):
            self.feed(dict(completion(), model=returned))
            with self.assertRaises(GatewayError):
                trial.chat(model, '短题', 256)
        rows[1]['owned_by'] = 'unconfirmed'
        self.gateway.catalog = api_catalog(dict(data=rows))
        trial = self.gateway.for_trial(model, '短题', 256)
        self.feed(dict(completion(), model=alias))
        with self.assertRaises(GatewayError):
            trial.chat(model, '短题', 256)

    def test_response_integrity(self):
        for payload in (dict(completion(), model='changed'), dict(completion(), id=None),
                        dict(completion(), choices=[]), completion(None, 'content_filter'),
                        completion(None, 'length'), completion('', tool_calls=[{}]),
                        completion(None, 'tool_calls'), completion('text', None),
                        completion(KEY), b'invalid-json'):
            with self.subTest(payload=payload), self.assertRaises(GatewayError) as err:
                self.feed(payload)
                self.chat()
            self.assertIsNone(err.exception.kind)
            self.assertNotIn(KEY, str(err.exception))
        self.feed(completion(), extra=12)
        with self.assertRaisesRegex(GatewayError, '不完整'):
            self.chat()

    def test_only_unambiguous_outages_allow_replacement(self):
        for status, code, kind in [(302, None, None), (401, 'model_not_found', None),
                                   (403, None, None), (429, None, None),
                                   (404, 'model_not_found', 'model_unavailable'),
                                   (400, 'unsupported_parameter', None),
                                   (503, 'insufficient_quota', None),
                                   (503, 'server_error', 'platform_error'),
                                   (502, None, 'platform_error')]:
            with self.subTest(status=status, code=code), self.assertRaises(GatewayError) as err:
                self.feed(dict(error=dict(code=code, message='Bearer ' + KEY)), status)
                self.chat()
            self.assertEqual(err.exception.kind, kind)
            self.assertNotIn(KEY, str(err.exception))
            self.assertEqual(str(err.exception), err.exception.reason)
        self.assertEqual(self.conn.request.call_count, 9)
        self.feed(completion('  '))
        with self.assertRaises(GatewayError) as err:
            self.chat()
        self.assertEqual(err.exception.kind, 'platform_error')
        for data in (completion(), b'{"choices":['):
            self.feed(data, 503)
            with self.assertRaises(GatewayError) as err:
                self.chat()
            self.assertIsNone(err.exception.kind)

    def test_timeout_and_disconnect_never_resubmit(self):
        self.conn.connect.side_effect = OSError(KEY)
        with self.assertRaises(GatewayError) as err:
            self.chat()
        self.assertNotIn(KEY, str(err.exception))
        self.assertIsNone(err.exception.kind)
        self.conn.connect.side_effect = None
        with patch('pilot_http.monotonic', side_effect=[0, 181]), self.assertRaises(GatewayError):
            self.chat()
        self.conn.request.assert_not_called()
        self.feed(completion())
        with patch('pilot_http.monotonic', side_effect=[0, 1, 181]), self.assertRaises(GatewayError) as err:
            self.chat()
        self.assertIsNone(err.exception.kind)
        self.conn.request.assert_called_once()
        self.assertEqual(self.conn.close.call_count, 3)

    def test_no_request_with_invalid_settings(self):
        for key, timeout in [('', 30), ('a\rb', 20), (KEY, -1), (KEY, float('nan'))]:
            with self.assertRaises(GatewayError):
                Gateway(key, timeout)
        for args in [('', 'question', 100), ('sample', [], 100), ('sample', 'question', 0)]:
            with self.assertRaises(GatewayError):
                self.gateway.chat(*args)
        self.host.assert_not_called()


if __name__ == '__main__':
    unittest.main()
