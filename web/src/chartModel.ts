// UTC bar-open milliseconds. Keep the source prices and times separate from displayed coordinates.
export type Bar = number[]
export type Mapping = 'ratio' | 'vol' | 'raw' | 'percent'
export type Point = { time: number, candle: Bar, source: Bar, offset: number }
export type Landmark = { name: string, time: number, sourceTime: number, offset: number, price: number, pct: number, high: boolean }
export type Sample = {
  rank:number, selected:boolean, end:number, closes:{time:number,value:number}[]
}
export const comparisonStroke='rgba(166,166,166,0.15)'

// Logical endpoints are inclusive. Negative indices leave empty space on the
// left without creating prices before listing or shortening the query.
const marketSlots=120
const followingSlots=Math.round(marketSlots*3/7)
export function marketRange(end:number) {
  return {from:end-marketSlots+1, to:end+followingSlots}
}
export function fullRange(prefix:number,end:number,final:number) {
  const view=marketRange(end)
  return {from:Math.min(view.from,prefix-2),to:Math.max(view.to,final+2)}
}
export interface Inputs {
  query: Bar[]
  context: Bar[]
  history: Bar[]
  future: Bar[]
  actual: Bar[]
  interval: string
  matches?: {bars?:Bar[],future?:Bar[]}[]
}

export const last = <T>(x: T[]) => x[x.length - 1]

export function advance(ms: number, interval: string, n: number) {
  if (interval === '1M') {
    const d = new Date(ms)
    return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + n, 1)
  }
  const unit = ({ m: 60, h: 3600, d: 86400, w: 604800 } as Record<string, number>)[interval.slice(-1)]
  if (!unit || !(Number(interval.slice(0,-1)) > 0)) throw new Error('无效周期')
  return ms + n * Number(interval.slice(0,-1)) * unit * 1000
}

// A brush sets the right edge of the preset window. Never shorten the
// query near the start of the data or silently bridge a missing candle.
export function endingWindow(candles:Bar[], endIndex:number, length:number, interval:string) {
  const first=endIndex-length+1
  if(!Number.isInteger(length)||length<1||first<0||!candles[first]||!candles[endIndex])return null
  for(let i=first+1;i<=endIndex;i++){
    if(candles[i][0]!==advance(candles[i-1][0],interval,1))return null
  }
  return {start:candles[first][0],end:candles[endIndex][0],length}
}

function logStd(bars: Bar[]) {
  if (bars.length < 3) return 0
  const mean = Math.log(last(bars)[4] / bars[0][4]) / (bars.length - 1)
  let sum = 0
  for (let i = 1; i < bars.length; i++) {
    sum += (Math.log(bars[i][4] / bars[i - 1][4]) - mean) ** 2
  }
  return Math.sqrt(sum / (bars.length - 1))
}

function mapped(bar: Bar, f: (price:number) => number) {
  return [bar[0], f(bar[1]), f(bar[2]), f(bar[3]), f(bar[4]), bar[5]]
}

function marketPrice(mapping: Mapping, anchor: number) {
  return (price:number) => mapping==='percent' ? (price / anchor - 1) * 100 : price
}

// A tick belongs to its own layer. Never append it to the brushable candles,
// the query's volatility estimate or the replay series. A minute snapshot and
// its live counterpart share the same exchange open time.
export function projectLive(input: Pick<Inputs,'query'|'interval'|'actual'> & {
  liveBar?: Bar, preview?: boolean, replay?: boolean
}, mapping: Mapping): Point|undefined {
  const {query,interval,liveBar,preview,replay,actual}=input
  const anchor=last(query)
  if(replay || actual.length || !liveBar || !anchor || !Number.isFinite(anchor[4]) || anchor[4]<=0)return
  const [time,open,high,low,close,volume]=liveBar
  const offset=preview ? 0 : 1
  if(time!==(preview ? anchor[0] : advance(anchor[0],interval,1)))return
  if(![time,open,high,low,close,volume].every(Number.isFinite) || volume<0 || low<=0
    || low>Math.min(open,close) || high<Math.max(open,close))return
  return {time,source:liveBar,candle:mapped(liveBar,marketPrice(mapping,anchor[4])),offset}
}

// A compressed slot contains the real OHLC extremes of all source candles within it.
// Expanded paths retain sparse candles, never inserting fictitious candles.
function compress(bars: Bar[], slot: (i:number) => number, price: (x:number) => number, isFuture = false) {
  const points: Point[] = []
  bars.forEach((bar, i) => {
    const time = slot(i), prev = last(points)
    const source = prev?.time === time ? [
      bar[0], prev.source[1], Math.max(prev.source[2], bar[2]), Math.min(prev.source[3], bar[3]),
      bar[4], prev.source[5] + bar[5],
    ] : bar
    if (prev?.time === time) points.pop()
    points.push({ time, candle: mapped(source, price), source, offset: isFuture ? i + 1 : i + 1 - bars.length })
  })
  return points
}

