"""Offline MCP fixtures. No real account, original question, public website or model calls."""
import copy
from io import BytesIO
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric/scripts'))
import pilot_api as api
import pilot_mcp as mcp
import pilot_pharma as pharma
import pilot_research
from pilot_http import Gateway
from model_pilot import unique_files, verify_api_receipts


def schema(name, required, allowed):
    return dict(name=name, inputSchema=dict(type='object', required=required,
                                           properties={k: {} for k in allowed}))


class Remote:
    def __init__(self, readers=False):
        self.tools = [dict(name=t['function']['name'], inputSchema=t['function']['parameters'])
                      for t in pharma.definitions()]
        self.tools.append(dict(name='old_search', description='Deprecated: use current tools'))
        if readers:
            self.tools.extend(schema(v[0], ['url'], ['url']) for v in mcp.READERS.values())
        self.calls = []
        self.results = {}

    def rpc(self, method, args):
        if method == 'tools/list':
            if not args:
                return 'list', dict(tools=self.tools[:2], nextCursor='second')
            assert args == dict(cursor='second')
            return 'list2', dict(tools=self.tools[2:])
        assert method == 'tools/call'
        self.calls.append(args)
        name = args['name']
        result = self.results.get(name, dict(content=[dict(type='text', text='returned text')]))
        if name == 'ls_web_search':
            result = dict(content=[dict(type='text', text='summary https://agency.example/doc.pdf '
                                        + args['arguments']['query'])])
        return mcp.secrets.token_hex(12), result


class Response(BytesIO):
    def __init__(self, data, status=200, mime='application/json'):
        super().__init__(data)
        self.status, self.mime = status, mime

    def getheader(self, name, default):
        return self.mime


