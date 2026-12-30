"""BTC pattern research API. Run one Uvicorn worker per data directory."""
from __future__ import annotations
import os
for var in ('OPENBLAS_NUM_THREADS','OMP_NUM_THREADS','MKL_NUM_THREADS','NUMBA_NUM_THREADS'):
    os.environ[var]='1'

import asyncio
from collections import OrderedDict, deque
from contextlib import asynccontextmanager
import hashlib
import json
import io
import csv
import logging
from pathlib import Path
from queue import Empty, Queue
import threading
from time import time
from typing import Literal
from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.staticfiles import StaticFiles
from fastapi.responses import Response, StreamingResponse
from fastapi.middleware.gzip import GZipMiddleware
from pydantic import BaseModel, Field, ConfigDict, model_validator

import numpy as np

import data
import engine
import preview
from scanner import Scanner, ROOT, WINDOWS, horizon as default_horizon, now_ms
import validation
import research_pages
import comparisons

BASE = Path(__file__).resolve().parent
REVISION = (BASE/'REVISION').read_text().strip() if (BASE/'REVISION').is_file() else 'development'
LOG = logging.getLogger('btc')
Market = Literal['spot']
Mode = Literal['price','candle','volume','elastic','combined','vector']
MAX_HISTORY = int(os.getenv('BTC_VALIDATION_BARS','250000'))
MAX_RESULTS_BYTES=32*1024*1024


class Filters(BaseModel):
    model_config=ConfigDict(extra='forbid',populate_by_name=True)
    trend: Literal['up','down','flat','same']|None = None
    volatility: Literal['low','medium','high','same']|None = None
    volume: Literal['high','low','same']|None = None
    since:int|None=Field(default=None,alias='from',ge=0)
    to:int|None=Field(default=None,ge=0)
    pattern:str|None=Field(default=None,max_length=20)
    position:Literal['low','middle','high']|None=None
    ma:Literal['bull','bear','mixed']|None=None
    regime:Literal['same']|None=None


class Search(BaseModel):
    model_config=ConfigDict(extra='forbid',allow_inf_nan=False)
    market:Market='spot'
    interval:str='1h'
    length:int=Field(WINDOWS['1h'][0],ge=6,le=1000)
    end:int|None=Field(None,ge=0,le=4102444800000)
    count:int=Field(engine.DEFAULT_COUNT,ge=1,le=30)
    horizon:int=Field(default_horizon(WINDOWS['1h'][0]),ge=1,le=500)
    mode:Mode='price'
    preview:bool=False
    min_score:float=Field(0,ge=0,le=100)
    weights:dict[str,float]|None=None
    emphasis:Literal['uniform','recent','early','middle']|list[float]='uniform'
    filters:Filters=Field(default_factory=Filters)
    samples:int=Field(40,ge=5,le=100)

    @model_validator(mode='after')
    def valid(self):
        if self.interval not in WINDOWS:
            raise ValueError('未知 K 线周期')
        # Resolve omitted values after validation so explicit custom lengths,
        # including legacy monthly/weekly searches, keep working.
        if 'length' not in self.model_fields_set:
            self.length=WINDOWS[self.interval][0]
        if 'horizon' not in self.model_fields_set:
            self.horizon=default_horizon(self.length)
        if self.preview and (self.end is not None or self.length!=WINDOWS[self.interval][0]):
            raise ValueError('盘中预览仅支持当前时点与本周期的固定根数')
        if self.length<12 and (self.interval,self.length) not in [('1M',6),('1w',8)]:
            raise ValueError('请至少选择 12 根')
        if self.weights is not None and (set(self.weights)!=set(('price','candle','volume','elastic','volatility','change'))
              or any(not 0<=x<=100 for x in self.weights.values()) or sum(self.weights.values())==0):
            raise ValueError('权重组合无效')
        if isinstance(self.emphasis,list) and (len(self.emphasis)!=self.length or
                not all(0<=v<=100 for v in self.emphasis) or sum(self.emphasis)==0):
            raise ValueError('局部权重无效')
        if self.filters.pattern and self.filters.pattern not in engine.PATTERNS:
            raise ValueError('未知形态')
        if self.filters.since is not None and self.filters.to is not None and self.filters.since>self.filters.to:
            raise ValueError('筛选日期范围错误')
        return self


class Comparison(BaseModel):
    model_config=ConfigDict(extra='forbid')
    interval:Literal['1M','1w','1d','4h','1h','15m']
    kind:Literal['periods','modes']
    through:int=Field(ge=1,le=4102444800000)


def encode(value):
    return json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode()


