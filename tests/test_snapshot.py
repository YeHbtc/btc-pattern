"""Independent six-period deployment snapshot, online backups and upgrade safety."""
from contextlib import closing
import sqlite3

import numpy as np
import pytest

import data
import snapshot


@pytest.fixture
def bundle(tmp_path, monkeypatch):
    monkeypatch.setenv("BTC_DATA_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("BTC_V1_DB", str(tmp_path / "missing.sqlite3"))
    # 2023-01-01 through 2023-02-01 UTC, including a full calendar month.
    step = data.STEP["15m"]
    t = 1672531200000 + np.arange(32 * 96) * step
    one = np.ones_like(t, dtype=float)
    bars = np.column_stack((t, 10*one, 15*one, 8*one, 11*one, one, 10*one,
                            2*one, one, t+step-1))
    batch = {iv: data.aggregate(bars, "15m", iv) for iv in data.NATIVE}
    path = tmp_path / "snapshot.npz"
    np.savez_compressed(path, **batch)
    return path, batch


def test_install_once_no_legacy_seed(bundle):
    path, batch = bundle
    assert snapshot.install(path) == {iv: len(a) for iv, a in batch.items()}
    data.bootstrap()
    assert not snapshot.install(path)
    for iv, bars in batch.items():
        np.testing.assert_array_equal(data.load("spot", iv)[:, :10], bars)
    assert not len(data.load("spot", "1m"))
    with data.database() as db:
        assert db.execute("SELECT count(*) FROM shards WHERE iv='15m'").fetchone()[0] == 2


def test_upgrade_and_live_backup(bundle, tmp_path):
    path, batch = bundle
    legacy = tmp_path / "v1.sqlite3"
    backup = tmp_path / "rollback"
    # The very first snapshot is sparse. A live writer updates the monthly bar.
    sparse = tmp_path / "subset.npz"
    np.savez_compressed(sparse, **{iv: a[:1] for iv, a in batch.items()})
    snapshot.install(sparse)
    monthly = batch["1M"].copy()
    monthly[0, 4] = 14
    data.store("spot", monthly, "1M")
    with closing(sqlite3.connect(legacy)) as old:
        old.execute("PRAGMA journal_mode=WAL")
        old.execute("CREATE TABLE original(id INTEGER)")
        old.execute("INSERT INTO original VALUES(42)")
        old.commit()
        result = snapshot.install(path, backup, legacy)
        assert old.execute("SELECT * FROM original").fetchall() == [(42,)]
        with closing(sqlite3.connect(backup / "v1.sqlite3")) as saved:
            assert saved.execute("SELECT * FROM original").fetchall() == [(42,)]
    assert result["1M"] == 0 and result["15m"] == len(batch["15m"]) - 1
    np.testing.assert_array_equal(data.load("spot", "1M")[:, :10], monthly)
    np.testing.assert_array_equal(data.load("spot", "15m")[:, :10], batch["15m"])
    # Compaction must leave the old Parquet versions recoverable in the backup.
    with closing(sqlite3.connect(backup / "catalog.sqlite3")) as saved:
        file, n = saved.execute("SELECT file,n FROM shards WHERE iv='15m'").fetchone()
        assert n == 1 and (backup / "bars" / file).is_file()
        with data.engine() as conn:
            assert conn.execute("SELECT count(*) FROM read_parquet(?)",
                                [str(backup / "bars" / file)]).fetchone()[0] == 1


def test_reject_open_bar_and_extra_intervals_atomically(bundle, tmp_path):
    path, batch = bundle
    bad = tmp_path / "bad.npz"
    np.savez_compressed(bad, **batch, um=batch["1h"])
    with pytest.raises(ValueError):
        snapshot.install(bad)
    batch["1M"][:, [0, 9]] = [4102444800000, 4105123199999]  # January 2100, UTC.
    np.savez_compressed(bad, **batch)
    with pytest.raises(ValueError):
        snapshot.install(bad)
    assert not any(row["count"] for row in data.status())
    assert snapshot.install(path)["1M"] == 1


def test_minutes_are_optional_idempotent_and_atomic(bundle, tmp_path):
    path, batch = bundle
    snapshot.install(path)
    f=tmp_path/"minute.npz"
    row=batch['15m'][:1].copy()
    row[0,9]=row[0,0]+data.MINUTE-1
    np.savez_compressed(f, **{"2023-01":row, "2023-02":row})
    with pytest.raises(ValueError):
        snapshot.install_minutes(f)
    assert not len(data.load("spot", "1m"))
    np.savez_compressed(f, **{"2023-01":row})
    assert snapshot.install_minutes(f)==1
    assert snapshot.install_minutes(f)==0
    np.testing.assert_array_equal(data.load("spot","1m")[:,:10],row)
    np.testing.assert_array_equal(data.load("spot","1M")[:,:10],batch["1M"])


def test_source_only_boot_and_export(bundle, tmp_path):
    path, batch = bundle
    snapshot.initialize()
    data.bootstrap()
    assert all(r["count"] == 0 for r in data.status())
    out = tmp_path / "exported.npz"
    with pytest.raises(ValueError):
        snapshot.export(out)
    snapshot.install(path)
    snapshot.initialize()
    snapshot.export(out)
    with np.load(out, allow_pickle=False) as saved:
        assert set(saved.files) == set(data.NATIVE)
        for iv, expected in batch.items():
            np.testing.assert_array_equal(saved[iv], expected)
    with pytest.raises(FileExistsError):
        snapshot.export(out)
