"""Offline checks for causal, equal-size reference groups."""
import itertools
import json

import numpy as np

import engine as e
import validation


OPTS = dict(length=12, interval='1h', horizon=5, count=6, mode='price')


def series(size=800):
    rng = np.random.default_rng(1023)
    a = np.zeros((size, 10))
    a[:, 0] = 1609459200000 + np.arange(size)*3600000
    a[:, 4] = np.exp(10 + rng.normal(0, .008, size).cumsum())
    a[:, 1] = np.r_[a[0, 4], a[:-1, 4]]
    a[:, 2] = np.maximum(a[:, 1], a[:, 4])*1.01
    a[:, 3] = np.minimum(a[:, 1], a[:, 4])*.99
    a[:, 5:9] = 1
    a[:, 9] = a[:, 0]+3599999
    return a


def test_reference_universe_is_causal_gap_free_and_matches_validation():
    a = np.delete(series(), [11, 260, 261], axis=0)
    n, h, t = OPTS['length'], OPTS['horizon'], 640
    opts = dict(OPTS, end=int(a[t, 0]))
    result = e.match(a, a, opts)
    refs = result['references']
    before, query = a[:t+1-n], a[t+1-n:t+1]
    ref, med, regime, regime_med = validation._baseline(before, query, n, h, [h], '1h')[0]
    ends = np.array([i+n-1 for i in range(len(before)-n-h+1)
                     if before[i+n+h-1, 0]-before[i, 0] == (n+h-1)*3600000])
    returns = 100*(before[ends+h, 4]/before[ends, 4]-1)
    assert refs['history'] == dict(count=len(ends), up_rate=e._pct(ref), median=e._rounded(med),
                                   mean=e._rounded(returns.mean()))
    assert refs['regime']['up_rate'] == e._pct(regime)
    assert refs['regime']['median'] == e._rounded(regime_med)
    assert 0 < refs['regime']['count'] < len(ends)
    assert refs['random']['draws'] == 10000
    assert refs['random']['size'] == len(result['matches'])
    assert result == e.match(a[:t+1], a[:t+1], opts)
    poisoned = a.copy()
    poisoned[t+1:, 1:6] *= 100
    assert result == e.match(poisoned, poisoned, opts)
    # Historical candles overlapping the query cannot enter any reference group.
    poisoned[t+1-n:t+1, 1:6] *= 100
    assert result == e.match(a, poisoned, opts)
    json.dumps(refs, allow_nan=False)


def test_draws_are_uniform_over_legal_groups_including_adjacent_windows():
    starts = np.array([0, 1, 2, 3, 4, 12, 13, 14, 15])
    span, size = 3, 3
    indices = e._draw_reference_indices(starts, span, size, 1436, 10000)
    assert np.array_equal(indices, e._draw_reference_indices(starts, span, size, 1436, 10000))
    assert indices.shape == (10000, size)
    assert (np.diff(starts[indices], axis=1) >= span).all()
    expected = [x for x in itertools.combinations(starts, size) if (np.diff(x) >= span).all()]
    groups, freq = np.unique(starts[indices], axis=0, return_counts=True)
    assert np.array_equal(groups, expected)
    assert np.max(abs(freq - 10000/len(expected))) < .2*10000/len(expected)
    assert e._draw_reference_indices(starts, span, 5, 1436, 10000) is None


def test_same_size_draws_use_inclusive_unrounded_tail_thresholds():
    a = series()
    result = e.match(a, a, OPTS)
    random = result['references']['random']
    n, h = OPTS['length'], OPTS['horizon']
    starts = np.arange(len(a)-2*n-h+1)
    rows = e._draw_reference_indices(starts, n+h, len(result['matches']), random['seed'], 10000)
    anchors = starts[rows]+n-1
    returns = 100*(a[anchors+h, 4]/a[anchors, 4]-1)
    picked = np.array([100*(m['future'][-1][4]/m['bars'][-1][4]-1) for m in result['matches']])
    assert random['up_tail'] == e._pct(np.mean((returns > 0).sum(axis=1) >= (picked > 0).sum()))
    assert random['median_tail'] == e._pct(np.mean(np.median(returns, axis=1) >= np.median(picked)))
    # One legal group, hence both ties must count as reaching the observation.
    short = series(2*n+h)
    tie = e.match(short, short, OPTS)['references']['random']
    assert tie['size'] == 1 and tie['up_tail'] == tie['median_tail'] == 100


