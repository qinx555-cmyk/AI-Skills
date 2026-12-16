"""只在临时目录模拟 API 调度、故障补位和断点恢复。"""
from collections import Counter
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Lock
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
import pilot_api as pilot
import pilot_mcp
import pilot_pharma
from pilot_research import CombinedProvider
from model_pilot import check_draw, file_hash, replacements, unique_files, verify_api_receipts
from pilot_http import GatewayError
from pilot_pool import API_SOURCE
from review_checks import attachment


class FakeGateway:
    def __init__(self):
        self.rows = [dict(id=mid, owned_by='test') for mid in
                     ('qwen-91', 'glm-92', 'deepseek-93', 'kimi-94', 'gpt-95')]
        self.rows.append(dict(id='qwen-96', owned_by='test', max_tokens=128))
        self.catalog_reads = 0
        self.calls = []
        self.lock = Lock()
        self.on_call = lambda model, attempt: None

    def models(self):
        self.catalog_reads += 1
        return dict(data=self.rows)

    def chat(self, model, question, max_tokens, *, history, tools_active):
        if history or not tools_active:
            raise AssertionError("首轮只提供题面和检索工具")
        with self.lock:
            self.calls.append((model, question, max_tokens))
            attempt = sum(m == model for m, _, _ in self.calls)
        self.on_call(model, attempt)
        return dict(model=model, id='mock-' + model, content='  保留原卷\r\n末行\n',
                    finish_reason='stop', usage={'total_tokens': 19})

    def counts(self):
        return Counter(m for m, _, _ in self.calls)


class PilotTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder / 'pilot'
        self.root.mkdir()
        pilot.store(self.root / '可答性.json',
                    {'Q': dict(quote='题面', source='给定材料', channel='prompt', basis='题面自足')})
        self.api = FakeGateway()
        provider = CombinedProvider(pilot_mcp.Provider(None, {k: k for k in pilot_pharma.SPECS}, '0'*64))
        for guard in [patch.object(pilot, 'PRIVATE', self.folder),
                      patch.object(pilot, 'search_provider', return_value=provider),
                      patch.object(pilot, 'verified_needs', return_value={'Q'}),
                      patch.object(pilot, 'connect', return_value=self.api),
                      patch.object(pilot, 'emit'), patch('pilot_http.HTTPSConnection',
                          side_effect=AssertionError('禁止连接网络'))]:
            guard.start()
            self.addCleanup(guard.stop)
        self.args = dict(task='test', revision='r1', question='题面',
                         answer=self.file('a', '定稿'), rubric=self.file('r', '评分规则'),
                         conditions='仅内部条件', max_tokens=512)

    def file(self, name, value):
        path = self.folder / name
        path.write_text(value, encoding='utf-8')
        return path

    def execute(self, **changes):
        return pilot.run(self.api, self.root, **dict(self.args, **changes))

    def test_block_before_catalog_or_dispatch(self):
        path = self.root / '可答性.json'
        path.unlink()
        with self.assertRaisesRegex(ValueError, '可答性'):
            self.execute()
        pilot.store(path, {'Q': dict(quote='题面', source='不可得', channel='blocked', basis='无此渠道')})
        with self.assertRaisesRegex(ValueError, '必要资料不可得'):
            self.execute()
        self.assertEqual((self.api.calls, self.api.catalog_reads), ([], 0))

    def test_coverage_bound_to_original_draw(self):
        self.execute()
        path = self.root / '可答性.json'
        value = pilot.read(path)
        value['Q']['basis'] = '事后更改依据'
        path.unlink()
        pilot.store(path, value)
        with self.assertRaisesRegex(ValueError, '可答性记录改变'):
            self.execute()
        self.assertEqual(len(self.api.calls), 3)

    def test_three_in_parallel_and_save_first_without_waiting(self):
        started, saved = Barrier(3, timeout=5), Event()

        def on_call(mid, attempt):
            started.wait()
            # 最后抽中的卷先返回。其余两路必须能在当前批次内看到该卷已落盘。
            if mid != pilot.read(self.root / '抽签.json')['selected'][-1]:
                self.assertTrue(saved.wait(5))

        def capture(**event):
            if 'submission' in event:
                path = attachment(self.root, event['submission'], '匿名原卷')
                self.assertEqual(path.read_bytes(), '  保留原卷\r\n末行\n'.encode())
                self.assertNotIn('model', event)
                saved.set()

        self.api.on_call = on_call
        pilot.emit.side_effect = capture
        state = self.execute()
        pick = pilot.read(attachment(self.root, state['draw'], '原签'))
        self.assertEqual(len(pick['models']), 4)
        self.assertNotIn('qwen-96', pick['models'])
        self.assertNotIn('gpt-95', pick['models'])
        self.assertEqual(self.api.counts(), Counter(pick['selected']))
        self.assertEqual({args[1:] for args in self.api.calls}, {('题面', 512)})
        trials = state['trials']
        self.assertEqual(trials[0]['model'], pick['selected'][-1])
        for field in ('run_id', 'solver', 'model'):
            self.assertEqual(len({t[field] for t in trials}), 3)
        for trial in trials:
            self.assertIs(trial['isolated'], True)
            self.assertEqual(trial['source'], API_SOURCE)
            receipt = pilot.read(attachment(self.root, trial['api_call'], '回执'))
            self.assertEqual(receipt['draw_sha256'], state['draw']['sha256'])
            self.assertEqual(receipt['submission_sha256'], trial['submission']['sha256'])
            self.assertEqual(receipt['run_id'], trial['run_id'])
            self.assertEqual(receipt['model'], trial['model'])

    def test_resume_and_reject_changed_inputs(self):
        state = self.execute()
        self.assertEqual(self.execute(), state)
        for changes in [dict(task='other'), dict(revision='r2'), dict(question='另一题'),
                        dict(answer=self.file('new_a', '新定稿')), dict(rubric=self.file('new_r', '新表')),
                        dict(conditions='不同条件'), dict(question='题面 '),
                        dict(max_tokens=1024)]:
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                self.execute(**changes)
        self.assertEqual(self.api.catalog_reads, 1)
        self.assertEqual(len(self.api.calls), 3)
        self.assertEqual(pilot.read(self.root / '试答进度.json'), state)

    def test_recover_single_transient_error(self):
        def transient(mid, attempt):
            if mid == pilot.read(self.root / '抽签.json')['selected'][0] and attempt == 1:
                raise GatewayError('HTTP 503', 'platform_error')

        self.api.on_call = transient
        state = self.execute()
        selected = pilot.read(self.root / '抽签.json')['selected']
        self.assertEqual(self.api.counts(), Counter(selected + selected[:1]))
        self.assertEqual({t['model'] for t in state['trials']}, set(selected))
        self.assertNotIn('failures', state)

    def test_retry_only_failed_model_then_replace_by_original_draw(self):
        def unavailable(mid, attempt):
            if mid == pilot.read(self.root / '抽签.json')['selected'][1]:
                raise GatewayError('HTTP 404 model_not_found', 'model_unavailable')

        self.api.on_call = unavailable
        state = self.execute()
        pick = pilot.read(self.root / '抽签.json')
        info = {k: v for k, v in pick.items() if k not in ('nonce', 'selected')}
        check_draw(pick, info)
        failed = pick['selected'][1]
        report = pilot.read(attachment(self.root, state['failures'], '替补记录'))
        self.assertEqual([e['model'] for e in report['events']], [failed])
        active = replacements(info, pick, report, file_hash(self.root / '抽签.json'),
                              file_for=unique_files(self.root, []),
                              occupied={t['run_id'] for t in state['trials']})
        self.assertEqual({t['model'] for t in state['trials']}, set(active))
        self.assertEqual(set(active), set(pick['models']) - {failed})
        self.assertEqual(self.execute(), state)
        self.assertEqual(self.api.counts(), Counter(active + [failed, failed]))
        self.assertEqual(self.api.catalog_reads, 1)
        evidence = attachment(self.root, report['events'][0]['evidence'], '故障原件')
        evidence.write_text('其他故障', encoding='utf-8')
        with self.assertRaises(ValueError):
            self.execute()
        self.assertEqual(len(self.api.calls), 5)

    def test_timeout_keeps_other_submissions_and_never_resends(self):
        def timeout(mid, attempt):
            if mid == pilot.read(self.root / '抽签.json')['selected'][0]:
                raise GatewayError('请求超时，调用结果待核')

        self.api.on_call = timeout
        for _ in range(2):
            with self.assertRaisesRegex(ValueError, '待核'):
                self.execute()
        state = pilot.read(self.root / '试答进度.json')
        selected = pilot.read(self.root / '抽签.json')['selected']
        self.assertEqual({t['model'] for t in state['trials']}, set(selected[1:]))
        self.assertEqual(self.api.counts(), Counter(selected))
        self.assertFalse((self.root / '故障.json').exists())

    def test_unknown_attempt_is_not_resent(self):
        def interrupted(mid, attempt):
            raise RuntimeError('模拟调用期间中断')

        self.api.on_call = interrupted
        with self.assertRaisesRegex(RuntimeError, '中断'):
            self.execute()
        self.api.on_call = lambda mid, attempt: None
        with self.assertRaisesRegex(ValueError, '待核'):
            self.execute()
        self.assertEqual(self.api.counts(), Counter(pilot.read(self.root / '抽签.json')['selected']))

    def test_exhausted_pool_never_draws_again(self):
        self.api.rows = self.api.rows[:3]

        def no_reserve(mid, attempt):
            if mid == 'qwen-91':
                raise GatewayError('HTTP 503', 'platform_error')

        self.api.on_call = no_reserve
        for _ in range(2):
            with self.assertRaises(ValueError):
                self.execute()
        self.assertEqual(self.api.counts(), Counter(['qwen-91', 'qwen-91', 'glm-92', 'deepseek-93']))
        self.assertEqual(self.api.catalog_reads, 1)
        self.assertEqual(len(pilot.read(self.root / '试答进度.json')['trials']), 2)

    def test_second_process_does_not_redispatch(self):
        def second_call(mid, attempt):
            if mid == pilot.read(self.root / '抽签.json')['selected'][0]:
                with self.assertRaisesRegex(ValueError, '并发'):
                    self.execute()

        self.api.on_call = second_call
        self.execute()
        self.assertEqual(len(self.api.calls), 3)

    def test_tampered_records_cannot_trigger_new_request(self):
        trial = self.execute()['trials'][0]
        for field in ('api_call', 'submission'):
            original = attachment(self.root, trial[field], field)
            raw = original.read_bytes()
            original.write_bytes(raw + b' ')
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.execute()
            original.write_bytes(raw)
        self.assertEqual(len(self.api.calls), 3)

    def test_receipts_must_match_model_conditions_and_unique_response(self):
        result = self.execute()
        trials = result['trials']
        catalog = pilot.read(self.root / '目录.json')
        digest = result['draw']['sha256']
        verify_api_receipts(trials, catalog, digest, unique_files(self.root, []))
        first, second = [pilot.read(attachment(self.root, t['api_call'], '回执')) for t in trials[:2]]
        without_returned = {key: val for key, val in first.items() if key != 'returned_model'}
        ref = pilot.store(self.root / 'previous.json', without_returned)
        with self.assertRaisesRegex(ValueError, 'returned_model'):
            verify_api_receipts([dict(trials[0], api_call=ref), *trials[1:]], catalog, digest,
                                unique_files(self.root, []))
        # 工具策略已签入目录，删除回执版本号也不得回退到旧模式。
        without_returned.pop('schema')
        ref = pilot.store(self.root / 'previous.json', without_returned)
        with self.assertRaisesRegex(ValueError, 'v3'):
            verify_api_receipts([dict(trials[0], api_call=ref), *trials[1:]], catalog, digest,
                                unique_files(self.root, []))
        for changed in (dict(returned_model='other'), dict(response_id=second['response_id']),
                        dict(run_id=second['run_id']), dict(submission_sha256='0' * 64),
                        dict(binding=dict(first['binding'], max_tokens=256))):
            ref = pilot.store(self.root / 'changed.json', dict(first, **changed))
            altered = [dict(trials[0], api_call=ref), *trials[1:]]
            with self.subTest(change=changed), self.assertRaises(ValueError):
                verify_api_receipts(altered, catalog, digest, unique_files(self.root, []))

    def test_cli_rejects_attachments_and_internal_files(self):
        dummy = self.file('gateway.key', '')
        q = self.file('q', '题面')
        cond = self.file('c', '内部使用')
        args = ['pilot_api.py', 'run', q, self.args['answer'], self.args['rubric'], self.root,
                '--task', 'test', '--revision', 'r1', '--conditions-file', cond]
        with patch.object(sys, 'argv', list(map(str, args + ['--material', q]))), patch('sys.stderr'):
            with self.assertRaises(SystemExit):
                pilot.main()
        for path in (self.args['answer'], self.args['rubric'], cond, dummy):
            with self.subTest(path=path), patch.object(sys, 'argv', list(map(str, args[:2] + [path] + args[3:]))):
                with self.assertRaisesRegex(ValueError, '禁止发送'):
                    pilot.main()
        self.assertFalse(self.api.calls)
        self.assertFalse(self.api.catalog_reads)


if __name__ == '__main__':
    unittest.main()
