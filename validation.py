"""Causal walk-forward diagnostics. No strategy fitting or trading assumptions."""
from __future__ import annotations

import math

import numpy as np

from engine import (DEFAULT_COUNT, MODES, Search, _context, _pct, _rounded,
                    beijing_time, closed, continuous, horizons)


_REGIMES = {1: '上涨', -1: '下跌', 0: '震荡'}
_UNCERTAINTY = ('n 为有效回放时点数，输入窗口和历史候选可能重叠，不能视为独立样本。'
                'Brier 差值按基准减模型计算，正值表示误差较小。95% 区间按时间分块配对重采样，'
                '同环境差值只用存在该基准的时点。')
MODE_BARS = 16_000
MODE_SAMPLES = 10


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
    differences = [r['baseline_brier']-r['brier'] for r in rows]
    out['delta'] = _rounded(np.mean(differences)) if differences else None
    out['delta_ci'] = _bootstrap(differences, block)
    paired = [r['regime_brier']-r['brier'] for r in rows if r['regime_brier'] is not None]
    out['regime_n'] = len(paired)
    out['regime_delta'] = _rounded(np.mean(paired)) if paired else None
    out['regime_ci'] = _bootstrap(paired, block)
    return out


def _schedule(a, opts):
    """Fix evaluation times before seeing which searches succeed."""
    n, h = int(opts['length']), int(opts['horizon'])
    samples = int(opts.get('samples', 40))
    split = max(n-1, int(.8*len(a)))
    stride = max(h, int(opts.get('stride', h)))
    last = len(a) - h - 1
    if split > last or samples < 1:
        raise ValueError('末尾 20% 的数据不足以留出完整观察期，请缩短窗口或等待回补')
    size = min(samples, (last-split)//stride+1)
    positions = np.linspace(split, last, size, dtype=int) if size > 1 else [last]
    # Block length covers overlapping inputs as well as adjacent outcomes.
    spacing = (last-split)/(size-1) if size > 1 else stride
    block = max(math.ceil(size**(1/3)), math.ceil((n+h)/spacing))
    return split, positions, block


def _trials(a, history, opts, positions, hs, skipped, missing):
    """Run one mode at a time, retaining only the score and small return paths."""
    n, h = int(opts['length']), int(opts['horizon'])
    interval = opts['interval']
    for t in positions:
        window = a[t-n+1:t+h+1]
        if not continuous(window, n+h, interval)[0]:
            skipped['gap'] += 1
            continue
        q = window[:n]
        asof = int(q[-1, 0])
        results = {}
        try:
            for mode in missing:
                result = Search(q, history, dict(opts, mode=mode, end=asof))
                if result.picks:
                    results[mode] = (result.picks[0][0], result.paths())
        except ValueError as exc:
            if '缺少完整' in str(exc) or '没有波动' in str(exc):
                skipped['gap'] += 1
                continue
            raise
        if len(results) != len(missing):
            for mode in missing:
                missing[mode] += int(mode not in results)
            skipped['no_match'] += 1
            continue
        baseline = _baseline(a[:t-n+1], q, n, h, hs, interval)
        if baseline is None:
            skipped['history'] += 1
            continue
        actual = 100 * (window[n:, 4]/q[-1, 4] - 1)
        yield asof, q, results, actual, baseline


def validate(query_series, history_series, opts):
    """Evaluate a frozen retrieval configuration on the final 20% by bar order.

    A query ends at bar t. Its realized continuation starts at t+1. Subsequent
    tests may observe earlier outcomes, just as a real rolling search would.
    """
    a = closed(query_series, opts)
    n, h = int(opts['length']), int(opts['horizon'])
    requested = int(opts.get('count', DEFAULT_COUNT))
    hs = horizons(opts['interval'], h)
    split, positions, block = _schedule(a, opts)
    size = len(positions)
    # Comparing Top-1/5/10 never changes the requested primary sample count.
    groups = (1, 5, 10)
    rows = {length: {k: [] for k in (0, *groups)} for length in hs}
    paired = {length: {k: [] for k in groups} for length in hs}
    years = {}
    groups_by_score = {(0,60): [], (60,75): [], (75,90): [], (90,100): []}
    regimes = {key: [] for key in _REGIMES}
    points = []
    skipped = dict(gap=0, history=0, no_match=0)
    mode = opts.get('mode', 'price')
    local = dict(opts, count=max(groups[-1], requested))
    for asof, q, results, actual, baseline in _trials(
            a, history_series, local, positions, hs, skipped, {mode: 0}):
        best, paths = results[mode]
        for k in (0, *groups):
            if k > len(paths):
                continue
            take = paths[:k or requested]
            for obs in _observations(take, actual, hs, baseline):
                rows[obs['horizon']][k].append(obs)
                if k and len(paths) >= groups[-1]:
                    paired[obs['horizon']][k].append(obs)
                if k == 1 and obs['horizon'] == h:
                    # Bins compare the single displayed path and its own score.
                    score = _pct(best)
                    bucket = next(pair for pair in groups_by_score if score < pair[1] or pair[1] == 100)
                    groups_by_score[bucket].append(obs)
                if k == 0 and obs['horizon'] == h:
                    trend = int(_context(q, n)[0][0])
                    regimes[trend].append(obs)
                    year = beijing_time(asof).year
                    years.setdefault(year, []).append(obs)
                    points.append(dict(time=asof, actual=_rounded(obs['actual']),
                                       predicted=_rounded(obs['predicted']), up_rate=_pct(obs['up_rate']),
                                       count=len(take)))
    metrics = []
    for length in hs:
        stats = _metric(rows[length][0], size, block)
        top = [dict(k=k, **_metric(rows[length][k], size, block)) for k in groups]
        # Often every time has ten picks. Reuse the same summaries and intervals.
        paired_top = [summary if len(paired[length][k]) == summary['n']
                      else dict(k=k, **_metric(paired[length][k], size, block))
                      for k, summary in zip(groups, top)]
        metrics.append(dict(horizon=length, top=top, paired_top=paired_top, **stats))
    annual = [dict(year=yr, **_metric(items, len(items), block)) for yr, items in sorted(years.items())]
    warnings = ['固定参数、按时间留出末尾 20%，历史基准取查询市场此前所有完整窗口，'
                '同环境基准要求趋势相同且波动率在查询的 2/3 到 1.5 倍之间。',
                _UNCERTAINTY,
                '配对 Top 1、5、10 仅比较候选至少 10 个的共同回放时点。'
                '趋势分组采用查询窗口和所选样本数，分数分组只看首名。']
    if not points:
        warnings.append('没有可评估的时点，请检查历史长度、缺口和筛选条件')
    elif len(points) < 30:
        warnings.append('可评估时点少于 30 个，结果仅供探索')
    if metrics[-1]['delta_ci'] is None:
        warnings.append('可用于分块重采样的时点不足，未报告 95% 区间')
    elif min(metrics[-1]['delta_ci'][0], (metrics[-1]['regime_ci'] or [0])[0]) <= 0:
        warnings.append('最长观察期尚无充分证据表明 Brier 评分同时优于两项基准')
    if any(skipped.values()):
        warnings.append('部分回放时点因行情缺口、历史不足或没有合格样本而跳过')
    by_score = [dict(low=low, high=high, **_metric(items, len(items), block))
                for (low, high), items in groups_by_score.items() if items]
    by_regime = [dict(label=_REGIMES[key], **_metric(items, size, block))
                 for key, items in regimes.items()]
    return dict(samples=len(points), attempts=size, split=int(a[split, 0]), by_score=by_score,
                by_regime=by_regime,
                first=points[0]['time'] if points else None, last=points[-1]['time'] if points else None,
                metrics=metrics, years=annual, points=points, skipped=skipped, warnings=warnings)


def compare_modes(query_series, history_series, opts, modes):
    """Opt-in, bounded comparison at exactly the same times and retrieval depth."""
    if (not isinstance(modes, (tuple, list)) or not 2 <= len(modes) <= len(MODES)
            or any(mode not in MODES for mode in modes) or len(set(modes)) != len(modes)):
        raise ValueError('请选择至少两种不同的有效模式')
    if opts.get('preview'):
        raise ValueError('模式对比仅支持已收盘 K 线')
    h = int(opts['horizon'])
    count = min(10, int(opts.get('count', DEFAULT_COUNT)))
    local = dict(opts, count=count, weights=None,
                 samples=min(MODE_SAMPLES, int(opts.get('samples', MODE_SAMPLES))))
    a = closed(query_series, local)[-MODE_BARS:]
    history = closed(history_series, local)[-MODE_BARS:]
    split, positions, block = _schedule(a, local)
    skipped = dict(gap=0, history=0, no_match=0)
    missing = dict.fromkeys(modes, 0)
    points = []
    rows = {mode: [] for mode in modes}
    for asof, _, results, actual, baseline in _trials(
            a, history, local, positions, [h], skipped, missing):
        depth = min(len(paths) for _, paths in results.values())
        for mode, (_, paths) in results.items():
            rows[mode].extend(_observations(paths[:depth], actual, [h], baseline))
        points.append(dict(time=asof, count=depth))
    depths = [p['count'] for p in points]
    warnings = ['小样本探索，使用内置权重和完全相同的回放时点。每个时点统一取各模式中最少的可用候选数。',
                _UNCERTAINTY]
    if not points:
        warnings.append('没有各模式均能评估的时点，无法比较。')
    if skipped['gap']:
        warnings.append('部分时点行情有缺口、异常或查询价格没有波动。')
    if skipped['history']:
        warnings.append('部分时点缺少完整的先前窗口，无法计算历史基准。')
    if skipped['no_match']:
        warnings.append('一个或多个模式没有合格候选，相关时点已从所有模式中剔除。')
    return dict(horizon=h, count=count, attempts=len(positions), samples=len(points),
                split=int(a[split, 0]), first=points[0]['time'] if points else None,
                last=points[-1]['time'] if points else None, points=points,
                min_count=min(depths, default=None), max_count=max(depths, default=None),
                rows=[dict(mode=mode, **_metric(items, len(positions), block))
                      for mode, items in rows.items()],
                skipped=skipped, missing_by_mode=missing, warnings=warnings)
