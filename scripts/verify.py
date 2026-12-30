"""Check a running release, including actual six-period matches and the scanner."""
import argparse
import json
from pathlib import Path
from urllib.error import HTTPError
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


def verify_live(base, api):
    # Require two different exchange timestamps, not two reads of one quote.
    seen = set()
    deadline = monotonic() + 45
    with urlopen(base.rstrip("/")+"/api/v2/events", timeout=22) as stream:
        for line in stream:
            if monotonic() > deadline:
                break
            if not line.startswith(b"data: "):
                continue
            q = json.loads(line[6:]).get("quote")
            if (q and q.get("price",0)>0 and set(q.get("bars",{}))==set(PERIODS)
                    and all(k in q for k in ("change24","volume24","high24","low24"))):
                seen.add(q["time"])
                if len(seen)>1:
                    break
    if len(seen)<2:
        raise ValueError("未收到连续的现货报价、24 小时行情与六根未收盘 K 线")
    print("SSE", sorted(seen), "24h + 6 live bars")
    for iv, length in PERIODS.items():
        deadline = monotonic()+100
        while True:
            started = monotonic()
            try:
                result = api("matches", {"interval": iv, "preview": True})
                while result.get("pending") and monotonic()<deadline:
                    sleep(.25)
                    result = api("matches/"+result["id"])
                break
            except HTTPError as exc:
                if exc.code!=422 or monotonic()>=deadline:
                    raise
                reason = json.load(exc)["detail"]
                print(iv, reason)
                if not any(t in reason for t in ("分钟","同步")):
                    raise
                sleep(8)
        if "references" in result:
            raise ValueError(f"{iv} 预览错误引用了闭线对照")
        info = result["preview"]
        query = result["query"]
        closed = api(f"klines?interval={iv}&end={int(query[-1][0])-1}&limit={length-1}")["bars"]
        if (info["cutoff"]!=query[-1][0]+info["minutes"]*60000
                or not 0<info["minutes"]<info["total_minutes"]
                or len(query)!=length or result["options"]["count"]!=10 or not 1<=len(result["matches"])<=10
                or [r[0] for r in query[:-1]]!=[r[0] for r in closed]
                or any(m["future"][-1][0]>=query[0][0] for m in result["matches"])):
            raise ValueError(f"{iv} 实时预览与已收盘窗口不一致")
        print(iv, "progress", info["minutes"], "/", info["total_minutes"], "excluded", info["excluded"],
              "matches", len(result["matches"]), "elapsed", round(monotonic()-started,2), "s")


def verify(base, revision, live=False):
    def api(path, params=None):
        body = json.dumps(params).encode() if params is not None else None
        req = Request(base.rstrip("/") + "/api/v2/" + path, body, {"Content-Type": "application/json"})
        with urlopen(req, timeout=15) as response:
            return json.load(response)

    def public(path):
        with urlopen(base.rstrip("/") + "/" + path,timeout=20) as resp:
            return resp.read().decode("utf-8")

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
                or result["options"]["count"]!=10 or not 1<=len(result["matches"])<=10
                or any(len(m["future"]) != HORIZONS[iv] or m["future"][-1][0] >= bars[0][0]
                       for m in result["matches"])):
            raise ValueError(f"{iv} K 线与历史匹配校验失败")
        refs = result["references"]
        random = refs["random"]
        if (not refs["history"]["count"] or not random or random["draws"] != 10000
                or random["size"] != len(result["matches"])
                or not all(0 <= random[k] <= 100 for k in ("up_tail","median_tail"))):
            raise ValueError(f"{iv} 历史对照异常")
        print(iv, "closed", int(bars[-1][0]), "matches", len(result["matches"]),
              "history", refs["history"]["count"], "draws", random["draws"])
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
                   or r["horizon"] != HORIZONS[r["interval"]] or not 1<=r["count"]<=10 for r in rows)):
        raise ValueError("自动扫描未覆盖现货六周期")
    if any(not r.get('references') for r in rows):
        raise ValueError("缺少新版扫描对照")
    sitemap = public("sitemap.xml")
    for path in ["", "method"]+["history/"+iv for iv in PERIODS]:
        page = public(path)
        if ("相似分不代表上涨概率" not in page or "application/ld+json" not in page
                or "/"+path+"</loc>" not in sitemap or (path!="method" and "中位涨跌" not in page)):
            raise ValueError(f"文字页面未就绪 {path}")
    print("PAGES_OK 8 SCANS_OK 6")
    if live:
        verify_live(base, api)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("base", nargs="?", default="http://127.0.0.1:18742")
    parser.add_argument("--health", action="store_true", help="Only inspect a data-status JSON from stdin")
    parser.add_argument("--revision", default=None)
    parser.add_argument("--live", action="store_true", help="Also verify real-time updates and intrabar search")
    args = parser.parse_args()
    revision = args.revision or (Path(__file__).resolve().parent.parent / "REVISION").read_text().strip()
    if args.health:
        check(json.load(sys.stdin), revision)
    else:
        verify(args.base, revision, args.live)
