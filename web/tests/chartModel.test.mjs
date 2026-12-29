// Node 22.6+ with: node --experimental-strip-types --test tests/chartModel.test.mjs
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {advance, endingWindow, last, project, projectLive, comparisonStroke} from '../src/chartModel.ts'
import {bjtDay, bjtHeatmap, dt, inputDate, utc} from '../src/api.ts'

const hour = 3600000
const start = Date.UTC(2024, 1, 1)
const bars=(t,x)=>x.map((c,i)=>[t+i*hour,c-1,c+1,c-2,c,10])
const query=bars(start,[99,101,100])
const history=bars(0,[30,38,35,40])
const future=bars(history.length*hour,[39,44,43,37])
const opts={query,history,future,interval:'1h',context:[...bars(start-hour,[92]), ...query],actual:[]}

test('ratio, percentage and volatility modes join at the query close',()=>{
  for(const m of ['ratio','percent','vol']){
    const {now,match,next,anchor,levels}=project(opts,m,false)
    assert.equal(now.length,4)
    assert.equal(last(now).candle[4],anchor)
    assert.equal(last(match).candle[4],anchor)
    assert.equal(last(match).time,last(query)[0])
    assert.equal(next[0].time,last(query)[0]+hour)
    assert.equal(next[0].source[0],future[0][0])
    assert.equal(levels[0].offset,2)
    assert.equal(levels[0].pct,12.5)
  }
  assert.equal(project(opts,'ratio',false).next[0].candle[4],97.5)
  assert.equal(project(opts,'raw',false).next[0].candle[4],39)
})

test('compressed candle paths preserve OHLC highs, lows, volume and closing price',()=>{
  const {match,next}=project(opts,'raw',true)
  assert.equal(match.length,query.length)
  assert.deepEqual(match[1].candle.slice(1),[37,39,33,35,20])
  assert.equal(next.length,3)
  assert.equal(last(next).time,last(query)[0]+3*hour)
  assert.equal(last(next).source[4],last(future)[4])
})

test('expansion keeps candle count and replay cannot change the mapped history',()=>{
  const longer={...opts,query:bars(start,[101,102,103,104,105,123])}
  const a=project(longer,'vol',true)
  const b=project({...longer,actual:bars(start+6*hour,[540,210,110])},'vol',true)
  assert.deepEqual(a.match,b.match)
  assert.deepEqual(a.next,b.next)
  assert.equal(a.match.length,history.length)
  assert.equal(last(a.next).time,last(longer.query)[0]+6*hour)
  assert.equal(new Set(b.grid).size,b.grid.length)
})

test('monthly timestamps roll over by calendar month',()=>{
  assert.equal(advance(Date.UTC(2023,11,1),'1M',3), Date.UTC(2024,2,1))
  for(const pair of [['1m',60000],['4h',hour*4],['3d',hour*72],['1w',hour*168]]){
    assert.equal(advance(start,pair[0],2),start+2*pair[1])
  }
})

test('empty or missing history remains safe for selecting new ranges',()=>{
  assert.deepEqual(project({...opts,history:[],future:[]},'ratio',false).levels,[])
  assert.deepEqual(project({...opts,query:[]},'raw',false).match,[])
})

test('Beijing wall times round trip without moving exchange bar boundaries',()=>{
  const midnight=Date.UTC(2024,11,31,16)
  assert.equal(dt(midnight-1),'2024-12-31 23:59')
  assert.equal(dt(midnight,false),'2025-01-01')
  assert.equal(inputDate(midnight),'2025-01-01T00:00')
  assert.equal(bjtDay('2025-01-01',false),midnight)
  assert.equal(bjtDay('2024-12-31',true),midnight-1)
  assert.equal(utc(inputDate(midnight)),midnight)
  assert.equal(utc(''),undefined)
  assert.equal(dt(null),'—')
  assert.equal(inputDate(undefined),'')
  const first=Date.UTC(2024,11,1)
  const next=advance(first,'1M',1)
  assert.equal(dt(next),'2025-01-01 08:00')
  assert.equal(utc(inputDate(next)),Date.UTC(2025,0,1))
  assert.equal(dt(Date.UTC(2017,7,17,4)),'2017-08-17 12:00')
})

test('saved match month buckets follow Beijing time and preserve ranked order',()=>{
  const t=Date.UTC(2024,11,31,16)
  const ranked=[{start:t-hour,end:t},{start:t-2*hour,end:t-hour},{start:t,end:t+hour}]
  const map=bjtHeatmap(ranked)
  assert.deepEqual(map.map(m=>[m.year,m.month,m.count,m.best_end]),[[2024,12,1,t-hour],[2025,1,2,t]])
})

