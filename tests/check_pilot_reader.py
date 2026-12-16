"""No network and no Codex processes. Verify the 19-tool protocol and raw text handling."""
from io import StringIO
import json
from pathlib import Path
import socket
import sys
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'ls-research-rubric/scripts'))
import pilot_reader as reader
import pilot_research as research
import pilot_mcp as mcp
import pilot_pharma
import reader_extract as worker

WEB = 'https://agency.example/official'
PDF = 'https://agency.example/reports/doc.pdf'


class ReaderTests(unittest.TestCase):
    def setUp(self):
        self.mcp = mcp.Provider(None, {n:n for n in pilot_pharma.SPECS}, '1'*64)
        self.provider = research.CombinedProvider(self.mcp)
        self.a, self.b = (self.provider.session('original question') for _ in range(2))
        guard = patch('pilot_reader.subprocess.Popen',side_effect=AssertionError('no live calls'))
        guard.start()
        self.addCleanup(guard.stop)

    def test_menu_and_previous_replay(self):
        old = research.CombinedProvider(self.mcp, readers=False)
        self.assertEqual(len(old.tools),17)
        self.assertEqual(self.provider.tools[:17],old.tools)
        self.assertEqual(len(self.provider.tools),19)
        self.assertEqual(self.provider.routes['read_pdf'],reader.SOURCE)
        for p in (old,self.provider):
            policy = research.policy(p)
            call = dict(model='gemini-sample',returned_model='gemini-sample',binding={'retrieval':policy},
                        response_id='last',finish_reason='stop',rounds=[dict(response_id='last',
                        finish_reason='stop',calls=[],returned_model='gemini-sample')])
            research.verify_rounds(call, dict(retrieval=policy),set())

    def test_link_chain_replay_and_isolation(self):
        hit = dict(status='ok', text=json.dumps({'result':'**[source]('+WEB+')**.\n\n###'}))
        self.a.readers.remember(hit)
        web = dict(status='ok',text='Official page <'+PDF+'>',final_url=WEB,content_sha256='a'*64)
        pdf = dict(status='ok',text='Page two',page=2,pages=2,final_url=PDF,content_sha256='b'*64)
        first, second = ('read_webpage',dict(url=WEB)),('read_pdf',dict(url=PDF,page=2))
        with patch.object(reader,'execute',side_effect=[web,pdf]) as run:
            self.assertEqual(self.a.call(*second)['status'],'invalid')
            w = self.a.call(*first)
            f = self.a.call(*second)
            self.assertEqual(f['text'],'Page two')
            self.assertEqual(self.b.call(*second)['status'],'invalid')
            self.assertEqual(self.a.call(*second)['text'],f['text'])
            self.assertEqual([c.args for c in run.call_args_list],[first,second])
        replay, seen = self.provider.session(''),set()
        replay.readers.remember(hit)
        with self.assertRaises(ValueError):
            replay.verify(*second,f,seen)
        replay.verify(*first,w,seen)
        replay.verify(*second,f,seen)
        with self.assertRaises(ValueError):
            replay.verify(*second,f,seen)
        with self.assertRaises(ValueError):
            replay.verify(*second,dict(f,text='summary'),set())

    def test_only_returned_public_urls_and_reader_fields(self):
        self.a.readers.remember(dict(status='ok',text=WEB))
        for args in [dict(url=WEB,query='help'),dict(url=WEB,keyword='original   question'),
                     dict(url=WEB,page=1),dict(url=WEB,offset=True),dict(url=WEB+'?x=2')]:
            self.assertEqual(self.a.call('read_webpage',args)['status'],'invalid')
        for url in ['http://agency.example/file','https://localhost/x','https://127.0.0.1/x',
                    'https://user:secret@agency.example','https://agency.example:8888/',
                    'file:///etc/passwd',WEB+'?access_token=secret','https://agency.example\\@x.net']:
            self.assertFalse(worker.public(url),url)
        with patch.object(worker.socket,'getaddrinfo',return_value=[(socket.AF_INET,1,6,'',('10.1.2.3',443))]),\
             patch.object(worker.socket,'socket',side_effect=AssertionError('private connection')):
            with self.assertRaises(worker.Unavailable):
                worker._connect('host.example')

    def test_cli_protocol_never_starts_a_model(self):
        def reply(rid, value):
            return json.dumps(dict(id=rid,result=value))+'\n'
        p = Mock()
        p.stdin = Mock()
        p.stdout = StringIO(reply(1,{})+reply(2,dict(exitCode=0,stdout='{"status":"ready"}')))
        with patch('pilot_reader.shutil.which',return_value='/bin/codex'),\
             patch('pilot_reader.subprocess.Popen',return_value=p) as launch:
            args = dict(url=WEB)
            reader.execute('read_webpage',args)
        conf = launch.call_args
        self.assertEqual(conf.args[0],['/bin/codex','app-server','--listen','stdio://'])
        self.assertNotIn('OPENAI_API_KEY',conf.kwargs['env'])
        self.assertEqual(conf.kwargs['env']['CODEX_HOME'],conf.kwargs['cwd'])
        messages = [json.loads(c.args[0]) for c in p.stdin.write.call_args_list]
        self.assertEqual([j['method'] for j in messages],['initialize','initialized','command/exec'])
        cmd = messages[-1]['params']
        self.assertEqual(cmd['sandboxPolicy'],dict(type='readOnly',networkAccess=True))
        self.assertEqual(cmd['command'][-2:],['read_webpage',json.dumps(args)])

    def test_no_fallback_if_codex_fails(self):
        self.a.readers.remember(dict(status='ok',text=WEB))
        with patch.object(reader,'execute',side_effect=OSError('hidden')):
            out = self.a.call('read_webpage',dict(url=WEB))
        self.assertEqual(out['status'],'error')
        self.assertNotIn('text',out)
        self.assertNotIn('hidden',str(out))

    def test_excerpt_and_html(self):
        text = 'x'*7500+' found'
        self.assertEqual(worker.excerpt(text,{})['next_offset'],7200)
        self.assertEqual(worker.excerpt(text,dict(offset=7200))['text'],text[7200:])
        self.assertIn('found',worker.excerpt(text,dict(keyword='found'))['text'])
        self.assertIsNone(worker.excerpt(text,dict(keyword='absent')))
        try:
            import lxml.html
        except ImportError:
            self.skipTest('extraction runs in the Codex Python environment')
        doc = '<html><script>ignore</script><p>原文</p><a href="/reports/doc.pdf">PDF</a></html>'
        result = worker.html_text(doc.encode(), WEB, None)
        self.assertNotIn('ignore',result)
        self.assertIn('原文',result)
        self.assertIn(PDF,result)


if __name__ == '__main__':
    unittest.main()
