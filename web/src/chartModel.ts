// UTC bar-open milliseconds. Keep the source prices and times separate from displayed coordinates.
export type Bar = number[]
export type Mapping = 'ratio' | 'vol' | 'raw' | 'percent'
export type Point = { time: number, candle: Bar, source: Bar, offset: number }
export type Landmark = { name: string, time: number, sourceTime: number, offset: number, price: number, pct: number, high: boolean }
export interface Inputs {
  query: Bar[]
  context: Bar[]
  history: Bar[]
  future: Bar[]
  actual: Bar[]
  interval: string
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

export function project(input: Inputs, mapping: Mapping, stretch: boolean) {
  const { query, context, actual, history, future, interval } = input
  const end = last(query)?.[0] ?? 0, q = last(query)?.[4] || 1, h = last(history)?.[4] || 1
  const percent = mapping === 'percent'
  const mainPrice = (p:number) => percent ? (p / q - 1) * 100 : p
  const hs = logStd(history), qs = logStd(query)
  const ratio = hs > 1e-10 && qs > 1e-10 ? qs / hs : 1
  const exponent = mapping === 'vol' ? ratio : 1
  const historyPrice = (p:number) => mapping === 'raw' ? p : mainPrice(q * Math.pow(p / h, exponent))
  const anchor = mainPrice(q)
  const prefix = context.filter(b => b[0] < (query[0]?.[0] ?? 0))
  const candles = [...prefix, ...query]
  const now = compress([...candles, ...actual], i => i < candles.length ? candles[i][0] : actual[i-candles.length][0], mainPrice)
  const grid = now.map(pt => pt.time)
  const match = !query.length ? [] : compress(history, i => {
    const slot = history.length > 1 ? Math.round(i / (history.length - 1) * (query.length - 1)) : query.length - 1
    return query[slot][0]
  }, historyPrice)
  const duration = stretch && history.length ? Math.max(1, Math.round(future.length * query.length / history.length)) : future.length
  function futureTime(i: number) {
    return advance(end, interval, Math.max(1, Math.round((i + 1) * duration / future.length)))
  }
  const next = match.length ? compress(future, futureTime, historyPrice, true) : []
  if (next.length) {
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
  return { anchor, exponent, now, match, next, grid, end, prefix:prefix.length, candles, levels }
}
