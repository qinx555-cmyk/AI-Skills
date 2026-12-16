"""仅用合成目录检查 API 优先抽签、原签顺延与旧版复算。"""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'ls-research-rubric' / 'scripts'))
from evidence_trace import canonical
from model_pilot import check_draw, select_three


def sample(google=3, anthropic=3, other=3, source='approved-model-api'):
    rows = [dict(id=f'{prefix}-{i}', name=f'{prefix} {i}', vendor=vendor)
            for prefix, vendor, count in [('gemini', 'Google', google),
                                          ('claude', 'Anthropic', anthropic),
                                          ('other', 'Other', other)]
            for i in range(count)]
    return dict(models=sorted(r['id'] for r in rows), catalog=dict(source=source, models=rows))


def ranking(info, nonce):
    return sorted(info['models'], key=lambda m: canonical([info, nonce, m]))


class PriorityTests(unittest.TestCase):
    def test_both_families_then_random_third(self):
        info = sample()
        thirds = set()
        for i in range(16):
            nonce = f'{i:064x}'
            preferred = [m for m in ranking(info, nonce) if not m.startswith('other-')]
            first = preferred.pop(0)
            second = next(m for m in preferred if m[0] != first[0])
            preferred.remove(second)
            selected = select_three(info, nonce)
            self.assertEqual(selected, [first, second, preferred[0]])
            thirds.add(selected[2].split('-')[0])
            check_draw(dict(info, nonce=nonce, selected=selected), info)
        self.assertEqual(thirds, {'gemini', 'claude'})

    def test_fallback_only_for_missing_slots(self):
        for google, anthropic in [(4, 0), (0, 3), (1, 1), (1, 0), (0, 0)]:
            info = sample(google, anthropic)
            nonce = '0' * 64
            order = ranking(info, nonce)
            expected = sorted(order, key=lambda m: m.startswith('other-'))[:3]
            self.assertEqual(select_three(info, nonce), expected)

    def test_vendor_and_prefix_must_both_match_and_model_must_be_eligible(self):
        info = sample(2, 1, 0)
        for mid, vendor in [('gemini-alias', 'other'), ('claude-alias', 'Google'),
                            ('unrelated', 'Anthropic'), ('other-claude', 'Anthropic')]:
            info['catalog']['models'].append(dict(id=mid, name='Gemini Claude', vendor=vendor))
            info['models'].append(mid)
        info['catalog']['models'].append(dict(id='gemini-excluded', name='excluded', vendor='Google'))
        for i in range(8):
            self.assertEqual(set(select_three(info, f'{i:064x}')),
                             {'gemini-0', 'gemini-1', 'claude-0'})

    def test_replacements_keep_survivors_and_restore_missing_family(self):
        info, nonce = sample(4, 4), 'a' * 64
        order = ranking(info, nonce)
        selected = select_three(info, nonce)
        # 不断淘汰当前只有一个代表的厂商，直到该厂商候补耗尽。
        prefix = next(m[0] for m in selected if sum(x[0] == m[0] for x in selected) == 1)
        failed = []
        for _ in range(4):
            failed.append(next(m for m in selected if m[0] == prefix))
            survivors = [m for m in selected if m not in failed]
            remaining = [m for m in order if m not in failed + survivors and m[0] != 'o']
            replacement = next((m for m in remaining if m[0] == prefix), remaining[0])
            selected = select_three(info, nonce, failed)
            self.assertEqual(selected, survivors + [replacement])
        for _ in range(2):
            failed.append(selected[0])
            extras = [m for m in order if m not in failed + selected]
            expected = next((m for m in extras if m[0] != 'o'), extras[0])
            selected = select_three(info, nonce, failed)
            self.assertEqual(selected[-1], expected)
        self.assertTrue(selected[-1].startswith('other-'))

    def test_invalid_failures_rejected(self):
        info, nonce = sample(2, 2, 0), 'a' * 64
        selected = select_three(info, nonce)
        outside = next(m for m in info['models'] if m not in selected)
        for failed in [[outside], [selected[0]] * 2, selected[:2]]:
            with self.assertRaises(ValueError):
                select_three(info, nonce, failed)

    def test_old_draws_preserve_exact_order(self):
        legacy = sample(source='approved-model-platform')
        for info in (legacy, dict(models=legacy['models'])):
            nonce = 'b' * 64
            order = ranking(info, nonce)
            check_draw(dict(info, nonce=nonce, selected=order[:3]), info)
            self.assertEqual(select_three(info, nonce, [order[1], order[3]]),
                             [order[0], order[2], order[4]])


if __name__ == '__main__':
    unittest.main()
