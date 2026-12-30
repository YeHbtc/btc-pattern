"""Bounded, opt-in diagnostics. Keep at most one interval's bars in memory."""
import math
import numpy as np

import data
import engine
import validation as v
from scanner import WINDOWS, horizon


def _schedule(a, iv, through):
    # The slowest member defines the calendar and non-overlapping outcome blocks.
    n = WINDOWS[iv][0]
    h = horizon(n)
    stop = through
    times = []
    for i in range(len(a)-h-1,max(int(.8*len(a)),n-1)-1,-1):
        end = int(a[i,9])+1
        # Monthly and weekly candles can only both close on the first, a Monday.
        if iv=='1M' and engine.beijing_time(end).weekday()!=0:
            continue
        if a[i+h,9]>=stop:
            continue
        times.append(end)
        stop = end
        if len(times)==12:
            break
    return times[::-1]


def _trials(a, iv, times):
    n=WINDOWS[iv][0]
    h=horizon(n)
    cutoffs=a[:,9]+1
    positions=[int(t) for expected,t in zip(times,np.searchsorted(cutoffs,times))
               if max(n-1,int(.8*len(a)))<=t<len(a)-h and cutoffs[t]==expected]
    opts=dict(interval=iv,length=n,horizon=h,mode='price',count=10)
    results={}
    skipped=dict(gap=0,history=0,no_match=0)
    for _,q,picks,actual,baseline in v._trials(a,a,opts,positions,[h],skipped,{'price':0}):
        results[int(q[-1,9])+1]=(picks['price'][1],actual,baseline)
    return results


def _group(intervals, times, outcomes):
    rows={iv:[] for iv in intervals}
    points=[]
    for t in times:
        if any(t not in outcomes[iv] for iv in intervals):
            continue
        depth=min(len(outcomes[iv][t][0]) for iv in intervals)
        points.append(dict(time=t,count=depth))
        for iv in intervals:
            paths,actual,baseline=outcomes[iv][t]
            rows[iv].extend(v._observations(paths[:depth],actual,[len(actual)],baseline))
    # Conservative for the coarsest period: inputs overlap even when outcomes do not.
    n=WINDOWS[intervals[0]][0]
    block=max(math.ceil(len(times)**(1/3)),math.ceil((n+horizon(n))/horizon(n)))
    metrics=[dict(interval=iv,horizon=horizon(WINDOWS[iv][0]),**v._metric(rows[iv],len(times),block))
             for iv in intervals]
    return dict(samples=len(points),attempts=len(times),points=points,rows=metrics)


def compare(opts, limit):
    through=min(opts['through'],data.now())
    def load(iv, cap):
        a=data.load('spot',iv,end=through,limit=cap,auxiliary=False)
        return a[:np.searchsorted(a[:,9],through)]
    if opts['kind']=='modes':
        iv=opts['interval']
        n=WINDOWS[iv][0]
        cap=min(limit,v.MODE_BARS)
        a=load(iv,cap)
        frozen=dict(interval=iv,length=n,horizon=horizon(n),count=10,samples=v.MODE_SAMPLES)
        report=v.compare_modes(a,a,frozen,['price','candle','volume','elastic','combined','vector'])
    else:
        cap=min(limit,250000)
        full=list(WINDOWS)
        short=['1d','4h','1h','15m']
        monthly=_schedule(load('1M',cap),'1M',through)
        daily=_schedule(load('1d',cap),'1d',through)
        outcomes={}
        for iv in full:
            times=sorted(set(monthly+daily)) if iv in short else monthly
            outcomes[iv]=_trials(load(iv,cap),iv,times) if times else {}
        report=dict(groups=[_group(full,monthly,outcomes),_group(short,daily,outcomes)])
    return dict(report,kind=opts['kind'],through=through,bar_limit=cap)
