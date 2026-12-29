"""Check a running release, including actual six-period matches and the scanner."""
import argparse
import json
from pathlib import Path
import sys
from time import monotonic, sleep
from urllib.request import Request, urlopen


PERIODS = {"1M": 12, "1w": 24, "1d": 90, "4h": 180, "1h": 336, "15m": 288}
HORIZONS = {"1M": 5, "1w": 10, "1d": 39, "4h": 72, "1h": 72, "15m": 72}


def check(rows, revision):
    if rows.get("revision") != revision:
        raise ValueError("API 发布版本不匹配")
    if (rows.get("symbol") != "BTCUSDT" or "health" not in rows
            or rows.get("windows") != {iv: [n] for iv, n in PERIODS.items()}
            or any(r["market"] != "spot" for r in rows["rows"])):
        raise ValueError("服务未限制为 BTCUSDT 现货六周期")
    ready = {r["interval"] for r in rows["rows"] if r["count"]}
    if not set(PERIODS) <= ready:
        raise ValueError(f"缺少周期 {set(PERIODS) - ready}")


def verify(base, revision):
    def api(path, params=None):
        body = json.dumps(params).encode() if params is not None else None
        req = Request(base.rstrip("/") + "/api/v2/" + path, body, {"Content-Type": "application/json"})
        with urlopen(req, timeout=15) as response:
            return json.load(response)

    check(api("data-status"), revision)
    print("revision", revision)
    for iv, length in PERIODS.items():
        bars = api(f"klines?interval={iv}&limit={length}")["bars"]
        # Pin the query cutoff in case another candle closes during the test.
        if len(bars) != length:
            raise ValueError(f"{iv} 不足 {length} 根已收盘 K 线")
        result = api("matches", {"interval": iv, "end": int(bars[-1][0])})
        deadline = monotonic() + 120
        while result.get("pending") and monotonic() < deadline:
            sleep(0.5)
            result = api("matches/" + result["id"])
        if (result.get("pending") or result["options"]["market"] != "spot"
                or result["options"]["interval"] != iv
                or result["options"]["length"] != length
                or result["options"]["horizon"] != HORIZONS[iv]
                or [r[0] for r in result["query"]] != [r[0] for r in bars]
                or not result["matches"]
                or any(len(m["future"]) != HORIZONS[iv] or m["future"][-1][0] >= bars[0][0]
                       for m in result["matches"])):
            raise ValueError(f"{iv} K 线与历史匹配校验失败")
        print(iv, "末根开盘时间 (ms)", int(bars[-1][0]), "匹配数", len(result["matches"]))
    deadline = monotonic() + 180
    while True:
        board = api("scanner")
        rows = board["rows"]
        if (not board["pending"] and {r["interval"] for r in rows} == set(PERIODS)) or monotonic() >= deadline:
            break
        sleep(2)
    if (board["error"] or board["pending"] or len(rows) != len(PERIODS)
            or {r["interval"] for r in rows} != set(PERIODS)
            or any(r["market"] != "spot" or r["length"] != PERIODS[r["interval"]]
                   or r["horizon"] != HORIZONS[r["interval"]] for r in rows)):
        raise ValueError("自动扫描未覆盖现货六周期")
    print("自动扫描已覆盖全部六个周期")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:18742")
    parser.add_argument("--health", action="store_true", help="Only inspect a data-status JSON from stdin")
    parser.add_argument("--revision", default=None)
    args = parser.parse_args()
    revision = args.revision or (Path(__file__).resolve().parent.parent / "REVISION").read_text().strip()
    if args.health:
        check(json.load(sys.stdin), revision)
    else:
        verify(args.base, revision)
