"""离线检查工具选择、回包协议、隔离和轮次上限，不连接平台或公共数据库。"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric/scripts'))
from pilot_http import Gateway, GatewayError
from pilot_research import MAX_CALLS, MAX_ROUNDS, answer, policy, verify_rounds


def fn(name, args, cid='id1'):
    return dict(id=cid, type='function', extra_content={'google': {'thought_signature': 'private'}},
                function=dict(name=name, arguments=json.dumps(args)))


def packet(num, calls=(), finish='stop'):
    msg = dict(role='assistant', content=None if calls else '模型答案')
    if calls:
        msg['tool_calls'] = list(calls)
    return dict(id='response-' + str(num), model='gemini-sample',
                choices=[dict(message=msg, finish_reason=finish)])


class ResearchTests(unittest.TestCase):
    def setUp(self):
        self.api = Gateway('synthetic')
        for target in ['pilot_http.HTTPSConnection', 'pilot_literature.HTTPSConnection']:
            guard = patch(target, side_effect=AssertionError('禁止联网'))
            guard.start()
            self.addCleanup(guard.stop)

    def execute(self, replies):
        with patch.object(self.api, '_request', side_effect=replies) as send:
            final = answer(self.api, 'gemini-sample', '原始题面', 512)
        self.requests = [c.args[-1] for c in send.call_args_list]
        self.record = dict(rounds=final['rounds'], response_id=final['id'], model=final['model'],
                           returned_model=final['model'], finish_reason='stop',
                           binding={'retrieval': policy()})
        self.check()

    def check(self):
        verify_rounds(self.record, {'retrieval': policy()}, set())

    def test_search_then_read_and_no_preselected_paper(self):
        calls = [fn('search_papers', dict(query='user-selected term')),
                 fn('read_paper', dict(paper_id='123'))]
        hits = dict(status='ok', results=[dict(paper_id='123', pmcid='PMC100')])
        text = dict(status='ok', source='PMC', paper_id='123', pmcid='PMC100', text='来自工具')
        with patch('pilot_literature.LiteratureTools.call', side_effect=[hits, text]):
            self.execute([packet(1, calls[:1]), packet(2, calls[1:], 'tool_calls'), packet(3)])
        first, second, last = self.requests
        self.assertEqual(first['messages'], [dict(role='user', content='原始题面')])
        self.assertEqual([t['function']['name'] for t in first['tools']], ['search_papers', 'read_paper'])
        self.assertNotIn('user-selected term', str(first))
        self.assertEqual(second['messages'][1]['tool_calls'], calls[:1])
        self.assertEqual(json.loads(last['messages'][-1]['content']), text)
        self.assertNotIn('private', str(self.record))
        self.record['rounds'][0]['calls'][0]['output']['results'][0]['paper_id'] = '888'
        with self.assertRaises(ValueError):
            self.check()

    def test_no_call_is_preserved(self):
        self.execute([packet(1)])
        self.assertEqual(self.record['rounds'][0]['calls'], [])

    def test_reject_external_actions_and_full_question(self):
        self.execute([packet(1, [fn('search_papers', dict(query='原始题面')),
                                 fn('open', dict(url='file:///'), 'b'),
                                 fn('read_paper', dict(paper_id='123'), 'c')]), packet(2)])
        for event in self.record['rounds'][0]['calls']:
            self.assertEqual(event['output']['status'], 'invalid')

    def test_max_calls_forces_final_turn_without_tools(self):
        calls = [fn('search_papers', dict(query='words'), str(i)) for i in range(MAX_CALLS + 1)]
        with patch('pilot_literature.LiteratureTools.call', return_value=dict(status='no_results')) as fetch:
            self.execute([packet(1, calls), packet(2)])
        self.assertEqual(fetch.call_count, MAX_CALLS)
        self.assertNotIn('tools', self.requests[-1])
        self.assertEqual(self.record['rounds'][0]['calls'][-1]['output']['status'], 'budget')

    def test_max_rounds_and_service_disruption(self):
        replies = [packet(i, [fn('search_papers', dict(query='words'))]) for i in range(MAX_ROUNDS)]
        with patch('pilot_literature.LiteratureTools.call', return_value=dict(status='error')):
            self.execute([*replies, packet(100)])
        self.assertNotIn('tools', self.requests[-1])
        self.assertEqual(len(self.requests), MAX_ROUNDS + 1)
        self.assertEqual(self.record['rounds'][0]['calls'][0]['output']['status'], 'error')

    def test_collision_never_sends_tools(self):
        call = fn('search_papers', dict(query='words'))
        with self.assertRaisesRegex(GatewayError, '重复'):
            self.execute([packet(1, [call, call])])


if __name__ == '__main__':
    unittest.main()