def test_no_matches_and_no_continuous_reference():
    a = series()
    r = e.match(a, a, dict(OPTS, filters={'from':int(a[-1, 0])}))
    assert not r['matches'] and r['references']['random'] is None
    assert r['references']['history']['count'] > 0
    tiny = series(2*OPTS['length']+OPTS['horizon']-1)
    assert e.match(tiny, tiny, OPTS)['references'] == dict(
        history=dict(count=0, up_rate=None, median=None, mean=None), regime=None, random=None)
    opposite = series(29)
    opposite[:17, 1:5] = np.arange(17, 0, -1)[:, None]
    opposite[17:, 1:5] = np.arange(1, 13)[:, None]
    refs = e.match(opposite, opposite, OPTS)['references']
    assert refs['regime'] is None and refs['history']['mean'] < 0


def test_two_short_elastic_matches_do_not_shorten_the_fixed_length_baseline():
    a = series(40)
    for i in (0, 14):
        compressed = np.interp(np.linspace(0, 11, 9), np.arange(12), a[-12:, 4])
        a[i:i+9, 1:5] = compressed[:, None]
    result = e.match(a, a, dict(OPTS, mode='elastic'))
    assert [m['length'] for m in result['matches']] == [9, 9]
    # There are 12 rolling 12+5 windows, but 28 bars cannot fit two disjoint ones.
    assert result['references']['history']['count'] == 12
    assert result['references']['random'] is None


def test_monthly_windows_skip_missing_month_and_use_only_earlier_complete_groups():
    a = series(96)
    a[:, 0] = np.arange('2016-01', '2024-01', dtype='datetime64[M]').astype('datetime64[ms]').astype(int)
    a = np.delete(a, 40, axis=0)
    result = e.match(a, a, dict(OPTS, interval='1M'))
    # 40 and 43 contiguous history bars precede the final 12 query bars.
    assert result['references']['history']['count'] == (40-17+1)+(43-17+1)
    assert result['references']['random']['size'] == len(result['matches'])


def test_scan_opt_in_preserves_ranking_and_preview_has_no_references():
    a = series()
    plain = e.scan(a, a, OPTS)
    assert 'references' not in plain
    scan = e.scan(a, a, dict(OPTS, with_references=True))
    assert {k:scan[k] for k in plain} == plain
    match = e.match(a, a, OPTS)
    assert scan['references'] == match['references']
    final = match['stats'][-1]
    for key in ('up', 'down', 'mean', 'median', 'up_rate'):
        assert scan[key] == final[key]
    returns = [m['ret'] for m in match['matches']]
    assert (scan['best'], scan['worst']) == (max(returns), min(returns))
    preview = e.match(a, a, OPTS, partial=a.copy())
    assert 'references' not in preview
    assert match['matches'] == preview['matches'] and match['stats'] == preview['stats']


def test_random_cache_refreshes_on_history_cutoff_or_group_size(monkeypatch):
    a = series(792)
    original = e._draw_reference_indices
    calls = []
    def record(*args):
        calls.append(1)
        return original(*args)
    monkeypatch.setattr(e, '_draw_reference_indices', record)
    for mode in ['price','candle']:
        e.match(a, a, dict(OPTS, mode=mode))
    e.scan(a, a, dict(OPTS, with_references=True))
    # Reusing a null distribution must not reuse a previous median threshold.
    s = e.Search(a, a, OPTS)
    assert e._references(s, np.full(6, -100.))['random']['median_tail'] == 100
    assert e._references(s, np.full(6, 100.))['random']['median_tail'] == 0
    assert len(calls) == 1
    a[60, 1:5] *= 1.05
    e.match(a, a, OPTS)
    e.match(a, a, dict(OPTS, end=int(a[-2, 0])))
    e.match(a, a, dict(OPTS, count=2))
    assert len(calls) == 4
