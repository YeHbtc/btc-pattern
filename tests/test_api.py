"""Exercise real TestClient lifespan, persistent scanner and queued matching offline."""
from collections import OrderedDict
from time import monotonic, sleep
import asyncio

from fastapi.testclient import TestClient
import numpy as np
import pytest

import data
import scanner
import server

API = '/api/v2'
# Exercise old custom lookbacks separately from the six scanner defaults.
PERIODS = {'1M': 6, '1w': 8, '1d': 30, '4h': 48, '1h': 168, '15m': 48}
FIXED = {'1M': (12,5), '1w': (24,10), '1d': (90,39),
         '4h': (180,72), '1h': (336,72), '15m': (288,72)}


def client_loop():
    # Ensure scheduled work from TestClient's worker threads is processed even
    # on CI hosts where asyncio's cross-thread socket wakeups are unavailable.
    loop = asyncio.new_event_loop()
    def tick():
        loop.call_later(.005, tick)
    tick()
    return loop


@pytest.fixture(scope='module')
def client(tmp_path_factory):
    base = tmp_path_factory.mktemp('btc-test-v2')
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv('BTC_DATA_DIR', str(base))
        mp.setenv('BTC_V1_DB', str(data.ROOT/'btc.sqlite3'))
        # These values are snapshotted on import, unlike data.root().
        mp.setattr(scanner, 'ROOT', base)
        mp.setattr(server, 'ROOT', base)
        mp.setattr(server, 'limits', OrderedDict())
        data.bootstrap()
        # 2024 seed has hourly and higher bars only. Include a finite 15m
        # test range earlier than the seed so it never overwrites seed values.
        t = 1672531200000 + np.arange(900)*900000
        p = 17000. + np.sin(np.arange(len(t)) / 5)*12
        v = np.ones_like(p)
        data.store('spot', np.column_stack((t, p, p+2, p-2, p+1, v, p, 8*v,
                                            .5*v, t+900000-1)), '15m')
        with TestClient(server.app, backend_options={"loop_factory":client_loop}) as cli:
            assert server.app.state.jobs.board.dbfile.parent == base
            yield cli


def resolve(client, response, expected=200):
    assert response.status_code == 202
    payload = response.json()
    assert payload['pending']
    deadline = monotonic()+15
    while monotonic()<deadline:
        response = client.get(f"{API}/matches/{payload['id']}")
        if response.status_code != 202:
            assert response.status_code == expected, response.text[:500]
            return response.json()
        sleep(.025)
    pytest.fail('queued job exceeded 15 seconds')


def test_status_and_scanner(client):
    s = client.get(API+'/data-status')
    assert s.status_code == 200 and s.headers['cache-control']=='no-store'
    payload = s.json()
    assert payload['windows'] == {iv:[n] for iv,(n,h) in FIXED.items()}
    assert 'health' in payload
    assert {r['market'] for r in payload['rows']} == {'spot'}
    assert set(PERIODS) <= {r['interval'] for r in payload['rows'] if r['count']}
    for _ in range(300):
        board = client.get(API+'/scanner').json()
        if not board['pending'] and board['rows']:
            break
        sleep(.05)
    assert board['rows'] and not board['error']
    assert len({r['interval'] for r in board['rows']}) == len(board['rows'])
    for row in board['rows']:
        assert row['market']=='spot' and row['interval'] in PERIODS
        assert (row['length'],row['horizon']) == FIXED[row['interval']]
        assert 1<=row['count']<=10
        assert row['rare'] == (row['count']<10)
        assert row['end']<row['query_end']
        assert row['interval'] in row['consensus']['intervals']
        assert row['consensus']['start'] <= row['consensus']['end']
    # A cached board can be reopened without starting new scans.
    assert scanner.Scanner().results('spot')['rows']


@pytest.mark.parametrize('interval', FIXED)
def test_interval_defaults(interval):
    n, h = FIXED[interval]
    opts = server.Search(interval=interval)
    assert (opts.length,opts.horizon) == (n,h)
    assert scanner.horizon(n) == h
    assert server.Search(interval=interval,horizon=2).length == n
    assert server.Search(interval=interval,length=24).horizon == 10
    assert server.Search(interval=interval,length=24,horizon=2).horizon == 2


def test_scan_queue_omits_legacy_and_outdated_cache(tmp_path):
    board = scanner.Scanner(tmp_path/'scanner.sqlite3')
    with board.db() as db:
        for key in ('price-1:spot:1h:336', scanner.scan_key('spot','1h',168)):
            db.execute('INSERT INTO board VALUES(?,?,?,?)', (key,'old','{}',1))
    assert board.results('spot')['updated'] is None
    entries = [dict(market='spot',interval=iv,count=1000,last_time=1000,gaps=0,updated_at=2)
               for iv in FIXED]
    board.schedule(entries)
    assert [(iv,n) for _,_,_,iv,n in board.todo] == [(iv,n) for iv,(n,h) in FIXED.items()]
    with board.db() as db:
        for key,stamp,*_ in board.todo:
            db.execute('INSERT INTO board VALUES(?,?,?,?)', (key,stamp,'null',2))
    board.schedule(entries)
    assert not board.todo and board.results('spot')['updated'] == 2
    board.schedule([{**entries[0], 'last_time':2000}])
    assert len(board.todo)==1 and board.results('spot')['updated'] is None


