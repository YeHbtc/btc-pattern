"""Read-only spot history audit. Run against BTC_DATA_DIR or a daily backup.

UTC calendar partitions, [start,end). No network, data imports or repairs. Run with
--output NEW_DIRECTORY. Each month owns its openings, including weeks ending in
the next month. Comparisons use complete 1m buckets only. Stored higher bars can
be native or previously aggregated: the catalog has no per-bar provenance.
"""
from __future__ import annotations

import argparse
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import data


START = 1502942400000
END = int(datetime(2026, 12, 27, 18, 15, tzinfo=timezone.utc).timestamp()) * 1000
BASELINE = {"valid": 4915588, "gaps": 8627}
FIELDS = ("open", "high", "low", "close", "volume")


def months(start, end):
    while start < end:
        stop = min(int(data._bounds(np.array([start]), "1M")[1][0]), end)
        yield str(data._months(np.array([start]))[0]), start, stop
        start = stop


@contextmanager
def catalog(root):
    # Use an existing reader lock on the active store. Offline backups do not
    # have a lock file. Never bootstrap or call store() on the audited directory.
    with ExitStack() as stack:
        lock = root / ".readers.lock"
        if lock.exists():
            handle = stack.enter_context(lock.open("rb"))
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_RLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_SH)
        path = (root / "catalog.sqlite3").resolve()
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri()+"?mode=ro", uri=True)))
        db.execute("BEGIN")
        conn = stack.enter_context(data.engine())
        bars = (root / "bars").resolve()

        def read(iv, left, right):
            files = db.execute(
                "SELECT file FROM shards WHERE market='spot' AND iv=? AND last>=? "
                "AND first<? ORDER BY first", (iv, int(left), int(right)))
            chunks = []
            for (name,) in files:
                file = (bars / name).resolve()
                if file.parent != bars or file.suffix != ".parquet":
                    raise ValueError("Invalid shard path")
                columns = conn.execute(
                    "SELECT * FROM read_parquet(?) WHERE t>=? AND t<?",
                    (str(file), int(left), int(right))).fetchnumpy()
                chunks.append(np.column_stack([columns[c].filled(np.nan)
                               if np.ma.isMaskedArray(columns[c]) else columns[c] for c in data.COLS]))
            return np.concatenate(chunks) if chunks else data.EMPTY

        yield read


def clean(rows, iv, cutoff):
    """Mirror data.validate per row, separating bad data from unclosed bars."""
    finite = np.isfinite(rows).all(axis=1)
    a = rows[finite]
    t, o, h, low, c, v, q, n, buy, close = a.T
    left, right = data._bounds(t, iv)
    ok = ((t > 0) & (t == left) & (close + 1 == right) & (low > 0)
          & (low <= np.minimum(o, c)) & (h >= np.maximum(o, c))
          & (v >= 0) & (q >= 0) & (buy >= 0) & (buy <= v + 1e-8)
          & (n >= 0) & (n == np.floor(n)))
    unclosed = close >= cutoff
    stats = dict(rows=len(rows), invalid=len(rows)-int(ok.sum()),
                 unclosed=int((ok & unclosed).sum()),
                 out_of_order=int(np.sum(np.diff(t) < 0)),
                 duplicates=len(t)-len(np.unique(t)))
    a = a[ok & ~unclosed]
    # Do not choose between ambiguous duplicate rows when rebuilding a candle.
    _, ix, counts = np.unique(a[:, 0], return_index=True, return_counts=True)
    unique = a[ix[counts == 1]]
    return data.validate(unique, iv), stats


def ranges(missing, iv):
    """Compact inclusive first/last open timestamps and run length."""
    if not len(missing):
        return []
    ends = data._bounds(missing, iv)[1]
    breaks = np.flatnonzero(missing[1:] != ends[:-1])+1
    return [[int(x[0]), int(x[-1]), len(x)] for x in np.split(missing, breaks)]


def grid(iv, left, right, start, end):
    first = int(data._bounds(np.array([left]), iv)[0][0])
    if iv == "1M":
        opens = np.array([first])
    else:
        opens = np.arange(first, right, data.STEP[iv])
    # A week spanning a month boundary already belongs to the prior month.
    opens = opens[(opens >= left) | (left == start)]
    full = (opens >= start) & (data._bounds(opens, iv)[1] <= end)
    return opens[full], opens[~full]


