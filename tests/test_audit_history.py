"""Offline history checks. Only disposable stores and output directories."""
import json

import numpy as np
import pytest

import data
import snapshot
from scripts import audit_history as audit


def minutes(start, count):
    t = start + np.arange(count) * data.MINUTE
    v = np.ones(count)
    return np.column_stack((t, v*10, v*12, v*8, v*11, v, v*10, 2*v, v, t+data.MINUTE-1))


def test_reference_grid():
    spans = list(audit.months(audit.START, audit.END))
    assert spans[0][0] == "2017-08" and spans[-1][0] == "2026-12"
    assert sum((r-l)//data.MINUTE for _,l,r in spans) == 4915588+8627
    assert all(s[2] == t[1] for s,t in zip(spans,spans[1:]))
    for iv in data.INTERVALS:
        opens = np.concatenate([audit.grid(iv,l,r,audit.START,audit.END)[0] for _,l,r in spans])
        assert opens[0]>=audit.START
        ends = data._bounds(opens,iv)[1]
        assert ends[-1]<=audit.END
        np.testing.assert_array_equal(ends[:-1],opens[1:])


def test_invalid_duplicate_unclosed_and_gap():
    a = minutes(audit.START,10)
    a[1,4] = 20
    a[2,7] = 3.5
    a[3,8] = 2
    a[4,9] -= 1
    a[5,1] = np.nan
    a[6] = a[7]
    a[[0,8]] = a[[8,0]]
    good, stats = audit.clean(a,"1m",audit.START+9*data.MINUTE)
    assert stats == dict(rows=10,invalid=5,duplicates=1,out_of_order=2,unclosed=1)
    assert good[:,0].tolist() == [audit.START,audit.START+8*data.MINUTE]
    info, details = audit.compare(good,data.EMPTY,np.array([audit.START]),"15m")
    assert info["incomplete_minutes"]==1 and info["compared"]==0
    assert details["incomplete_minutes"]==[[audit.START,audit.START,1]]


def test_week_across_month_and_native_disagreement(tmp_path,monkeypatch):
    root = tmp_path/"runtime"
    monkeypatch.setenv("BTC_DATA_DIR",str(root))
    snapshot.initialize()
    start = 1675036800000  # Monday 2023-01-30 UTC
    end = start+7*data.DAY
    a = minutes(start,7*1440)
    data.store("spot",a)
    stored = data.load("spot","1w")[:,:10]
    assert len(stored)==1
    stored[0,4] += .25
    stored[0,5] += 1
    data.store("spot",stored,"1w")
    q = root/"quarantine"
    q.mkdir()
    (q/"1m-test.jsonl").write_text(json.dumps({"raw":[start*1000]})+"\n{}\n",encoding="utf8")
    output = tmp_path/"report"
    result = audit.audit(root,output,start,end)
    assert result["baseline"] is None
    assert result["totals"]["1m"]["valid"]==10080
    assert result["totals"]["1m"]["quarantine_events"]==1
    assert result["unattributed_events"]==1
    assert result["totals"]["1w"]["compared"]==1
    assert result["totals"]["1w"]["mismatched"]==1
    assert result["totals"]["1M"]["skipped_boundary"]==2
    week = json.loads((output/"2023-01.json").read_text())["intervals"]["1w"]
    assert week["differences"]==[dict(open_ms=start, changes={
        "close":[11,11.25],"volume":[10080,10081]})]
    assert json.loads((output/"summary.json").read_text())==result
    np.testing.assert_array_equal(data.load("spot","1w")[:,:10],stored)
    with pytest.raises(FileExistsError):
        audit.audit(root,output,start,end)
    with pytest.raises(ValueError):
        audit.audit(root,root/"report",start,end)


def test_separate_missing_and_mismatch():
    a = minutes(audit.START,45)
    expected = a[::15,0]
    ref = data.aggregate(a,"1m","15m")[:2]
    ref[0,5] += 1e-10
    result, _ = audit.compare(np.delete(a,20,axis=0),ref,expected,"15m")
    assert result == dict(compared=1,mismatched=0,incomplete_minutes=1,missing_reference=1)
