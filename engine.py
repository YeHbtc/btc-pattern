"""BTCUSDT similarity search. Inputs are time-sorted closed bars, UTC open milliseconds.

No prices from a candidate's forward path participate in its scoring or ranking.
Only the existence/continuity of that path is checked before retrieval.
"""
from __future__ import annotations

import hashlib
import math
import time
from collections import OrderedDict, defaultdict
from datetime import datetime, timedelta, timezone
from threading import Lock

import numpy as np
from scipy.ndimage import maximum_filter1d, minimum_filter1d
from scipy.signal import oaconvolve

try:
    from numba import njit
except ImportError:  # Small offline installations can use the same recurrence in Python.
    def njit(**_):
        return lambda f: f


PATTERNS = ('双顶', '双底', '头肩顶', '头肩底', '三角收敛', '箱体震荡', '突破回踩',
            '假突破', '插针收复', '急跌', '上涨回调', '放量突破', '波动收缩')
DEFAULT_COUNT = 10
DEFAULT_WEIGHTS = dict(price=35, elastic=20, candle=15, volume=15, volatility=10, change=5)
MODES = ('price', 'candle', 'volume', 'elastic', 'combined', 'vector')
_EPS = 1e-12
_CHUNK = 196608
_DTW_POINTS = 224
_SHORTLIST = 500
_REF_DRAWS = 10_000
_REF_SEED = 209675
_reference_cache = OrderedDict()
_reference_lock = Lock()


def _step(interval):
    units = {'m': 60_000, 'h': 3_600_000, 'd': 86_400_000, 'w': 604_800_000}
    if interval == '1M':
        return None
    return int(interval[:-1]) * units[interval[-1]]


