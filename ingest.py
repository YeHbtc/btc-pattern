"""BTCUSDT spot public market collector. See DATA.md for commands and recovery."""
from __future__ import annotations

import argparse
import asyncio
import csv
from datetime import datetime, timezone
import hashlib
import io
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
import sqlite3
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen
from zipfile import BadZipFile, ZipFile

import numpy as np

import data
from data import MINUTE, HOUR, DAY

BASE = {"spot": "https://api.binance.com/api/v3"}
STREAM = {"spot": "wss://stream.binance.com:9443/ws/btcusdt@kline_1m"}
FIRST = data.LISTED
ARCHIVE = "https://data.binance.vision/data"
LOG = logging.getLogger("btc")
ACCESS_ERRORS = (401, 403, 418, 429, 451)
SOURCE_ERRORS = (URLError, TimeoutError, ConnectionError, ValueError, BadZipFile, csv.Error)


def date_ms(value):
    return int(datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp()) * 1000


def utc(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc)


def request(url):
    """Bounded retry for transient errors only. Respect server throttling."""
    for attempt in range(4):
        delay = 2 ** attempt
        try:
            with urlopen(url, timeout=30) as response:
                body = response.read(32 * 1024 * 1024 + 1)
                if len(body) > 32 * 1024 * 1024:
                    raise ValueError("下载超过 32 MiB")
                return body
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 3:
                raise
            if error.code == 429:
                wait = error.headers.get("Retry-After", "60")
                delay = max(delay, int(wait) if wait.isdigit() else 60)
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 3:
                raise
        time.sleep(delay)


def api(base, endpoint, **params):
    url = base + "/" + endpoint + ("?" + urlencode(params) if params else "")
    result = json.loads(request(url))
    if isinstance(result, dict) and "code" in result:
        raise ValueError(f"币安 {endpoint} 返回 {str(result)[:160]}")
    return result


def ms(timestamp):
    t = int(timestamp)
    return t // 1000 if t >= 10**15 else t


def normalize(row):
    """Binance spot ZIP switched from milliseconds to microseconds on 2025-01-01."""
    if len(row) != 12:
        raise ValueError("预期币安 12 列数据")
    return [ms(row[0]), *row[1:6], row[7], row[8], row[9], ms(row[6])]


def checked_zip(url):
    checksum = request(url + ".CHECKSUM").decode("ascii").strip().split()
    if not checksum:
        raise ValueError(f"SHA-256 校验文件为空 {url}")
    digest = checksum[0]
    payload = request(url)
    if hashlib.sha256(payload).hexdigest() != digest.lower():
        raise ValueError(f"SHA-256 校验失败 {url}")
    with ZipFile(io.BytesIO(payload)) as z:
        files = z.infolist()
        if len(files) != 1 or not files[0].filename.endswith(".csv") or files[0].file_size > 64*1024*1024:
            raise ValueError("压缩包文件格式或长度异常")
        with z.open(files[0]) as file:
            for j, row in enumerate(csv.reader(io.TextIOWrapper(file, encoding="utf-8-sig"))):
                if j == 0 and row and row[0].strip().lower() in {"open_time", "open time", "opentime"}:
                    continue
                if row:
                    yield row


def canonical(raw_rows, label, interval="1m"):
    """Keep exact exchange bars only. Quarantine malformed rows without rounding."""
    rejected = []
    good = []
    previous = None
    for raw in raw_rows:
        try:
            row = [float(x) for x in normalize(raw)]
            t, o, h, low, c, v, q, trades, buy, close = row
            if interval == "1M":
                left, right = data._bounds(np.array([t]), interval)
                aligned = left[0] == t and right[0] == close + 1
            else:
                width = data.STEP[interval]
                aligned = ((t - data.ANCHOR.get(interval, 0)) % width == 0
                           and close + 1 == t + width)
            # Preserve exact millisecond or microsecond boundaries in native units.
            if int(raw[0]) >= 10**15:
                aligned = aligned and int(raw[0]) % 1000 == 0 and int(raw[6]) % 1000 == 999
            if not (aligned and t > 0 and close < data.now() and
                    all(map(math.isfinite, row)) and 0 < low <= min(o,c) <= max(o,c) <= h
                    and min(v,q,trades,buy) >= 0 and buy <= v + 1e-8 and trades.is_integer()):
                raise ValueError("时间边界或行情值非法")
            if previous is not None and previous >= t:
                raise ValueError("重复或乱序时间")
            previous = t
            good.append(row)
        except (ValueError, TypeError, OverflowError, IndexError) as exc:
            rejected.append({"reason":str(exc), "raw":list(raw) if isinstance(raw,(list,tuple)) else raw})
    if rejected:
        folder = data.root() / "quarantine"
        folder.mkdir(parents=True, exist_ok=True)
        content = "".join(json.dumps(item, ensure_ascii=False, default=str)+"\n" for item in rejected)
        digest = hashlib.sha256(content.encode()).hexdigest()[:16]
        filename = re.sub(r"[^0-9A-Za-z_-]", "_", str(label))[:80]
        out = folder / f"{interval}-{filename}-{digest}.jsonl"
        if not out.exists():
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as file:
                file.write(content)
            os.replace(file.name, out)
        LOG.warning("%s %s 保留 %s 根，原样隔离 %s 行到 %s", label, interval, len(good),
                    len(rejected), out.name)
    return data.validate(good,interval) if good else data.EMPTY


