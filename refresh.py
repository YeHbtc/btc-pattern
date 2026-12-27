"""python refresh.py 同步两市场并生成 public/index.html。
python refresh.py --offline 仅从本机已有行情生成网页。所有路径相对于本脚本。
"""
import argparse
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import NamedTemporaryFile
import time

import fetch


ROOT = Path(__file__).resolve().parent
START = fetch.date_ms("2024-01-01")
MARKETS = ("spot", "um")


def split_html(path):
    text = path.read_text(encoding="utf-8")
    marker = "const DATA="
    start = text.index(marker) + len(marker)
    data, end = json.JSONDecoder().raw_decode(text, start)
    if not isinstance(data, list) or len(data) != 2:
        raise ValueError(f"{path.name} 的行情数据格式错误")
    for series in data:
        if not isinstance(series, list) or not series or not all(
                type(v) in (int, float) and math.isfinite(v) and v > 0 for v in series):
            raise ValueError(f"{path.name} 的价格无效")
    return text[:start], data, text[end:]


def prices(db, market):
    """图表通过数组下标推算时间，因此绝不拼接有缺口的数据。"""
    now = int(time.time() * 1000)
    rows = db.execute(
        "SELECT open_time, close, close_time FROM klines WHERE market=? "
        "AND symbol='BTCUSDT' AND interval='1h' AND open_time>=? AND open_time<? "
        "ORDER BY open_time", (market, START, now // fetch.HOUR * fetch.HOUR))
    out = []
    for t, value, end in rows:
        expected = START + len(out) * fetch.HOUR
        if t != expected or end != t + fetch.HOUR - 1:
            raise ValueError(f"从 {fetch.stamp(expected)} UTC 开始时间不连续或收盘时刻异常")
        price = float(value)
        if not math.isfinite(price) or price <= 0:
            raise ValueError(f"{fetch.stamp(t)} UTC 收盘价无效")
        out.append(price)
    return out


def publish(path, html):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
        try:
            file.write(html)
            file.close()
            tmp.chmod(0o644)
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)


def build(offline):
    target = ROOT / "public" / "index.html"
    prefix, data, suffix = split_html(ROOT / "BTC.html")
    if target.exists():
        _, old, _ = split_html(target)
        for j in range(2):
            if len(old[j]) > len(data[j]):
                data[j] = old[j]
    failed = False
    dbpath = ROOT / "btc.sqlite3"
    db = None
    try:
        if offline and not dbpath.exists():
            print("未找到数据库，离线使用已有页面行情。", file=sys.stderr)
        elif offline:
            db = sqlite3.connect(dbpath.as_uri() + "?mode=ro", uri=True)
        else:
            db = sqlite3.connect(dbpath)
            db.execute(fetch.SCHEMA)
        for j, market in enumerate(MARKETS):
            if db is None:
                break
            if not offline:
                try:
                    _, gap = fetch.sync(db, market, START, None)
                    if gap:
                        failed = True
                        print(f"{market} 缺少 {gap} 根，稍后重新运行可补缺。", file=sys.stderr)
                except Exception as error:
                    failed = True
                    print(f"{market} 同步失败，尝试使用本地行情。{error}", file=sys.stderr)
            try:
                series = prices(db, market)
                if len(series) >= len(data[j]):
                    data[j] = series
                else:
                    print(f"{market} 数据库只有 {len(series)} 根，保留已有页面行情。", file=sys.stderr)
            except (ValueError, TypeError, sqlite3.Error) as error:
                failed = True
                print(f"{market} 保留已有页面行情。{error}", file=sys.stderr)
    except sqlite3.Error as error:
        failed = True
        print(f"数据库不可用，保留已有页面行情。{error}", file=sys.stderr)
    finally:
        if db is not None:
            db.close()

    for market, series in zip(MARKETS, data):
        last = START + (len(series) - 1) * fetch.HOUR
        print(f"{market} 已载入 {len(series)} 根，末根开盘 {fetch.stamp(last)} UTC")
    html = prefix + json.dumps(data, separators=(",", ":"), allow_nan=False) + suffix
    html = html.replace("内置数据为 2024 全年。", "数据自 2024 年 1 月 1 日起，两个市场的最后一根可能不同。")
    html = html.replace("内置示例", "本地行情快照").replace("恢复示例", "恢复快照")
    html = html.replace("离线模式", "历史快照")
    html = html.replace("day(start+(p.length-1)*H);run()",
                        "iso(start+(p.length-1)*H).slice(0,16).replace('T',' ')+' UTC（末根开盘）';run()")
    publish(target, html)
    print(f"已生成 {target}")
    return int(failed)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true", help="不连接行情接口")
    try:
        sys.exit(build(parser.parse_args().offline))
    except (OSError, ValueError, TypeError) as error:
        sys.exit(f"网页生成失败，原文件未替换。{error}")
