"""Deterministic fixtures: no network, external credentials or production writes."""
import json
import numpy as np
import pytest

import engine as e
from validation import validate, _bootstrap

H = 3_600_000
START = 1_609_459_200_000
DEFAULT = dict(length=24, interval='1h', horizon=12, count=10, mode='price')


def sample(n=1500, seed=42):
    rng = np.random.default_rng(seed)
    a = np.full((n,14), np.nan)
    a[:, 0] = START + np.arange(n) * H
    a[:, 4] = np.exp(10 + rng.normal(0, .003, n).cumsum())
    a[:, 1] = np.r_[a[0,4], a[:-1,4]]
    a[:, 2] = np.maximum(a[:,1], a[:,4]) * 1.001
    a[:, 3] = np.minimum(a[:,1], a[:,4]) * .999
    a[:, 5] = rng.uniform(1, 2, n)
    a[:, 6] = a[:, 5] * a[:, 4]
    a[:, 7] = rng.integers(10, 1000, n)
    a[:, 8] = a[:, 5] * rng.random(n)
    a[:, 9] = a[:, 0] + H - 1
    return a


def assert_causal(m):
    windows = sorted(m['matches'], key=lambda b:b['start'])
    last = 0
    for row in windows:
        assert row['start'] > last
        t = np.array(row['bars']+row['future'])[:,0]
        assert np.all(np.diff(t)==H)
        last = t[-1]
    assert last < m['query'][0][0]


@pytest.mark.parametrize('mode',e.MODES)
def test_all_modes_causal_and_consistent(mode):
    a = sample()
    options = {**DEFAULT, 'mode':mode, 'end':int(a[999,0])}
    r = e.match(a, a, options)
    cut = e.match(a[:1000],a[:1000],options)
    assert r == cut
    json.dumps(r,allow_nan=False)
    assert len(r['matches'])==10
    assert_causal(r)
    scores = [m['score'] for m in r['matches']]
    assert scores==sorted(scores,reverse=True)
    for m in r['matches']:
        assert 0<=m['score']<=100
        assert m['score']==pytest.approx(sum(m['parts'][k]*w for k,w in r['weights'].items()),abs=.005)
        p = m['bars'][-1][4]
        assert m['ret']==pytest.approx(100*(m['future'][-1][4]/p-1),abs=.000001)
        assert m['mae']<=0<=m['mfe']
    assert sum(h['count'] for h in r['heatmap'])==10
    final = r['stats'][-1]
    assert final['up_rate']==round(100*final['up']/final['count'],3)
    assert final['up']==sum(m['ret']>0 for m in r['matches'])


def test_duplicate_exact_match_and_gap():
    a=sample()
    a[100:124,1:9]=a[-24:,1:9]
    hit=e.match(a,a,DEFAULT)['matches'][0]
    assert hit['start']==int(a[100,0])
    assert hit['score']==pytest.approx(100,abs=.005)
    for removed in (100,115,123,125,135):
        g=np.delete(a,removed,axis=0)
        match=e.match(g,g,DEFAULT)
        assert match['matches'][0]['start']!=int(a[100,0])
        assert_causal(match)
    a[190,4]=np.nan
    report=e.match(a,a,DEFAULT)
    assert report['matches'][0]['start']==int(a[100,0])
    assert all(not m['start']<=a[190,0]<=m['future'][-1][0] for m in report['matches'])
    with pytest.raises(ValueError,match='查询窗口'):
        e.match(np.delete(a,-2,axis=0),a,DEFAULT)


def test_no_future_outcome_changes_score():
    a=sample()
    # Restrict to one candidate, so the next candle cannot enter another candidate.
    opts={**DEFAULT,'filters':{'from':int(a[0,0]), 'to':int(a[23,0])}}
    first=e.match(a,a,opts)['matches'][0]
    a[24:36,1:5]*=2
    second=e.match(a,a,opts)['matches'][0]
    assert first['ret']!=second['ret']
    assert first['score']==second['score']
    assert first['parts']==second['parts']


def test_validated_position_ma_pattern_and_empty_filters():
    a=sample()
    found=e.match(a,a,{**DEFAULT,'filters':{'position':'high','ma':'bull','trend':'up'}})
    assert found['matches']
    for m in found['matches']:
        x=np.asarray(m['bars'])
        high,low=x[:,2].max(),x[:,3].min()
        assert x[-1,4] > low+(high-low)*2/3
        assert x[-1,4] > x[-5:,4].mean() > x[-20:,4].mean()
        assert m['regime']['trend']=='上涨'
    f=e.match(a,a,{**DEFAULT,'filters':{'pattern':'波动收缩'}})
    assert f['matches'] and all('波动收缩' in m['pattern']['tags'] for m in f['matches'])
    none=e.match(a,a,{**DEFAULT,'min_score':100})
    assert not none['matches'] and none['warnings']


def test_aligned_peer_and_gaps():
    a=sample()
    b=sample(seed=43)
    missing=np.delete(b,110,axis=0)
    r=e.match(a,a,{**DEFAULT,'peer':missing})
    assert_causal(r)
    for m in r['matches']:
        assert not m['start']<=a[110,0]<=m['end']
    with pytest.raises(ValueError,match='同期查询'):
        e.match(a,a,{**DEFAULT,'peer':b[:-1]})
    assert_causal(e.match(a,b,DEFAULT))


