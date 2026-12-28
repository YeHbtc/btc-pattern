export type Bar = number[]
export type Market = 'spot'
export type Dict = Record<string,any>
export const labels:Record<string,string> = {
  price:'价格走势',candle:'蜡烛形态',elastic:'时间弹性',volume:'量价关系',combined:'综合匹配',
  vector:'向量检索 · 实验',volatility:'波动率',change:'涨跌幅',spot:'现货',

}
export const modes=['price','candle','volume','elastic','combined','vector']
export const defaults = {price:35,elastic:20,candle:15,volume:15,volatility:10,change:5}
export const fmt=(n:number,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d}):'—'
export const pct=(n:number)=>Number.isFinite(n)?(n>0?'+':'')+fmt(n)+'%':'—'
export const dt=(n:number,long=true)=>n?new Date(n).toISOString().slice(0,long?16:10).replace('T',' '):'—'
export const inputDate=(n:number)=>n?dt(n).replace(' ','T'):''
export const utc=(s:string)=>s?Date.parse(s+'Z'):undefined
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
