"""Offline tests. Every mutable path is a disposable directory."""
import hashlib
import io
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import numpy as np

import data
import ingest
from data import HOUR, MINUTE

START = ingest.date_ms("2023-01-01")


def series(count, start=START, step=MINUTE):
    t = start + np.arange(count) * step
    x = np.arange(count) + 10
    ones = np.ones(count)
    return np.column_stack((t, x, x+4, x-2, x+1, ones*2, ones*4,
                            ones*6, ones, t+step-1))


def api_row(t, unit=1):
    return [t*unit, "10", "15", "9", "12", "3", (t+MINUTE)*unit-1,
            "33", 7, "2", "22", "0"]


class DataTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.seed = data.ROOT / "btc.sqlite3"
        env = patch.dict(os.environ, {"BTC_DATA_DIR": str(self.base),
                                     "BTC_V1_DB": str(self.seed)})
        env.start()
        self.addCleanup(env.stop)
        digest = hashlib.sha256(self.seed.read_bytes()).digest()
        data.bootstrap()
        self.assertEqual(digest, hashlib.sha256(self.seed.read_bytes()).digest())

    def test_repair_closed_slots_preserves_concurrent_updates(self):
        data.store("spot", series(3)[[0,2]])
        def get_rows(base, endpoint, **kw):
            if endpoint=="time":
                return {"serverTime":START+3*MINUTE+1}
            self.assertEqual(kw["interval"],"1m")
            self.assertEqual(kw["startTime"],START+MINUTE)
            self.assertEqual(kw["endTime"],START+MINUTE)
            data.store("spot",series(3)[1:2])
            return [api_row(START+MINUTE)]
        with patch.dict(ingest.FIRST,spot=START), patch.object(ingest,"api",side_effect=get_rows), \
                patch.object(ingest,"archive",side_effect=AssertionError):
            self.assertEqual(ingest.repair("spot")["1m"],[1,1])
            self.assertEqual(ingest.repair("spot")["1m"],[0,0])
        np.testing.assert_equal(data.load("spot","1m")[:,:10],series(3))

    def test_repair_refuses_empty_minute_store(self):
        with patch.object(ingest,"api",return_value={"serverTime":START}), self.assertRaises(ValueError):
            ingest.repair("spot")

    def test_health_and_listing_coverage(self):
        data.store("spot",series(3)[[0,2]])
        with patch.dict(data.LISTED,spot=START-MINUTE), patch.object(data,"now",return_value=START+4*MINUTE):
            m = data.status()[0]
            self.assertEqual((m["expected"],m["gaps"],m["missing"],m["coverage"]),(5,1,3,40.0))
            data.event("spot","backfill")
            self.assertFalse(data.health()["collector_ok"])
            data.event("spot","rest")
            self.assertTrue(data.health()["collector_ok"])
            self.assertIsNone(data.health()["last_backup"])
            self.assertGreater(data.health()["free_bytes"],0)
            ingest.canonical([["invalid"]],"test")
            self.assertEqual(data.health()["quarantined"],1)
        self.assertFalse(data.health()["collector_ok"])

    def test_seed_isolated_status_and_months(self):
        data.bootstrap()
        status = data.status()
        self.assertEqual(len(status), 7)
        json.dumps(status, allow_nan=False)
        with data.database() as db:
            self.assertEqual(db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        for market in data.MARKETS:
            a = data.load(market, "1h")
            self.assertEqual(a.shape, (8784, 14))
            self.assertTrue(np.isnan(a[:, 10:]).all())
            self.assertEqual(len(data.load(market, "1m")), 0)
            self.assertEqual(len(data.load(market, "1M")), 12)
            self.assertEqual(len(data.load(market, "1w")), 52)
            feb = data.load(market, "1M")[1]
            self.assertEqual(feb[9] + 1, ingest.date_ms("2024-03-01"))
            self.assertEqual(feb[0], ingest.date_ms("2024-02-01"))
            hours = a[(a[:, 0] >= feb[0]) & (a[:, 0] <= feb[9])]
            self.assertEqual(len(hours), 29*24)
            self.assertEqual(feb[1], hours[0, 1])
            self.assertEqual(feb[2], np.max(hours[:, 2]))
            self.assertEqual(feb[3], np.min(hours[:, 3]))
            self.assertEqual(feb[4], hours[-1, 4])
            np.testing.assert_allclose(feb[5:9], hours[:, 5:9].sum(axis=0))

    def test_gaps_overlap_and_cross_partition(self):
        rows = series(120, ingest.date_ms("2023-02-01")-HOUR)
        data.store("spot", np.delete(rows, 30, 0))
        status = {e["interval"]:e for e in data.status() if e["market"]=="spot"}
        self.assertEqual(status["1m"]["gaps"], 1)
        self.assertEqual(status["1m"]["count"], 119)
        self.assertEqual(status["15m"]["count"], 7)
        self.assertEqual(len(data.load("spot", "1h", end=rows[-1, 9]+1)), 1)
        self.assertEqual(ingest.holes(data.load("spot","1m"), int(rows[0,0]),int(rows[-1,9]+1)),
                         [(rows[30, 0], rows[31, 0])])
        data.store("spot", rows[25:35])
        data.store("spot", rows[25:35])
        np.testing.assert_equal(rows, data.load("spot", "1m")[:, :10])
        a = data.load("spot", "1h", end=rows[-1, 9]+1)
        self.assertEqual(len(a), 2)
        np.testing.assert_equal(a[0, :10], [rows[0,0], 10, 73, 8, 70,
                                           120, 240, 360, 60, rows[59,9]])
        for forward in (False, True):
            test = data.load("spot", "1m", int(rows[10,0]), int(rows[99,0]),
                             limit=60, forward=forward)
            want = rows[10:70] if forward else rows[39:99]
            np.testing.assert_equal(test[:, :10], want)
        with self.assertRaises(ValueError):
            data.load("um", "1m")
        self.assertFalse(any(e["gaps"] for e in data.status() if e["interval"] == "1m"))

    def test_invalid_batch_and_failed_publish_preserve_snapshot(self):
        rows = series(5)
        data.store("spot", rows)
        bad = rows.copy()
        bad[0,2] = -1
        for a in (bad, rows[::-1], series(1, data.now()+MINUTE)):
            with self.assertRaises(ValueError):
                data.store("spot", a)
        with patch.object(data, "_save", wraps=data._save) as save:
            def fail(db, conn, market, iv, part, bars):
                if iv == "15m":
                    raise OSError("mock disk full")
                return save._mock_wraps(db, conn, market, iv, part, bars)
            save.side_effect = fail
            with self.assertRaises(OSError):
                data.store("spot", series(15))
        np.testing.assert_equal(data.load("spot", "1m")[:,:10], rows)

    def test_checked_archive_and_checkpoint(self):
        archive = io.BytesIO()
        with ZipFile(archive, "w") as z:
            z.writestr("sample.csv", "open_time,other\n"+"\n".join(
                ",".join(map(str,api_row(START+i*MINUTE,1000))) for i in range(6)))
        blob = archive.getvalue()
        digest = hashlib.sha256(blob).hexdigest().encode()
        with patch.object(ingest, "request", side_effect=[b"invalid", blob]):
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                ingest.archive("spot","2023-01",START,START+MINUTE)
        with patch.object(ingest, "request", side_effect=[digest, blob]) as req:
            ingest.backfill("spot", START, START+6*MINUTE, True)
            ingest.backfill("spot", START, START+6*MINUTE, True)
            self.assertEqual(req.call_count, 2)
        a = data.load("spot","1m")
        self.assertEqual(a.shape,(6,14))
        self.assertEqual(a[0,0],START)
        self.assertEqual(a[-1,9],START+6*MINUTE-1)

    def test_legacy_bad_rows_quarantined_without_rounding(self):
        wrong = api_row(START + MINUTE)
        wrong[6] += 1
        shifted = api_row(START + 2*MINUTE + 20799)
        partial = api_row(START + 3*MINUTE)
        partial[6] -= 40000
        valid = api_row(START+4*MINUTE, 1000)
        a = ingest.canonical([api_row(START),wrong,shifted,partial,valid], "2017-12")
        np.testing.assert_equal(a[:,0],[START, START+4*MINUTE])
        file, = (self.base/"quarantine").glob("*.jsonl")
        self.assertEqual([json.loads(s)["raw"] for s in file.read_text(encoding="utf-8").splitlines()],
                         [wrong,shifted,partial])

    def test_native_quarters_partition_and_preserve_missing_minutes(self):
        begin = ingest.date_ms("2023-02-01")-HOUR
        quarters = series(8, begin, 15*MINUTE)
        data.store("spot", quarters, "15m")
        data.store("spot", series(14,begin))
        np.testing.assert_equal(quarters,data.load("spot","15m")[:,:10])
        data.store("spot", series(15,begin))
        out = data.load("spot","15m")
        self.assertEqual(len(out),8)
        self.assertEqual(out[0,4],quarters[0,4])
        np.testing.assert_equal(quarters[1:],out[1:,:10])
        self.assertEqual(len(data.load("spot","1h",end=begin+2*HOUR)),2)

    def test_finer_data_cannot_overwrite_closed_native_bars(self):
        start=ingest.date_ms("2023-05-01")  # Monday
        native={}
        for iv in ("1M", "1w", "1d", "4h", "1h", "15m"):
            native[iv]=series(1, start, data.STEP.get(iv, 31*data.DAY))
            data.store("spot", native[iv], iv)
        data.store("spot", series(31*1440,start))
        for iv,expected in native.items():
            np.testing.assert_array_equal(data.load("spot",iv,start,limit=1,forward=True)[:,:10],expected)
        self.assertEqual(len(data.load("spot","15m",start,start+data.DAY)),96)
        corrected=native["1h"].copy()
        corrected[0,4]+=1
        data.store("spot",corrected,"1h")
        self.assertEqual(data.load("spot","1h",start,limit=1,forward=True)[0,4],corrected[0,4])

    def test_native_listing_calendar_precedes_first_trade(self):
        begin=ingest.FIRST["spot"]
        end=ingest.date_ms("2017-09-01")
        openings={"1d":"2017-08-17", "1w":"2017-08-14", "1M":"2017-08-01"}
        def native(market,label,left,right,boundary,today,iv):
            if iv not in openings:
                return data.EMPTY
            t=ingest.date_ms(openings[iv])
            self.assertEqual(left,t)
            return series(1,t,data.STEP.get(iv, end-t))
        with patch.object(ingest,"_load_archive",side_effect=native):
            ingest.repair_native("spot","2017-08",begin,end,end,end,end)
        for iv,date in openings.items():
            self.assertEqual(data.load("spot",iv)[0,0],ingest.date_ms(date))
        self.assertFalse(len(data.load("spot","1m")))
        with patch.object(ingest,"checked_zip",return_value=[]) as url:
            ingest.archive("spot","2017-08",begin,end,"1M")
            self.assertTrue(url.call_args.args[0].endswith("/1mo/BTCUSDT-1mo-2017-08.zip"))

    def test_native_repair_survives_incomplete_source(self):
        data.store("spot", series(59))
        hour = series(1, step=HOUR)
        with patch.object(ingest, "_load_archive", side_effect=[data.EMPTY,hour]) as source:
            ingest.repair_native("spot","2023-01",START,START+HOUR,START+31*data.DAY,
                                 START+31*data.DAY,START+HOUR)
            self.assertEqual(source.call_args.args[-1],"1h")
        data.store("spot", series(1,step=data.DAY),"1d")
        data.store("spot", series(60,start=START+HOUR))
        self.assertEqual(len(data.load("spot","1m")),119)
        self.assertEqual(len(data.load("spot","1h",end=START+data.DAY)),2)
        self.assertEqual(len(data.load("spot","1d",end=START+data.DAY)),1)

    def test_early_missing_month_or_page_does_not_block_later_data(self):
        boundary=ingest.date_ms("2023-02-01")
        with patch.object(ingest,"_load_archive",side_effect=[ValueError("invalid"), series(2,start=boundary)]):
            with self.assertRaisesRegex(ValueError, "缺失分钟"):
                ingest.backfill("spot",boundary-2*MINUTE,boundary+2*MINUTE,True)
        np.testing.assert_equal(data.load("spot","1m")[:,0],[boundary,boundary+MINUTE])
        with patch.object(ingest,"api",side_effect=[TimeoutError(),[api_row(START+1000*MINUTE)]]):
            rows=ingest.rest("spot",START,START+1001*MINUTE,tolerate_gaps=True)
            self.assertEqual(rows[0,0],START+1000*MINUTE)

    def test_native_rest_can_fill_missing_archival_slots_only(self):
        raw = []
        for h in range(3):
            row = api_row(START + h*HOUR)
            row[6] = row[0] + HOUR - 1
            raw.append(row)
        with patch.object(ingest, 'api', return_value=raw) as request:
            wanted = np.array([START, START+2*HOUR])
            a = ingest.remaining_native("spot", "1h", wanted)
        np.testing.assert_equal(a[:,0],wanted)
        self.assertEqual(request.call_args.kwargs["interval"], "1h")
        self.assertEqual(request.call_args.kwargs["endTime"], START+2*HOUR)

    def test_rest_repair_and_websocket(self):
        end = START + HOUR
        rows = series(60)
        data.store("spot", np.delete(rows, 11, 0))
        with patch.object(ingest,"api",side_effect=[{"serverTime":end},[api_row(START+11*MINUTE)]]) as req:
            ingest.update("spot", 1)
            self.assertEqual(req.call_args.kwargs["startTime"], START+11*MINUTE)
            self.assertEqual(req.call_args.kwargs["endTime"], START+12*MINUTE-1)
        self.assertEqual(len(data.load("spot","1m")),60)
        k = {"s":"BTCUSDT","i":"1m","x":False,"t":START,"T":START+MINUTE-1,
             "o":"10","c":"12","h":"15","l":"9","v":"3","q":"33","n":7,"V":"2"}
        self.assertIsNone(ingest.ws_row({"k":k}))
        k["x"]=True
        np.testing.assert_equal(ingest.ws_row({"k":k})[0],
                                np.asarray(ingest.normalize(api_row(START)),float))
        ingest.live("spot", 12, START)
        self.assertEqual(json.loads((self.base/"live-spot.json").read_text()),
                         {"price":12,"time":START})

    def test_backup_restore_and_retention(self):
        rows = series(6)
        data.store("spot", rows)
        ingest.canonical([["invalid"]],"backup")
        for i in range(8):
            with patch.object(data, "now", return_value=START+i*data.DAY):
                ingest.backup()
        paths = sorted((self.base/"backups").iterdir())
        self.assertEqual(len(paths),7)
        self.assertIsNotNone(data.health()["last_backup"])
        self.assertEqual(len(list((paths[-1]/"quarantine").glob("*.jsonl"))),1)
        data.store("spot", series(8))
        with patch.dict(os.environ, {"BTC_DATA_DIR":str(paths[-1])}):
            np.testing.assert_equal(data.load("spot", "1m")[:,:10], rows)


if __name__ == "__main__":
    unittest.main()
