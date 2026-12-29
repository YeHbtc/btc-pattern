"""Reconstruct only complete minute prefixes at the current exchange progress."""
import hashlib
import numpy as np
import data

# One compute worker owns this single-entry cache. Never persist previews.
_cache = {}


def _aggregate(rows, times, lengths, out):
    if not len(rows) or not len(times):
        return
    start = np.searchsorted(rows[:, 0], times)
    stop = start + lengths
    possible = (lengths > 0) & (stop <= len(rows))
    ids = np.flatnonzero(possible)
    # Ingestion guarantees unique, strictly increasing, aligned timestamps.
    # Correct endpoints plus count therefore imply a gap-free prefix.
    ids = ids[(rows[start[ids], 0] == times[ids]) &
              (rows[stop[ids]-1, 9]+1 == times[ids]+lengths[ids]*data.MINUTE)]
    if not len(ids):
        return
    i, j = start[ids], stop[ids]
    split = np.column_stack((i, j)).ravel()
    if split[-1] == len(rows):
        split = split[:-1]
    out[ids, 0] = times[ids]
    out[ids, 1] = rows[i, 1]
    out[ids, 2] = np.maximum.reduceat(rows[:, 2], split)[::2]
    out[ids, 3] = np.minimum.reduceat(rows[:, 3], split)[::2]
    out[ids, 4] = rows[j-1, 4]
    out[ids, 5:9] = np.add.reduceat(rows[:, 5:9], split, axis=0)[::2]
    out[ids, 9] = rows[j-1, 9]


def build(history, interval, cutoff):
    if interval not in data.NATIVE or cutoff % data.MINUTE or cutoff > data.now():
        raise ValueError("预览时点无效")
    start, close = (int(v[0]) for v in data._bounds(np.array([cutoff]),interval))
    elapsed, total = (cutoff-start)//data.MINUTE, (close-start)//data.MINUTE
    if not elapsed:
        raise ValueError("当前 K 线尚未完成第一分钟，请稍后再试")
    times = np.append(history[:, 0].astype(np.int64), start)
    right = data._bounds(times, interval)[1]
    lengths = (right-times)//data.MINUTE*elapsed//total
    ends = times + lengths*data.MINUTE
    with data.lock("readers", shared=True), data.database() as db:
        shards = db.execute("SELECT file, digest FROM shards WHERE market='spot' AND iv='1m' "
                            "AND first<? ORDER BY first",(cutoff,)).fetchall()
        key = (interval, cutoff, hashlib.blake2b(times, digest_size=16).digest(),
               tuple(s["digest"] for s in shards))
        if key in _cache:
            return _cache[key]
        _cache.clear()
        out = np.full((len(times), 10), np.nan)
        with data.engine() as conn:
            carry = data.EMPTY
            lo = 0
            for shard in shards:
                rows = data._read(conn,shard["file"],right=cutoff)
                if len(carry):
                    rows = np.vstack((carry,rows))
                hi = int(np.searchsorted(ends, rows[-1,9]+1, side="right"))
                _aggregate(rows, times[lo:hi], lengths[lo:hi], out[lo:hi])
                lo = hi
                if lo == len(times):
                    break
                # Monday-aligned weekly bars can span two monthly shards.
                carry = rows[np.searchsorted(rows[:,0],times[lo]):].copy()
    if not np.isfinite(out[-1,0]):
        raise ValueError("当前 K 线的分钟数据缺失或正在同步，请稍后刷新预览")
    meta = dict(cutoff=cutoff, minutes=elapsed, total_minutes=total,
                excluded=int(np.isnan(out[:-1,0]).sum()))
    result = (np.r_[out[-1],np.full(4,np.nan)], out[:-1], meta)
    _cache[key] = result
    return result
