// Node 22.6+ with: node --experimental-strip-types --test tests/chartModel.test.mjs
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {advance, last, project} from '../src/chartModel.ts'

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
