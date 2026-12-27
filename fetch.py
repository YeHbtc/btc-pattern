"""下载币安 BTCUSDT 现货及 USDT 永续 1h 已收盘 K 线，Python 3.9+，无第三方依赖。

    python fetch.py --start 2024-01-01 --end 2025-01-01 --csv
    python fetch.py --market um --csv
    python fetch.py --self-test

所有日期均为 UTC，包含开始日期，不含结束日期。默认从 2024 年至最新已收盘小时。
重复运行会补齐指定区间内缺少的小时。每批提交一次，缺失小时不会虚构填充。
--csv 会在数据库同目录重写对应市场的 CSV，导出该市场已保存的所有小时。
"""

import argparse
import csv
import json
import sqlite3
import sys
import time
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import urlopen

BASE = {"spot": "https://api.binance.com/api/v3", "um": "https://fapi.binance.com/fapi/v1"}
HOUR = 3_600_000
PAGE = 1000
FIELDS = ("open_time,open,high,low,close,volume,close_time,quote_volume,"
          "trades,taker_buy_base,taker_buy_quote,ignored")
SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
    market TEXT, symbol TEXT, interval TEXT,
    open_time INTEGER, open TEXT, high TEXT, low TEXT, close TEXT, volume TEXT,
    close_time INTEGER, quote_volume TEXT, trades INTEGER,
    taker_buy_base TEXT, taker_buy_quote TEXT, ignored TEXT,
    PRIMARY KEY (market, symbol, interval, open_time)
) WITHOUT ROWID
"""


def date_ms(value):
    dt = datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp()) * 1000


def stamp(ms):
    return datetime.fromtimestamp(ms / 1000, timezone.utc).strftime("%Y-%m-%d %H:%M")


def get_json(url):
    for attempt in range(5):
        delay = 2 ** attempt
        try:
            with urlopen(url, timeout=25) as response:
                return json.load(response)
        except HTTPError as error:
            if error.code not in (408, 429, 500, 502, 503, 504) or attempt == 4:
                raise
            retry = error.headers.get("Retry-After", "")
            if retry.isdigit():
                delay = max(delay, int(retry))
            elif error.code == 429:
                delay = max(delay, 60)
        except (URLError, TimeoutError, ConnectionError, json.JSONDecodeError):
            if attempt == 4:
                raise
        print(f"请求失败，等待 {delay} 秒后重试", file=sys.stderr)
        time.sleep(delay)


def pages(db, market, start, stop):
    """仅请求缺失的连续区间。每批最多 1000 小时，两市场通用。"""
    existing = {row[0] for row in db.execute(
        "SELECT open_time FROM klines WHERE market=? AND symbol='BTCUSDT' "
        "AND interval='1h' AND open_time>=? AND open_time<?", (market, start, stop))}
    cursor = start
    while cursor < stop:
        if cursor in existing:
            cursor += HOUR
            continue
        left = cursor
        while cursor < min(stop, left + PAGE * HOUR) and cursor not in existing:
            cursor += HOUR
        yield left, cursor


def validate(row, left, right):
    if not isinstance(row, list) or len(row) != 12:
        raise ValueError("K 线必须为 12 列")
    t = row[0]
    if not (left <= t < right and t % HOUR == 0 and row[6] == t + HOUR - 1):
        raise ValueError(f"异常的 K 线时间 {t}")
    o, h, low, c, vol, quote, taker, taker_quote = [
        Decimal(row[i]) for i in (1, 2, 3, 4, 5, 7, 9, 10)]
    if not (0 < low <= min(o, c) <= max(o, c) <= h and h.is_finite()
            and all(v.is_finite() and v >= 0 for v in (vol, quote, taker, taker_quote))
            and isinstance(row[8], int) and row[8] >= 0):
        raise ValueError(f"异常的价格或成交数据 {t}")


def sync(db, market, start, end, request=get_json):
    now = int(request(BASE[market] + "/time")["serverTime"])
    stop = now // HOUR * HOUR
    if end is not None:
        stop = min(stop, end)
    if stop <= start:
        raise ValueError("所选范围内没有已收盘的完整小时")
    missing = added = 0
    for left, right in pages(db, market, start, stop):
        query = urlencode(dict(symbol="BTCUSDT", interval="1h", startTime=left,
                               endTime=right - 1, limit=PAGE))
        rows = request(BASE[market] + "/klines?" + query)
        if not isinstance(rows, list):
            raise ValueError(f"接口返回错误 {str(rows)[:150]}")
        for row in rows:
            validate(row, left, right)
        if len({row[0] for row in rows}) != len(rows):
            raise ValueError("接口返回了重复的开盘时间")
        with db:
            db.executemany(f"INSERT INTO klines (market,symbol,interval,{FIELDS}) "
                           "VALUES (?, 'BTCUSDT','1h', ?,?,?,?,?,?,?,?,?,?,?,?)",
                           [(market, *row) for row in rows])
        added += len(rows)
        gap = (right - left) // HOUR - len(rows)
        missing += gap
        print(f"{market} [{stamp(left)}, {stamp(right)}) UTC 新增 {len(rows)}，缺 {gap}")
        if request is get_json:
            time.sleep(0.25)
    print(f"{market} 共新增 {added} 根，区间内缺失 {missing} 根")
    return added, missing


def export(db, market, path):
    tmp = path.with_suffix(".csv.tmp")
    with tmp.open("w", encoding="utf-8", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(FIELDS.split(","))
        writer.writerows(db.execute(f"SELECT {FIELDS} FROM klines WHERE market=? "
                                    "AND symbol='BTCUSDT' AND interval='1h' ORDER BY open_time",
                                    (market,)))
    tmp.replace(path)
    print(f"已导出 {path}")


def self_test():
    from urllib.parse import parse_qs, urlsplit
    db = sqlite3.connect(":memory:")
    db.execute(SCHEMA)
    start = date_ms("2024-01-01")
    calls = []

    def fake(url):
        if url.endswith("/time"):
            return {"serverTime": start + 1003 * HOUR + 1000}
        params = parse_qs(urlsplit(url).query)
        left, right = [int(params[k][0]) for k in ("startTime", "endTime")]
        calls.append((left, right))
        return [[t, "2", "3", "1", "2", "0", t + HOUR - 1, "0", 0, "0", "0", "0"]
                for t in range(left, right + 1, HOUR)]

    assert sync(db, "spot", start, None, fake) == (1003, 0)
    assert len(calls) == 2 and calls[-1][1] == start + 1003 * HOUR - 1
    assert sync(db, "spot", start, None, fake) == (0, 0) and len(calls) == 2
    db.execute("DELETE FROM klines WHERE open_time=?", (start + HOUR,))
    assert sync(db, "spot", start, None, fake) == (1, 0)
    assert calls[-1] == (start + HOUR, start + 2 * HOUR - 1)
    assert sync(db, "um", start, start + 24 * HOUR, fake) == (24, 0)
    assert db.execute("SELECT count(*) FROM klines").fetchone()[0] == 1027
    db.close()
    print("离线测试通过")


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--start", type=date_ms, default="2024-01-01", metavar="YYYY-MM-DD")
    parser.add_argument("--end", type=date_ms, metavar="YYYY-MM-DD")
    parser.add_argument("--market", choices=["spot", "um", "both"], default="both")
    parser.add_argument("--db", type=Path, default=Path("btc.sqlite3"))
    parser.add_argument("--csv", action="store_true", help="同时导出 spot.csv 或 um.csv")
    parser.add_argument("--self-test", action="store_true", help="离线自测")
    args = parser.parse_args()
    if args.self_test:
        self_test()
        return 0
    if args.end is not None and args.end <= args.start:
        parser.error("结束日期必须晚于开始日期")
    if args.csv and args.db.name.lower() in {"spot.csv", "um.csv", "spot.csv.tmp", "um.csv.tmp"}:
        parser.error("数据库文件名与 CSV 导出文件冲突")
    db = sqlite3.connect(args.db)
    db.execute(SCHEMA)
    failed = False
    for market in BASE if args.market == "both" else [args.market]:
        try:
            _, gap = sync(db, market, args.start, args.end)
            if gap:
                failed = True
            if args.csv:
                export(db, market, args.db.with_name(market + ".csv"))
        except (ValueError, TypeError, KeyError, InvalidOperation, OSError, sqlite3.Error) as err:
            print(f"{market} 同步失败，已提交的批次仍保留。{err}", file=sys.stderr)
            failed = True
    db.close()
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
