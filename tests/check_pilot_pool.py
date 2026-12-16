"""仅用合成目录验收平台限制、别名和同签替补，不连接线上模型。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from model_pilot import check_draw, draw, select_three, ticket
from pilot_pool import SOURCE, api_catalog, eligible_models


def row(mid, name=None, vendor='sample'):
    return dict(id=mid, name=name or mid, vendor=vendor)


class ApiCatalogTests(unittest.TestCase):
    def setUp(self):
        self.chat = ['demo/claude-99', 'qwen99-vl', 'gemini-99-flash']
        self.data = [dict(id=mid, owned_by='demo') for mid in self.chat]

    def test_full_list_filtered_only_at_draw(self):
        data = self.data + [dict(id=mid, owned_by='demo') for mid in (
            'qwen99-vl-highspeed', 'qwen99-embedding', 'gemini-image-99', 'grok-99-auto', 'opaque')]
        data.extend([dict(id='glm-99', owned_by='demo', label='ＧＰＴ 99', max_tokens=100),
                     dict(id='mistral-99', owned_by='demo', supports_chat=False),
                     dict(id='kimi-99', owned_by='demo', output_modalities=['audio']),
                     dict(id='llama-99', owned_by=None)])
        catalog = api_catalog(dict(data=data, total=len(data), has_more=False))
        self.assertEqual([m['id'] for m in catalog['models']], [m['id'] for m in data])
        self.assertEqual(catalog['models'][0], row(self.chat[0], vendor='demo'))
        self.assertEqual(catalog['models'][-4], row('glm-99', 'ＧＰＴ 99', 'demo'))
        self.assertEqual(eligible_models(catalog), sorted(self.chat))
        info = ticket('t', 'r', 'q', 'a', 'b', 'text', sorted(self.chat), catalog=catalog)
        check_draw(draw(info), info)

    def test_local_review_stale_ids_and_non_overridable_blocks(self):
        ids = ['audited', 'router', 'fake-gpt', 'audio-9', 'manual']
        data = self.data + [dict(id=mid, owned_by='demo') for mid in ids]
        catalog = api_catalog(dict(data=data), include=self.chat[1:] + ids + ['old'],
                              exclude={'old': 'obsolete', 'manual': 'alias'})
        self.assertEqual(eligible_models(catalog), sorted(self.chat[1:] + ['audited']))
        self.assertEqual(catalog['exclude']['manual'], 'alias')
        self.assertNotIn('old', catalog['exclude'])
        for config in [dict(include=[]), dict(include='invalid'), dict(exclude={'old': ''})]:
            with self.subTest(config=config), self.assertRaises(ValueError):
                api_catalog(dict(data=data), **config)

    def test_type_labels_are_not_display_names(self):
        data = [dict(item, label='chat') for item in self.data]
        kinds = ['image', 'embedding', 'video', 'ocr', 'decisions', 'rerank']
        data += [dict(id=f'glm-9-{i}', owned_by='demo', label=kind) for i, kind in enumerate(kinds)]
        catalog = api_catalog(dict(data=data), include=[m['id'] for m in data])
        self.assertEqual(catalog['models'], [row(item['id'], vendor='demo') for item in data])
        self.assertEqual(eligible_models(catalog), sorted(self.chat))
        for item in data[len(self.chat):]:
            self.assertIn(item['label'], catalog['exclude'][item['id']])

    def test_version_order_aliases(self):
        versions = [('opus', 1), ('opus', 2), ('haiku', 1), ('sonnet', 1)]
        preferred = [f'claude-99.{n}-{series}' for series, n in versions]
        aliases = [f'claude-{series}-99-{n}' for series, n in versions]
        data = [dict(id=mid, owned_by='demo', label='chat') for mid in aliases + preferred]
        self.assertEqual(eligible_models(api_catalog(dict(data=data))), sorted(preferred))
        for item in data:
            item.pop('label')
        catalog = api_catalog(dict(data=data[::-1]), exclude={preferred[0]: 'unavailable'})
        self.assertEqual(eligible_models(catalog), sorted([aliases[0]] + preferred[1:]))

    def test_no_partial_or_error_catalog(self):
        for props in [dict(error={'message': 'test'}), dict(code=401), dict(success=False),
                      dict(data=[]), dict(status='failed'), dict(has_more=True), dict(next_cursor='n'),
                      dict(total=4), dict(truncated=True), dict(pagination={'page': 2}),
                      dict(meta={'total_count': 9}), dict(links={'next': 'n'}),
                      dict(data=self.data + self.data), dict(data=self.data + [None])]:
            with self.subTest(props=props), self.assertRaises(ValueError):
                api_catalog(dict({'data': self.data}, **props))


class PoolTests(unittest.TestCase):
    def setUp(self):
        self.catalog = dict(source=SOURCE, models=[row(i) for i in 'abcd'])
        self.args = ('task', 'revision', 'question', 'a' * 64, 'b' * 64, 'text')

    def test_gpt_any_vendor_and_alias(self):
        self.catalog['models'].extend([row('other-GpT-2'), row('x', 'ＧＰＴ ４'),
                                       row('y', 'G.P-T'), row('z', vendor='GPT'),
                                       row('gpt-oss-test', 'hidden'), row('hidden')])
        self.assertEqual(eligible_models(self.catalog), list('abcd'))

    def test_alias_and_capability(self):
        self.catalog['models'].extend([row('b-highspeed'), row('other', 'C')])
        self.catalog['exclude'] = {'d': 'specialized'}
        self.assertEqual(eligible_models(self.catalog), list('abc'))
        self.catalog['models'].reverse()
        self.assertEqual(eligible_models(self.catalog), list('abc'))

    def test_insufficient(self):
        self.catalog['models'] = [row('a'), row('b'), row('gpt-1'), row('a-highspeed')]
        with self.assertRaisesRegex(ValueError, '至少需要 3'):
            eligible_models(self.catalog)

    def test_wrong_source_or_unknown_fields(self):
        for extra in [dict(source='elsewhere'), dict(exclude={'d': ''}),
                      dict(exclude={'unknown': 'reason'}), dict(extra='unused')]:
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                eligible_models(dict(self.catalog, **extra))

    def test_binding_and_reserve(self):
        self.catalog['models'].append(row('one-gpt'))
        info = ticket(*self.args, list('abcd'), catalog=self.catalog)
        pick = draw(info)
        check_draw(pick, info)
        self.assertEqual(len(set(pick['selected'])), 3)
        selected = select_three(info, pick['nonce'], [pick['selected'][0]])
        self.assertEqual(set(selected), set('abcd') - {pick['selected'][0]})
        tampered = deepcopy(pick)
        tampered['catalog']['source'] = 'other'
        with self.assertRaises(ValueError):
            check_draw(tampered, info)
        for pool in [list('abc'), list('abcd') + ['one-gpt']]:
            with self.assertRaises(ValueError):
                ticket(*self.args, pool, catalog=self.catalog)

    def test_historical_replay_cannot_create_new_draw(self):
        old = ticket(*self.args, ['a', 'b', 'gpt-1'], historical=True)
        nonce = '0' * 64
        check_draw(dict(old, nonce=nonce, selected=select_three(old, nonce)), old)
        with self.assertRaises(ValueError):
            draw(old)
        with self.assertRaises(ValueError):
            ticket(*self.args, list('abc'))


if __name__ == '__main__':
    unittest.main()
