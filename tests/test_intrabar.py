"""Window-by-window oracles for the vectorized, minute-aligned preview scorer."""
import json
import numpy as np
import pytest

import engine as e
from test_engine import sample, DEFAULT, H, assert_causal


def observed(history):
    a = history.copy()
    a[:, 4] = a[:, 1] + .28*(a[:, 4]-a[:, 1])
    a[:, 2] = np.maximum(a[:, 1], a[:, 4])*1.0002
    a[:, 3] = np.minimum(a[:, 1], a[:, 4])*.9998
    a[:, 5:9] *= .28
    a[:, 9] -= int(.72*H)
    return a


@pytest.mark.parametrize('n', [12, 25, 288])
@pytest.mark.parametrize('emphasis', ['uniform','recent'])
def test_each_window_has_its_own_last_bar(n, emphasis):
    x, q = sample(n+14), sample(24, seed=11)
    ends = observed(x)[n-1:]
    keys = set(e.DEFAULT_WEIGHTS) | {'vector'}
    got = e._parts(x, q, n, emphasis, keys, last=ends)
    masks = np.array(e._pattern_mask(x, n, ends))
    filters = [dict(trend='same'), dict(volume='high'), dict(ma='bull'),
               dict(position='high'), dict(volatility='medium'), dict(pattern='三角收敛')]
    def accept(bars, last=None):
        results = []
        for f in filters:
            good = np.ones(len(bars)-n+1, bool)
            e._filter(bars, q, n, good, f, '1h', last)
            results.append(good)
        return np.array(results)
    accepted = accept(x, ends)
    for i, last in enumerate(ends):
        row = x[i:i+n].copy()
        row[-1] = last
        expected = e._parts(row, q, n, emphasis, keys)
        for key, values in got.items():
            assert values[i] == pytest.approx(expected[key][0], abs=2e-7), key
        np.testing.assert_array_equal(masks[:, i], np.array(e._pattern_mask(row, n))[:, 0])
        np.testing.assert_array_equal(accepted[:, i], accept(row)[:, 0])


@pytest.mark.parametrize('mode', e.MODES)
def test_preview_changes_neither_closed_bars_nor_uses_hidden_close(mode, monkeypatch):
    monkeypatch.setattr(e, '_CHUNK', 21)
    history = sample(260)
    partial = observed(history)
    original = history.copy()
    partial[65] = np.nan
    query = np.vstack([history[-24:-1], partial[-1]])
    options = dict(DEFAULT, mode=mode, count=4)
    out = e.match(query, history, options, partial=partial)
    assert out['matches'] and out['query'][-1][4] == pytest.approx(query[-1,4])
    assert_causal(out)
    for item in out['matches']:
        j = np.searchsorted(history[:, 0], item['end'])
        assert j != 65
        np.testing.assert_allclose(item['bars'][-1], partial[j, :6], atol=1e-6)
        assert item['ret'] == pytest.approx(100*(history[j+options['horizon'],4]/partial[j,4]-1),abs=.00001)
        assert item['future'][0][0] == item['end']+H
    np.testing.assert_equal(history,original)
    json.dumps(out,allow_nan=False)


@pytest.mark.parametrize('mode', e.MODES)
def test_future_extremes_at_one_endpoint_cannot_change_its_score(mode):
    x = sample(60)
    q = sample(24, seed=555)
    p = observed(x)
    s = dict(DEFAULT, mode=mode)
    def score():
        return e._scored(x, q, 24, 12, s, e._weights(s), None, p)[0]
    before = score()
    x[23, 4] *= 60
    x[23, 2] *= 80
    x[23, 3] *= .3
    x[23, 5:9] *= 9
    assert before >= 0 and score() == before
    p[23] = np.nan
    assert score() < 0