def archive(market, label, start, end, interval="1m"):
    if market not in data.MARKETS:
        raise ValueError("仅支持现货")
    period = "monthly" if len(label) == 7 else "daily"
    iv = "1mo" if interval == "1M" else interval
    url = f"{ARCHIVE}/spot/{period}/klines/BTCUSDT/{iv}/BTCUSDT-{iv}-{label}.zip"
    rows = canonical(checked_zip(url), label, interval)
    return rows[(rows[:,0] >= start) & (rows[:,0] < end)]


def rest(market, left, right, *, tolerate_gaps=False):
    """Fetch [left, right) in bounded pages, including empty listing/outage spans."""
    results = []
    for start in range(left, right, 1000 * MINUTE):
        stop = min(right, start + 1000 * MINUTE)
        try:
            raw = api(BASE[market], "klines", symbol="BTCUSDT", interval="1m",
                      limit=1000, startTime=start, endTime=stop - 1)
            if not isinstance(raw, list):
                raise ValueError("K 线响应异常")
            batch = canonical(raw, f"rest-{start}")
            if any(not start <= r[0] < stop for r in batch):
                raise ValueError("返回的开盘时间超出请求范围")
            results.extend(batch)
        except SOURCE_ERRORS as exc:
            if not tolerate_gaps or getattr(exc, "code", None) in ACCESS_ERRORS:
                raise
            LOG.warning("%s %s 分页失败，保留缺口：%s", market, utc(start), exc)
        if stop < right:
            time.sleep(0.25)
    return data.validate(results, "1m") if results else data.EMPTY


def holes(rows, start, stop):
    times = rows[:, 0].astype("int64")
    edges = np.r_[start - MINUTE, times, stop]
    return [(int(edges[i] + MINUTE), int(edges[i+1])) for i in np.flatnonzero(np.diff(edges) > MINUTE)]


def month_windows(left, right):
    while left < right:
        date = utc(left)
        year, month = date.year + (date.month == 12), date.month % 12 + 1
        boundary = int(datetime(year, month, 1, tzinfo=timezone.utc).timestamp()) * 1000
        yield date.strftime("%Y-%m"), left, min(boundary, right), boundary
        left = boundary


