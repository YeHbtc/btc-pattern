import json
from queue import Queue
from threading import Lock
import pytest
from fastapi import HTTPException

import server
import data
from test_engine import sample, H


def test_preview_api_contract_and_cache(monkeypatch):
    opts = server.Search(preview=True, interval='1M')
    assert opts.length == 12
    with pytest.raises(ValueError):
        server.Search(preview=True, interval='1M', length=6)
    with pytest.raises(ValueError):
        server.Search(preview=True, end=100)
    work = object.__new__(server.Work)
    work.q, work.results, work.lock = Queue(6), {}, Lock()
    db = [{'interval':'1m','count':1,'last_time':200,'gaps':0,'updated_at':1}]
    work.status = lambda: db
    now = [1234567800000]
    monkeypatch.setattr(data,'now',lambda:now[0])
    with pytest.raises(HTTPException) as exc:
        work.enqueue(opts, True)
    assert exc.value.status_code==422 and work.q.empty()
    def submit(o):
        return json.loads(work.enqueue(o,False).body)['id']
    closed = server.Search(interval='1M')
    normal = submit(closed)
    p = submit(opts)
    assert submit(opts)==p!=normal
    now[0]+=60000
    assert submit(opts)!=p and submit(closed)==normal
    db[0]['updated_at']+=1
    submit(opts)
    assert work.q.qsize()==4


def test_compute_does_not_persist_or_mix_intrabar_with_closed(monkeypatch):
    a = sample(1200)
    t = int(a[-1,0])+H
    monkeypatch.setattr(data,'load',lambda *args,**kw:a)
    monkeypatch.setattr(data,'now',lambda:t+123456)
    bar = a[-1].copy()
    bar[0],bar[4],bar[9] = t, bar[1], t+119999
    def build(rows, iv, cutoff):
        assert cutoff == t+120000 and iv=='1h' and rows is a
        return bar, a.copy(), dict(cutoff=cutoff,minutes=2,total_minutes=60,excluded=0)
    monkeypatch.setattr(server.preview,'build',build)
    opts = server.Search(preview=True,interval='1h').model_dump(exclude_none=True)
    with pytest.raises(ValueError):
        server.compute(opts, True)
    with pytest.raises(ValueError):
        server.compute(dict(opts,_cutoff=t+60000),False)
    p = server.compute(opts,False)
    c = server.compute(dict(opts,preview=False),False)
    assert p['preview']['minutes']==2 and 'preview' not in c
    assert p['asof']==t and c['asof']==t-H
    assert c['query'][1:]==p['query'][:-1]
    assert len(c['query'])==len(p['query'])==336
    assert p['matches'] and c['matches']
    assert all(m['future'][-1][0]<p['query'][0][0] for m in p['matches'])


def test_expired_sse_quotes_not_served(tmp_path,monkeypatch):
    monkeypatch.setattr(server, 'ROOT', tmp_path)
    monkeypatch.setattr(data, 'now', lambda:1000000)
    file = tmp_path/'live-spot.json'
    for t in (985000,1002001,None,'1000000',False):
        file.write_text(json.dumps({'time':t,'price':10}))
        assert server.live_quote('spot') is None
    file.write_text(json.dumps({'time':999999,'price':11}))
    assert server.live_quote('spot')['price']==11
