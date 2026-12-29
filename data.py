"""Closed BTCUSDT bars. SQLite WAL selects immutable DuckDB/Parquet snapshots."""
from __future__ import annotations

import contextlib
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import re
import shutil
import sqlite3
import time
import uuid

import duckdb
import numpy as np

if os.name == 'nt':
    import msvcrt
else:
    import fcntl

ROOT = Path(__file__).resolve().parent
MARKETS = ("spot",)
LISTED = {"spot": 1502942400000}
MINUTE = 60_000
HOUR = 60 * MINUTE
DAY = 24 * HOUR
STEP = {"1m": MINUTE, "15m": 15 * MINUTE, "1h": HOUR,
        "4h": 4 * HOUR, "1d": DAY, "1w": DAY * 7}
INTERVALS = (*STEP, "1M")
NATIVE = INTERVALS[1:]
# UTC Monday 1970-01-05 starts a calendar week.
ANCHOR = {"1w": 4 * DAY}
COLS = "t o h l c volume quote trades taker end_ms".split()
EMPTY = np.empty((0, 10), dtype=np.float64)
SCHEMA = """
CREATE TABLE IF NOT EXISTS shards(
  market TEXT, iv TEXT, part TEXT, file TEXT, digest TEXT, n INTEGER, first INTEGER,
  last INTEGER, closed INTEGER, updated INTEGER, PRIMARY KEY(market,iv,part)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS events(
  market TEXT, channel TEXT, updated INTEGER, error TEXT, PRIMARY KEY(market,channel)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS progress(
  task TEXT PRIMARY KEY, updated INTEGER NOT NULL
) WITHOUT ROWID;
"""


def root():
    return Path(os.environ.get("BTC_DATA_DIR", ROOT / "runtime")).expanduser().resolve()


def now():
    return time.time_ns() // 1_000_000


