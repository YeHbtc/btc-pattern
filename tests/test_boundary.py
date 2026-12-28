"""Spot precision, archive / REST overlap and unfinished calendar candles."""
from unittest.mock import patch

import numpy as np

import data
import ingest


# Two raw Binance BTCUSDT minute rows either side of the 2025 timestamp change.
BEFORE = (
    '1735689540000,93600.01000000,93616.05000000,93576.00000000,93576.00000000,'
    '5.48662000,1735689599999,513548.26425720,1062,3.26948000,306031.40828490,0'
).split(',')
AFTER = (
    '1735689600000000,93576.00000000,93610.93000000,93537.50000000,93610.93000000,'
    '8.21827000,1735689659999999,768978.75522470,2631,3.95157000,369757.32652890,0'
).split(',')


def test_spot_archive_precision_and_overlapping_rest(tmp_path, monkeypatch):
    monkeypatch.setenv("BTC_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("BTC_V1_DB", str(data.ROOT / "btc.sqlite3"))
    data.bootstrap()
    midnight = ingest.date_ms("2025-01-01")
    minute = data.MINUTE
    archived = ingest.canonical([BEFORE, AFTER], "unit-change")
    np.testing.assert_equal(archived[:, 0], [midnight - minute, midnight])
    np.testing.assert_equal(archived[:, 9], [midnight - 1, midnight + minute - 1])
    np.testing.assert_equal(archived[:, 4], [93576.0, 93610.93])
    data.store("spot", archived)
    # Typical REST backfill includes an already archived bar in millisecond units.
    duplicate = [midnight, *AFTER[1:6], midnight + minute - 1, *AFTER[7:]]
    following = [midnight + minute, *AFTER[1:6], midnight + 2*minute - 1, *AFTER[7:]]
    end = midnight + 2*minute
    with patch.object(ingest, "api", return_value=[duplicate, following]) as api:
        tail = ingest.rest("spot", midnight, end)
        assert api.call_args.kwargs["endTime"] == end - 1
    data.store("spot", tail)
    data.store("spot", tail)
    saved = data.load("spot", "1m")
    assert len(saved) == 3
    assert not ingest.holes(saved, midnight - minute, end)
    np.testing.assert_equal(saved[:2, :10], archived)
    np.testing.assert_equal(saved[1:, :10], tail)


def test_calendar_month_requires_exact_close(tmp_path, monkeypatch):
    monkeypatch.setenv("BTC_DATA_DIR", str(tmp_path))
    february = ingest.date_ms("2024-02-01")
    march = ingest.date_ms("2024-03-01")
    april = ingest.date_ms("2024-04-01")
    monkeypatch.setattr(data, "now", lambda: march)
    leap = [february, *BEFORE[1:6], march - 1, *BEFORE[7:]]
    partial = [march, *BEFORE[1:6], april - 1, *BEFORE[7:]]
    bars = ingest.canonical([leap, partial], "calendar", "1M")
    assert bars.shape == (1, 10)
    assert bars[0, 9] + 1 - bars[0, 0] == 29 * data.DAY
    assert bars[0, 9] == march - 1