def compute(opts, is_validation):
    if is_validation=='compare':
        return comparisons.compare(opts,MAX_HISTORY)
    opts=dict(opts)
    cutoff=opts.pop('_cutoff',None)
    live=opts.get('preview',False)
    if live and is_validation:
        raise ValueError('历史验证仅支持已收盘 K 线')
    end=opts.get('end')
    cap=MAX_HISTORY if is_validation else None
    history=query=data.load('spot',opts['interval'],end=end+1 if end is not None else None,limit=cap,auxiliary=False)
    if len(query)<opts['length']-int(live) or not len(history):
        raise ValueError('当前周期在所选时间之前的连续数据不足，请换用较短周期或等待回补。')
    saved = dict(opts)
    if live:
        current=data.now()//data.MINUTE*data.MINUTE
        if cutoff is not None and cutoff!=current:
            raise ValueError('分钟已切换，请刷新预览')
        bucket=int(data._bounds(np.array([current]),opts['interval'])[0][0])
        if int(history[-1,9])+1!=bucket:
            raise ValueError('上一根已收盘 K 线尚未同步，请稍后刷新预览')
        bar,partial,info=preview.build(history,opts['interval'],current)
        query=np.vstack((history[-(opts['length']-1):],bar))
        payload=engine.match(query,history,opts,partial=partial)
        payload['preview']=info
    elif is_validation:
        payload=validation.validate(query,history,opts)
        payload['bar_limit']=cap
    else:
        payload=engine.match(query,history,opts)
    payload['options']=saved
    payload['asof']=int(query[-1,0])
    payload['history_start']=int(history[0,0])
    return payload


class Work:
    """One bounded queue for CPU jobs. Interactive requests preempt idle scans."""
    def __init__(self):
        self.q=Queue(maxsize=6)
        self.results=OrderedDict()
        self.lock=threading.Lock()
        self.board=Scanner()
        self.stopped=threading.Event()
        self.thread=threading.Thread(target=self.run,name='compute',daemon=True)
        self.status_lock=threading.Lock()
        self.expires=0
        self.rows=[]

    def status(self):
        with self.status_lock:
            if time()>=self.expires:
                self.rows=data.status()
                self.expires=time()+5
            return self.rows

    def enqueue(self, body, check):
        opts=body.model_dump(exclude_none=True,by_alias=True)
        watched={body.interval}
        if check=='compare':
            if body.through>data.now():
                raise HTTPException(422,'请使用已收盘的截止时间')
            if body.kind=='periods':
                watched=set(WINDOWS)
                opts.pop('interval')
        elif body.preview:
            if check:
                raise HTTPException(422,'历史验证仅支持已收盘 K 线')
            opts['_cutoff']=data.now()//data.MINUTE*data.MINUTE
            watched.add('1m')
        else:
            opts.pop('preview')
        versions=[(r['interval'],r['count'],r['last_time'],r['gaps'],r['updated_at']) for r in self.status()
                  if r['interval'] in watched]
        key=hashlib.sha256(encode([check,opts,versions])).hexdigest()[:32]
        with self.lock:
            if key not in self.results:
                if self.q.full():
                    raise HTTPException(429,'计算队列已满，请稍后再试')
                self.results[key]=(202,b'')
                self.q.put_nowait((key,opts,check))
            return self.result(key)

    def result(self,key):
        entry=self.results.get(key)
        if entry is None:
            raise HTTPException(404,'结果已过期，请重新检索')
        status,buf=entry
        return Response(buf or encode({'id':key,'pending':True}),status,media_type='application/json')

    def run(self):
        while not self.stopped.is_set():
            try:
                key,opts,check=self.q.get_nowait()
            except Empty:
                try:
                    if self.board.todo:
                        self.board.step()
                    elif time()>self.board.next_poll:
                        self.board.schedule(self.status())
                    else:
                        self.stopped.wait(.15)
                except Exception:
                    LOG.exception('scanner schedule')
                    self.stopped.wait(5)
                continue
            try:
                self.board.current=None
                result=(200,encode(dict(compute(opts,check),id=key)))
            except (ValueError,LookupError) as exc:
                result=(422,encode({'detail':str(exc)[:200] or '历史数据不足'}))
            except Exception:
                LOG.exception('job failed %s',key)
                result=(500,encode({'detail':'任务未完成，请减少匹配长度或检查行情同步状态'}))
            with self.lock:
                self.results[key]=result
                self.results.move_to_end(key)
                while len(self.results)>60 or sum(len(v[1]) for v in self.results.values())>MAX_RESULTS_BYTES:
                    old=next((k for k,v in self.results.items() if v[0]!=202 and k!=key),None)
                    if old is None:
                        break
                    self.results.pop(old)
            self.q.task_done()


@asynccontextmanager
async def lifespan(app):
    data.bootstrap()
    jobs=Work()
    app.state.jobs=jobs
    jobs.thread.start()
    try:
        yield
    finally:
        jobs.stopped.set()
        jobs.thread.join(timeout=3)


app=FastAPI(lifespan=lifespan,docs_url=None,redoc_url=None,openapi_url=None)
app.add_middleware(GZipMiddleware,minimum_size=2048)
limits=OrderedDict()


