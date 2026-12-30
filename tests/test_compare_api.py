"""A common event means exactly the same closed UTC instant, even for weekly bars."""
import json
import numpy as np
import pytest
from pydantic import ValidationError
import server
import engine


def test_request_is_bounded_and_cannot_accept_preview():
    req = dict(kind='modes', interval='1h', through=1735000000000)
    assert server.Comparison(**req).interval == '1h'
    for extra in [dict(interval='1m'),dict(kind='x'),dict(through=-1),dict(samples=1000),dict(preview=True)]:
        with pytest.raises(ValidationError):
            server.Comparison(**{**req,**extra})


def make_bars(iv):
    # End early enough that real system time cannot change the fixture.
    if iv == '1M':
        t=np.arange('2010-01','2025-01',dtype='datetime64[M]').astype('datetime64[ms]').astype('int64')
    else:
        base=1262563200000 if iv=='1w' else 1262304000000
        t=np.arange(base,1735689600000,engine._step(iv))[-70000:]
    x=np.zeros((len(t),14))
    x[:,0]=t
    x[:,9]=engine._close_exclusive(t,iv)-1
    x[:,1:5]=(400+np.sin(np.arange(len(t))/12))[:,None]
    x[:,5]=10
    return x


def test_comparisons_only_use_available_closes(monkeypatch):
    def load(market,interval,*,end,limit,auxiliary):
        assert market=='spot' and end==1735689600000 and limit<=250000
        return make_bars(interval)[-limit:]
    monkeypatch.setattr(server.data,'load',load)
    body=dict(kind='periods',interval='1h',through=1735689600000)
    report=server.compute(body,'compare')
    assert [len(group['rows']) for group in report['groups']]==[6,4]
    for group in report['groups']:
        assert all(r['n']==group['samples'] for r in group['rows'])
        for point in group['points']:
            assert point['time']<body['through']
            if len(group['rows'])==6:
                date=engine.beijing_time(point['time'])
                assert date.weekday()==0 and date.day==1 and date.hour==8
    assert report['groups'][1]['samples']>0
    json.dumps(report, allow_nan=False)
    m=server.compute({**body,'interval':'1M','kind':'modes'},'compare')
    assert len(m['rows'])==6 and m['samples']<=10
    assert all(r['n']==m['samples'] for r in m['rows'])
