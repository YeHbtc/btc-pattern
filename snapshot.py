"""Load the bundled closed BTCUSDT spot bars once, without touching existing bars."""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile

import numpy as np

import data


def _backup(source: sqlite3.Connection, target: Path):
    with closing(sqlite3.connect(target)) as dest:
        source.backup(dest)
        dest.execute("PRAGMA journal_mode=DELETE")
        if dest.execute("PRAGMA integrity_check").fetchone() != ("ok",):
            raise ValueError(f"备份无法通过 SQLite 完整性检查 {target}")


def _before_deploy(target: Path, legacy: Path | None):
    """The caller owns the V2 writer lock. Never use V1 contents as inputs to V2."""
    target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if target.exists():
        raise FileExistsError(target)
    with tempfile.TemporaryDirectory(dir=target.parent) as name:
        temp = Path(name)
        if legacy is not None:
            if not legacy.is_file() or not legacy.stat().st_size:
                raise FileNotFoundError(f"找不到 V1 数据库 {legacy}")
            uri = legacy.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as source:
                _backup(source, temp / "v1.sqlite3")
        if (data.root() / "catalog.sqlite3").exists():
            with data.database() as db:
                _backup(db, temp / "catalog.sqlite3")
            (temp / "bars").mkdir()
            # Immutable files outlive compaction thanks to the extra hard link.
            with closing(sqlite3.connect(temp / "catalog.sqlite3")) as copy:
                for file, in copy.execute("SELECT file FROM shards"):
                    os.link(data.root() / "bars" / file, temp / "bars" / file)
        temp.rename(target)


def _parts(iv, bars):
    if iv == "15m":
        months = data._months(bars[:, 0])
        for group in np.split(bars, np.flatnonzero(months[1:] != months[:-1]) + 1):
            yield str(data._months(group[:1, 0])[0]), group
    else:
        yield "all", bars


def install(path: Path, backup: Path | None = None, legacy: Path | None = None):
    task = "snapshot/" + hashlib.sha256(path.read_bytes()).hexdigest()
    with data.lock():
        if backup is not None:
            _before_deploy(backup, legacy)
        with data.database() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript(data.SCHEMA)
            (data.root() / "bars").mkdir(exist_ok=True)
            if db.execute("SELECT 1 FROM progress WHERE task=?", (task,)).fetchone():
                return {}
            additions = {}
            with np.load(path, allow_pickle=False) as batch, data.engine() as conn:
                if sorted(batch.files) != sorted(data.NATIVE):
                    raise ValueError("快照须包含 6 个现货分析周期")
                for iv in data.NATIVE:
                    bars = data.validate(batch[iv], iv)
                    if not len(bars):
                        raise ValueError(f"快照缺少数据 {iv}")
                    additions[iv] = 0
                    for part, rows in _parts(iv, bars):
                        old = data._get(db, conn, "spot", iv, part)
                        # Last row wins on equal timestamps. Keep existing data intact.
                        # Bypass data._store(), which would regenerate coarser periods.
                        merged = data._merge(rows, old)
                        if len(merged) != len(old):
                            data._save(db, conn, "spot", iv, part, merged)
                            additions[iv] += len(merged) - len(old)
            # Explicitly mark bootstrap complete in the same manifest transaction.
            db.execute("INSERT OR IGNORE INTO progress VALUES ('seed',?)", (data.now(),))
            db.execute("INSERT INTO progress VALUES (?,?)", (task, data.now()))
        data._collect_unused()
    return additions


def install_minutes(path: Path):
    """Optional audited 1m source. Stream one month at a time, preserve newer rows."""
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024*1024), b''):
            digest.update(block)
    task = 'minutes/' + digest.hexdigest()
    added = 0
    with data.lock():
        with data.database() as db, data.engine() as conn:
            if db.execute("SELECT 1 FROM progress WHERE task=?", (task,)).fetchone():
                return 0
            with np.load(path, allow_pickle=False) as batch:
                if not batch.files or len(batch.files) != len(set(batch.files)):
                    raise ValueError("分钟快照为空或包含重复月份")
                for part in sorted(batch.files):
                    bars = data.validate(batch[part], "1m")
                    if not len(bars) or any(str(t) != part for t in data._months(bars[[0,-1],0])):
                        raise ValueError("分钟快照分片月份不符")
                    old = data._get(db, conn, "spot", "1m", part)
                    merged = data._merge(bars, old)
                    if len(merged) > len(old):
                        data._save(db, conn, "spot", "1m", part, merged)
                        added += len(merged)-len(old)
            db.execute("INSERT INTO progress VALUES (?,?)", (task, data.now()))
        data._collect_unused()
    return added


def initialize():
    """Create the spot catalog for an archive-only install, without a legacy seed."""
    with data.lock(), data.database() as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(data.SCHEMA)
        (data.root() / "bars").mkdir(exist_ok=True)
        db.execute("INSERT OR IGNORE INTO progress VALUES ('seed',?)", (data.now(),))


def export(path: Path):
    """Produce a separate six-interval file from an existing closed-bar catalog."""
    with data.lock():
        batch = {}
        for iv in data.NATIVE:
            bars = data.load("spot", iv, auxiliary=False)[:, :10]
            if not len(bars):
                raise ValueError(f"尚无 {iv} 行情，无法导出")
            batch[iv] = data.validate(bars, iv)
        with path.open("xb") as out:
            np.savez_compressed(out, **batch)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--init-only", action="store_true", help="只初始化现货目录")
    mode.add_argument("--export", type=Path, help="从现有行情导出独立六周期快照")
    parser.add_argument("--minutes", type=Path)
    parser.add_argument("--backup", type=Path)
    parser.add_argument("--legacy", type=Path, help="Only for the online backup")
    args = parser.parse_args()
    if args.init_only or args.export:
        if args.backup or args.legacy or args.minutes:
            parser.error("初始化或导出不能同时指定安装参数")
        if args.init_only:
            initialize()
        else:
            export(args.export)
        raise SystemExit(0)
    result = install(data.ROOT / "snapshot.npz", args.backup, args.legacy)
    print("各周期新增根数", result or "相同快照已经导入")
    if args.minutes:
        print("分钟底库新增根数", install_minutes(args.minutes))
