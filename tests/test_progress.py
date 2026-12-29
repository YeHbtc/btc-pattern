"""Verify minute prefixes against the actual SQLite manifest and monthly Parquet files."""
from datetime import datetime, timezone
import numpy as np
import pytest

import data
import preview


def epoch(d):
    return int(datetime.fromisoformat(d).replace(tzinfo=timezone.utc).timestamp()*1000)


def rows(d, n):
    t = epoch(d)+np.arange(n)*data.MINUTE
    p = 22000 + np.arange(n)
    u = np.ones_like(p)
    return np.column_stack([t,p,p+5,p-2,p+1,u,p,2*u,.2*u,t+59999]).astype(float)


@pytest.fixture
def put(tmp_path,monkeypatch):
    monkeypatch.setenv('BTC_DATA_DIR',str(tmp_path))
    (tmp_path/'bars').mkdir()
    with data.database() as db:
        db.executescript(data.SCHEMA)
    def save(a):
        months = data._months(a[:,0])
        with data.database() as db, data.engine() as conn:
            for m in np.unique(months):
                data._save(db,conn,'spot','1m',str(m),data.validate(a[months==m],'1m'))
    yield save
    preview._cache.clear()


def test_week_crosses_year_and_shard_boundary(put):
    old = rows('2024-12-30',3020)
    now = rows('2025-01-06',3000)
    old[3000:,2] = 5e6
    put(np.vstack([old,now]))
    cutoff = int(now[-1,9])+1
    bar, tails, info = preview.build(old[:1],'1w',cutoff)
    assert info==dict(cutoff=cutoff,minutes=3000,total_minutes=10080,excluded=0)
    np.testing.assert_equal(bar[1:9],tails[0,1:9])
    assert tails[0,2]==old[2999,2] and tails[0,5]==3000
    assert bar[9]+1==cutoff and len(bar)==14
    # A late correction to an earlier shard must invalidate cached partials.
    old[4,2] = 1e6
    put(np.vstack([old,now]))
    assert preview.build(old[:1],'1w',cutoff)[1][0,2]==1e6


def test_leap_month_uses_proportional_complete_minutes(put):
    feb, mar = rows('2024-02-01',100), rows('2024-03-01',100)
    put(np.vstack([feb,mar]))
    _, tails, _ = preview.build(feb[:1],'1M',int(mar[-1,9])+1)
    assert tails[0,5]==100*29//31
    assert tails[0,9]+1==feb[100*29//31,0]


def test_do_not_fill_gaps_or_first_minute(put):
    a = rows('2025-01-01',45)
    put(np.delete(a,[2,35],axis=0))
    history = a[[0,15]]
    with pytest.raises(ValueError,match='第一分钟'):
        preview.build(history,'15m',int(a[30,0]))
    with pytest.raises(ValueError,match='缺失'):
        preview.build(history,'15m',int(a[38,0]))
    bar, tails, meta = preview.build(history,'15m',int(a[35,0]))
    assert meta['excluded']==1 and np.isnan(tails[0]).all()
    assert bar[5]==tails[1,5]==5