def compare(minutes, stored, expected, iv):
    rebuilt = data.aggregate(minutes, "1m", iv)
    available, i, j = np.intersect1d(rebuilt[:,0], stored[:,0], return_indices=True)
    x, y = rebuilt[i,1:6], stored[j,1:6]
    same = np.isclose(x, y, atol=1e-8, rtol=[0, 0, 0, 0, 1e-12])
    bad = np.flatnonzero(~same.all(axis=1))
    incomplete = np.setdiff1d(expected, rebuilt[:,0])
    missing = np.setdiff1d(expected, np.union1d(incomplete, available))
    counts = dict(compared=len(i), mismatched=len(bad), incomplete_minutes=len(incomplete),
                  missing_reference=len(missing))
    details = dict(incomplete_minutes=ranges(incomplete,iv), missing_reference=ranges(missing,iv),
                   differences=[dict(open_ms=int(available[k]), changes={
                       FIELDS[l]: [float(x[k,l]),float(y[k,l])] for l in np.flatnonzero(~same[k])
                   }) for k in bad])
    return counts, details


def rejected(root, start, end):
    """Quarantine files record rejection events, not distinct missing slots."""
    by_month = defaultdict(Counter)
    unknown = 0
    for path in root.glob("*.jsonl"):
        iv = path.name.split("-",1)[0]
        if iv not in data.INTERVALS:
            continue
        with path.open(encoding="utf-8") as source:
            for line in source:
                try:
                    stamp = int(json.loads(line)["raw"][0])
                    if stamp >= 10**15:
                        stamp //= 1000
                    if start <= stamp < end:
                        label = datetime.fromtimestamp(stamp/1000, timezone.utc).strftime("%Y-%m")
                        by_month[label][iv] += 1
                except (KeyError, IndexError, TypeError, ValueError, OverflowError):
                    unknown += 1
    return by_month, unknown


def write_json(path, obj):
    with path.open("x", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=True, allow_nan=False, separators=(",",":"))
        f.write("\n")


def audit(root, output, start=START, end=END, quarantine=None):
    if start >= end or start % data.MINUTE or end % data.MINUTE:
        raise ValueError("Expected a nonempty interval of whole minutes")
    if output.resolve().is_relative_to(root.resolve()):
        raise ValueError("Use an output directory outside the data store")
    quarantine = quarantine or root / "quarantine"
    events, unknown = rejected(quarantine, start, end)
    totals = {iv:Counter() for iv in data.INTERVALS}
    cutoff = min(end, data.now())
    with catalog(root) as read:
        output.mkdir(parents=True, exist_ok=False)
        for label, left, right in months(start, end):
            report = dict(start_ms=left, end_exclusive_ms=right, intervals={})
            minutes = data.EMPTY
            for iv in data.INTERVALS:
                expected, boundary = grid(iv, left, right, start, end)
                stored, stats = clean(read(iv, left, right), iv, cutoff)
                missing = np.setdiff1d(expected, stored[:,0])
                stats.update(expected=len(expected), valid=len(stored), gaps=len(missing),
                             skipped_boundary=len(boundary), quarantine_events=events[label][iv])
                details = dict(gap_ranges=ranges(missing,iv), boundary_opens=boundary.tolist())
                if iv == "1m":
                    minutes = stored
                else:
                    source = minutes
                    if iv == "1w" and len(expected):
                        week_end = int(expected[-1])+7*data.DAY
                        if week_end > right:
                            tail,_ = clean(read("1m",right,week_end),"1m",cutoff)
                            source = np.concatenate((minutes,tail))
                    counts, skipped = compare(source,stored,expected,iv)
                    stats.update(counts)
                    details.update(skipped)
                totals[iv].update(stats)
                report["intervals"][iv] = dict(counts=stats, **details)
            write_json(output / (label+".json"), report)
    m = totals["1m"]
    baseline = None
    if (start,end) == (START,END):
        baseline = dict(**BASELINE, matches=all(m[k]==v for k,v in BASELINE.items()))
    result = dict(start_ms=start, end_exclusive_ms=end, baseline=baseline, totals=totals,
                  quarantine_available=quarantine.is_dir(), unattributed_events=unknown,
                  notes=["UTC open times, ranges [first,last,count] inclusive. Boundary buckets excluded.",
                         "Valid excludes duplicate opens. Unclosed is measured at the audit cutoff.",
                         "Quarantine counts available rejection events, not unique raw anomalies.",
                         "Each difference is [rebuilt,stored]. Stored origin may be native or derived.",
                         "Incomplete minutes take priority over missing references for skipped buckets."])
    write_json(output / "summary.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", type=Path, default=data.root())
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--quarantine", type=Path)
    args = parser.parse_args()
    result = audit(args.data_dir,args.output,quarantine=args.quarantine)
    totals = result["totals"]
    print(json.dumps(dict(baseline=result["baseline"], minutes=totals["1m"],
                          comparisons={iv:[totals[iv][k] for k in ("compared","mismatched",
                                          "incomplete_minutes","missing_reference")] for iv in data.NATIVE},
                          columns=["compared","mismatched","incomplete_minutes","missing_reference"],
                          output=str(args.output)), separators=(",",":")))


if __name__ == "__main__":
    main()
