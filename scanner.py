"""Incremental UTC-close scanner. Isolated from the data writer and V1."""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
import sqlite3
from time import time
import numpy as np

import data
import engine

# Keep the array shape for existing clients, with one scan per interval.
WINDOWS = {
    '1M': (12,), '1w': (24,), '1d': (90,),
    '4h': (180,), '1h': (336,), '15m': (288,)
}
# This version is part of the cache key. Bump for algorithm changes.
VERSION = 'price-2'
ROOT = data.root()
LOG = logging.getLogger('scanner')


def now_ms():
    return int(time()*1000)


def horizon(n: int) -> int:
    return max(3, min(72, round(n*3/7)))


def scan_key(market, interval, length):
    return f'{VERSION}:{market}:{interval}:{length}'


def ranked(rows):
    """Rank on previous scores, never on how favorably a match turned out."""
    def rank(r):
        return (not r['rare'], r['percentile'] is not None,
                r['percentile'] if r['percentile'] is not None else r['score'],
                r['score'])
    return sorted(rows, key=rank, reverse=True)


def annotate(rows):
    # A consensus requires one shared time, not just a chain of pairwise intersections.
    for r in rows:
        others = [s for s in rows if s['market']==r['market']
                  and s['start'] <= r['end'] and r['start'] <= s['end']]
        points = {max(r['start'],s['start']) for s in others}
        best = []
        for p in sorted(points):
            active = {r['interval']:r}
            for s in others:
                if s['start'] <= p <= s['end']:
                    active.setdefault(s['interval'],s)
            if len(active)>len(best):
                best = list(active.values())
        r['consensus'] = dict(intervals=[s['interval'] for s in best],
                              start=max(s['start'] for s in best), end=min(s['end'] for s in best))
    return rows


class Scanner:
    def __init__(self, dbfile=None):
        self.dbfile = dbfile or ROOT/'scanner.sqlite3'
        self.dbfile.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as conn:
            conn.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS board (
                    key TEXT PRIMARY KEY, stamp TEXT, payload TEXT, saved INTEGER
                );
                CREATE TABLE IF NOT EXISTS scores (
                    key TEXT, time INTEGER, score REAL, PRIMARY KEY(key,time)
                ) WITHOUT ROWID;
            """)
        self.todo = []
        self.version = 0
        self.next_poll = 0
        self.current = None
        self.last_error = None
        self.failures = {}
        self.expected = None

    def db(self):
        return sqlite3.connect(self.dbfile,timeout=8)

    def results(self, market):
        keys = [scan_key(market, iv, n) for iv, (n,) in WINDOWS.items()]
        expected = self.expected
        with self.db() as conn:
            entries = conn.execute(
                "SELECT key,stamp,payload,saved FROM board WHERE key IN ("
                + ",".join("?" for _ in keys) + ")", keys).fetchall()
        rows = []
        updated = None
        for key,stamp,payload,saved in entries:
            if expected is not None and expected.get(key) != stamp:
                continue
            updated = max(updated or 0, saved)
            row = json.loads(payload)
            if row:
                rows.append(dict(row,saved=saved))
        return dict(rows=annotate(ranked(rows)), pending=len(self.todo), error=self.last_error,
                    updated=updated, version=self.version)

    def schedule(self, status):
        with self.db() as conn:
            have = dict(conn.execute('SELECT key,stamp FROM board'))
        jobs=[]
        expected={}
        for entry in status:
            itv = entry['interval']
            m = entry['market']
            if m != 'spot':
                continue
            if not entry['count'] or itv not in WINDOWS:
                continue
            stamp = ':'.join(str(entry.get(k)) for k in ('last_time','count','gaps','updated_at'))
            # Changing display depth invalidates summaries, not prior top-score calibration.
            stamp += f':top{engine.DEFAULT_COUNT}:refs1'
            n = WINDOWS[itv][0]
            if entry['count'] < 2*n+horizon(n):
                continue
            key = scan_key(m,itv,n)
            expected[key] = stamp
            if have.get(key)!=stamp and self.failures.get(key,0)<time():
                jobs.append((key,stamp,m,itv,n))
        priority = list(WINDOWS)
        jobs.sort(key=lambda j: priority.index(j[3]))
        self.expected = expected
        self.todo = jobs
        self.next_poll = time()+10

    def step(self):
        # Keep the running interval pending until its board row is committed.
        key,stamp,m,itv,n = self.todo[0]
        try:
            if self.current is None or self.current[0] != (m,itv,stamp):
                self.current = None
                self.current = ((m,itv,stamp),data.load(m,itv,auxiliary=False))
            a = self.current[1]
            if len(a)==0 or int(a[-1,0])!=int(stamp.split(':')[0]):
                return
            opts = dict(market=m,target=m,interval=itv,mode='price',length=n,
                        count=engine.DEFAULT_COUNT,horizon=horizon(n),end=int(a[-1,0]),min_score=0)
            with self.db() as conn:
                scores = conn.execute('SELECT time,score FROM scores WHERE key=? ORDER BY time DESC LIMIT 2000',(key,)).fetchall()
            calib = [dict(query_end=t, score=s) for t,s in scores]
            # Non-overlapping, strictly earlier historical queries warm up a new board.
            # Limit their expense for very long minute series.
            stride = n + opts['horizon']
            if not scores and len(a) < 500000:
                for i in np.linspace(2*stride,len(a)-stride,10,dtype=int) if len(a) >= 8*stride else []:
                    part=a[:i]
                    previous=engine.scan(part,part,{**opts,'end':int(part[-1,0])})
                    if previous:
                        calib.append(dict(query_end=int(part[-1,0]),score=float(previous['score'])))
            best=engine.scan(a,a,dict(opts,calibration=calib,with_references=True))
            if best:
                best.update(market=m, interval=itv, length=n, horizon=opts['horizon'],
                            query_end=int(a[-1,0]),rare=best['count']<10,
                            new=bool(scores and best.get('percentile') is not None and best['percentile']>=90
                                     and best['score']>scores[0][1]))
                best.setdefault('percentile',None)
            payload=json.dumps(best,ensure_ascii=False,allow_nan=False)
            with self.db() as conn:
                conn.execute('REPLACE INTO board VALUES(?,?,?,?)',(key,stamp,payload,now_ms()))
                if not scores:
                    conn.executemany('INSERT OR IGNORE INTO scores VALUES(?,?,?)',
                                     [(key,x['query_end'],x['score']) for x in calib])
                if best:
                    conn.execute('REPLACE INTO scores VALUES(?,?,?)',(key,int(a[-1,0]),best['score']))
                    conn.execute('DELETE FROM scores WHERE key=? AND time < (SELECT time FROM scores WHERE key=? ORDER BY time DESC LIMIT 1 OFFSET 2999)',(key,key))
            self.version += 1
            self.failures.pop(key,None)
            if not self.failures:
                self.last_error=None
        except Exception:
            LOG.exception('Failed scan %s',key)
            self.failures[key]=time()+300
            self.last_error=f'{m} · {itv} · {n} 根扫描失败，5 分钟后重试'
        finally:
            self.todo.pop(0)
            if not self.todo:
                self.current=None
