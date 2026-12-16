"""离线核对模型自主检索、逐卷隔离、XML 定位、错误分类和传输边界。"""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
import pilot_literature as lib


def hits(*ids):
    return json.dumps({'esearchresult': {'idlist': ids, 'count': str(len(ids))}}).encode()


def paper(pmid='45', pmcid='PMC78'):
    pmc = f'<ArticleId IdType="pmc">{pmcid}</ArticleId>' if pmcid else ''
    return f'''<PubmedArticleSet><PubmedArticle>
    <MedlineCitation><PMID>{pmid}</PMID><Article>
    <Journal><JournalIssue><PubDate><Year>2024</Year></PubDate></JournalIssue></Journal>
    <ArticleTitle>Neutral <i>words</i></ArticleTitle>
    <Abstract><AbstractText>Only abstract</AbstractText></Abstract>
    </Article></MedlineCitation><PubmedData><ArticleIdList>
    <ArticleId IdType="doi">10.1/x</ArticleId>{pmc}
    </ArticleIdList></PubmedData></PubmedArticle></PubmedArticleSet>'''.encode()


def body(pmcid='PMC78', extra=''):
    return f'''<pmc-articleset><article><front><article-meta>
    <article-id pub-id-type="pmcid">{pmcid}</article-id>
    </article-meta></front><body><sec><title>Results</title>
    <p>Non-table part <i>of</i> prose<table-wrap><label>Table 1</label>
    <caption><title>Colors</title></caption>
    <table><tr><th>Color</th><th>Count</th></tr><tr><td>Blue</td><td>4</td></tr></table>
    <table-wrap-foot><p>Comment</p></table-wrap-foot>
    </table-wrap> after.</p>
    <fig><label>Figure 1</label><caption><p>Red.</p></caption></fig>
    <p>{extra}</p></sec></body></article></pmc-articleset>'''.encode()


class LiteratureTests(unittest.TestCase):
    def setUp(self):
        target = patch.object(lib, 'HTTPSConnection', side_effect=AssertionError('不要联网'))
        target.start()
        self.addCleanup(target.stop)
        self.a = lib.LiteratureTools()

    def search(self, inst=None):
        return (inst or self.a).call('search_papers', dict(query='colors AND 2024[dp]'))

    def read(self, inst=None, **args):
        return (inst or self.a).call('read_paper', dict(paper_id='45', **args))

    def test_isolated_access_and_tool_schemas(self):
        self.assertEqual([x['function']['name'] for x in lib.TOOLS], ['search_papers', 'read_paper'])
        self.assertEqual(self.read()['status'], 'invalid')
        with patch.object(lib, '_request', side_effect=[hits('45'), paper(), body()]) as fetch:
            result = self.search()
            self.assertEqual(result['source'], 'PubMed')
            row = result['results'][0]
            self.assertEqual((row['paper_id'], row['title'], row['pmcid'], row['abstract']),
                             ('45', 'Neutral words', 'PMC78', 'Only abstract'))
            self.assertEqual(fetch.call_count, 2)
            self.assertEqual(fetch.call_args_list[0].kwargs['term'], 'colors AND 2024[dp]')
            self.assertEqual(self.read(lib.LiteratureTools())['status'], 'invalid')
            text = self.read(keyword='table 1')['text']
            self.assertIn('[Results] Table 1', text)
            self.assertIn('Blue | 4', text)
            self.assertIn('Comment', text)
            self.assertNotIn('Non-table', text)
            self.assertIn('Figure 1', self.read(keyword='Red')['text'])
            self.assertEqual(self.read(keyword='absent')['status'], 'no_results')
            self.assertEqual(self.read()['text'].count('Blue'), 1)
            self.assertEqual(fetch.call_count, 3)
            self.assertEqual(fetch.call_args.kwargs['id'], '78')

    def test_no_results_vs_unavailable_vs_service_error(self):
        with patch.object(lib, '_request', side_effect=[hits(), hits('45'), paper(pmcid=''),
                                                        OSError('Private message'), b'not json']):
            self.assertEqual(self.search()['status'], 'no_results')
            self.search()
            record = self.read()
            self.assertEqual(record['status'], 'unavailable')
            self.assertEqual(record['abstract'], 'Only abstract')
            self.assertNotIn('text', record)
            failure = self.search()
            self.assertEqual(failure['status'], 'error')
            self.assertNotIn('Private message', str(failure))
            self.assertEqual(self.search()['status'], 'error')

    def test_invalid_and_untrusted_values_never_fetch(self):
        for args in [dict(query='file:///etc/passwd'), dict(query='https://example.org'),
                     dict(query='a', url='x'), dict(query='x', page=True), dict(query='x', page=0),
                     dict(query=''), dict(query='a' * 301), dict(query='user@example.org'),
                     dict(query='a\nb'), dict(query='bEaReR secret')]:
            self.assertEqual(self.a.call('search_papers', args)['status'], 'invalid')
        for unknown in ['PMC78', '../x', None, 1, []]:
            self.assertEqual(self.a.call('read_paper', dict(paper_id=unknown))['status'], 'invalid')
        self.assertEqual(self.a.call('other', {})['status'], 'invalid')

    def test_incorrect_ids_and_html_are_not_full_text(self):
        with patch.object(lib, '_request', side_effect=[hits('45'), paper('46'), hits('45'), paper(),
                                                        body('PMC79'), b'<html>page</html>',
                                                        b'<!DOCTYPE a [<!ENTITY a "x">]><a>&a;</a>']):
            self.assertEqual(self.search()['status'], 'error')
            self.search()
            for _ in range(3):
                self.assertEqual(self.read()['status'], 'error')

    def test_pages(self):
        with patch.object(lib, '_request', side_effect=[hits('45'), paper(), body(extra='X' * 7200 + 'end')]):
            self.search()
            first = self.read()
            self.assertEqual(first['pages'], 2)
            self.assertLess(len(json.dumps(first)), 8000)
            self.assertNotIn('end', first['text'])
            self.assertIn('end', self.read(page=2)['text'])
            self.assertEqual(self.read(page=3)['status'], 'no_results')

    def test_fixed_host_no_redirect_no_credentials(self):
        with patch.object(lib, 'HTTPSConnection') as https:
            response = https.return_value.getresponse.return_value.__enter__.return_value
            response.status = 302
            self.assertEqual(self.search()['status'], 'error')
            self.assertEqual(https.call_count, 1)
            self.assertEqual(https.call_args.args[0], 'eutils.ncbi.nlm.nih.gov')
            operation = https.return_value.request.call_args
            self.assertEqual(operation.args[0], 'GET')
            self.assertNotIn('Authorization', operation.kwargs['headers'])
            self.assertIn('colors+AND+2024%5Bdp%5D', operation.args[1])


if __name__ == '__main__':
    unittest.main()