test('fixed brush matches up to the right edge without crossing gaps or shortening',()=>{
  const series=bars(start,Array.from({length:200},(_,i)=>100+i))
  const window=endingWindow(series,181,168,'1h')
  assert.deepEqual(window,{start:series[14][0],end:series[181][0],length:168})
  assert.equal(endingWindow(series,166,168,'1h'),null)
  assert.equal(endingWindow(series,200,168,'1h'),null)
  assert.equal(endingWindow(series.toSpliced(118,1),181,168,'1h'),null)
  const months=Array.from({length:6},(_,i)=>[advance(start,'1M',i)])
  assert.deepEqual(endingWindow(months,5,6,'1M'),{start,end:months[5][0],length:6})
})

test('live candle shares the first future slot without entering the brush or historical projection',()=>{
  const liveBar=Object.freeze([start+3*hour,100,112,98,105,27])
  for(const mapping of ['ratio','percent','vol','raw']){
    const state={...opts,liveBar}
    const before=project(opts,mapping,true)
    const tick=projectLive(state,mapping)
    assert.equal(tick.time,before.next[0].time)
    assert.equal(tick.offset,1)
    assert.equal(tick.source,liveBar)
    assert.equal(tick.candle[5],27)
    if(mapping==='percent'){
      for(const [i,v] of [0,12,-2,5].entries())assert.ok(Math.abs(tick.candle[i+1]-v)<1e-9)
    }else assert.deepEqual(tick.candle,liveBar)
    const after=project(state,mapping,true)
    assert.deepEqual(after,before)
    assert.equal(last(after.candles),last(query))
    assert.equal(endingWindow(after.candles,after.candles.length,3,'1h'),null)
  }
})

test('preview keeps the matched snapshot and uses its close as the percentage anchor across ticks',()=>{
  const snapshot=structuredClone(query)
  const baseline=project(opts,'percent',false)
  for(const close of [103,97]){
    const state={...opts,preview:true,liveBar:[last(query)[0],99,105,96,close,42]}
    const tick=projectLive(state,'percent')
    assert.equal(tick.time,baseline.end)
    assert.equal(tick.offset,0)
    assert.ok(Math.abs(tick.candle[4]-(close-100))<1e-9)
    assert.equal(tick.candle[5],42)
    assert.deepEqual(project(state,'percent',false),baseline)
  }
  assert.deepEqual(query,snapshot)
  assert.equal(last(baseline.now).candle[4],0)
  assert.equal(last(baseline.now).source[5],10)
})

test('hide live data in replay, on stale or invalid input, and during the interval handoff',()=>{
  const time=start+3*hour
  const liveBar=[time,100,105,98,102,0]
  const get=overrides=>projectLive({...opts,liveBar,...overrides},'ratio')
  assert.equal(get({}).candle[5],0)
  for(const overrides of [
    {replay:true},{actual:bars(time,[101])},{query:[]},{liveBar:undefined},{preview:true},
    {preview:true,replay:true,liveBar:last(query)},{liveBar:last(query)},
    {liveBar:[time+hour,...liveBar.slice(1)]},{liveBar:[time,100,105,98,102]},
    {liveBar:[time,100,105,98,Infinity,12]},{liveBar:[time,100,105,98,102,-1]},
    {liveBar:[time,100,99,98,102,42]},{liveBar:[time,100,105,101,102,42]},
  ])assert.equal(get(overrides),undefined)
})

test('each live interval follows its exchange boundary across year end',()=>{
  const year=Date.UTC(2025,0,1)
  for(const [interval,anchor,end] of [
    ['1M',Date.UTC(2024,11,1),year],['1w',Date.UTC(2024,11,30),Date.UTC(2025,0,6)],
    ['1d',year-24*hour,year],['4h',year-4*hour,year],['1h',year-hour,year],['15m',year-hour/4,year],
  ]){
    const liveBar=[end,99,105,95,100,20]
    const state={...opts,interval,query:bars(anchor,[99]),liveBar}
    assert.equal(projectLive(state,'raw').time,end)
    assert.equal(projectLive({...state,preview:true},'raw'),undefined)
    assert.equal(projectLive({...state,preview:true,query:bars(end,[101])},'raw').time,end)
  }
})

const samples=Array.from({length:10},(_,i)=>{
  const t=start-(i+1)*30*hour,q=20+i*10
  const history=bars(t,[q,q-2,q+4,q+1])
  return {bars:history,future:bars(t+4*hour,[q-4,q,q+7,q+3])}
})
function showing(matches,i){
  return {...opts,matches,history:matches[i].bars,future:matches[i].future}
}