@contextlib.contextmanager
def lock(name="writer", shared=False):
    base = root()
    base.mkdir(parents=True, exist_ok=True)
    with (base / f".{name}.lock").open("a+b") as file:
        if os.name == "nt":
            # Windows serializes local readers. Closing the handle releases the lock.
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_LOCK, 1)
        else:
            fcntl.flock(file, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


@contextlib.contextmanager
def database():
    db = sqlite3.connect(root() / "catalog.sqlite3", timeout=30)
    db.row_factory = sqlite3.Row
    try:
        with db:
            yield db
    finally:
        db.close()


def engine():
    return duckdb.connect(config={"threads": "1", "memory_limit": "128MB",
                                  "enable_external_access": "true"})


def _months(t):
    return t.astype("int64").astype("datetime64[ms]").astype("datetime64[M]")


def _bounds(t, interval):
    if interval == "1M":
        months = _months(t)
        left = months.astype("datetime64[ms]").astype("int64")
        right = (months + 1).astype("datetime64[ms]").astype("int64")
    else:
        step, anchor = STEP[interval], ANCHOR.get(interval, 0)
        left = (t.astype("int64") - anchor) // step * step + anchor
        right = left + step
    return left, right


def validate(rows, interval):
    """Require typed, finite, unique, aligned and closed candles in canonical order."""
    a = np.asarray(rows, dtype="float64")
    if a.ndim != 2 or a.shape[1] != 10 or not np.isfinite(a).all():
        raise ValueError("K 线列数或数值异常")
    if not len(a):
        return a
    t, o, h, low, c, v, q, n, buy, end = a.T
    left, right = _bounds(t, interval)
    if (not (t == left).all() or not (end + 1 == right).all() or
            np.any(t[1:] <= t[:-1]) or t[0] <= 0 or end[-1] >= now()):
        raise ValueError("K 线未收盘、时间戳不匹配或排序异常")
    if (np.any(low <= 0) or np.any(low > np.minimum(o, c)) or
            np.any(h < np.maximum(o, c)) or np.any(a[:, 5:9] < 0) or
            np.any(n != np.floor(n)) or np.any(buy > v + 1e-8)):
        raise ValueError("K 线价格或成交数据非法")
    return a


def aggregate(a, source, interval):
    """Group sorted unique rows. Never bridge an outage or use a partial candle."""
    if len(a) == 0:
        return EMPTY
    width = STEP[source]
    left, right = _bounds(a[:, 0], interval)
    starts = np.r_[0, np.nonzero(left[1:] != left[:-1])[0] + 1]
    stops = np.r_[starts[1:], len(a)]
    full = ((stops - starts) * width == right[starts] - left[starts])
    full &= (a[starts, 0] == left[starts]) & (a[stops - 1, 9] + 1 == right[starts])
    out = np.empty((len(starts), 10))
    out[:, 0] = left[starts]
    out[:, 1] = a[starts, 1]
    out[:, 2] = np.maximum.reduceat(a[:, 2], starts)
    out[:, 3] = np.minimum.reduceat(a[:, 3], starts)
    out[:, 4] = a[stops - 1, 4]
    out[:, 5:9] = np.add.reduceat(a[:, 5:9], starts, axis=0)
    out[:, 9] = right[starts] - 1
    return out[full]


def _merge(old, additions):
    if not len(old):
        return additions
    if not len(additions):
        return old
    a = np.concatenate((old, additions))
    if old[-1, 0] < additions[0, 0]:
        return a
    a = a[np.argsort(a[:, 0], kind="stable")]
    return a[np.r_[a[:-1, 0] != a[1:, 0], True]]


def _fill_closed(existing, derived):
    """Only fill missing buckets. Explicit same-period exchange rows take priority.

    A later replay of fine data must not reprice already closed native candles,
    e.g. during early exchange interruptions. Feed corrections at their native
    resolution via store() when an exchange republishes an existing bar.
    """
    if not len(existing) or not len(derived):
        return existing if len(existing) else derived
    pending = ~np.isin(derived[:, 0], existing[:, 0], assume_unique=True)
    return _merge(existing, derived[pending])


def _read(conn, file, left=0, right=2**63-1, limit=None, forward=False):
    path = str(root() / "bars" / file)
    sql = "SELECT * FROM read_parquet(?) WHERE t>=? AND t<? ORDER BY t"
    args = [path, left, right]
    if limit is not None:
        sql += " ASC LIMIT ?" if forward else " DESC LIMIT ?"
        args.append(int(limit))
    rows = conn.execute(sql, args).fetchnumpy()
    a = np.column_stack([rows[col] for col in COLS])
    return a[::-1] if limit is not None and not forward else a


def _get(db, conn, market, iv, part="all"):
    row = db.execute("SELECT file FROM shards WHERE market=? AND iv=? AND part=?",
                     (market, iv, part)).fetchone()
    return _read(conn, row[0]) if row else EMPTY


def _save(db, conn, market, iv, part, a):
    if not len(a):
        return
    a = np.ascontiguousarray(a)
    digest = hashlib.blake2b(a, digest_size=16).hexdigest()
    prior = db.execute("SELECT digest FROM shards WHERE market=? AND iv=? AND part=?",
                       (market, iv, part)).fetchone()
    if prior and prior[0] == digest:
        return
    file = f"{market}-{iv}-{part}-{uuid.uuid4().hex}.parquet"
    path = root() / "bars" / file
    conn.register("batch", dict(zip(COLS, a.T)))
    try:
        conn.execute("COPY batch TO ? (FORMAT PARQUET, COMPRESSION ZSTD)", [str(path)])
    finally:
        conn.unregister("batch")
    # No reader can see a new path until the manifest transaction commits.
    with path.open("rb+") as f:
        os.fsync(f.fileno())
    db.execute("INSERT OR REPLACE INTO shards VALUES(?,?,?,?,?,?,?,?,?,?)",
               (market, iv, part, file, digest, len(a), int(a[0, 0]),
                int(a[-1, 0]), int(a[-1, 9]), now()))


def _store(db, conn, market, rows, interval, *, fill_only=False):
    combine = _fill_closed if fill_only else _merge
    derived_hours = interval in ("1m","15m")
    if derived_hours:
        buckets = _months(rows[:, 0])
        more_hours = []
        for bucket in np.unique(buckets):
            part = str(bucket)
            old = _get(db, conn, market, interval, part)
            a = combine(old, rows[buckets == bucket])
            if np.array_equal(a, old):
                continue
            _save(db, conn, market, interval, part, a)
            if interval == "1m":
                quarters = _get(db, conn, market, "15m", part)
                a = _fill_closed(quarters, aggregate(a, "1m", "15m"))
                if np.array_equal(a, quarters):
                    continue
                _save(db, conn, market, "15m", part, a)
            more_hours.append(aggregate(a, "15m", "1h"))
        if not more_hours:
            return
        rows = np.concatenate(more_hours)
        interval = "1h"
    previous = _get(db, conn, market, interval)
    merged = _fill_closed(previous, rows) if derived_hours else combine(previous, rows)
    if np.array_equal(merged, previous):
        return
    _save(db, conn, market, interval, "all", merged)
    # Keep archived native bars where the finer source cannot supply a complete
    # period, even when later minute updates regenerate the rest of the history.
    if interval == "1h":
        for iv in ("4h","1d"):
            result = _fill_closed(_get(db,conn,market,iv), aggregate(merged, "1h", iv))
            _save(db, conn, market, iv, "all", result)
        merged = result  # daily rows include any native 1d repairs
    if interval in ("1h","1d"):
        for iv in ("1w","1M"):
            result = _fill_closed(_get(db,conn,market,iv), aggregate(merged, "1d", iv))
            _save(db, conn, market, iv, "all", result)


def _collect_unused():
    # The caller owns the writer lock. Protect in-flight readers of prior versions.
    with lock("readers"), database() as db:
        keep = {r[0] for r in db.execute("SELECT file FROM shards")}
        for file in (root() / "bars").glob("*.parquet"):
            if file.name not in keep and re.fullmatch(
                    r"spot-[0-9]+[mhdwM]-(all|[0-9]{4}-[0-9]{2})-[a-f0-9]{32}", file.stem):
                file.unlink(missing_ok=True)


def store(market, rows, interval="1m", task=None, *, fill_only=False):
    if market not in MARKETS or interval not in ("1m", *NATIVE):
        raise ValueError("未知市场或基础周期")
    with lock():
        with database() as db, engine() as conn:
            _store(db, conn, market, validate(rows, interval), interval, fill_only=fill_only)
            if task:
                db.execute("INSERT OR REPLACE INTO progress VALUES(?,?)", (task, now()))
        _collect_unused()


def bootstrap():
    """Read the original hourly database exactly once. All new files live in runtime/."""
    with lock(), database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(SCHEMA)
        (root() / "bars").mkdir(exist_ok=True)
        if db.execute("SELECT 1 FROM progress WHERE task='seed'").fetchone():
            return
        seed = Path(os.environ.get("BTC_V1_DB", ROOT / "btc.sqlite3")).expanduser().resolve()
        if not seed.is_file():
            raise FileNotFoundError(f"初始数据库不存在 {seed}")
        wal = Path(str(seed) + "-wal")
        if wal.exists() and wal.stat().st_size:
            raise ValueError("请用 SQLite .backup 生成 V1 一致性快照，再设置 BTC_V1_DB")
        with contextlib.closing(sqlite3.connect(seed.as_uri() + "?mode=ro&immutable=1",
                                               uri=True)) as original, engine() as conn:
            for market in MARKETS:
                bars = original.execute(
                    "SELECT open_time,open,high,low,close,volume,quote_volume,trades,"
                    "taker_buy_base,close_time FROM klines WHERE symbol='BTCUSDT' "
                    "AND market=? AND interval='1h' ORDER BY open_time", (market,)).fetchall()
                if bars:
                    _store(db, conn, market, validate(bars, "1h"), "1h")
        db.execute("INSERT INTO progress VALUES('seed',?)", (now(),))


def event(market, channel, error=None):
    with database() as db:
        db.execute("INSERT OR REPLACE INTO events VALUES(?,?,?,?)",
                   (market, channel, now(), str(error)[:320] if error else None))


def load(market, interval, start=None, end=None, limit=None, *, forward=False, auxiliary=True):
    """[start,end) UTC open ms. Final four columns reserved as NaN for V1 compatibility."""
    if market not in MARKETS or interval not in INTERVALS:
        raise ValueError("未知市场或周期")
    if limit is not None and (not isinstance(limit, int) or limit < 0):
        raise ValueError("limit 必须是非负整数")
    left, right = int(start or 0), (2**63 - 1 if end is None else int(end))
    if right <= left or limit == 0:
        return np.empty((0, 14))
    with lock("readers", shared=True), database() as db:
        db.execute("BEGIN")
        shards = db.execute("SELECT * FROM shards WHERE market=? AND iv=? AND last>=? "
                            "AND first<? ORDER BY first DESC",
                            (market, interval, left, right)).fetchall()
        size = sum(r["n"] for r in shards)
        if limit is not None:
            size = min(size, limit)
        out = np.empty((size, 14), dtype="float64")
        cursor = 0 if forward else size
        if size:
            with engine() as conn:
                for shard in reversed(shards) if forward else shards:
                    room = size - cursor if forward else cursor
                    a = _read(conn, shard["file"], left, right,
                              room if room < shard["n"] else None, forward)
                    if forward:
                        out[cursor:cursor+len(a), :10] = a
                        cursor += len(a)
                    else:
                        out[cursor-len(a):cursor, :10] = a
                        cursor -= len(a)
                    if room == len(a):
                        break
            out = out[:cursor] if forward else out[cursor:]
            out[:, 10:] = np.nan
        return out


@lru_cache(maxsize=4)
def _rejections(folder, mtime):
    # Files are immutable and installed by rename. Count records, not missing slots.
    total = 0
    for path in folder.glob("*.jsonl"):
        with path.open("rb") as stream:
            total += sum(1 for _ in stream)
    return total


def health():
    base = root()
    with database() as db:
        feed = db.execute("SELECT MAX(updated) FROM events WHERE market='spot' "
                          "AND channel IN ('websocket','rest') AND error IS NULL").fetchone()[0]
    folder = base / "quarantine"
    rejected = _rejections(folder, folder.stat().st_mtime_ns) if folder.is_dir() else 0
    backups = (base / "backups").glob("????-??-??/.btc-backup")
    latest = max((p.stat().st_mtime_ns // 1_000_000 for p in backups if p.is_file()), default=None)
    return dict(collector_ok=feed is not None and 0 <= now()-feed < 180_000,
                last_backup=latest, free_bytes=shutil.disk_usage(base).free, quarantined=rejected)


def status():
    """JSON-safe interval coverage, internal gaps and independent feed health."""
    with database() as db:
        db.execute("BEGIN")
        result = []
        for m in MARKETS:
            events = db.execute("SELECT * FROM events WHERE market=?", (m,)).fetchall()
            errors = {e["channel"]: e["error"] for e in events if e["error"]}
            beat = max((e["updated"] for e in events if e["channel"] in ("rest","websocket")), default=None)
            span = np.array([LISTED[m], now()])
            for iv in INTERVALS:
                left, _ = _bounds(span, iv)
                expected = (int(np.diff(_months(left).astype("int64"))[0]) if iv == "1M"
                            else int((left[1]-left[0]) // STEP[iv]))
                n, first, last, closed, updated = db.execute(
                    "SELECT COALESCE(SUM(n),0),MIN(first),MAX(last),MAX(closed),MAX(updated) "
                    "FROM shards WHERE market=? AND iv=?", (m, iv)).fetchone()
                gaps = 0
                stale = True
                if n:
                    if iv == "1M":
                        month = _months(np.array([first, last])).astype("int64")
                        gaps = int(month[1] - month[0]) + 1 - n
                    else:
                        gaps = (last - first) // STEP[iv] + 1 - n
                    current = int(_bounds(np.array([now() - 90_000]), iv)[0][0])
                    stale = closed + 1 < current
                result.append(dict(market=m, interval=iv, count=n, first_time=first,
                                   last_time=last, close_time=closed, updated_at=updated,
                                   gaps=gaps, expected=expected, missing=max(0, expected-n),
                                   coverage=min(100., n*100./expected) if expected > 0 else None,
                                   stale=stale, heartbeat=beat, errors=errors,
                                   error=" | ".join(errors.values()) or None,
                                   auxiliary={}))
    return result
