"""Causal walk-forward diagnostics. No strategy fitting or trading assumptions."""
from __future__ import annotations

import math
from datetime import datetime, timezone

import numpy as np

from engine import Search, _context, _pct, _rounded, closed, continuous, horizons


def _bootstrap(difference, block):
    """Paired circular moving-block bootstrap, preserving serial dependence."""
    n = len(difference)
    if n < max(8, 3*block):
        return None
    rng = np.random.default_rng(209674)
    starts = rng.integers(n, size=(1000, math.ceil(n/block), 1))
    indices = ((starts + np.arange(block)) % n).reshape(1000, -1)[:, :n]
    estimates = np.asarray(difference)[indices].mean(axis=1)
    return list(map(_rounded, np.percentile(estimates, [2.5, 97.5])))


def _baseline(a, q, n, h, hs, interval):
    """Both baselines use only the query market before the current input.

    Compute historical unconditional and trend/volatility-conditional references
    on the same complete-window universe. No future rows are backfilled.
    """
    eligible = continuous(a, n+h, interval)
    starts = np.flatnonzero(eligible)
    if not len(starts):
        return None
    trend, vol, _ = _context(a[:-h], n)
    qt, qv, _ = _context(q, n)
    same = ((trend[starts] == qt) &
            (vol[starts] >= qv*(2/3)) & (vol[starts] <= qv*1.5))
    refs = []
    anchor = starts + n - 1
    base = a[anchor, 4]
    for length in hs:
        ret = 100*(a[anchor + length, 4]/base - 1)
        subset = ret[same]
        refs.append((float((ret > 0).mean()), float(np.median(ret)),
                     float((subset > 0).mean()) if len(subset) else None,
                     float(np.median(subset)) if len(subset) else None))
    return refs


def _observations(paths, actual, hs, baseline):
    prediction = np.median(paths, axis=0)
    cumulative = np.cumsum(np.abs(prediction - actual))
    flat = np.cumsum(np.abs(actual))
    for j, length in enumerate(hs):
        p = float((paths[:, length-1] > 0).mean())
        ref, ref_median, regime, regime_median = baseline[j]
        realized = float(actual[length-1])
        pred = float(prediction[length-1])
        event = float(realized > 0)
        yield dict(horizon=length, actual=realized, predicted=pred, up_rate=p,
                   hit_rate=float(np.sign(realized) == np.sign(pred)), mae=abs(pred-realized),
                   flat_mae=abs(realized), flat_path_mae=float(flat[length-1]/length),
                   path_mae=float(cumulative[length-1]/length), brier=(p-event)**2,
                   baseline_brier=(ref-event)**2, baseline_mae=abs(ref_median-realized),
                   regime_brier=None if regime is None else (regime-event)**2,
                   regime_mae=None if regime is None else abs(regime_median-realized))


def _metric(rows, attempts, block):
    def average(key):
        values = [row[key] for row in rows if row[key] is not None]
        return float(np.mean(values)) if values else None

    out = dict(n=len(rows), coverage=_pct(len(rows)/max(1, attempts)), block=block)
    for key in ('up_rate', 'hit_rate', 'mae', 'path_mae', 'brier', 'baseline_brier',
                'baseline_mae', 'regime_brier', 'regime_mae', 'flat_mae', 'flat_path_mae'):
        avg = average(key)
        out[key] = None if avg is None else (_pct(avg) if key in ('hit_rate','up_rate') else _rounded(avg))
    baseline = average('baseline_brier')
    out['skill'] = _pct(1 - average('brier')/baseline) if baseline else None
    out['delta_ci'] = _bootstrap([r['baseline_brier']-r['brier'] for r in rows], block)
    paired = [r['regime_brier']-r['brier'] for r in rows if r['regime_brier'] is not None]
    out['regime_n'] = len(paired)
    out['regime_ci'] = _bootstrap(paired, block)
    return out