test('ten ranked samples use one full candle path and nine neutral follow-up curves',()=>{
  const ranks=samples.map((_,i)=>i+1)
  assert.equal(comparisonStroke,'rgba(166,166,166,0.15)')
  const state=showing(samples,1)
  const model=project({...state,history:structuredClone(state.history)},'ratio',false)
  assert.deepEqual(model.samples.map(s=>s.rank),ranks)
  assert.deepEqual(model.samples.filter(s=>s.selected).map(s=>s.rank),[2])
  assert.equal(model.samples[1].selected,true)
  assert.equal(model.samples[1].closes.length,0)
  assert.equal(model.match.length,query.length)
  assert.equal(model.match[0].time,query[0][0])
  assert.equal(last(model.match).source[4],last(samples[1].bars)[4])
  assert.equal(model.samples.filter(s=>s.closes.length).length,9)
  for(const s of model.samples.filter(s=>!s.selected)){
    const row=samples[s.rank-1]
    assert.equal(s.selected,false)
    assert.equal(s.end,last(row.bars)[0])
    assert.equal(s.closes.length,1+row.future.length)
    assert.deepEqual(s.closes[0],{time:model.end,value:100})
    assert.ok(s.closes.slice(1).every(p=>p.time>model.end))
    assert.equal(last(s.closes).value,100*(last(row.future)[4]/last(row.bars)[4]))
    assert.equal(last(s.closes).time,last(model.grid))
  }
})

test('switching selected rank preserves mapped prices and the full elastic time axis',()=>{
  const short={bars:bars(0,[42,48]),future:bars(2*hour,[47,54,52,50])}
  const mixed=[samples[0],short,samples[2]]
  for(const mode of ['ratio','percent','raw','vol']){
    const first=project(showing(mixed,0),mode,true)
    assert.equal(last(first.grid),last(query)[0]+6*hour)
    assert.equal(last(first.next).time,last(query)[0]+3*hour)
    for(const i of [1,2]){
      const switched=project(showing(mixed,i),mode,true)
      assert.deepEqual(switched.grid,first.grid)
      assert.deepEqual(switched.now,first.now)
      assert.equal(switched.samples[i].selected,true)
      assert.deepEqual(first.samples[i].closes,[last(switched.match),...switched.next].map(p=>({time:p.time,value:p.candle[4]})))
      assert.deepEqual(switched.samples[0].closes,[last(first.match),...first.next].map(p=>({time:p.time,value:p.candle[4]})))
      assert.equal(first.samples[i].closes[0].value,mode==='raw'?last(mixed[i].bars)[4]:mode==='percent'?0:100)
    }
  }
})

test('follow-up lines leave original bars, replay timestamps and selected statistics unchanged',()=>{
  const input=showing(samples.slice(0,4),1)
  const copy=structuredClone(input)
  for(const mode of ['ratio','vol','percent','raw']){
    const initial=project(input,mode,false)
    for(const actual of [[],bars(start+3*hour,[130]),bars(start+3*hour,[130,90,100])]){
      const replay=project({...input,actual},mode,false)
      const selected=project({...input,actual,matches:[]},mode,false)
      assert.deepEqual(replay.samples,initial.samples)
      for(const k of ['levels','anchor','exponent','candles','now','grid','match','next']){
        assert.deepEqual(replay[k],selected[k])
      }
    }
  }
  assert.deepEqual(input,copy)
})

test('a sample with no follow-up contributes only the anchor',()=>{
  const rows=[samples[0],{...samples[1],future:[]}]
  const model=project(showing(rows,0),'percent',false)
  assert.deepEqual(model.samples[1].closes,[{time:model.end,value:0}])
  assert.equal(last(model.grid),last(model.next).time)
})

test('partial rankings are not padded, replay and live ticks never affect other sample curves',()=>{
  const input=showing(samples.slice(0,3),2)
  const before=project(input,'vol',false)
  assert.equal(before.samples.length,3)
  assert.equal(project(opts,'ratio',false).samples.length,1)
  assert.equal(project({...opts,history:[]},'ratio',false).samples.length,0)
  assert.deepEqual(project({...input,actual:bars(start+3*hour,[500,300])},'vol',false).samples,before.samples)
  assert.deepEqual(project({...input,liveBar:[start+3*hour,100,500,99,400,81]},'vol',false),before)
  const many=[...samples,...samples]
  assert.equal(project(showing(many,0),'ratio',false).samples.length,10)
})