def horizons(interval, maximum):
    """Report only true integer-bar durations; a month has no fixed hour count."""
    step = _step(interval)
    bars = {1, 3, 6, 12, 24, 48, maximum}
    if step is not None:
        bars.update(h * 3600000 // step for h in (6, 24, 72, 168) if h * 3600000 % step == 0)
    return sorted(b for b in bars if 0 < b <= maximum)


def _calendar(t):
    return t.astype('datetime64[ms]').astype('datetime64[M]')


def _close_exclusive(t, interval):
    step = _step(interval)
    if step:
        return t + step
    return (_calendar(np.asarray(t)) + 1).astype('datetime64[ms]').astype('int64')


def closed(series, opts):
    """Drop unclosed candles and dates beyond the inclusive as-of open time."""
    series = np.asarray(series)
    if not len(series):
        return series
    end = opts.get('end')
    if end is not None:
        series = series[:np.searchsorted(series[:, 0], end, side='right')]
    now = int(time.time() * 1000)
    if len(series) and _close_exclusive(series[-1, 0], opts['interval']) > now:
        limit = now - _step(opts['interval']) if opts['interval'] != '1M' else (
            _calendar(np.asarray(now)).astype('datetime64[ms]').astype('int64') - 1)
        series = series[:np.searchsorted(series[:, 0], limit, side='right')]
    return series


# A live preview supplies one reconstructed terminal observation per window.
# All prefix operations deliberately omit the original last observation.
def _sum(a, n, last=None):
    if last is not None:
        return _sum(a[:-1], n-1) + last if n > 1 else last
    z = np.empty(len(a) + 1, dtype=np.float64)
    z[0] = 0
    np.cumsum(a, dtype=np.float64, out=z[1:])
    return z[n:] - z[:-n]


def continuous(x, n, interval):
    """Mask all length-n windows, rejecting gaps across both inputs and outcomes."""
    if len(x) < n:
        return np.empty(0, bool)
    t = x[:, 0]
    step = _step(interval)
    gaps = np.diff(t) != step if step else t[1:] != _close_exclusive(t[:-1], interval)
    good = np.ones(len(x) - n + 1, bool)
    if n > 1 and gaps.any():
        good &= _sum(gaps, n - 1) == 0
    # Public ingestion validates OHLC. Also protect direct engine users from invalid rows.
    invalid = (~np.isfinite(t) | ~np.isfinite(x[:, 1:6]).all(axis=1) |
               (x[:, 3] <= 0) | (x[:, 4] <= 0) | (x[:, 1] <= 0) | (x[:, 5] < 0) |
               (x[:, 2] < np.maximum(x[:, 1], x[:, 4])) |
               (x[:, 3] > np.minimum(x[:, 1], x[:, 4])))
    if invalid.any():
        good &= _sum(invalid, n) == 0
    return good


def _interp(v, n):
    if len(v) == n:
        return v
    return np.interp(np.linspace(0, len(v) - 1, n), np.arange(len(v)), v)


def _emphasis(value, n):
    if isinstance(value, (list, tuple, np.ndarray)):
        if len(value) == 0:
            raise ValueError('时间权重不能为空')
        weights = np.asarray(value, dtype=float)
        if len(weights) == n:
            w = weights
        else:
            # Preserve isolated emphasis marks even when DTW compresses the path.
            if not np.isfinite(weights).all() or np.any(weights < 0):
                raise ValueError('时间权重必须非负')
            cdf = np.r_[0., np.cumsum(weights)]
            w = np.diff(np.interp(np.linspace(0, len(weights), n+1), np.arange(len(cdf)), cdf))
    else:
        t = np.linspace(0, 1, n)
        if value in ('recent', 'late', 'tail'):
            w = np.exp(2.5 * t)
        elif value in ('early', 'head'):
            w = np.exp(-2.5 * t)
        elif value in ('middle', 'center'):
            w = np.exp(-10 * (t - .5)**2)
        else:
            w = np.ones(n)
    if not np.all(np.isfinite(w)) or np.any(w < 0) or not w.sum():
        raise ValueError('时间权重必须非负且至少有一个大于零')
    return w / w.sum()


def _dot(x, kernel, last=None):
    if last is not None:
        return _dot(x[:-1], kernel[:-1]) + last * kernel[-1]
    if len(kernel) <= 384 or len(x) < len(kernel) + 2048:
        return np.correlate(x, kernel, 'valid')
    return oaconvolve(x, kernel[::-1], mode='valid')


def _mean(x, w, last=None):
    return _sum(x, len(w), last) / len(w) if w.min() == w.max() else _dot(x, w, last)


def _std(x, w, last=None):
    square = None if last is None else last * last
    return np.sqrt(np.maximum(_mean(x * x, w, square) - _mean(x, w, last)**2, 0))


def _corr(x, q, w, last=None):
    # The centered query kernel has zero sum. Shift the history to improve
    # precision when log-prices have a large common offset.
    if last is not None:
        last = last - x[0]
    x = x - x[0]
    v = q - (q * w).sum()
    std = _std(x, w, last)
    ref = math.sqrt(float((v * v * w).sum()))
    if ref < 1e-10:
        return np.where(std < 1e-8, 1., 0.)
    r = _dot(x, v * w, last) / np.maximum(std * ref, 1e-18)
    return np.where(std < 1e-10, 0., np.clip(r, -1., 1.))


def _extrema(x, n, last=None):
    if last is not None:
        if n == 1:
            return last, last
        lo, hi = _extrema(x[:-1], n-1)
        return np.minimum(lo, last), np.maximum(hi, last)
    sl = slice(n // 2, n // 2 + len(x) - n + 1)
    return minimum_filter1d(x, n)[sl], maximum_filter1d(x, n)[sl]


def _price(x, q, w, last=None):
    n = len(w)
    lw = w[1:] + w[:-1]
    lw /= lw.sum()
    log = np.log(x)
    ref = _interp(np.log(q), n)
    tail = None if last is None else np.log(last)
    delta = None if tail is None else tail - log[n-2:-1]
    r = _corr(log, ref, w, tail)
    dr = _corr(np.diff(log), np.diff(ref), lw, delta)
    low, high = _extrema(log, n, tail)
    end = log[n-1:] if tail is None else tail
    span = np.maximum(high - low, _EPS)
    span_q = max(np.ptp(ref), _EPS)
    # Shape, standardized Euclidean proximity, return correlation, and
    # endpoint offsets from extrema. sqrt(2-2r) is weighted z-score RMSE.
    extremes = 1 - .5 * (np.abs((end - low) / span - (ref[-1] - ref.min()) / span_q)
                        + np.abs((log[:len(low)] - low) / span - (ref[0] - ref.min()) / span_q))
    # Similar paths with very different return scales are less alike in price mode.
    v = _vol(x, n, last)
    v_ref = np.std(np.diff(ref))
    volatility = np.minimum(v + _EPS, v_ref + _EPS) / np.maximum(v + _EPS, v_ref + _EPS)
    return (.42 * (.5 + .5 * r) + .2 * (1 - np.sqrt((1 - r) / 2))
            + .18 * (.5 + .5 * dr) + .1 * extremes + .1 * volatility)


def _candle_features(x):
    o, h, l, c = x[:, 1:5].T
    tr = h - l
    tr[1:] = np.maximum(h[1:], c[:-1]) - np.minimum(l[1:], c[:-1])
    return tr, (c - o, h - np.maximum(o, c), np.minimum(o, c) - l, np.sign(c - o))


def _candles(x, q, w, last=None):
    tr, features = _candle_features(x)
    trq, query = _candle_features(q)
    n = len(w)
    last_tr = None
    if last is not None:
        prev = x[n-2:-1, 4]
        last_tr = np.maximum(last[:, 2], prev) - np.minimum(last[:, 3], prev)
        _, final = _candle_features(last)
    # Do not import a gap from before the very first candidate candle.
    atr = np.maximum((_sum(tr, n, last_tr) - tr[:len(x)-n+1] + x[:len(x)-n+1, 2] -
                      x[:len(x)-n+1, 3]) / n, _EPS)
    atrq = max(trq.mean(), _EPS)
    cost = 0.
    for j, (v, u) in enumerate(zip(features, query)):
        scale = atr if j != 3 else 2.
        ref = _interp(u / (atrq if j != 3 else 2.), n)
        end = None if last is None else final[j]
        square = None if end is None else end * end
        mse = (_mean(v * v, w, square) / scale**2 + np.sum(w * ref**2)
               - 2 * _dot(v, w * ref, end) / scale)
        cost += (1 if j == 0 else .5) * np.maximum(mse, 0)
    # Range overlap is a pair feature: the candle before this window never enters.
    def overlap(a, b):
        ah, al, bh, bl = a[:, 2], a[:, 3], b[:, 2], b[:, 3]
        shared = np.maximum(0., np.minimum(ah, bh) - np.maximum(al, bl))
        return shared / np.maximum(_EPS, np.maximum(ah, bh) - np.minimum(al, bl))
    pair_w = w[:-1] + w[1:]
    pair_w /= pair_w.sum()
    v, u = overlap(x[1:], x[:-1]), _interp(overlap(q[1:], q[:-1]), n-1)
    end = None if last is None else overlap(last, x[n-2:-1])
    square = None if end is None else end * end
    mse = _mean(v*v, pair_w, square) + np.sum(pair_w * u*u) - 2*_dot(v, pair_w*u, end)
    return np.exp(-np.sqrt(cost + .5*np.maximum(0., mse)))


def _flow(x):
    vol = x[:, 5]
    taker = np.divide(x[:, 8], vol, out=np.full(len(vol), .5), where=vol > 0)
    return (np.log1p(vol), np.log1p(np.maximum(np.nan_to_num(x[:, 7]), 0)),
            np.clip(np.nan_to_num(taker, nan=.5), 0, 1))


def _volume(x, q, w, last=None):
    total = 0.
    ends = _flow(last) if last is not None else (None,)*3
    for v, u, end, weight in zip(_flow(x), _flow(q), ends, (.55, .2, .25)):
        total += weight * (.5 + .5 * _corr(v, _interp(u, len(w)), w, end))
    return total


def _vector(x, q, w, last=None):
    """Experimental exact cosine over a fixed handcrafted multiscale embedding."""
    n = len(w)
    ix = np.unique(np.rint(np.linspace(0, n - 1, min(n, 16))).astype(int))
    # Pool each neighborhood's weight into its representative time sample.
    edges = np.r_[0, (ix[:-1] + ix[1:])//2 + 1]
    weights = np.add.reduceat(w, edges)
    dot = sq = sq_q = 0.
    def features(bars):
        return (np.log(bars[:, 4]), np.log1p(bars[:, 5]), (bars[:, 4]-bars[:, 1])/bars[:, 1])
    ends = features(last) if last is not None else (None,)*3
    for j, (a, b, end) in enumerate(zip(features(x), features(q), ends)):
        u = _interp(b, n)
        norm = np.maximum(_std(a, np.full(n, 1 / n), end), 1e-9)
        mean = _sum(a, n, end) / n
        y = (u - u.mean()) / max(u.std(), 1e-9)
        for k, weight in zip(ix, weights * (3 if j == 0 else 1)):
            sample = end if k == n-1 and end is not None else a[k:k+len(mean)]
            z = (sample - mean) / norm
            dot += z * y[k] * weight
            sq += z * z * weight
            sq_q += y[k]**2 * weight
    return .5 + .5 * np.clip(dot / np.sqrt(np.maximum(sq * sq_q, _EPS)), -1., 1.)


@njit(cache=True, nogil=True)
def _dtw(q, x, weight):
    """Sakoe-Chiba band around the length-adjusted diagonal (±10%)."""
    m, n = len(q), len(x)
    radius = max(1, int(.1 * n))
    prev = np.full(n+1, np.inf)
    curr = np.full(n+1, np.inf)
    prev[0] = 0.
    for i in range(m):
        center = int(round(i * (n-1) / (m-1)))
        start, stop = max(0, center - radius), min(n, center + radius + 1)
        curr[:] = np.inf
        for j in range(start, stop):
            curr[j+1] = ((q[i] - x[j])**2 * weight[i] +
                         min(prev[j], curr[j], prev[j+1]))
        if stop < n:
            curr[stop+1] = np.inf
        prev, curr = curr, prev
    return math.exp(-math.sqrt(prev[n] * m / max(m, n)))


def _zpath(x, n):
    y = _interp(np.log(x), n)
    return (y - y.mean()) / max(y.std(), _EPS)


def _elastic(q, x, emphasis):
    factor = min(1., _DTW_POINTS / max(len(q), len(x)))
    a = _zpath(q, max(2, round(factor * len(q))))
    b = _zpath(x, max(2, round(factor * len(x))))
    return _dtw(a, b, _emphasis(emphasis, len(a)))


def _vol(x, n, last=None):
    log = np.log(x)
    r = np.diff(log)
    delta = None if last is None else np.log(last) - log[n-2:-1]
    square = None if delta is None else delta*delta
    return np.sqrt(np.maximum(_sum(r*r, n-1, square)/(n-1) - (_sum(r, n-1, delta)/(n-1))**2, 0))


def _col(last, j):
    return None if last is None else last[:, j]


def _context(x, n, last=None):
    p, v = x[:, 4], x[:, 5]
    end = p[n-1:] if last is None else last[:, 4]
    r = np.log(end / p[:len(p)-n+1])
    vol = _vol(p, n, _col(last, 4))
    scale = np.maximum(vol * np.sqrt(n - 1), 1e-9)
    trend = np.where(r > .6 * scale, 1, np.where(r < -.6 * scale, -1, 0))
    half = n // 2
    ratio = (_sum(v[n-half:], half, _col(last, 5)) + _EPS) / (_sum(v, n-half)[:-half] + _EPS) * (n-half)/half
    return trend, vol, ratio


def _pattern_mask(x, n, last=None):
    """Causal rule-based tags from seven segments and the final breakout area."""
    close = x[:, 4]
    size = len(x) - n + 1
    ix = np.rint(np.linspace(0, n-1, 7)).astype(int)
    a, b, c, d, e, f, g = [close[i:i+size] for i in ix]
    tail = x[n-1:] if last is None else last
    g = tail[:, 4]
    lo, hi = _extrema(close, n, _col(last, 4))
    span = np.maximum(hi - lo, _EPS)
    early = max(2, n // 3)
    low, high = _extrema(close, early)
    end_lo, end_hi = _extrema(close[n-early:], early, _col(last, 4))
    shrink = (end_hi - end_lo) < .6 * (high[:size] - low[:size])
    base = max(3, int(.7 * n))
    floor, ceiling = _extrema(close, base)
    floor, ceiling = floor[:size], ceiling[:size]
    recent_low, recent_high = _extrema(close[base:], n - base, _col(last, 4))
    v = x[:, 5]
    breakout = (g > ceiling + .05 * span) & (tail[:, 5] > 1.5 * _sum(v, n-1)[:-1] / (n-1))
    wick = np.minimum(tail[:, 1], g) - tail[:, 3]
    return (
        (np.abs(b-f) < .16*span) & (np.minimum(b, f) - np.maximum.reduce([a, d, g]) > .28*span),
        (np.abs(b-f) < .16*span) & (np.minimum.reduce([a, d, g]) - np.maximum(b, f) > .28*span),
        (d > np.maximum(b, f) + .18*span) & (np.abs(b-f) < .22*span) &
        (np.minimum(b, f) > np.maximum.reduce([a, c, e, g]) + .13*span),
        (d < np.minimum(b, f) - .18*span) & (np.abs(b-f) < .22*span) &
        (np.maximum(b, f) < np.minimum.reduce([a, c, e, g]) - .13*span),
        shrink & (end_hi < high[:size]) & (end_lo > low[:size]),
        (np.abs(g-a) < .22*span) & (np.abs(b-f) > .35*span),
        (recent_high > ceiling + .2*span) & (np.abs(g-ceiling) < .12*span),
        ((recent_high > ceiling + .14*span) & (g < ceiling - .12*span)) |
        ((recent_low < floor - .14*span) & (g > floor + .12*span)),
        (wick > .6 * (tail[:, 2] - tail[:, 3])) & (wick > .2*span),
        (g < f - .45*span) & (g < a - .5*span),
        (hi-a > .7*span) & (g-a > .32*span) & (hi-g > .18*span),
        breakout, shrink,
    )


def pattern(x):
    tags = [label for label, mask in zip(PATTERNS, _pattern_mask(x, len(x))) if mask[0]]
    return dict(name=tags[0] if tags else '未分类', tags=tags, method='规则标签')


def _filter(x, q, n, good, filters, interval, last=None):
    if not filters:
        return
    idx = len(good)
    tail = x[n-1:] if last is None else last
    if filters.get('from') is not None:
        good &= x[:idx, 0] >= filters['from']
    if filters.get('to') is not None:
        good &= x[n-1:, 0] <= filters['to']
    if filters.get('pattern') in PATTERNS:
        good &= _pattern_mask(x, n, last)[PATTERNS.index(filters['pattern'])]
    if filters.get('position'):
        lo = _extrema(x[:, 3], n, _col(last, 3))[0]
        hi = _extrema(x[:, 2], n, _col(last, 2))[1]
        pos = (tail[:, 4] - lo) / np.maximum(hi - lo, _EPS)
        zone = np.where(pos < 1/3, -1, np.where(pos > 2/3, 1, 0))
        good &= zone == {'low': -1, 'middle': 0, 'high': 1}[filters['position']]
    if filters.get('ma'):
        p = x[:, 4]
        fast, slow = min(5, n // 2), min(20, n)
        f = _sum(p[n-fast:], fast, _col(last, 4)) / fast
        s = _sum(p[n-slow:], slow, _col(last, 4)) / slow
        bull, bear = (tail[:, 4] > f) & (f > s), (tail[:, 4] < f) & (f < s)
        good &= {'bull': bull, 'bear': bear, 'mixed': ~(bull | bear)}[filters['ma']]
    if filters.get('trend') or filters.get('volume') or filters.get('volatility') or filters.get('regime'):
        t, v, f = _context(x, n, last)
        qt, qv, qf = _context(q, len(q))
        if filters.get('trend') in ('up', 'down', 'flat'):
            good &= t == {'up':1, 'down':-1, 'flat':0}[filters['trend']]
        if filters.get('trend') == 'same' or filters.get('regime') == 'same':
            good &= t == qt
        ratio = (v + _EPS) / (qv + _EPS)
        if filters.get('volatility') == 'high':
            good &= ratio > 1.5
        if filters.get('volatility') == 'low':
            good &= ratio < 2/3
        if filters.get('volatility') in ('medium', 'same') or filters.get('regime') == 'same':
            good &= (ratio >= 2/3) & (ratio <= 1.5)
        if filters.get('volume') == 'high':
            good &= f >= 1.2
        if filters.get('volume') == 'low':
            good &= f <= 1/1.2
        if filters.get('volume') == 'same':
            good &= np.abs(np.log((f + _EPS)/(qf + _EPS))) <= np.log(1.5)
    for key, plus, minus in [('funding','positive','negative'), ('basis','positive','negative'), ('oi','up','down')]:
        option = filters.get(key)
        if option not in (plus, minus):
            continue
        if key == 'funding':
            value = tail[:, 10]
        elif key == 'basis':
            value = tail[:, 12] - tail[:, 13]
        else:
            value = tail[:, 11] - x[:idx, 11]
        good &= np.isfinite(value) & ((value > 0) if option == plus else (value < 0))


def _weights(opts):
    mode = opts.get('mode', 'price')
    if mode not in MODES:
        raise ValueError('不支持的检索模式')
    if mode != 'combined':
        return {mode: 1.}
    requested = opts.get('weights') or DEFAULT_WEIGHTS
    parts = {k: float(requested.get(k, 0)) for k in DEFAULT_WEIGHTS}
    if not all(math.isfinite(v) and v >= 0 for v in parts.values()) or not sum(parts.values()):
        raise ValueError('组合权重必须非负且至少有一项大于零')
    return {k: v / sum(parts.values()) for k, v in parts.items() if v > 0}


def _peer_price(peer, times):
    """Exact timestamp join. Never forward/back-fill a missing peer candle."""
    if not len(peer):
        return np.full(len(times), np.nan)
    ix = np.searchsorted(peer[:, 0], times)
    ix = np.minimum(ix, len(peer)-1)
    return np.where((peer[ix, 0] == times) & (peer[ix, 4] > 0), peer[ix, 4], np.nan)


def _parts(x, q, n, emphasis, keys, peer=None, peerq=None, last=None):
    w = _emphasis(emphasis, n)
    result = {}
    p, ref = x[:, 4], q[:, 4]
    if 'price' in keys:
        result['price'] = _price(p, ref, w, _col(last, 4))
        if peer is not None:
            result['price'] = .5 * (result['price'] + _price(peer, peerq, w))
    if 'candle' in keys:
        result['candle'] = _candles(x, q, w, last)
    if 'volume' in keys:
        path_score = result['price'] if 'price' in result and peer is None else _price(p, ref, w, _col(last, 4))
        result['volume'] = .65 * _volume(x, q, w, last) + .35 * path_score
    if 'vector' in keys:
        result['vector'] = _vector(x, q, w, last)
    if 'volatility' in keys or 'change' in keys:
        v, vq = _vol(p, n, _col(last, 4)), np.std(np.diff(np.log(ref)))
        result['volatility'] = np.exp(-np.abs(np.log((v+_EPS)/(vq+_EPS))))
        end = p[n-1:] if last is None else last[:, 4]
        delta = np.log(end / p[:len(p)-n+1]) - math.log(ref[-1] / ref[0])
        result['change'] = np.exp(-np.abs(delta) / max(.0001, vq * np.sqrt(len(q))))
    return result


def _shortlist(scores, limit):
    """Best limit windows across lengths; stable ordering on ties."""
    rows = []
    for n, values in scores.items():
        if len(values) > limit:
            ix = np.argpartition(values, -limit)[-limit:]
        else:
            ix = np.arange(len(values))
        rows.extend((float(values[i]), int(i), n) for i in ix if values[i] >= 0)
    return sorted(rows, reverse=True)[:limit]


def _suppress(scores, i, n, h):
    # Windows are closed at index start+length+h-1. Adjacent windows are legal.
    for length, values in scores.items():
        values[max(0, i-length-h+1):i+n+h] = -1


def _choice(scores):
    best = (-1., 0, 0)
    for n, values in scores.items():
        if len(values):
            i = int(np.argmax(values))
            best = max(best, (float(values[i]), i, n))
    return best


def _scored(history, q, n, h, opts, weights, peerq, partial=None):
    """Rolling first pass in bounded chunks. Also used for exact non-DTW modes."""
    step = opts['interval']
    scores = np.full(max(0, len(history)-n-h+1), -1., dtype=np.float32)
    elastic = weights.get('elastic', 0)
    keys = set(weights)
    if elastic:
        keys.add('price')
    chunk = _CHUNK if partial is None else min(_CHUNK, 32768)
    for start in range(0, len(scores), chunk):
        seg = history[start:start + chunk+n+h-1]
        good = continuous(seg, n+h, step)
        if not good.any():
            continue
        x = seg[:-h]
        if not good.all():
            bad = (~np.isfinite(x[:, 1:6]).all(axis=1) | (x[:, 4] <= 0) |
                   (x[:, 1] <= 0) | (x[:, 5] < 0))
            if bad.any():
                # Suppress invalid windows via the mask, replace bad numerical
                # values only in the shared convolution buffer to protect neighbors.
                x = x.copy()
                x[bad, 1:9] = q[0, 1:9]
        last = None
        if partial is not None:
            last = partial[start+n-1:start+n-1+len(good)]
            missing = ~np.isfinite(last[:, 0])
            if missing.any():
                good &= ~missing
                last = last.copy()
                last[missing] = q[-1, :last.shape[1]]
        _filter(x, q, n, good, opts.get('filters') or {}, step, last)
        peer = None
        if peerq is not None:
            peer = _peer_price(opts['peer'], x[:, 0])
            missing = ~np.isfinite(peer)
            if missing.any():
                good &= _sum(missing, n) == 0
                peer[missing] = peerq[0]
        if not good.any():
            continue
        if keys & {'price', 'vector', 'volume'}:
            changed = None if last is None else last[:, 4] != x[n-2:-1, 4]
            good &= _sum(np.diff(x[:, 4]) != 0, n-1, changed) > 0
        parts = _parts(x, q, n, opts.get('emphasis'), keys, peer, peerq, last)
        # In the screen, price similarity is a conservative computational proxy
        # for elastic alignment. Only survivors incur dynamic programming.
        score = sum(w * parts['price' if k == 'elastic' else k] for k, w in weights.items())
        good &= np.isfinite(score)
        scores[start:start+len(good)] = np.where(good, np.clip(score, 0., 1.), -1.)
    return scores


class Search:
    """An as-of search. Picks are (score, start index, historical length)."""
    def __init__(self, query_series, history_series, opts, partial=None):
        self.opts = opts
        n = self.n = int(opts['length'])
        h = self.h = int(opts['horizon'])
        count = int(opts.get('count', DEFAULT_COUNT))
        threshold = float(opts.get('min_score', 0)) / 100
        if n < 6 or h < 1 or count < 1 or not 0 <= threshold <= 1:
            raise ValueError('窗口至少 6 根，观察期和样本数须为正，相似度范围为 0 到 100')
        weights = self.weights = _weights(opts)
        self.partial = partial
        if partial is not None and (opts.get('end') is not None or opts.get('peer') is not None):
            raise ValueError('盘中预览仅支持当前现货窗口')
        q = self.q = (closed(query_series, opts) if partial is None else query_series)[-n:]
        if len(q) != n:
            raise ValueError('所选日期前没有足够的已收盘 K 线')
        if not continuous(q, n, opts['interval'])[0]:
            raise ValueError('查询窗口有缺口或异常 K 线，无法计算')
        if np.ptp(q[:, 4]) == 0 and set(weights) & {'price', 'elastic', 'vector', 'volume'}:
            raise ValueError('查询价格没有波动，无法比较走势')
        self.peerq = None
        if opts.get('peer') is not None:
            if 'price' not in weights:
                raise ValueError('双市场同步匹配需要价格分量')
            self.peerq = _peer_price(opts['peer'], q[:, 0])
            if not np.isfinite(self.peerq).all():
                raise ValueError('另一市场缺少完整的同期查询窗口')
        # Half-open bound uses the query START; neither target market nor
        # different elastic lengths can leak observations across this cut.
        self.a = history_series[:np.searchsorted(history_series[:, 0], q[0, 0])]
        elastic = weights.get('elastic', 0)
        sizes = [n] if not elastic else sorted({max(4, round(n*k)) for k in (.75, 1., 1.25)})
        scores = {m: _scored(self.a, q, m, h, opts, weights, self.peerq, partial) for m in sizes}
        self.candidates = sum(int(np.count_nonzero(x >= 0)) for x in scores.values())
        self.excluded = sum(len(x) for x in scores.values()) - self.candidates
        self.picks = []
        self.reranked = 0
        self.candidate_percentile = None
        if not self.candidates:
            return
        # Midrank percentile of the best first-pass score, useful only as a
        # relative description within this candidate universe.
        screen_best, _, _ = _choice(scores)
        ties = sum(int(np.count_nonzero(x == screen_best)) for x in scores.values())
        self.candidate_percentile = round(100 * (1 - .5 * ties / self.candidates), 4)
        if not elastic:
            for _ in range(count):
                candidate = _choice(scores)
                score, i, m = candidate
                if score < threshold:
                    break
                self.picks.append(candidate)
                _suppress(scores, i, m, h)
            return
        # Expand with separated high-scoring windows when a dense cluster of
        # similar neighbors occupies the initial top 500. Never duplicate paths.
        refined = []
        trial = _shortlist(scores, _SHORTLIST)
        while trial:
            for score, i, m in trial:
                scores[m][i] = -1.
                x = self.window(i, m)[:, 4]
                ref = _price(x, q[:, 4], _emphasis(opts.get('emphasis'), m))[0]
                if self.peerq is not None:
                    other = _peer_price(opts['peer'], self.a[i:i+m, 0])
                    ref = .5 * (ref + _price(other, self.peerq, _emphasis(opts.get('emphasis'), m))[0])
                alignment = _elastic(q[:, 4], x, opts.get('emphasis'))
                final = float(np.clip(score + elastic * (alignment - ref), 0, 1))
                refined.append((final, i, m))
            self.reranked += len(trial)
            self.picks = []
            for final, i, m in sorted(refined, reverse=True):
                if final < threshold or len(self.picks) == count:
                    break
                if all(i+m+h <= j or j+length+h <= i for _, j, length in self.picks):
                    self.picks.append((final, i, m))
            if len(self.picks) == count or self.reranked >= 2 * _SHORTLIST:
                break
            for _, i, m in self.picks:
                _suppress(scores, i, m, h)
            trial = []
            # The expansion cap bounds work even with impossible min_score.
            for _ in range(min(count * 3, 2*_SHORTLIST - self.reranked)):
                candidate = _choice(scores)
                score, i, m = candidate
                if score < 0:
                    break
                trial.append(candidate)
                _suppress(scores, i, m, h)

    def window(self, i, m):
        x = self.a[i:i+m]
        if self.partial is not None:
            x = x.copy()
            x[-1, :self.partial.shape[1]] = self.partial[i+m-1]
        return x

    def paths(self):
        """Subsequent closed bars relative to the observed endpoint, in percent."""
        end = self.a if self.partial is None else self.partial
        return np.asarray([100 * (self.a[i+m:i+m+self.h, 4] / end[i+m-1, 4] - 1)
                           for _, i, m in self.picks]).reshape(len(self.picks), self.h)


def _rounded(v):
    return round(float(v), 6)


def _pct(score):
    return round(float(score)*100, 3)


def _returns(returns):
    a = np.asarray(returns)
    n, up, down = len(a), int((a > 0).sum()), int((a < 0).sum())
    lo, med, hi = map(_rounded, np.percentile(a, [10, 50, 90]))
    return dict(count=n, up=up, down=down, up_rate=_pct(up / n), median=med, mean=_rounded(a.mean()),
                p10=lo, p90=hi)


def _draw_reference_indices(starts, span, size, seed, draws):
    """Uniform legal groups of fixed-length input + outcome windows.

    prev[i] counts starts that can precede window i. If W(k,j) is the
    number of k-groups among the first j starts, then the mass ending at
    i is W(k-1,prev[i]). Sample the last member by its cumulative mass
    and recurse into its legal prefix. No rejection bias near capacity.
    """
    if not 0 < size <= len(starts):
        return None
    rng = np.random.default_rng(seed)
    prev = np.searchsorted(starts, starts-span, side='right')
    bounds = np.full(draws, len(starts), dtype=np.intp)
    chosen = np.empty((draws, size), dtype=np.intp)
    # Recompute prefix counts instead of retaining a size x history table.
    # Only vectors linear in the history and the small drawn groups survive.
    for k in range(size, 0, -1):
        ways = np.arange(len(starts)+1, dtype=np.float64)
        for _ in range(1, k):
            np.cumsum(ways[prev], out=ways[1:])
        if not ways[-1]:
            return None
        targets = rng.random(draws)*ways[bounds]
        indices = np.searchsorted(ways, targets, side='right')-1
        chosen[:, k-1] = indices
        bounds = prev[indices]
    return chosen


def _random_reference(s, starts, returns, observed):
    size = len(observed)
    if not size or not len(starts) or size*(s.n+s.h) > len(s.a):
        return None
    # Cache only the null distribution. A new ranking of the same size can
    # reuse the draws but must compare against its own unrounded observations.
    # Fingerprint the actual eligible positions and returns, so historical
    # corrections invalidate a hit even if the row count and cutoff are fixed.
    digest = hashlib.sha256(starts)
    digest.update(returns)
    key = (s.opts['interval'], s.n, s.h, size, int(s.q[0, 0]), int(s.q[-1, 0]),
           len(starts), digest.digest(), _REF_SEED, _REF_DRAWS)
    with _reference_lock:
        if key not in _reference_cache:
            picks = _draw_reference_indices(starts, s.n+s.h, size, _REF_SEED, _REF_DRAWS)
            distribution = None
            if picks is not None:
                values = returns[picks]
                counts = np.count_nonzero(values > 0, axis=1)
                distribution = counts, np.median(values, axis=1, overwrite_input=True)
            _reference_cache[key] = distribution
            if len(_reference_cache) > 12:
                _reference_cache.popitem(last=False)
        _reference_cache.move_to_end(key)
        distribution = _reference_cache[key]
    if distribution is None:
        return None
    counts, medians = distribution
    return dict(draws=_REF_DRAWS, size=size, seed=_REF_SEED,
                up_tail=_pct(np.mean(counts >= np.count_nonzero(observed > 0))),
                median_tail=_pct(np.mean(medians >= np.median(observed))))


def _references(s, observed):
    """Closed-bar references at the terminal horizon, using the fixed query
    length even when elastic search chose a different historical length."""
    a, q, n, h = s.a, s.q, s.n, s.h
    starts = np.flatnonzero(continuous(a, n+h, s.opts['interval']))
    if not len(starts):
        return dict(history=dict(count=0, up_rate=None, median=None, mean=None),
                    regime=None, random=None)
    # Match validation._baseline's trend and volatility definitions. Keep
    # invalid prices out of cumulative sums even outside eligible windows.
    history = a[:-h]
    bad = ~np.isfinite(history[:, 4]) | (history[:, 4] <= 0)
    if bad.any():
        history = history.copy()
        history[bad, 4] = 1.
    trend, vol, _ = _context(history, n)
    qt, qv, _ = _context(q, n)
    same = ((trend[starts] == qt) & (vol[starts] >= qv*(2/3)) & (vol[starts] <= qv*1.5))
    del history, bad, trend, vol
    anchors = starts+n-1
    returns = 100*(a[anchors+h, 4]/a[anchors, 4]-1)

    def describe(values):
        return dict(count=len(values), up_rate=_pct(np.mean(values > 0)),
                    median=_rounded(np.median(values)), mean=_rounded(np.mean(values)))

    return dict(history=describe(returns), regime=describe(returns[same]) if same.any() else None,
                random=_random_reference(s, starts, returns, observed))


def _excursions(base, f):
    # Highs/lows for MFE/MAE, close-only peak-to-trough for max drawdown.
    closes = np.r_[base, f[:, 4]]
    return dict(ret=_rounded(100*(closes[-1]/base-1)),
                mfe=_rounded(100*max(0., np.max(f[:, 2])/base-1)),
                mae=_rounded(100*min(0., np.min(f[:, 3])/base-1)),
                drawdown=_rounded(100*np.min(closes / np.maximum.accumulate(closes) - 1)))


def _bars(a):
    return a[:, :6].tolist()


def _regime(x, q):
    t, vol, flow = _context(x, len(x))
    base = _vol(q[:, 4], len(q))[0]
    return dict(trend=('下跌', '震荡', '上涨')[int(t[0])+1],
                volatility=_rounded(vol[0] * 100),
                volatility_ratio=_rounded((vol[0]+_EPS)/(base+_EPS)),
                volume_ratio=_rounded(flow[0]))


def _explain(x, q, parts, regime, active):
    inc, incq = [100*(a[-1, 4] / a[0, 4] - 1) for a in (x, q)]
    names = dict(price='价格路径', candle='实体与影线', volume='价格、成交量与买盘', volatility='波动率',
                 change='区间涨跌', elastic='弹性时间对齐', vector='多尺度向量')
    top = max(active, key=lambda key: parts[key])
    notes = [f'{names[top]}相似度 {parts[top]:.1f} 分',
             f'区间涨跌 {inc:+.2f}%，查询段 {incq:+.2f}%',
             f'每根收益波动为查询段的 {regime["volatility_ratio"]:.2f} 倍']
    if 'elastic' in active:
        notes.append(f'按时间对齐历史 {len(x)} 根与查询 {len(q)} 根')
    if len(active) > 1:
        weakest = min(active, key=lambda key: parts[key])
        notes.append(f'差异较大的维度为{names[weakest]}（{parts[weakest]:.1f} 分）')
    return notes


def _detail(s, row):
    score, i, n = row
    x, q = s.window(i, n), s.q
    f = s.a[i+n:i+n+s.h]
    keys = set(DEFAULT_WEIGHTS) | set(s.weights)
    peer = _peer_price(s.opts['peer'], x[:, 0]) if s.peerq is not None else None
    measures = _parts(x, q, n, s.opts.get('emphasis'), keys, peer, s.peerq)
    parts = {k: _pct(v[0]) for k, v in measures.items()}
    if 'elastic' in s.weights:
        parts['elastic'] = _pct(_elastic(q[:, 4], x[:, 4], s.opts.get('emphasis')))
    regime = _regime(x, q)
    return dict(start=int(x[0, 0]), end=int(x[-1, 0]), length=n, score=_pct(score),
                parts=parts, bars=_bars(x), future=_bars(f), pattern=pattern(x), regime=regime,
                notes=_explain(x, q, parts, regime, s.weights), **_excursions(x[-1, 4], f))


BEIJING = timezone(timedelta(hours=8))


def beijing_time(open_ms):
    """Calendar labels only. Candle boundaries and API timestamps stay unchanged."""
    return datetime.fromtimestamp(open_ms / 1000, tz=BEIJING)


def _heatmap(matches):
    grouped = defaultdict(list)
    for item in matches:
        dt = beijing_time(item['end'])
        grouped[dt.year, dt.month].append(item)
    rows = []
    for (year, month), group in sorted(grouped.items()):
        stats = _returns([m['ret'] for m in group])
        rows.append(dict(year=year, month=month, best_start=group[0]['start'], best_end=group[0]['end'],
                         score=group[0]['score'], **stats))
    return rows


def match(query_series, history_series, opts, *, partial=None):
    s = Search(query_series, history_series, opts, partial)
    matches = [_detail(s, pick) for pick in s.picks]
    paths = s.paths()
    hs = horizons(opts['interval'], s.h)
    stats = [dict(horizon=h, **_returns(paths[:, h-1])) for h in hs] if matches else []
    warnings = []
    if not matches:
        warnings.append('没有达到门槛且包含完整后续路径的样本，可检查数据范围或筛选条件')
    elif len(matches) < 10:
        warnings.append('可用样本少于 10 个，上涨比例与分位数不稳定')
    if 'elastic' in s.weights:
        warnings.append(f'弹性模式先按价格等特征筛选，再对 {s.reranked} 段做 DTW，可能漏掉初筛靠后的形态')
        if s.n * 1.25 > _DTW_POINTS:
            warnings.append(f'为限制计算量，DTW 对长路径等比例重采样至最多 {_DTW_POINTS} 点')
    if 'vector' in s.weights:
        warnings.append('实验模式使用多尺度手工特征的余弦相似度，未经预测能力验证')
    if s.peerq is not None:
        warnings.append('价格分量为两个市场的同步相似度均值，筛掉同期行情缺失的窗口')
    if opts.get('filters') and any((opts['filters'] or {}).get(k) in ('up','down','positive','negative')
                                   for k in ('funding', 'oi', 'basis')):
        warnings.append('缺失合约辅助数据的窗口不参与相应筛选')
    quality = dict(label=('无可用样本' if not matches else '样本较少' if len(matches) < 10 else '可供对照'),
                   score=s.candidate_percentile, warnings=warnings,
                   coverage=_pct(len(matches) / int(opts.get('count', DEFAULT_COUNT))))
    result = dict(query=_bars(s.q), query_end=int(s.q[-1, 0]), matches=matches,
                stats=stats, heatmap=_heatmap(matches), candidates=s.candidates, excluded=s.excluded,
                pattern=pattern(s.q), regime=_regime(s.q, s.q), effective_count=len(matches),
                quality=quality, warnings=warnings, weights=s.weights,
                engine=opts.get('mode', 'price'), reranked=s.reranked)
    if partial is None:
        result['references'] = _references(s, paths[:, -1])
    return result


def scan(query_series, history_series, opts):
    """Compact board entry ranked by similarity; calibration is strictly causal."""
    try:
        s = Search(query_series, history_series, opts)
    except ValueError:
        return None
    if not s.picks:
        return None
    score, i, n = s.picks[0]
    x = s.a[i:i+n]
    outcomes = s.paths()[:, -1]
    stats = _returns(outcomes)
    previous = []
    bound = int(s.q[0, 0])
    # Consecutive scanner ticks use largely overlapping queries. Keep one
    # earlier observation per disjoint input window for the empirical CDF.
    step = _step(opts['interval'])
    for r in sorted(opts.get('calibration') or [], key=lambda d: d['query_end'], reverse=True):
        t = int(r['query_end'])
        if t >= bound or not np.isfinite(r['score']):
            continue
        previous.append(float(r['score']))
        bound = t-(s.n-1)*step if step else int((_calendar(np.asarray(t))-(s.n-1))
                                                 .astype('datetime64[ms]').astype('int64'))
    cdf = None
    if len(previous) >= 5:
        earlier = np.array(previous)
        cdf = _pct((np.count_nonzero(earlier < _pct(score)) +
                    .5 * np.count_nonzero(earlier == _pct(score))) / len(earlier))
    summary = _excursions(x[-1, 4], s.a[i+n:i+n+s.h])
    result = dict(start=int(x[0, 0]), end=int(x[-1, 0]), length=n, query_end=int(s.q[-1, 0]),
                score=_pct(score), percentile=cdf, calibration_n=len(previous), count=len(outcomes),
                candidate_percentile=s.candidate_percentile, pattern=pattern(s.q)['name'],
                spread=_rounded(stats['p90']-stats['p10']), up_rate=stats['up_rate'],
                median=stats['median'], overlap=0, **summary)
    if opts.get('with_references'):
        result.update(references=_references(s, outcomes), mean=stats['mean'],
                      up=stats['up'], down=stats['down'],
                      best=_rounded(outcomes.max()), worst=_rounded(outcomes.min()))
    return result