@app.middleware('http')
async def guard(request:Request,call_next):
    if request.method=='POST' or '/export/' in request.url.path:
        if request.method=='POST' and not request.headers.get('content-type','').startswith('application/json'):
            return Response(status_code=415)
        size=request.headers.get('content-length','0' if request.method=='GET' else '')
        if not size.isdigit() or int(size)>32000:
            return Response(status_code=413)
        ip=request.client.host if request.client else ''
        bucket=limits.setdefault(ip,deque())
        limits.move_to_end(ip)
        if len(limits)>2048:
            limits.popitem(last=False)
        while bucket and bucket[0]<time()-60:
            bucket.popleft()
        if len(bucket)>=30:
            return Response(encode({'detail':'请求太频繁，请稍后重试'}),429,media_type='application/json')
        bucket.append(time())
    resp=await call_next(request)
    resp.headers['X-Content-Type-Options']='nosniff'
    if '/assets/' not in request.url.path:
        resp.headers['Cache-Control']='no-store'
    return resp


@app.get('/api/v2/data-status')
def status():
    return dict(rows=app.state.jobs.status(), health=data.health(), patterns=list(engine.PATTERNS),
                windows=WINDOWS,now=now_ms(),revision=REVISION,symbol="BTCUSDT")


@app.get('/api/v2/klines')
def klines(market:Market='spot',interval:str='1h',start:int|None=Query(None,ge=0,le=4102444800000),
           end:int|None=Query(None,ge=0,le=4102444800000),limit:int=Query(500,ge=1,le=2000)):
    if interval not in WINDOWS:
        raise HTTPException(422,'未知周期')
    arr=data.load(market,interval,start=start,end=end+1 if end is not None else None,
                  limit=limit,forward=start is not None,auxiliary=False)
    return {'bars':arr[:limit,:6].tolist()}



def csv_chunks(a):
    out=io.StringIO()
    writer=csv.writer(out)
    writer.writerow(('open_time_ms','open','high','low','close','volume','quote_volume',
                     'trades','taker_buy_base','close_time_ms'))
    for i,row in enumerate(a):
        writer.writerow([int(row[0]),*row[1:7],int(row[7]),row[8],int(row[9])])
        if i%2048==2047:
            yield out.getvalue()
            out.seek(0)
            out.truncate()
    yield out.getvalue()


@app.get('/api/v2/export/{interval}')
def export_csv(interval:str):
    if interval not in WINDOWS:
        raise HTTPException(404,'未知分析周期')
    a=data.load('spot',interval,auxiliary=False)
    return StreamingResponse(csv_chunks(a), media_type='text/csv', headers={
        'Content-Disposition':f'attachment; filename="BTCUSDT-spot-{interval}.csv"'})

@app.get('/api/v2/scanner')
def scanner(market:Market='spot'):
    return app.state.jobs.board.results(market)


@app.post('/api/v2/matches')
def matches(body:Search):
    return app.state.jobs.enqueue(body,False)


@app.post('/api/v2/compare')
def compare(body:Comparison):
    return app.state.jobs.enqueue(body,'compare')


@app.post('/api/v2/validation')
def validate(body:Search):
    return app.state.jobs.enqueue(body,True)


@app.get('/api/v2/validation')
def default_validation(market:Market='spot', interval:str='1h',length:int|None=Query(None,ge=6,le=1000),
                       horizon:int|None=Query(None,ge=1,le=500),mode:Mode='price'):
    if interval not in WINDOWS:
        raise HTTPException(422,'未知周期')
    options = {k:v for k,v in (('length', length), ('horizon', horizon)) if v is not None}
    try:
        body = Search(market=market,interval=interval,mode=mode,**options)
    except ValueError as exc:
        raise HTTPException(422,'该周期不支持所选匹配长度') from exc
    return validate(body)


@app.get('/api/v2/matches/{key}')
def result(key:str):
    return app.state.jobs.result(key)


def live_quote(market):
    try:
        quote=json.loads((ROOT/f'live-{market}.json').read_bytes())
        if isinstance(quote,dict) and type(quote.get('time')) is int and -2000<=data.now()-quote['time']<15000:
            return quote
    except (OSError,ValueError):
        pass
    return None


@app.get('/api/v2/events')
async def events(request:Request,market:Market='spot'):
    async def stream():
        previous=b''
        count=0
        while not await request.is_disconnected():
            quote=live_quote(market)
            payload=encode(dict(quote=quote,version=app.state.jobs.board.version))
            if payload!=previous or count%15==0:
                yield b'data: '+payload+b'\n\n'
                previous=payload
            count+=1
            await asyncio.sleep(1)
    return StreamingResponse(stream(),media_type='text/event-stream',headers={'X-Accel-Buffering':'no'})


dist=BASE/'web'/'dist'
research_pages.install(app,dist)
if dist.exists():
    app.mount('/',StaticFiles(directory=dist,html=True),name='web')