// Use exactly the same compression, close anchor and future slot rules for a
// sample regardless of whether it is selected as candles or drawn as a line.
function historyPath(query:Bar[], interval:string, history:Bar[], future:Bar[], mapping:Mapping, stretch:boolean, qs:number) {
  const end=last(query)?.[0] ?? 0, q=last(query)?.[4] || 1, h=last(history)?.[4] || 1
  const mainPrice=marketPrice(mapping,q)
  const hs=mapping==='vol'?logStd(history):0
  const ratio = hs > 1e-10 && qs > 1e-10 ? qs / hs : 1
  const exponent = mapping === 'vol' ? ratio : 1
  const historyPrice = (p:number) => mapping === 'raw' ? p : mainPrice(q * Math.pow(p / h, exponent))
  const match = !query.length ? [] : compress(history, i => {
    const slot = history.length > 1 ? Math.round(i / (history.length - 1) * (query.length - 1)) : query.length - 1
    return query[slot][0]
  }, historyPrice)
  const duration = stretch && history.length ? Math.max(1, Math.round(future.length * query.length / history.length)) : future.length
  function futureTime(i: number) {
    return advance(end, interval, Math.max(1, Math.round((i + 1) * duration / future.length)))
  }
  const next = match.length ? compress(future, futureTime, historyPrice, true) : []
  return {match,next,exponent,duration:next.length?duration:0,historyPrice,futureTime}
}

export function project(input: Inputs, mapping: Mapping, stretch: boolean) {
  const { query, context, actual, history, future, interval, matches=[] } = input
  const end = last(query)?.[0] ?? 0, q = last(query)?.[4] || 1, h = last(history)?.[4] || 1
  const mainPrice = marketPrice(mapping,q)
  const anchor = mainPrice(q)
  const prefix = context.filter(b => b[0] < (query[0]?.[0] ?? 0))
  const candles = [...prefix, ...query]
  const now = compress([...candles, ...actual], i => i < candles.length ? candles[i][0] : actual[i-candles.length][0], mainPrice)
  const grid = now.map(pt => pt.time)
  const qs=mapping==='vol'?logStd(query):0
  const chosen=historyPath(query,interval,history,future,mapping,stretch,qs)
  const {match,next,exponent,historyPrice,futureTime}=chosen
  let duration=chosen.duration
  const samples:Sample[]=[]
  if(match.length){
    const endTime=last(history)[0]
    let active=matches.findIndex(r=>r.bars===history)
    if(active<0)active=matches.findIndex(r=>r.bars?.length && last(r.bars)[0]===endTime && r.bars[0][0]===history[0][0])
    samples.push({rank:active<0?1:active+1,selected:true,end:endTime,closes:[]})
    for(let i=0;active>=0 && i<matches.length && samples.length<10;i++){
      const {bars,future:after}=matches[i]
      if(i===active || !bars?.length)continue
      const path=historyPath(query,interval,bars,after??[],mapping,stretch,qs)
      duration=Math.max(duration,path.duration)
      // Keep the same mapped close when a sample switches between candles
      // and a comparison line. Only its follow-up extends beyond this point.
      samples.push({rank:i+1,selected:false,end:last(bars)[0],
        closes:[last(path.match),...path.next].map(p=>({time:p.time,value:p.candle[4]}))})
    }
    samples.sort((a,b)=>a.rank-b.rank)
  }
  if (duration) {
    const times = new Set(grid)
    for (let i = 1; i <= duration; i++) times.add(advance(end, interval, i))
    grid.splice(0, grid.length, ...Array.from(times).sort((a, b) => a-b))
  }
  const levels: Landmark[] = []
  if (next.length) {
    function annotate(name: string, i: number, high: boolean) {
      if (i < 0) return
      const raw = future[i][high ? 2 : 3]
      levels.push({ name, time: futureTime(i), sourceTime: future[i][0], offset: i + 1,
        price: historyPrice(raw), pct: (raw / h - 1) * 100, high })
    }
    function extreme(bars:Bar[], high:boolean) {
      return bars.reduce((j, b, i) => (high ? b[2] > bars[j][2] : b[3] < bars[j][3]) ? i : j, 0)
    }
    const upper = history[extreme(history, true)][2], lower = history[extreme(history, false)][3]
    annotate('最高', extreme(future, true), true)
    annotate('最低', extreme(future, false), false)
    let peak = h
    annotate('首回落 ≥1%', future.findIndex(b => {
      const retraced = b[3] <= peak * .99
      peak = Math.max(peak, b[2])
      return retraced
    }), false)
    annotate('破前高', future.findIndex(b => b[2] > upper), true)
    annotate('破前低', future.findIndex(b => b[3] < lower), false)
  }
  return { anchor, exponent, now, match, next, grid, end, prefix:prefix.length, candles, levels, samples }
}