def test_http_defaults_and_legacy_length(client):
    r=resolve(client,client.post(API+'/matches',json={'interval':'1h'}))
    assert r['options']['count']==10 and 1<=len(r['matches'])<=10
    assert len(r['query'])==336 and len(r['matches'][0]['future'])==72
    v=resolve(client,client.get(API+'/validation?interval=1d'))
    assert (v['options']['length'],v['options']['horizon'])==FIXED['1d']
    assert client.get(API+'/validation?interval=1d&length=6').status_code==422


@pytest.mark.parametrize('interval', PERIODS)
def test_allowed_intervals_and_open_bounds(client,interval):
    params = {'interval':interval,'limit':8}
    k = client.get(API+'/klines',params=params).json()['bars']
    assert len(k)==8 and all(len(row)==6 for row in k)
    assert client.get(API+'/klines',params={**params,'start':int(k[2][0]),
                      'end':int(k[5][0]),'limit':3}).json()['bars']==k[2:5]
    assert client.get(API+'/klines',params={**params,'end':int(k[5][0]),
                      'limit':3}).json()['bars']==k[3:6]
    cfg = {'interval':interval,'length':PERIODS[interval],'horizon':3}
    r=resolve(client,client.post(API+'/matches',json=cfg))
    assert r['options']['market']=='spot' and r['asof']==k[-1][0]
    assert len(r['query'])==cfg['length']
    if interval=='1M':
        assert not r['matches'] and r['warnings']  # 12 months cannot cover 2*6+3.
    else:
        assert r['matches']
        assert all(m['future'][-1][0] < r['query'][0][0] for m in r['matches'])


def test_causal_match_and_validation(client):
    cutoff=1730419200000  # 2024-11-01 UTC
    cfg={'end':cutoff,'interval':'1h','length':72,'horizon':24,'samples':6}
    orig=client.post(API+'/matches',json=cfg)
    r=resolve(client,orig)
    assert r['query_end']==r['query'][-1][0]==cutoff
    # Truncate history independently. Future rows exist in the test store.
    a=data.load('spot','1h',end=cutoff+1)
    assert data.load('spot','1h',start=cutoff+1,limit=1).size
    truncated=server.engine.match(a,a,r['options'])
    assert r['matches']==truncated['matches']
    assert r['id']==client.post(API+'/matches',json=cfg).json()['id']
    validation=resolve(client,client.post(API+'/validation',json=cfg))
    assert validation['id']!=r['id']
    assert validation['samples']==6
    assert all(validation['split']<=p['time']<=cutoff-24*data.HOUR for p in validation['points'])


def test_rejects_unknown_intervals_markets_and_bad_payloads(client):
    for path in ('/scanner','/klines','/validation'):
        assert client.get(API+path,params={'market':'um'}).status_code==422
    assert client.get(API+'/klines',params={'interval':'1m'}).status_code==422
    assert client.get(API+'/klines',params={'limit':2001}).status_code==422
    assert client.get(API+'/matches/not-found').status_code==404
    path=API+'/matches'
    for body in ({'interval':'1m'}, {'interval':'1mo'}, {'market':'um'},
                 {'dual':True}, {'target':'spot'}, {'length':6}, {'count':31},
                 {'horizon':501}, {'samples':101}, {'mode':'bad'}, {'weights':{}},
                 {'emphasis':[1]}, {'filters':{'oi':'up'}}, {'filters':{'from':2,'to':1}}):
        assert client.post(path,json=body).status_code==422, body
    assert client.post(path,content='{}').status_code==415
    assert client.post(path,json={'ignored':'x'*32000}).status_code==413
    early=resolve(client,client.post(path,json={'end':0}),422)
    assert early['detail']


def test_spot_csv_export_matches_public_bars(client):
    import csv
    response=client.get(API+'/export/1h')
    assert response.status_code==200
    assert response.headers['content-type'].startswith('text/csv')
    assert 'BTCUSDT-spot-1h.csv' in response.headers['content-disposition']
    rows=list(csv.DictReader(response.text.splitlines()))
    data_rows=client.get(API+'/klines?interval=1h&limit=2').json()['bars']
    assert len(rows)==8784+900//4  # Seed plus the complete fixture hours.
    for fields,bar in zip(rows[-2:],data_rows):
        values=[float(fields[k]) for k in ('open_time_ms','open','high','low','close','volume')]
        np.testing.assert_allclose(values,bar)
    assert client.get(API+'/export/1m').status_code==404