def _load_archive(market, label, left, right, boundary, today, interval="1m"):
    if boundary <= today:
        try:
            return archive(market, label, left, right, interval)
        except HTTPError as err:
            if err.code != 404:
                raise
    days = []
    for day in range(left // DAY * DAY, min(right, today), DAY):
        try:
            day_rows = archive(market, utc(day).strftime("%Y-%m-%d"),
                               max(day, left), min(day + DAY, right), interval)
            days.append(day_rows)
        except HTTPError as err:
            if err.code != 404:
                raise
        time.sleep(0.10)
    return np.concatenate(days) if days else data.EMPTY


def remaining_native(market, iv, missing):
    """Inspect only unfilled native slots. REST can contain records missing from ZIPs."""
    pages = []
    while len(missing):
        start = int(missing[0])
        width = data.STEP.get(iv, 31*DAY)
        n = int(missing.searchsorted(start + 1000 * width))
        slots, missing = missing[:n], missing[n:]
        end = int(slots[-1])
        raw = api(BASE[market], "klines", symbol="BTCUSDT", interval=iv,
                  limit=1000, startTime=start, endTime=end)
        if not isinstance(raw, list):
            raise ValueError("原生 K 线响应异常")
        batch = canonical(raw, f"rest-{start}", iv)
        pages.append(batch[np.isin(batch[:,0], slots)])
        time.sleep(.25)
    return np.concatenate(pages) if pages else data.EMPTY


def repair_native(market, label, left, right, boundary, today, stop, *, allow_rest=False):
    """Fill missing full higher bars using exchange data, never synthesized prices."""
    for iv in data.NATIVE:
        # The first calendar bar can open before the listing. Only the
        # exchange can supply that bar. Never fabricate the preceding minutes.
        begin = int(data._bounds(np.array([left]), iv)[0][0]) if left == FIRST[market] else left
        if iv == "1M":
            month_open = date_ms(label + "-01")
            need = np.array([month_open] if begin <= month_open < right and boundary <= stop else [])
        else:
            width = data.STEP[iv]
            first = begin + (data.ANCHOR.get(iv, 0) - begin) % width
            need = np.arange(first, min(right, stop - width + 1), width, dtype="int64")
        if not len(need):
            continue
        old = data.load(market, iv, begin, right, auxiliary=False)
        missing = np.setdiff1d(need, old[:, 0], assume_unique=True)
        if not len(missing):
            continue
        try:
            rows = _load_archive(market, label, begin, right, boundary, today, iv)
        except SOURCE_ERRORS as exc:
            if getattr(exc, "code", None) in ACCESS_ERRORS:
                raise
            LOG.warning("%s %s 原生归档不可用：%s", label, iv, exc)
            rows = data.EMPTY
        repairs = rows[np.isin(rows[:,0], missing)]
        if len(repairs):
            data.store(market, repairs, iv, fill_only=True)
            LOG.info("%s %s 使用原生归档补齐 %s 根", label, iv, len(repairs))
        if allow_rest and len(repairs) < len(missing):
            try:
                extra = remaining_native(market, iv, np.setdiff1d(missing, repairs[:, 0]))
                if len(extra):
                    data.store(market, extra, iv, fill_only=True)
                    LOG.info("%s %s 使用现货 REST 补齐 %s 根", label, iv, len(extra))
            except SOURCE_ERRORS as exc:
                LOG.warning("%s %s 原生 REST 不可用：%s", label, iv, exc)
                if getattr(exc, "code", None) in ACCESS_ERRORS:
                    allow_rest = False


def backfill(market, start=None, end=None, archives_only=False, native=True):
    """Archive-first history, with checkpoint per exact range and safe REST gap repair."""
    now = data.now()
    stop = min(end or now, now) // MINUTE * MINUTE
    today = now // DAY * DAY
    if archives_only:
        stop = min(stop, today)
    begin = max(start or FIRST[market], FIRST[market])
    if begin >= stop:
        raise ValueError("指定时段没有可用的已收盘数据")
    missing = 0
    unavailable = False
    for label, left, right, boundary in month_windows(begin, stop):
        task = f"1m/{market}/{left}/{right}"
        with data.database() as db:
            if db.execute("SELECT 1 FROM progress WHERE task=?", (task,)).fetchone():
                if native and left == FIRST[market]:
                    repair_native(market, label, left, right, boundary, today, stop,
                                  allow_rest=not (archives_only or unavailable))
                continue
        saved = data.load(market, "1m", left, right, auxiliary=False)
        if len(saved) < (right - left) // MINUTE:
            try:
                batch = _load_archive(market, label, left, right, boundary, today)
            except SOURCE_ERRORS as exc:
                if getattr(exc, "code", None) in ACCESS_ERRORS:
                    raise
                # Do not publish invalid archives. Allow later months to progress.
                LOG.warning("%s %s 归档失败，保留缺口：%s", market, label, exc)
                missing += (right - left) // MINUTE - len(saved)
                data.event(market, "backfill", f"{label} 归档失败，已知缺失 {missing} 根")
                if native:
                    repair_native(market, label, left, right, boundary, today, stop,
                                  allow_rest=not (archives_only or unavailable))
                continue
            if len(batch):
                data.store(market, batch, fill_only=True)
            saved = data.load(market, "1m", left, right, auxiliary=False)
        gaps = holes(saved, left, right)
        if gaps and not archives_only and not unavailable:
            repaired = []
            for a, b in gaps:
                try:
                    rows = rest(market, a, b, tolerate_gaps=True)
                except HTTPError as exc:
                    # The archive host may still have data even where REST is unavailable.
                    LOG.warning("%s REST 返回 %s，本次回填后续只查归档", market, exc.code)
                    unavailable = True
                    break
                if len(rows):
                    repaired.append(rows)
                time.sleep(0.2)
            if repaired:
                data.store(market, np.concatenate(repaired), fill_only=True)
                saved = data.load(market, "1m", left, right, auxiliary=False)
        short = (right - left) // MINUTE - len(saved)
        missing += short
        if native and (short or left == FIRST[market]):
            repair_native(market, label, left, right, boundary, today, stop,
                                  allow_rest=not (archives_only or unavailable))
        if not short:
            with data.database() as db:
                db.execute("INSERT OR REPLACE INTO progress VALUES (?,?)", (task, data.now()))
        data.event(market, "backfill", f"历史缺失 {missing} 根" if missing else None)
        LOG.info("%s %s 已保存 %d 根，缺失 %d 根", market, label, len(saved), short)
    if missing:
        raise ValueError(f"历史区间存在 {missing} 个缺失分钟，保留可用数据")


def repair(market):
    """Check closed slots in an initialized store. Never replay full archives."""
    stop = min(data.now(), int(api(BASE[market], "time")["serverTime"])) // MINUTE * MINUTE
    start = FIRST[market]
    # A new or seriously incomplete installation needs the archive importer.
    # Refuse to turn a daily check into thousands of REST calls.
    with data.database() as db:
        n = db.execute("SELECT COALESCE(SUM(n),0) FROM shards WHERE market=? AND iv='1m'",
                       (market,)).fetchone()[0]
    if not n or (stop-start)//MINUTE - n > 100_000:
        raise ValueError("分钟库尚未初始化或大段缺失，请核对后按月使用 backfill")
    checked = {}
    for iv in data.INTERVALS:
        first, last = map(int, data._bounds(np.array([start,stop]), iv)[0])
        before = received = 0
        for label, left, right, _ in month_windows(first,last):
            if iv == "1M":
                slots = np.array([left])
            else:
                width = data.STEP[iv]
                aligned = left + (data.ANCHOR.get(iv,0)-left) % width
                slots = np.arange(aligned,right,width,dtype="int64")
            if not len(slots):
                continue
            bars = data.load(market,iv,left,right,auxiliary=False)
            missing = np.setdiff1d(slots,bars[:,0],assume_unique=True)
            if not len(missing):
                continue
            rows = remaining_native(market,iv,missing)
            if len(rows):
                # The live collector may have filled a slot during the network call.
                data.store(market,rows,iv,fill_only=True)
            before += len(missing)
            received += len(rows)
            LOG.info("repair %s %s missing=%d returned=%d",label,iv,len(missing),len(rows))
        checked[iv] = [before,received]
    # Outages without exchange rows remain visible as gaps, separate from feed errors.
    data.event(market, "backfill")
    LOG.info("repair [missing, returned] %s", checked)
    return checked


def update(market, lookback=24):
    """Rolling overlap repairs missed WebSocket closes. Limit work per run."""
    now = min(data.now(), int(api(BASE[market], "time")["serverTime"]))
    end = now // MINUTE * MINUTE
    begin = end - lookback * HOUR
    saved = data.load(market, "1m", begin, end, auxiliary=False)
    gaps = holes(saved, begin, end)
    additions = []
    for left, right in gaps:
        rows = rest(market, left, right, tolerate_gaps=True)
        if len(rows):
            additions.append(rows)
    if additions:
        data.store(market, np.concatenate(additions), fill_only=True)
    # Another writer (WebSocket) may have filled one of our gaps in the meantime.
    short = (end - begin) // MINUTE - len(data.load(market, "1m", begin, end, auxiliary=False))
    if short:
        raise ValueError(f"最近 {lookback} 小时仍缺 {short} 根")
    LOG.info("%s 已更新至 %s UTC", market, utc(end).isoformat())


def report(market, channel, function, *args):
    try:
        function(*args)
    except Exception as error:
        data.event(market, channel, error)
        LOG.error("%s %s %s", market, channel, error)
        return False
    data.event(market, channel)
    return True


def live(market, price, t):
    if market not in data.MARKETS or not math.isfinite(price) or price <= 0 or t <= 0:
        raise ValueError("行情价格或时间异常")
    target = data.root() / f"live-{market}.json"
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=data.root(),
                                     delete=False) as file:
        json.dump({"time": t, "price": price}, file)
    os.replace(file.name, target)


