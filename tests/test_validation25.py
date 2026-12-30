"""Walk-forward comparisons use the same as-of times and available evidence."""
import json
from types import SimpleNamespace

import numpy as np
import pytest

import engine
import validation as v


HOUR = 3_600_000
OPTS = dict(interval='1h', length=12, horizon=3, mode='price', count=3, samples=5)


def bars(size=800):
    a = np.zeros((size, 14))
    a[:, 0] = 1_600_000_000_000 + HOUR * np.arange(size)
    a[:, 1:5] = 100. + np.arange(size)[:, None]
    a[:, 5] = 1.
    a[:, 9] = a[:, 0] + HOUR - 1
    return a


def result(count, score=.8, up=True):
    paths = -np.ones((count, 3))
    if up:
        paths[0:1] = 1
        paths[5:] = 1
    return SimpleNamespace(picks=[(score, 0, 12)] * count, paths=lambda: paths)


def test_top_keeps_old_counts_but_compares_only_complete_sets(monkeypatch):
    a = bars()
    counts = iter([10, 1, 5, 10, 9])

    def search(q, history, local):
        assert local['count'] == 10 and local['end'] == q[-1, 0]
        amount = next(counts)
        return result(amount, score=1 if amount == 10 else .6, up=amount == 10)

    monkeypatch.setattr(v, 'Search', search)
    report = v.validate(a, a, OPTS)
    assert [p['count'] for p in report['points']] == [3, 1, 3, 3, 3]
    for row in report['metrics']:
        assert [r['n'] for r in row['top']] == [5, 4, 2]
        paired = row['paired_top']
        assert [(r['k'], r['n'], r['coverage']) for r in paired] == [
            (1, 2, 40.), (5, 2, 40.), (10, 2, 40.)]
        assert [r['brier'] for r in paired] == [0., .64, .16]
    assert [(r['low'], r['n'], r['brier']) for r in report['by_score']] == [
        (60, 3, 1.), (90, 2, 0.)]
    assert all(r['delta_ci'] is None for r in report['by_score'])
    assert report['metrics'][-1]['n'] == 5


def test_context_labels_are_based_only_on_query_and_empty_groups_are_visible(monkeypatch):
    a = bars()
    # These five terminal positions are 640, 679, 718, 757 and 796.
    a[668:680, 1:5] = a[668:680, 1:5][::-1]
    a[718, 1:5] = a[707, 1:5]
    monkeypatch.setattr(v, 'Search', lambda *_: result(2))
    report = v.validate(a, a, OPTS)
    assert {r['label']: r['n'] for r in report['by_regime']} == {'上涨': 3, '下跌': 1, '震荡': 1}
    assert all(r['n'] == 0 and r['delta'] is None for r in report['metrics'][-1]['paired_top'])
    assert any('独立' in warning for warning in report['warnings'])
    empty = v.validate(bars(), bars(), OPTS)
    assert [r['n'] for r in empty['by_regime']] == [5, 0, 0]
    json.dumps(empty, allow_nan=False)


def test_deltas_use_paired_denominators_and_resample_the_differences(monkeypatch):
    a = bars(3000)
    calls = iter(range(20))

    def conditional(prior, q, n, h, hs, interval):
        if next(calls) < 10:
            return [(.5, 0., .25, 0.)] * len(hs)
        return [(.5, 0., None, None)] * len(hs)

    predictions = iter([True] * 10 + [False] * 10)
    monkeypatch.setattr(v, 'Search', lambda *_: result(10, up=next(predictions)))
    monkeypatch.setattr(v, '_baseline', conditional)
    report = v.validate(a, a, dict(OPTS, samples=20, count=1))
    stats = report['metrics'][-1]
    for row in (stats, stats['paired_top'][0], report['by_score'][0], report['by_regime'][0]):
        assert (row['n'], row['regime_n']) == (20, 10)
        assert row['delta'] == -.25
        assert row['delta_ci'] == v._bootstrap([.25]*10 + [-.75]*10, row['block'])
        assert row['regime_delta'] == .5625
        assert row['regime_ci'] == [.5625, .5625]