class MCPTests(unittest.TestCase):
    def setUp(self):
        for target in ('pilot_literature.HTTPSConnection', 'pilot_http.HTTPSConnection',
                       'pilot_mcp.HTTPSConnection'):
            guard = patch(target, side_effect=AssertionError('no network'))
            guard.start()
            self.addCleanup(guard.stop)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        guard = patch.object(api, 'PRIVATE', self.root)
        guard.start()
        self.addCleanup(guard.stop)
        config = patch('pilot_mcp.endpoints', return_value=('models.example.invalid', 'docs.example.invalid', '/mcp'))
        config.start()
        self.addCleanup(config.stop)
        self.remote = Remote()

    def secret(self, name, value):
        key = self.root / name
        key.write_text(value, encoding='utf-8')
        key.chmod(0o600)
        return key

    def test_missing_key_no_draw_or_trial(self):
        root = self.root / 'new'
        root.mkdir()
        api.store(root/'可答性.json', {'Q':dict(quote='question', source='prompt',
                                               channel='prompt', basis='offline fixture')})
        with patch.object(api, 'verified_needs', return_value={'Q'}), self.assertRaisesRegex(ValueError, 'MCP Key'):
            api.run(Gateway('sample'), root, 'task', 'rev', 'question', None, None, 'terms')
        self.assertFalse((root/'抽签.json').exists())

    def test_separate_private_credentials(self):
        self.secret('gateway.key', 'dedicated-test')
        k = self.secret(api.MCP_KEY_NAME, 'dedicated-test')
        with self.assertRaisesRegex(ValueError, '网关'):
            api.search_provider()
        k.chmod(0o644)
        with self.assertRaisesRegex(ValueError, '本人'):
            api.search_provider()

    def test_authenticated_capabilities_and_reader_gate(self):
        self.secret(api.MCP_KEY_NAME, 'private-test')
        with patch('pilot_mcp.Transport', return_value=self.remote), patch.object(api, 'emit') as emit, \
             patch('pilot_reader.check') as check:
            with self.assertRaisesRegex(ValueError, '原文读取'):
                api.search_provider(True, mcp_only=True)
            result = api.search_provider(True)
            check.assert_called_once()
            self.assertNotIn('private-test', str(emit.call_args))
            self.assertEqual(len(result.tools), 19)
            self.assertEqual(set(result.routes), set(pharma.SPECS) | {'search_papers', 'read_paper',
                                                                       'read_webpage','read_pdf'})
            only = api.search_provider(mcp_only=True)
            self.assertEqual(len(only.tools), 15)
            self.assertEqual(set(only.routes), set(pharma.SPECS))
            self.assertNotIn('old_search', str(result.tools))
            self.assertNotIn('read_webpage', str(only.tools))

    def test_official_host_no_key_in_body_and_sse(self):
        key = 'fictional-mcp-secret'
        packet = dict(jsonrpc='2.0', id='abc', result=dict(tools=[]))
        body = (': keepalive\r\n\r\ndata: ' + json.dumps(packet) + '\r\n\r\n').encode()
        with patch('pilot_mcp.HTTPSConnection') as host, patch('pilot_mcp.secrets.token_hex', return_value='abc'):
            conn = host.return_value
            conn.getresponse.return_value = Response(body, mime='text/event-stream; charset=utf-8')
            rid, out = mcp.Transport(key).rpc('tools/list', {})
            self.assertEqual((rid, out), ('abc', {'tools': []}))
            host.assert_called_once_with('docs.example.invalid', timeout=30)
            args, kw = conn.request.call_args
            self.assertEqual(args, ('POST', '/mcp'))
            self.assertEqual(kw['headers']['Authorization'], 'Bearer ' + key)
            self.assertNotIn(key.encode(), kw['body'])
            conn.close.assert_called_once()

    def test_reject_redirect_mismatched_id_and_reflected_credentials(self):
        for status, rid in [(302, 'abc'), (401, 'abc'), (200, 'wrong'), (200, 'abc')]:
            with patch('pilot_mcp.HTTPSConnection') as host, patch('pilot_mcp.secrets.token_hex', return_value='abc'):
                msg = dict(jsonrpc='2.0', id=rid, result={'echo': 'test-credential'})
                host.return_value.getresponse.return_value = Response(json.dumps(msg).encode(), status)
                with self.assertRaises(ValueError) as exc:
                    mcp.Transport('test-credential').rpc('tools/list', {})
                self.assertNotIn('test-credential', str(exc.exception))
                self.assertEqual(host.call_count, 1)

    def test_missing_search_or_changed_parameters_stop_before_draw(self):
        for mode in ('missing', 'changed'):
            remote = Remote()
            if mode == 'missing':
                remote.tools.pop(0)
            else:
                remote.tools[0]['inputSchema']['required'] = ['new_input']
            with self.assertRaisesRegex(ValueError, 'ls_web_search'):
                mcp.discover(remote)

    def test_new_capabilities_and_nested_filters(self):
        provider = mcp.discover(self.remote)
        a = provider.session('private question')
        allowed = [
            ('ls_paper_search', dict(journal=['A'], year_from='2023-01-01', offset=2)),
            ('ls_patent_search', dict(sequence_numbers=[3], country=['US'])),
            ('ls_patent_vector_search', dict(query='compound', lang='CN')),
            ('ls_patent_fetch', dict(pn=['US100'], optional_fields=['pn'])),
            ('ls_entity_search', dict(entity_type='drug', target=['A','B'],
                field_options={'target':{'value_operator':'AND'}})),
            ('ls_entity_fetch', dict(entity_type='disease', disease=['B'])),
            ('ls_drug_milestone_fetch', dict(drug='X')),
            ('ls_organization_pipeline_fetch', dict(organization='O')),
            ('ls_evidence_fetch', dict(evidence_type='clinical_trial',registration_number=['NCT100'])),
        ]
        allowed += [('ls_evidence_by_entity_search',dict(evidence_type=k, drug=['X']))
                    for k in pharma.DETAILS]
        allowed += [('ls_evidence_by_semantic_search',dict(source=k,query='topic',lang='EN'))
                    for k in pharma.ENUM['source']]
        for name, args in allowed:
            self.assertEqual(a.call(name, args)['status'], 'ok', name)
            self.assertEqual(self.remote.calls[-1], dict(name=name, arguments=args))
        for name, args in [
            ('ls_paper_search',dict(drug=['X','private  question'])),
            ('ls_entity_search',dict(entity_type='drug', drug=['/Users/private'])),
            ('ls_paper_search',dict(limit=2)),
            ('ls_paper_search',dict(target=['X'],field_options={'target':{'value_operator':'bad'}})),
            ('ls_entity_fetch',dict(entity_type='drug', disease=['Y'])),
            ('ls_evidence_by_entity_search',dict(evidence_type='clinical_trial_result',query='topic')),
            ('ls_patent_search',dict(drug=['X'],limit=True)),
            ('ls_ner_nor_normalize',dict(user_input='PRIVATE QUESTION')),
            ('ls_patent_fetch',dict(optional_fields=['pn'])),
            ('ls_web_search',dict(query='x',extra='x'))]:
            self.assertEqual(a.call(name,args)['status'], 'invalid', name)
        self.assertEqual(len(self.remote.calls),len(allowed))

    def test_same_volume_ids_and_clipped_records(self):
        provider = mcp.discover(self.remote)
        a, b = provider.session('original'), provider.session('original')
        self.remote.results['ls_paper_search'] = dict(structuredContent={'items':[
            dict(id='P1', targets=[dict(id='nested')],content='X'*7300), dict(id='hidden')]})
        self.remote.results['ls_evidence_by_entity_search'] = dict(structuredContent={
            'items':[dict(ct_result_id='C1',drugs=[dict(id='not_a_trial')])]})
        self.remote.results['ls_ner_nor_normalize'] = dict(structuredContent={
            'entities_standardize_info':json.dumps([dict(data_type='drug',normalized_id='D1')])})
        self.assertTrue(a.call('ls_paper_search', dict(drug=['X']))['truncated'])
        a.call('ls_evidence_by_entity_search', dict(evidence_type='clinical_trial_result', drug=['X']))
        a.call('ls_ner_nor_normalize', dict(user_input='X'))
        for name, args in [('ls_paper_fetch',dict(paper_ids=['P1'])),
                           ('ls_evidence_fetch',dict(evidence_type='clinical_trial_result', result_ids=['C1'])),
                           ('ls_drug_milestone_fetch',dict(drug_id='D1'))]:
            self.assertEqual(a.call(name,args)['status'],'ok')
            self.assertEqual(b.call(name,args)['status'],'invalid')
        for pid in ['hidden','nested','C1','D1']:
            self.assertEqual(a.call('ls_paper_fetch', dict(paper_ids=['P1',pid]))['status'],'invalid')
        for pid in ['C1','not_a_trial']:
            args = dict(evidence_type='clinical_trial', trial_ids=[pid])
            self.assertEqual(a.call('ls_evidence_fetch',args)['status'],'invalid')

    def test_mixed_tools_share_neither_ids_nor_results_and_replay_offline(self):
        p = pilot_research.CombinedProvider(mcp.discover(self.remote))
        self.remote.results['ls_paper_search'] = dict(structuredContent={'items':[dict(id='200')]})
        a, b = p.session('original'), p.session('original')
        paper = dict(paper_id='100',pmcid='PMC300',url='https://example.org/100',abstract='abstract')
        with patch('pilot_literature._request', return_value=b'{"esearchresult":{"count":"1","idlist":["100"]}}'), \
             patch('pilot_literature._papers', return_value=[paper]), \
             patch('pilot_literature._full_text', return_value=['full text']):
            chain = [('search_papers', dict(query='public term')),
                     ('ls_paper_search', dict(drug=['X'])),
                     ('read_paper', dict(paper_id='100')),
                     ('ls_paper_fetch', dict(paper_ids=['200']))]
            events = [(name,args,a.call(name,args)) for name,args in chain]
        self.assertEqual([out['status'] for _,_,out in events],['ok']*4)
        self.assertEqual([out['source'] for _,_,out in events],['PubMed','ls_paper_search','PMC','ls_paper_fetch'])
        self.assertEqual(a.call('read_paper',dict(paper_id='200'))['status'],'invalid')
        self.assertEqual(a.call('ls_paper_fetch',dict(paper_ids=['100']))['status'],'invalid')
        for name, args in chain[2:]:
            self.assertEqual(b.call(name,args)['status'],'invalid')
        replay = pilot_research.CombinedProvider(mcp.replay(p.binding['mcp'])).session('')
        seen = set()
        for event in events:
            replay.verify(*event,seen)
        name,args,out = events[2]
        with self.assertRaisesRegex(ValueError,'NCBI'):
            replay.verify(name,args,dict(out,text='modified'),seen)
        with self.assertRaisesRegex(ValueError,'非本卷'):
            b.verify(name,args,out,set())

    def test_legacy_parameters_and_same_trial_record_ownership(self):
        provider = mcp.Provider(self.remote, {k:v[0] for k,v in mcp.ROUTES.items()}, 'a'*64, mcp.LEGACY_VERSION)
        self.assertEqual(mcp.replay(provider.binding).binding, provider.binding)
        a, b = provider.session('original question'), provider.session('original question')
        self.remote.results['ls_paper_vector_search'] = dict(structuredContent={'result': [{'id': 'P100'}]})
        self.remote.results['ls_evidence_by_entity_search'] = dict(
            content=[dict(type='text', text='{"items":[{"ct_result_id":"C29"}]}')])
        for name, args in [('web_search', {'query': 'original  question'}),
                           ('search_evidence', {'source':'fake', 'query':'words'}),
                           ('search_trials', {'kind':'clinical_trial'}),
                           ('web_search', {'query':'file:///tmp/private'}),
                           ('web_search', {'query':'topic', 'url':'https://untrusted.example'}),
                           ('other', {})]:
            self.assertEqual(a.call(name, args)['status'], 'invalid')
        self.assertEqual(len(self.remote.calls), 0)
        a.call('search_evidence', {'query':'term','source':'fda_label'})
        self.assertEqual(self.remote.calls[-1]['arguments'], dict(source='fda_label', query='term',
                                                                top_k=8, lang='EN'))
        a.call('search_papers', {'query':'term', 'lang':'CN'})
        a.call('search_trials', dict(kind='clinical_trial_result', drug='X'))
        self.assertEqual(self.remote.calls[-1]['arguments'], dict(evidence_type='clinical_trial_result',
                                                                 drug=['X'], limit=8))
        for name, args in [('read_paper', dict(paper_id='P100')),
                           ('read_trial', dict(kind='clinical_trial_result', record_id='C29'))]:
            self.assertEqual(b.call(name, args)['status'], 'invalid')
            self.assertEqual(a.call(name, args)['status'], 'ok')
        self.assertEqual(a.call('read_trial', dict(kind='clinical_trial', record_id='C29'))['status'], 'invalid')

    def test_optional_readers_never_contact_the_returned_host(self):
        remote = Remote(True)
        provider = mcp.discover(remote)
        a, b = provider.session('题面'), provider.session('题面')
        result = a.call('ls_web_search', {'query':'conference abstracts'})
        self.assertEqual(result['source'], 'ls_web_search')
        url = dict(url='https://agency.example/doc.pdf')
        self.assertEqual(b.call('read_pdf', url)['status'], 'invalid')
        self.assertEqual(a.call('read_pdf', url)['status'], 'ok')
        self.assertEqual(remote.calls[-1], dict(name='ls_pdf_read', arguments=url))
        for link in ('file:///etc/passwd', 'https://localhost/x', 'https://127.0.0.1/a',
                     'https://x.example:444/1', 'https://x.example/a?apikey=private'):
            a.urls.add(link)
            self.assertEqual(a.call('read_webpage', dict(url=link))['status'], 'invalid')

    def test_replay_requires_source_in_this_transcript(self):
        provider = mcp.discover(Remote(True))
        a = provider.session('原题')
        query = {'query': 'public topic'}
        params = {'url': 'https://agency.example/doc.pdf'}
        found = a.call('ls_web_search', query)
        detail = a.call('read_pdf', params)
        actor = mcp.replay(pilot_research.policy(provider)).session('')
        with self.assertRaisesRegex(ValueError, '跨卷'):
            actor.verify('read_pdf', params, detail, set())
        seen = set()
        actor.verify('ls_web_search', query, found, seen)
        actor.verify('read_pdf', params, detail, seen)
        with self.assertRaisesRegex(ValueError, '调用编号'):
            actor.verify('read_pdf', params, detail, seen)
        with self.assertRaisesRegex(ValueError, '结果'):
            actor.verify('read_pdf', params, dict(detail, truncated=True), set())

    def test_failed_retrieval_stays_on_provider(self):
        provider = mcp.discover(self.remote)
        with patch.object(self.remote, 'rpc', side_effect=ValueError('private diagnostic')):
            for name, args in [('ls_paper_vector_search', dict(lang='EN')), ('ls_web_search', {})]:
                out = provider.session('question').call(name, dict(args, query='public topic'))
                self.assertEqual(out['status'], 'error')
                self.assertNotIn('diagnostic', str(out))

    def test_cli_rejects_secret_as_input_even_under_a_different_name(self):
        key = self.secret(api.MCP_KEY_NAME, 'private-test')
        alias = self.root / 'question'
        alias.symlink_to(key)
        inputs = [alias, self.secret('answer', 'a'), self.secret('rubric', 'b'), self.root/'run']
        argv = ['pilot_api.py', 'run', '--mcp-only', *map(str, inputs), '--task', 'id',
                '--revision', 'r1', '--conditions-file', str(self.secret('terms', 'c'))]
        with patch.object(sys, 'argv', argv), patch.object(api, 'connect', return_value=Gateway('local')):
            with self.assertRaisesRegex(ValueError, '禁止发送'):
                api.main()
        self.assertFalse(inputs[-1].exists())

    def test_empty_error_and_clipping_are_distinct(self):
        a = mcp.discover(self.remote).session('题面')
        for result, status in [({'structuredContent': {'items': []}}, 'no_results'),
                               ({'isError': True, 'content': [{'type':'text','text':'not-public'}]}, 'error'),
                               ({'content': [{'type':'text','text':'a'*9000}]}, 'ok')]:
            self.remote.results['ls_paper_vector_search'] = result
            out = a.call('ls_paper_vector_search', dict(query='new words',lang='EN'))
            self.assertEqual(out['status'], status)
            self.assertNotIn('not-public', str(out))
            if status == 'ok':
                self.assertTrue(out['truncated'])
                self.assertEqual(len(out['text']), mcp.TEXT_LIMIT)

    def test_three_independent_runs_tools_and_replay(self):
        provider = pilot_research.CombinedProvider(mcp.discover(self.remote))
        models = ['gemini-99', 'claude-sonnet-99', 'claude-haiku-99']
        runner = Gateway('offline-key')
        barrier, first = Barrier(3, timeout=4), []
        def request(method, path, body=None):
            if method == 'GET':
                return dict(data=[dict(id=m, owned_by='test') for m in models])
            mid = body['model']
            self.assertEqual(body['tools'], provider.tools)
            messages = body['messages']
            if len(messages) == 1:
                first.append(copy.deepcopy(messages))
                barrier.wait()
                fn = dict(name='ls_web_search', arguments=json.dumps({'query':'keyword-'+mid}))
                msg = dict(content=None, role='assistant',
                           tool_calls=[dict(type='function', id='tool1', function=fn)])
            else:
                self.assertIn('keyword-'+mid, messages[-1]['content'])
                for other in set(models) - {mid}:
                    self.assertNotIn(other, str(messages))
                msg = dict(content='response', role='assistant')
            return dict(model=mid, id=mid+'-'+str(len(messages)),
                        choices=[dict(message=msg, finish_reason='stop')])
        root = self.root/'trial'
        root.mkdir()
        api.store(root/'可答性.json', {'Q':dict(quote='test question', source='offline fixture',
                                            channel='prompt', basis='synthetic protocol check')})
        needs = patch.object(api, 'verified_needs', return_value={'Q'})
        needs.start()
        self.addCleanup(needs.stop)
        args = (runner, root, 'T', 'v1', 'test question', self.secret('a','never sent'),
                self.secret('r','rubric'), 'uniform')
        with patch.object(runner, '_request', side_effect=request), patch.object(api, 'emit'), \
             patch.object(api, 'search_provider', return_value=provider):
            state = api.run(*args)
            self.assertEqual(state, api.run(*args))
            with patch.object(api, 'search_provider', return_value=mcp.discover(self.remote)):
                with self.assertRaisesRegex(ValueError, '变更'):
                    api.run(*args, mcp_only=True)
            readers = pilot_research.CombinedProvider(mcp.discover(self.remote), readers=False)
            with patch.object(api, 'search_provider', return_value=readers):
                with self.assertRaisesRegex(ValueError, '指定检索工具'):
                    api.run(*args)
        self.assertEqual(first, [[dict(role='user',content='test question')]]*3)
        catalog = api.read(root/'目录.json')
        self.assertEqual(catalog['retrieval'], pilot_research.policy(provider))
        key = state['trials'][0]['api_call']['path']
        call = api.read(root/key)
        call['rounds'][0]['calls'][0]['output']['text'] = 'altered'
        state['trials'][0]['api_call'] = api.store(root/key, call)
        with self.assertRaisesRegex(ValueError, 'MCP 结果'):
            verify_api_receipts(state['trials'], catalog, state['draw']['sha256'], unique_files(root, []))


if __name__ == '__main__':
    unittest.main()