def validate(query_series, history_series, opts):
    """Evaluate a frozen retrieval configuration on the final 20% by bar order.

    A query ends at bar t. Its realized continuation starts at t+1. Subsequent
    tests may observe earlier outcomes, just as a real rolling search would.
    """
    a = closed(query_series, opts)
    n, h = int(opts['length']), int(opts['horizon'])
    interval = opts['interval']
    requested = int(opts.get('count', 20))
    samples = int(opts.get('samples', 40))
    hs = horizons(interval, h)
    split = max(n-1, int(.8*len(a)))
    stride = max(h, int(opts.get('stride', h)))
    last = len(a) - h - 1
    if split > last or samples < 1:
        raise ValueError('末尾 20% 的数据不足以留出完整观察期，请缩短窗口或等待回补')
    size = min(samples, (last-split)//stride+1)
    positions = np.linspace(split, last, size, dtype=int) if size > 1 else [last]
    # Comparing Top-1/5/10 never changes the requested primary sample count.
    groups = (1, 5, 10)
    rows = {length: {k: [] for k in (0, *groups)} for length in hs}
    years = {}
    groups_by_score = {(0,60): [], (60,75): [], (75,90): [], (90,100): []}
    points = []
    skipped = dict(gap=0, history=0, no_match=0)
    for t in positions:
        window = a[t-n+1:t+h+1]
        if not continuous(window, n+h, interval)[0]:
            skipped['gap'] += 1
            continue
        q = window[:n]
        asof = int(q[-1, 0])
        local = dict(opts, end=asof, count=max(10, requested))
        try:
            result = Search(q, history_series, local)
        except ValueError as exc:
            if '缺少完整' in str(exc) or '没有波动' in str(exc):
                skipped['gap'] += 1
                continue
            raise
        if not result.picks:
            skipped['no_match'] += 1
            continue
        baseline = _baseline(a[:t-n+1], q, n, h, hs, interval)
        if baseline is None:
            skipped['history'] += 1
            continue
        paths = result.paths()
        actual = 100 * (window[n:, 4]/q[-1, 4] - 1)
        for k in (0, *groups):
            if k > len(paths):
                continue
            take = paths[:k or requested]
            for obs in _observations(take, actual, hs, baseline):
                rows[obs['horizon']][k].append(obs)
                if k == 1 and obs['horizon'] == h:
                    # Bins compare the single displayed path and its own score.
                    score = _pct(result.picks[0][0])
                    bucket = next(pair for pair in groups_by_score if score < pair[1] or pair[1] == 100)
                    groups_by_score[bucket].append(obs)
                if k == 0 and obs['horizon'] == h:
                    year = datetime.fromtimestamp(asof/1000, tz=timezone.utc).year
                    years.setdefault(year, []).append(obs)
                    points.append(dict(time=asof, actual=_rounded(obs['actual']),
                                       predicted=_rounded(obs['predicted']), up_rate=_pct(obs['up_rate']),
                                       count=len(take)))
    # Block length covers overlapping inputs as well as adjacent outcomes.
    spacing = (last-split)/(size-1) if size > 1 else stride
    block = max(math.ceil(size**(1/3)), math.ceil((n+h)/spacing))
    metrics = []
    for length in hs:
        stats = _metric(rows[length][0], size, block)
        top = [dict(k=k, **_metric(rows[length][k], size, block)) for k in groups]
        metrics.append(dict(horizon=length, top=top, **stats))
    annual = [dict(year=yr, **_metric(items, len(items), block)) for yr, items in sorted(years.items())]
    warnings = ['固定参数、按时间留出末尾 20%，历史基准取查询市场此前所有完整窗口，'
                '同环境基准要求趋势相同且波动率在查询的 2/3 到 1.5 倍之间。']
    if not points:
        warnings.append('没有可评估的时点，请检查历史长度、缺口和筛选条件')
    elif len(points) < 30:
        warnings.append('可评估时点少于 30 个，结果仅供探索')
    if metrics[-1]['delta_ci'] is None:
        warnings.append('独立时间块不足，未报告 95% 置信区间')
    elif min(metrics[-1]['delta_ci'][0], (metrics[-1]['regime_ci'] or [0])[0]) <= 0:
        warnings.append('最长观察期尚无充分证据表明 Brier 评分同时优于两项基准')
    if any(skipped.values()):
        warnings.append('部分回放时点因行情缺口、历史不足或没有合格样本而跳过')
    by_score = [dict(low=low, high=high, **_metric(items, len(items), block))
                for (low, high), items in groups_by_score.items() if items]
    return dict(samples=len(points), attempts=size, split=int(a[split, 0]), by_score=by_score,
                first=points[0]['time'] if points else None, last=points[-1]['time'] if points else None,
                metrics=metrics, years=annual, points=points, skipped=skipped, warnings=warnings)
