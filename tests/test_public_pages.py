"""Plain HTTP must work without rendering JS, even during scanner warmup."""
import json
import re
from types import SimpleNamespace
from xml.etree import ElementTree
import pytest
from fastapi.testclient import TestClient
import server

@pytest.fixture
def public(monkeypatch):
    record = dict(interval='1h', query_end=1704067200000, saved=1704070800000, count=4,
                  median=-1.25, mean=0.0, up_rate=50, best=3.42, worst=-4.33, up=2, down=2,
                  references={'history':dict(count=420, up_rate=51.25, median=.5, mean=.4),
                              'regime':None, 'random':None})
    rows = [dict(interval='1h', market='spot', count=900, last_time=record['query_end'],
                 first_time=1609459200000, stale=False, gaps=3)]
    jobs = SimpleNamespace(status=lambda:rows,
             board=SimpleNamespace(results=lambda market:dict(rows=[record])))
    monkeypatch.setattr(server.app.state,'jobs',jobs,raising=False)
    return TestClient(server.app),rows

def test_public_method_and_discovery(public):
    c,_ = public
    paths = ['/', '/method'] + ['/history/'+i for i in server.WINDOWS]
    sitemap = c.get('/sitemap.xml')
    assert sitemap.status_code==200
    root = ElementTree.fromstring(sitemap.content)
    assert {node.text for node in root.findall('.//{*}loc')} == {'http://testserver'+path for path in paths}
    assert 'Sitemap: http://testserver/sitemap.xml' in c.get('/robots.txt').text
    assert c.get('/history/1m').status_code==404
    for path in paths:
        r=c.get(path)
        assert r.status_code==200
        html=r.text
        assert '相似分不代表上涨概率' in html and '北京时间' in html and 'BTCUSDT' in html
        assert 'rel="canonical"' in html and 'name="description"' in html
        meta=json.loads(re.search(r'<script type="application/ld\+json">(.*?)</script>',html,re.S)[1])
        assert meta['url']=='http://testserver'+path
        if path=='/':
            assert 'id="app"' in html and 'type="module"' in html and '/history/15m' in html
        if path in ['/', '/history/1h']:
            assert '2024-01-01 08:00' in html and '-1.25%' in html
        if path=='/history/1h':
            assert '51.25%' in html and '样本极少' in html and '-4.33%' in html
    assert '10,000' in c.get('/method').text

def test_pending_stale_and_untrusted_host(public):
    c,rows=public
    rows[0]['stale']=True
    assert '滞后' in c.get('/history/1h').text
    rows[0]['last_time']+=3600000
    body=c.get('/history/1h').text
    assert '-1.25%' not in body and '更新' in body
    assert '<evil>' not in c.get('/method', headers={'host':'bad<evil>.example'}).text
    assert 'evil.test' not in c.get('/method',headers={'x-forwarded-host':'evil.test'}).text