def test_dtws_and_elastic_length_resampling():
    a=sample()
    for n in (18,24,30):
        a[50:50+n,1:5]=np.interp(np.linspace(0,23,n),np.arange(24),a[-24:,4])[:,None]
        opts={**DEFAULT,'mode':'elastic','filters':{'from':a[50,0],'to':a[49+n,0]}}
        r=e.match(a,a,opts)
        assert r['matches'][0]['length']==n
        assert_causal(r)
    r=e.match(a,a,{**DEFAULT,'mode':'combined','emphasis':[1]*12+[5]*12, 'weights':{'elastic':1}})
    assert r['weights']=={'elastic':1}
    assert e._elastic(a[:50,4],a[:50,4],'recent')==pytest.approx(1)


def test_calendar_boundaries_and_small_samples():
    a=sample(93)
    a[:,0]=np.arange('2017-01','2024-10',dtype='datetime64[M]').astype('datetime64[ms]').astype(int)
    opts={**DEFAULT,'interval':'1M','length':6,'horizon':3}
    r=e.match(a,a,opts)
    assert r['matches'] and len(r['matches'])<10
    assert r['warnings']
    assert e.horizons('1M',3)==[1,3]
    assert 42 in e.horizons('4h',48)
    assert not e.continuous(np.delete(a,4,axis=0),6,'1M')[0]
    with pytest.raises(ValueError,match='没有波动'):
        x=a.copy();x[:,1:5]=42
        e.match(x,x,opts)


def test_beijing_filter_and_month_year_rollover():
    # 2021-01-01 00:00 in Beijing is still December in the exchange calendar.
    midnight = START-8*H
    a=sample()
    a[:,[0,9]] -= 48*H
    opts={**DEFAULT,'filters':{'from':midnight-23*H, 'to':midnight}}
    result=e.match(a,a,opts)
    assert [m['end'] for m in result['matches']]==[midnight]
    assert [(r['year'],r['month']) for r in result['heatmap']]==[(2021,1)]
    assert e.beijing_time(midnight-1).year==2020
    # UTC monthly close calculation must not follow the display timezone.
    assert e._close_exclusive(np.asarray(START),'1M')==START+31*24*H
    a=sample(700)
    a[:,[0,9]] -= (8+len(a)-DEFAULT['horizon']-1)*H
    report=validate(a,a,{**DEFAULT,'samples':5})
    assert report['last']==midnight
    assert [(r['year'],r['n']) for r in report['years']]==[(2020,4),(2021,1)]


def test_calibration_is_prior_only():
    a=sample()
    earlier=[dict(query_end=t,score=0) for t in a[:120:24,0]]
    contaminated=earlier+[dict(query_end=a[-1,0],score=100)]
    scan=e.scan(a,a,{**DEFAULT,'calibration':contaminated})
    assert scan['calibration_n']==5 and scan['percentile']==100
    assert e.scan(a,a,DEFAULT)['percentile'] is None


def test_walk_forward_is_time_ordered_and_reproducible():
    a=sample(2700)
    opts={**DEFAULT,'samples':30,'end':int(a[2399,0])}
    report=validate(a,a,opts)
    assert report==validate(a[:2400],a[:2400],opts)
    json.dumps(report,allow_nan=False)
    assert report['split']==a[1920,0]
    assert report['samples']==30
    assert all(report['split']<=p['time']<=opts['end']-12*H for p in report['points'])
    row=report['metrics'][-1]
    assert [r['k'] for r in row['top']]==[1,5,10]
    assert sum(r['n'] for r in report['by_score'])==report['samples']
    assert row['flat_mae']==pytest.approx(np.mean([abs(p['actual']) for p in report['points']]),abs=.000002)
    assert 0<=row['brier']<=1 and row['delta_ci'][0]<=row['delta_ci'][1]
    assert _bootstrap([1.]*3,2) is None
    assert _bootstrap([.125]*50,3)==[.125,.125]
    # Modifying all bars after the first as-of time changes only its actual result.
    first=report['points'][0]
    a[a[:,0]>first['time'],1:5]*=1.05
    altered=validate(a,a,opts)['points'][0]
    assert first['predicted']==altered['predicted'] and first['actual']!=altered['actual']


def test_walk_forward_gap_and_insufficient_data():
    a=sample(2000)
    gap=np.delete(a,1605,axis=0)
    report=validate(gap,gap,{**DEFAULT,'samples':20})
    assert 0<report['skipped']['gap']<20
    empty=validate(a,a,{**DEFAULT,'samples':5,'min_score':100})
    assert empty['samples']==0 and empty['metrics'][-1]['delta_ci'] is None
    with pytest.raises(ValueError,match='末尾'):
        validate(a[:30],a[:30],DEFAULT)


def test_sparse_focus_and_partial_window_rejection():
    weights=np.zeros(1000)
    weights[527]=1.
    assert e._emphasis(weights,224).sum()==pytest.approx(1)
    with pytest.raises(ValueError,match='权重'):
        e._emphasis(np.zeros(20),25)
    with pytest.raises(ValueError,match='权重'):
        e.match(sample(),sample(),{**DEFAULT,'mode':'combined','weights':{'price':0}})


def test_market_outages_never_enter_future_statistics():
    a=sample(4500)
    # Probe the first and last windows around historical outages.
    legacy=np.delete(a,np.r_[120:170,500:900,2900:2920],axis=0)
    for n in (12,48,168,336):
        r=e.match(legacy,legacy,{**DEFAULT,'length':n})
        assert r['matches']
        assert_causal(r)
        assert r['excluded']>0