def ws_row(message):
    k = message["k"]
    if k["s"] != "BTCUSDT" or k["i"] != "1m":
        raise ValueError("行情市场或周期异常")
    if k["x"] is True:
        return data.validate([[k[key] for key in ("t","o","h","l","c","v","q","n","V","T")]], "1m")
    return None


async def listen(market):
    from websockets.asyncio.client import connect
    delay = 2
    while True:
        try:
            async with connect(STREAM[market], open_timeout=20, close_timeout=5,
                               ping_interval=30, max_queue=32) as client:
                last_write = 0
                while True:
                    message = json.loads(await asyncio.wait_for(client.recv(), timeout=45))
                    rows = ws_row(message)
                    t = int(message["E"])
                    if rows is not None or t - last_write >= 1000:
                        live(market, float(message["k"]["c"]), t)
                        last_write = t
                    if rows is not None:
                        await asyncio.to_thread(data.store, market, rows, fill_only=True)
                        data.event(market, "websocket")
                    delay = 2
        except Exception as exc:
            data.event(market, "websocket", repr(exc))
            LOG.warning("%s WebSocket %r", market, exc)
            await asyncio.sleep(delay)
            delay = min(90, delay * 2)


async def poll(market, lookback):
    while True:
        await asyncio.to_thread(report, market, "rest", update, market, lookback)
        await asyncio.sleep(60 - (time.time() - 8) % 60)


