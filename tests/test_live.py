"""Offline Binance combined-stream fixtures. No exchange calls or account keys."""
import asyncio
import json
from unittest.mock import Mock, patch

import numpy as np
import pytest

import data
import ingest


MIDNIGHT = ingest.date_ms("2024-03-01")
NOW = MIDNIGHT+2500


def ticker(event=NOW, **fields):
    payload = dict(e="24hrTicker", E=event, s="BTCUSDT", c="100", h="115",
                   l="85", v="648.71", P="-1.20")
    return {"stream":"btcusdt@ticker", "data":{**payload, **fields}}


def candle(iv, event=NOW, closed=False, **fields):
    left, right = data._bounds(np.array([event-data.MINUTE if closed else event]), iv)
    k = dict(t=int(left[0]), T=int(right[0]-1), i=iv, x=closed, s="BTCUSDT",
             o="99", h="110", l="90", c="101", v="10", n=5, q="1000", V="3")
    return {"stream":"btcusdt@kline_"+iv, "data":dict(e="kline", E=event,
            s="BTCUSDT", k={**k, **fields})}


def test_combined_stream_and_quote_fields():
    expected = {"btcusdt@ticker", *("btcusdt@kline_"+iv for iv in data.INTERVALS)}
    assert set(ingest.STREAM["spot"].split("?streams=")[1].split("/")) == expected
    feed = ingest.LiveQuote()
    for iv in data.NATIVE:
        assert feed.update(candle(iv), NOW) is None
    assert feed.snapshot(NOW) is None  # Higher bars cannot supply the current price.
    feed.update(ticker(), NOW)
    quote = feed.snapshot(NOW)
    assert set(quote["bars"]) == set(data.NATIVE)
    for iv, bar in quote["bars"].items():
        assert bar==[candle(iv)["data"]["k"]["t"],99,110,90,101,10]
    assert quote["bars"]["1w"][0] == ingest.date_ms("2024-02-26")
    assert quote["bars"]["1M"][0] == MIDNIGHT
    assert quote["price"]==100 and quote["time"]==NOW
    assert (quote["high24"],quote["low24"],quote["volume24"],quote["change24"]) == (115,85,648.71,-1.2)
    assert feed.update(candle("1m", NOW+200), NOW+200) is None
    assert feed.snapshot(NOW+200)["price"]==101
    assert "1m" not in feed.snapshot(NOW+200)["bars"]


def test_expiry_is_per_stream_and_rollover_drops_old_candle():
    feed = ingest.LiveQuote()
    before = MIDNIGHT-1000
    feed.update(ticker(before),before)
    feed.update(candle("1M",before),before)
    assert "1M" in feed.snapshot(before)["bars"]
    assert not feed.snapshot(NOW)["bars"]
    assert feed.update(candle("1M",NOW,True),NOW) is None
    feed.update(candle("1M",NOW+1),NOW+1)
    assert feed.snapshot(NOW+1)["bars"]["1M"][0] == MIDNIGHT
    later = NOW+ingest.LIVE_TTL+1
    assert feed.snapshot(later) is None
    feed.update(candle("1m",later),later)
    assert feed.snapshot(later)==dict(price=101,time=later,bars={})


@pytest.mark.parametrize("bad", [
    ticker(c="NaN"), ticker(v=-1), ticker(h=90), ticker(P="inf"),
    candle("1M",t=MIDNIGHT+1), candle("15m",T=MIDNIGHT+15*data.MINUTE),
    candle("1h",x="true"), candle("1d",v=-1), candle("1w",o=True),
    candle("1h",l="105"), candle("1m",s="ETHUSDT"), candle("1m",i="1M"),
    candle("1m",closed=True,V="11"),
])
def test_reject_bad_updates_without_polluting_quote(bad):
    feed = ingest.LiveQuote()
    feed.update(ticker(NOW-1),NOW)
    old = feed.snapshot(NOW)
    with pytest.raises(ValueError):
        feed.update(bad,NOW)
    assert feed.snapshot(NOW)==old


def test_closed_minute_only_and_no_time_regression():
    feed = ingest.LiveQuote()
    feed.update(ticker(NOW-100),NOW)
    assert feed.update(candle("1m",x=True),NOW) is None  # Premature close flag.
    assert feed.update(candle("1m",NOW,True),NOW).tolist()==[
        [MIDNIGHT-data.MINUTE,99,110,90,101,10,1000,5,3,MIDNIGHT-1]]
    assert feed.update(candle("1m",NOW,True),NOW) is None
    for bad in [ticker(NOW-200,c=98), ticker(NOW+3000), ticker(s="ETHUSDT"),
                candle("4h",NOW-20_000),candle("1h",NOW,True)]:
        assert feed.update(bad,NOW) is None
    assert feed.snapshot(NOW)["time"] == NOW-100
    assert feed.snapshot(NOW)["price"] == 100


def test_atomic_file_and_failed_write(tmp_path,monkeypatch):
    monkeypatch.setenv("BTC_DATA_DIR",str(tmp_path))
    feed = ingest.LiveQuote()
    feed.update(ticker(),NOW)
    path = tmp_path/"live-spot.json"
    quote = feed.snapshot(NOW)
    ingest._publish("spot",quote)
    with patch.object(ingest.os,"replace",side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            ingest._publish("spot",None)
    assert json.loads(path.read_text())==quote
    assert list(tmp_path.iterdir())==[path]


def test_listen_persists_only_closed_minutes_and_clears_on_disconnect(tmp_path,monkeypatch):
    monkeypatch.setenv("BTC_DATA_DIR",str(tmp_path))
    monkeypatch.setattr(data,"now",lambda:NOW)
    store = Mock()
    monkeypatch.setattr(data,"store",store)
    monkeypatch.setattr(data,"event",Mock())
    packets = iter([ticker(),candle("1m",NOW-1),candle("15m",NOW,True),
                    *[candle(iv,NOW+1) for iv in data.NATIVE],candle("1m",NOW,True)])
    path = tmp_path/"live-spot.json"
    class Socket:
        async def __aenter__(self):
            return self
        async def __aexit__(self,*exc):
            pass
        async def recv(self):
            packet = next(packets,None)
            if packet is None:
                assert set(json.loads(path.read_text())["bars"])==set(data.NATIVE)
                raise ConnectionError("fixture")
            return json.dumps(packet)
    async def stop(delay):
        raise asyncio.CancelledError
    with patch("websockets.asyncio.client.connect",return_value=Socket()) as connect, \
            patch.object(asyncio,"sleep",stop), pytest.raises(asyncio.CancelledError):
        asyncio.run(ingest.listen("spot"))
    assert connect.call_count==store.call_count==1
    assert store.call_args.args[1][0,0]==MIDNIGHT-data.MINUTE
    assert store.call_args.kwargs=={"fill_only":True}
    assert json.loads(path.read_text()) is None