def test_compare_modes_common_times_equal_depth_and_frozen_filters(monkeypatch):
    a = bars()
    sizes = {'price': iter([10, 0, 2, 4, 0]), 'candle': iter([4, 7, 0, 3, 0])}
    seen = []

    def search(q, history, local):
        assert local['end'] == q[-1, 0] and local['count'] == 10
        assert local['filters'] == {'trend': 'same'} and not local.get('weights')
        seen.append((local['mode'], local['end']))
        return result(next(sizes[local['mode']]))

    monkeypatch.setattr(v, 'Search', search)
    opts = dict(OPTS, count=10, filters={'trend': 'same'}, weights={'price': 100})
    report = v.compare_modes(a, a, opts, ['price', 'candle'])
    assert opts['weights'] == {'price': 100} and 'end' not in opts
    assert len(seen) == 10
    assert report['attempts'] == 5 and report['samples'] == 2
    assert report['points'] == [dict(time=a[640, 0], count=4), dict(time=a[757, 0], count=3)]
    assert (report['min_count'], report['max_count']) == (3, 4)
    assert report['skipped']['no_match'] == 3
    assert report['missing_by_mode'] == {'price': 2, 'candle': 2}
    assert [(r['mode'], r['n']) for r in report['rows']] == [('price', 2), ('candle', 2)]
    assert report['rows'][0]['brier'] == report['rows'][1]['brier'] == round((.75**2 + (2/3)**2)/2, 6)
    json.dumps(report, allow_nan=False)


def test_compare_modes_bounded_empty_and_asof(monkeypatch):
    a = bars(18000)
    seen = []

    def search(q, history, local):
        assert len(history) <= 16000
        assert local['count'] == 10
        seen.append(local['end'])
        return result(0 if local['mode'] == 'candle' else 10)

    monkeypatch.setattr(v, 'Search', search)
    opts = dict(OPTS, end=int(a[17000, 0]), count=30, samples=100)
    report = v.compare_modes(a, a, opts, ['price', 'candle'])
    assert report['attempts'] == 10 and len(seen) == 20
    assert min(seen) == a[1001 + 12800, 0] and max(seen) == a[16997, 0]
    assert report['first'] is report['last'] is report['min_count'] is report['max_count'] is None
    assert report['samples'] == 0 and report['skipped']['no_match'] == 10
    assert all(row['n'] == 0 and row['brier'] is None for row in report['rows'])
    assert report['warnings']


@pytest.mark.parametrize('modes', [[], ['price'], ['price', 'price'], ['price', 'invalid'], 'price'])
def test_compare_modes_requires_distinct_known_modes(modes):
    with pytest.raises(ValueError, match='模式'):
        v.compare_modes(bars(), bars(), OPTS, modes)


def test_no_preview_and_one_shared_skip_per_time(monkeypatch):
    a = bars()
    modes = ['price', 'candle']
    with pytest.raises(ValueError, match='已收盘'):
        v.compare_modes(a, a, dict(OPTS, preview=True), modes)
    a[640, 2] = 0  # Invalid high in the first query.
    monkeypatch.setattr(v, 'Search', lambda *_: result(3))
    monkeypatch.setattr(v, '_baseline', lambda *_: None)
    report = v.compare_modes(a, a, OPTS, modes)
    assert report['skipped'] == dict(gap=1, history=4, no_match=0)
    assert report['missing_by_mode'] == dict(price=0, candle=0)
    assert report['samples'] == 0


def test_comparison_reproducible_on_real_search():
    a = bars(1100)
    opts = dict(OPTS, end=int(a[899, 0]))
    modes = ['price', 'candle']
    report = v.compare_modes(a, a, opts, modes)
    assert report == v.compare_modes(a[:900], a[:900], opts, modes)
    assert report['samples'] == 5
    assert all(row['n'] == 5 for row in report['rows'])
