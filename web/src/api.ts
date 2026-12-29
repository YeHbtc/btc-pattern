export type Bar = number[]
export type Market = 'spot'
export type Dict = Record<string,any>
export type Quote = {
  time:number,price:number,high24?:number,low24?:number,volume24?:number,change24?:number,
  bars?:Record<string,Bar>
}
export type Feed = {
  quote:Readonly<{value:Quote|undefined}>,
  clock:Readonly<{value:number}>
}
export const labels:Record<string,string> = {
  price:'价格走势',candle:'蜡烛形态',elastic:'时间弹性',volume:'量价关系',combined:'综合匹配',
  vector:'向量检索 · 实验',volatility:'波动率',change:'涨跌幅',spot:'现货',

}
export const modes=['price','candle','volume','elastic','combined','vector']
export const defaults = {price:35,elastic:20,candle:15,volume:15,volatility:10,change:5}
export const fmt=(n:number,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d}):'—'
// Round at the UI boundary only. Quote payloads, exports and matches retain decimals.
const wholePrice=new Intl.NumberFormat('en-US',{maximumFractionDigits:0})
export const priceText=(value?:number)=>Number.isFinite(value)?wholePrice.format(value!):'—'
export const pct=(n:number)=>Number.isFinite(n)?(n>0?'+':'')+fmt(n)+'%':'—'
// Price bars and API boundaries always use exchange epoch milliseconds. Only
// format and parse wall-clock values here, independent of the browser's zone.
const beijingOffset = 8 * 60 * 60 * 1000
export function dt(ms:number,long=true) {
  if(!Number.isFinite(ms))return '—'
  const date=new Date(ms+beijingOffset)
  return Number.isFinite(date.getTime())?date.toISOString().slice(0,long?16:10).replace('T',' '):'—'
}
export const inputDate=(ms:number)=>Number.isFinite(ms)?dt(ms).replace(' ','T'):''
export function openAt(time:number,it:string){
  const d=new Date(time)
  if(it==='1M')return Date.UTC(d.getUTCFullYear(),d.getUTCMonth(),1)
  // Binance weeks start at 00:00 UTC on Mondays. Epoch day zero was a Thursday.
  if(it==='1w')return Date.UTC(d.getUTCFullYear(),d.getUTCMonth(),d.getUTCDate()-(d.getUTCDay()+6)%7)
  const size=({ '1d':86400, '4h':14400, '1h':3600, '15m':900 } as Record<string,number>)[it]*1000
  return Math.floor(time/size)*size
}
export function countdown(ms:number){
  const s=Math.max(0,Math.ceil(ms/1000)),days=Math.floor(s/86400)
  const parts=[Math.floor(s/3600)%24,Math.floor(s/60)%60,s%60]
  return (days?days+'天 ':'')+parts.map(v=>String(v).padStart(2,'0')).join(':')
}
export function utc(s:string) {
  if(!s)return undefined
  const ms=Date.parse(s+'+08:00')
  if(!Number.isFinite(ms))throw Error('请输入有效的北京时间')
  return ms
}
export function bjtDay(s:string,end:boolean):number {
  return utc(s+(end?'T23:59:59.999':'T00:00:00'))!
}

// Bookmarks created before the time-zone change have UTC month buckets.
// Rebuild their chart from the saved, ranked matches without mutating them.
export function bjtHeatmap(matches:Dict[]):Dict[] {
  const months=new Map<number,Dict>()
  for(const row of matches){
    const date=new Date(row.end+beijingOffset)
    const year=date.getUTCFullYear(),month=date.getUTCMonth()+1,key=year*100+month
    const current=months.get(key)
    if(current)current.count++
    else months.set(key,{year,month,count:1,best_start:row.start,best_end:row.end,score:row.score})
  }
  return [...months.values()].sort((a,b)=>a.year-b.year||a.month-b.month)
}
export const side=(x:number)=>x>0?'pos':x<0?'neg':''
export const url=(path:string)=>new URL('api/v2/'+path,document.baseURI).href
export const queryString=(params:Dict)=>new URLSearchParams(Object.entries(params).filter(([,v])=>v!==undefined).map(([k,v])=>[k,String(v)])).toString()
export async function api(path:string,body?:Dict,signal?:AbortSignal):Promise<any>{
  const r=await fetch(url(path),{signal,...(body?{method:'POST',body:JSON.stringify(body),headers:{'Content-Type':'application/json'}}:{})})
  const v=await r.json().catch(()=>null)
  if(!r.ok || !v){
    const message=v?.detail
    throw new Error((Array.isArray(message)?message[0]?.msg:message) || '行情服务暂不可用 · '+r.status)
  }
  if(r.status===202 && v.pending){
    await new Promise(done=>setTimeout(done,450))
    return api('matches/'+v.id,undefined,signal)
  }
  return v
}
export async function bars(market:Market, interval:string, range:Dict):Promise<Bar[]>{
  return (await api('klines?'+queryString({market,interval,...range}))).bars
}
export function download(name:string,text:string,mime='application/json'){
  const href=URL.createObjectURL(new Blob([text],{type:mime}))
  const a=document.createElement('a')
  a.href=href;a.download=name;a.click()
  setTimeout(()=>URL.revokeObjectURL(href),500)
}
export type Bookmark={id:string,created:number,note:string,index:number,result:Dict,actual:Bar[]}
export const saveBook=(item?:Bookmark,remove?:string)=>new Promise<Bookmark[]>((resolve,reject)=>{
  const open=indexedDB.open('btc-pattern',1)
  open.onupgradeneeded=()=>open.result.createObjectStore('book',{keyPath:'id'})
  open.onerror=()=>reject(open.error)
  open.onsuccess=()=>{
    const db=open.result, tx=db.transaction('book','readwrite'),store=tx.objectStore('book')
    if(item)store.put(JSON.parse(JSON.stringify(item)))
    if(remove)store.delete(remove)
    const all=store.getAll()
    tx.oncomplete=()=>{resolve(all.result.sort((a,b)=>b.created-a.created));db.close()}
    tx.onabort=()=>{reject(tx.error);db.close()}
  }
})

export const timeframes = ['1M','1w','1d','4h','1h','15m']
export const timeframe:Record<string,string>={'1M':'月 K','1w':'周 K','1d':'日 K','4h':'4H','1h':'1H','15m':'15m'}