async def daemon(market, lookback):
    await asyncio.gather(listen(market), poll(market, lookback))


def backup():
    """SQLite online backup plus same-filesystem hardlinks to immutable parquet files."""
    directory = data.root() / "backups"
    directory.mkdir(exist_ok=True)
    today = utc(data.now()).strftime("%Y-%m-%d")
    target = directory / today
    with data.lock():
        if target.exists():
            LOG.info("今日已备份 %s", target)
            return
        staging = Path(tempfile.mkdtemp(prefix=".pending-", dir=directory))
        try:
            path = staging / "bars"
            path.mkdir()
            dest = sqlite3.connect(staging / "catalog.sqlite3")
            try:
                with data.database() as db:
                    db.backup(dest)
                if dest.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                    raise ValueError("SQLite 备份校验失败")
                for file, in dest.execute("SELECT file FROM shards"):
                    os.link(data.root() / "bars" / file, path / file)
            finally:
                dest.close()
            rejected = data.root() / "quarantine"
            if rejected.is_dir():
                (staging / "quarantine").mkdir()
                for file in rejected.glob("*.jsonl"):
                    os.link(file, staging / "quarantine" / file.name)
            (staging / ".btc-backup").touch()
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging)
        backups = sorted(p for p in directory.iterdir() if re.fullmatch(r"\d{4}-\d\d-\d\d", p.name)
                         and not p.is_symlink() and (p / ".btc-backup").is_file())
        for old in backups[:-7]:
            shutil.rmtree(old)
    LOG.info("已备份至 %s", target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("backfill", "repair", "update", "daemon", "backup", "bootstrap"):
        p = commands.add_parser(name)
        if name in ("backup", "bootstrap"):
            continue
        p.add_argument("--market", choices=data.MARKETS, default="spot")
        if name == "repair":
            continue
        if name == "backfill":
            p.add_argument("--start", type=date_ms, metavar="YYYY-MM-DD")
            p.add_argument("--end", type=date_ms, metavar="YYYY-MM-DD")
            p.add_argument("--archives-only", action="store_true")
            p.add_argument("--no-native", action="store_true", help="有分钟缺失时不额外读取原生大周期归档")
        else:
            p.add_argument("--hours", type=int, choices=range(1, 745), metavar="1..744", default=24)
    args = parser.parse_args()
    if args.command == "repair":
        if not (data.root() / "catalog.sqlite3").is_file():
            parser.error("请先初始化行情库")
        return int(not report(args.market, "repair", repair, args.market))
    data.bootstrap()
    if args.command == "bootstrap":
        return 0
    if args.command == "backup":
        backup()
        return 0
    if args.command == "daemon":
        asyncio.run(daemon(args.market, args.hours))
        return 0
    if args.command == "backfill":
        ok = report(args.market, "backfill", backfill, args.market,
                    args.start, args.end, args.archives_only, not args.no_native)
    else:
        ok = report(args.market, "rest", update, args.market, args.hours)
    return int(not ok)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    raise SystemExit(main())
