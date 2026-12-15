"""仅用合成目录验收平台限制、别名和同签替补，不连接线上模型。"""
from copy import deepcopy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from model_pilot import check_draw, draw, select_three, ticket
from pilot_pool import SOURCE, eligible_models


def row(mid, name=None, vendor='sample'):
    return dict(id=mid, name=name or mid, vendor=vendor)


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
