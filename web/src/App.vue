<script setup lang="ts">
import {ref, shallowRef, reactive, shallowReactive, computed, onMounted, onUnmounted, defineAsyncComponent, nextTick} from 'vue'
import {ScanLine,Layers3,History,Database,ArrowRight,BookmarkPlus,BookMarked,Download,SlidersHorizontal,RotateCcw,Search,ChevronRight,RefreshCw,TriangleAlert,X,Play,Pause,StepForward,FolderOpen,ChevronDown} from 'lucide-vue-next'
import PatternChart from './PatternChart.vue'
import MarketHeadline from './MarketHeadline.vue'
import PreviewInfo from './PreviewInfo.vue'
import {advance,sampleColor} from './chartModel'
import {timeframes,timeframe,api,labels,bars,defaults,saveBook,modes,dt,pct,inputDate,fmt,side,utc,bjtDay,bjtHeatmap,url,download,openAt,type Bar,type Dict,type Market,type Bookmark,type Quote} from './api'

const AnalysisPlot=defineAsyncComponent(()=>import('./AnalysisPlot.vue'))
const pages=['行情分析','历史验证','数据中心']
const icons=[Layers3,History,Database]
const page=ref(1), market:Market='spot', interval=ref('1h')
const quickModes=modes.filter(m=>m!=='vector')
const sampleLimit=10
const rail=ref<HTMLElement>()
const previewTabs=reactive(new Set<string>())
const inspect=shallowRef<{row:Dict,from:string}|undefined>()
const preview=computed(()=>page.value===1&&!inspect.value&&previewTabs.has(interval.value))
const data=shallowRef<Dict>({rows:[],patterns:[],windows:{}})
const board=shallowRef<Dict>({rows:[]}), live=shallowRef<Quote>()
const clock=ref(Date.now()),feed={quote:live,clock}
const quoteFresh=(time:number,now:number)=>now-time>=-2000&&now-time<15000
let offset=0, secondsTimer:number
const minute=()=>Math.floor(clock.value/60000)*60000
const books=ref<Bookmark[]>([]), drawer=ref(false), message=ref(''), feedError=ref('')
const busy=ref(false), pendingReport=ref(false), playing=ref(false)
const rows=computed<Dict[]>(()=>data.value.rows.filter((r:Dict)=>r.market===market))
const status=computed(()=>rows.value.find(r=>r.interval===interval.value))
const lengthFor=(it:string)=>data.value.windows[it]?.[0]
const fixedLength=computed<number>(()=>lengthFor(interval.value))
const horizon=(n:number)=>Math.max(3,Math.min(72,Math.round(n*3/7)))
const hierarchy=computed(()=>timeframes.map(it=>({
  it, length:lengthFor(it), status:rows.value.find(r=>r.interval===it),
  best:board.value.rows.find((b:Dict)=>b.interval===it && b.length===lengthFor(it))
})))
const consensus=computed(()=>{
  const found:Dict[]=[]
  for(const {best:r} of hierarchy.value){
    const c=r?.consensus
    if(c?.intervals?.length>1 && !found.some(v=>v.start===c.start&&v.end===c.end))found.push(c)
  }
  return found
})
const topStatus=computed(()=>status.value?.count?(status.value.stale?'快照滞后':status.value.gaps?'存在缺口':'已同步'):'待同步')
const duration=(n:number,itv=interval.value)=>itv==='1M'?n+' 个月':itv==='1w'?n+' 周':(v=>v%1440===0?v/1440+' 天':v%60===0?v/60+' 小时':v+' 分钟')(
  n*parseInt(itv)*({m:1,h:60,d:1440} as Dict)[itv.slice(-1)])
function initialOptions(): Dict {
  const end=page.value===2 && status.value?.last_time ?
    inputDate(advance(status.value.last_time,interval.value,-horizon(fixedLength.value))) : ''
  return {mode:'price',emphasis:'uniform',min_score:0,end,samples:40,
    weights:{...defaults},filters:{},focusL:1,focusR:12}
}
// Closed, preview and replay workspaces have independent results and drafts.
// Keep the large immutable price arrays outside deep Vue reactivity.
function newView(){
  return shallowReactive({
    opts:reactive(initialOptions()),index:0,expanded:false,more:false,note:'',error:'',reportError:'',
    result:undefined as Dict|undefined,report:undefined as Dict|undefined,
    context:[] as Bar[],actual:[] as Bar[],reveal:0,speed:1,snapshot:false,attemptMinute:0,
    original:undefined as Dict|undefined
  })
}
const views=new Map<string,ReturnType<typeof newView>>()
const key=computed(()=>interval.value+':'+(inspect.value?'consensus':preview.value?'preview':page.value))
const closed=computed(()=>views.get(interval.value+':1')?.result)
const view=computed(()=>{
  const id=key.value
  let current=views.get(id)
  if(!current){
    current=newView()
    if(preview.value){
      const source=views.get(interval.value+':1')
      if(source)current.opts=reactive({...JSON.parse(JSON.stringify(source.opts)),end:''})
    }
    views.set(id,current)
  }
  return current
})
const opts=computed(()=>view.value.opts),result=computed(()=>view.value.result)
const report=computed(()=>view.value.report),index=computed(()=>view.value.index)
const chosen=computed<Dict|undefined>(()=>result.value?.matches[index.value])
const legacyNote=computed(()=>{
  const old=view.value.original?.matches
  if(!old||old.length<=sampleLimit)return ''
  const rank=old.indexOf(result.value?.matches.at(-1))+1
  const shown=rank>sampleLimit?'前 9 段和原第 '+rank+' 段':'前 10 段'
  return '旧收藏共 '+old.length+' 段，图表、排名和统计显示'+shown+'。完整原件可在收藏夹导出。'
})
const query=computed<Bar[]>(()=>result.value?.query||[])
const last=computed(()=>query.value.at(-1))
const saved=computed(()=>result.value?.options||{})
const revealed=computed(()=>view.value.actual.slice(0,view.value.reveal))
const visibleStats=computed<Dict[]>(()=>result.value?.stats||[])
const recentMetric=computed<Dict|undefined>(()=>report.value?.metrics?.at(-1))
const extremes=computed(()=>{
  const future:Bar[]=chosen.value?.future||[]
  if(!future.length)return
  return {high:future.reduce((p,b)=>b[2]>p[2]?b:p),low:future.reduce((p,b)=>b[3]<p[3]?b:p)}
})
const frozen=computed(()=>page.value===2||view.value.snapshot||!!saved.value.end||index.value>0)
const historical=computed(()=>page.value===2||!!inspect.value||!!saved.value.end||(!result.value&&!!opts.value.end))
const realtime=computed(()=>page.value===1&&!historical.value)
const liveBar=computed<Bar|undefined>((previous)=>{
  if(!realtime.value||frozen.value||!result.value)return
  const it=interval.value,b=live.value?.bars?.[it]
  const expected=advance(result.value.asof,it,preview.value?0:1)
  if(b?.length!==6||b[0]!==expected||!b.every(Number.isFinite)||b[0]!==openAt(live.value!.time,it))return
  return previous&&previous.every((v,i)=>v===b[i])?previous:b
})
const tools=[
 ['trend','趋势',{up:'上涨',down:'下跌',flat:'横盘',same:'与当前相同'}],
 ['volatility','相对波动',{low:'低',medium:'相近',high:'高'}],
 ['volume','成交量',{high:'放量',low:'缩量',same:'与当前相近'}],
 ['ma','均线结构',{bull:'多头',bear:'空头',mixed:'缠绕'}],
 ['position','区间位置',{high:'高位',middle:'中位',low:'低位'}],
] as [string,string,Record<string,string>][]

let event:EventSource|undefined,ticker:number,timer:number,noticeTimer:number
let ctrl:AbortController|undefined, validationCtrl:AbortController|undefined, playSeq=0
const tell=(text:string)=>{message.value=text;clearTimeout(noticeTimer);noticeTimer=window.setTimeout(()=>message.value='',4500)}
function stop(){playSeq++;clearInterval(timer);playing.value=false}
function cancel(){
  stop()
  ctrl?.abort();busy.value=false
  validationCtrl?.abort();pendingReport.value=false
}
function resetSearch(){view.value.opts=reactive(initialOptions())}
function navigate(i:number,it=interval.value){
  if(!fixedLength.value || !lengthFor(it))return
  if(page.value===i&&interval.value===it&&!inspect.value)return
  cancel()
  inspect.value=undefined
  interval.value=it;page.value=i
  if(i===3)void refresh()
  if(i===1&&!historical.value&&board.value.version===undefined)void syncBoard()
  if(i!==3)ensureCurrent()
}
function showConsensus(it:string){
  const row=hierarchy.value.find(h=>h.it===it)?.best
  if(!row)return
  cancel()
  inspect.value={row,from:interval.value}
  interval.value=it
  resetSearch()
  opts.value.end=inputDate(row.query_end)
  void run()
}
function togglePreview(next:boolean){
  if(next===preview.value||page.value!==1||inspect.value)return
  if(next&&(historical.value||opts.value.end))return tell('请先回到最新已收盘行情')
  cancel()
  if(next)previewTabs.add(interval.value)
  else previewTabs.delete(interval.value)
  ensureCurrent()
}
function setMode(mode:string){
  if(mode===opts.value.mode&&(busy.value||result.value?.engine===mode)&&!view.value.error)return
  opts.value.mode=mode
  void run()
}
function connect(){
  event?.close()
  event=new EventSource(url('events?market='+market))
  event.onmessage=e=>{
    const v=JSON.parse(e.data)
    const q=v.quote
    live.value=q&&Number.isFinite(q.price)&&quoteFresh(q.time,Date.now()+offset)?q:undefined
    if(v.version!==undefined&&v.version!==board.value.version&&realtime.value)void syncBoard()
  }
  event.onerror=()=>{live.value=undefined}
}
let refreshing=false, loadingBoard=false
async function syncBoard(){
  if(loadingBoard||document.hidden||!realtime.value)return
  loadingBoard=true
  try{board.value=await api('scanner?market='+market)}
  catch(e:any){board.value={...board.value,error:e.message||'扫描数据暂不可用'}}
  finally{loadingBoard=false}
}
function ensureCurrent(force=false){
  if(!fixedLength.value||page.value===3||busy.value||document.hidden)return
  if(preview.value){
    if(frozen.value)return
    const target=view.value
    if(!force&&target.attemptMinute>=minute())return
    void run(result.value?.options)
    return
  }
  if(!result.value){
    if(!view.value.error||force)void run()
  }else if(!frozen.value && (force||status.value?.last_time>result.value.asof)){
    // Keep pending form edits separate from the parameters of the displayed match.
    void run(saved.value)
  }
}
async function refresh(force=false){
  if(refreshing||document.hidden)return
  refreshing=true
  try{
    data.value=await api('data-status');feedError.value=''
    if(Number.isFinite(data.value.now)){
      offset=data.value.now-Date.now()
      clock.value=Date.now()+offset
    }
    if(realtime.value)void syncBoard()
    ensureCurrent(force)
  }catch(e:any){feedError.value=e.message||'行情服务暂不可用'}
  finally{refreshing=false}
}
function request(){
  const f:Dict={}
  const {mode,min_score,samples,filters,end,weights,emphasis,focusL,focusR}=opts.value
  for(const [k,v] of Object.entries(filters)){
    if(v)f[k]=k==='from'||k==='to'?bjtDay(String(v),k==='to'):v
  }
  const length=fixedLength.value
  const p:Dict={market,interval:interval.value,length,horizon:horizon(length),mode,min_score,samples,filters:f}
  if(preview.value)p.preview=true
  else p.end=utc(end)
  if(mode==='combined')p.weights={...weights}
  if(emphasis==='focus'&&!(focusL>=1&&focusL<=focusR&&focusR<=length))throw Error('重点区间需要在当前回看范围内，起点不能晚于终点。')
  p.emphasis=emphasis==='focus'?Array.from({length},(_,i)=>i+1>=focusL&&i+1<=focusR?4:1):emphasis
  return p
}
async function run(previous?:Dict){
  cancel()
  const control=new AbortController(), target=view.value,partial=preview.value
  ctrl=control;busy.value=true;target.error=''
  // A tab switch can abort an in-flight preview before its first result. Allow
  // an immediate retry on return, while keeping real errors on minute cadence.
  const interrupted=()=>{target.attemptMinute=0}
  if(partial){
    target.attemptMinute=minute()
    control.signal.addEventListener('abort',interrupted)
  }
  if(!previous){
    target.result=undefined;target.report=undefined;target.reportError=''
    target.actual=[];target.context=[];target.reveal=0;target.index=0;target.snapshot=false;target.original=undefined
  }
  try{
    if(!status.value?.count)throw Error('该周期尚无已收盘行情，请查看数据中心。')
    if(partial&&minute()===openAt(clock.value,interval.value)){
      target.result=undefined
      throw Error('当前 K 线尚未完成第一分钟，满一分钟后自动重试。')
    }
    const params:Dict={...(previous||request()),count:sampleLimit}
    if(partial){params.preview=true;delete params.end}
    const r=await api('matches',params,control.signal)
    if(control.signal.aborted)return
    control.signal.removeEventListener('abort',interrupted)
    if(partial&&!Number.isFinite(r.preview?.cutoff))throw Error('没有可核实的分钟快照，请切换至已收盘。')
    if(partial)target.attemptMinute=Math.max(target.attemptMinute,r.preview.cutoff)
    const row=inspect.value?.row
    const index=row?r.matches.findIndex((m:Dict)=>m.start===row.start&&m.end===row.end):0
    if(index<0)throw Error('该重合片段已更新，请返回后重新查看。')
    const sameWindow=target.result?.query[0]?.[0]===r.query[0]?.[0]
    target.result=r;target.index=index
    if(!sameWindow)target.context=[]
    if(!sameWindow)await earlier()
  }catch(e:any){if(!control.signal.aborted)target.error=e.message||'请求未完成'}
  finally{
    control.signal.removeEventListener('abort',interrupted)
    if(ctrl===control)busy.value=false
  }
}
async function earlier(){
  const target=view.value,r=target.result
  if(!r)return
  const end=(target.context[0]||r.query[0])?.[0]
  if(!end)return
  try{
    const more=await bars(market,r.options.interval,{end:end-1,limit:500})
    if(target.result===r && (target.context[0]||r.query[0])?.[0]===end){
      if(!more.length&&target.context.length&&target===view.value)tell('已到历史起点')
      target.context=more.concat(target.context).slice(0,8000)
    }
  }catch{if(target===view.value&&target.result===r)tell('暂时无法加载更早的行情')}
}
function brush(v:{end:number}){
  if(preview.value||inspect.value)return
  opts.value.end=inputDate(v.end)
  void run()
}
function focus(v:{from:number,to:number}){
  if(preview.value||inspect.value)return
  if(view.value.snapshot&&saved.value.length!==fixedLength.value)return tell('旧收藏的窗口长度已变更，请先按固定窗口重新检索')
  const end=inputDate(result.value?.asof)
  opts.value.end=end
  Object.assign(opts.value,{emphasis:'focus',focusL:v.from,focusR:v.to})
  void run()
}
function choose(i:number,fromChart=false){
  if(busy.value||!result.value?.matches[i])return
  view.value.index=i
  if(fromChart){
    // Scroll just the ranking pane. Preserve the user's viewport and chart zoom.
    void nextTick(()=>{
      const box=rail.value,row=box?.querySelector('.picked')
      if(!box||!row)return
      const bounds=box.getBoundingClientRect(),item=row.getBoundingClientRect()
      const top=bounds.top+(box.querySelector('thead')?.clientHeight||0)
      if(item.top<top)box.scrollTop+=item.top-top
      else if(item.bottom>bounds.bottom)box.scrollTop+=item.bottom-bounds.bottom
    })
  }else if(window.innerWidth<970)document.querySelector('.graph')?.scrollIntoView({behavior:'smooth'})
}
async function check(){
  const target=view.value
  if(page.value!==2||!target.result||target.result.preview)return
  const control=new AbortController()
  validationCtrl?.abort();validationCtrl=control;pendingReport.value=true;target.reportError='';target.report=undefined
  try{
    const v=await api('validation',{...saved.value,count:sampleLimit,samples:opts.value.samples},control.signal)
    if(!control.signal.aborted)target.report=v
  }catch(e:any){if(!control.signal.aborted)target.reportError=e.message}
  finally{if(control===validationCtrl)pendingReport.value=false}
}
async function step(command:'all'|'next'|'play'){
  stop()
  const ticket=playSeq,target=view.value,r=target.result
  if(!r)return
  if(target.actual.length<r.options.horizon && (command!=='next'||target.reveal>=target.actual.length)){
    try{
      const future=await bars(market,r.options.interval,{start:r.asof+1,limit:r.options.horizon})
      if(ticket!==playSeq)return
      const ix=future.findIndex((b,i)=>b[0]!==advance(r.asof,r.options.interval,i+1))
      const fetched=ix<0?future:future.slice(0,ix)
      if(fetched.length>target.actual.length)target.actual=fetched
    }catch(e:any){if(ticket===playSeq)tell(e.message);return}
  }
  const max=target.actual.length
  if(!max)return tell('该时点之后没有连续的已收盘行情，试试更早的日期。')
  if(command==='all')target.reveal=max
  if(command==='next')target.reveal=Math.min(max,target.reveal+1)
  if(command==='play'){
    if(target.reveal===max)target.reveal=0
    playing.value=true
    timer=window.setInterval(()=>{target.reveal++;if(target.reveal>=max)stop()},800/target.speed)
  }
}
function jump(i:number){
  const h=result.value?.heatmap[i]
  if(!h)return
  const n=result.value?.matches.findIndex((m:Dict)=>m.end===h.best_end||m.start===h.best_start)
  if(n>=0){choose(n);document.querySelector('.graph')?.scrollIntoView({behavior:'smooth'})}
}
function exportCsv(){
  const fields=['start','end','score','ret','mfe','mae','drawdown']
  const cutoff=result.value?.preview?.cutoff
  const header=['start_beijing','end_beijing',...fields,...(cutoff?['preview_cutoff_ms']:[])]
  const lines=result.value?.matches.map((r:Dict)=>[dt(r.start),dt(r.end),...fields.map(k=>Number(r[k])),...(cutoff?[cutoff]:[])].join(','))
  download('BTCUSDT-'+interval.value+(cutoff?'-preview':'')+'.csv','\uFEFF'+[header.join(','),...lines].join('\n'),'text/csv')
}
function toggleDetails(event:Event){
  view.value.more=(event.currentTarget as HTMLDetailsElement).open
}
const templateKey=()=> 'btc-template:bjt:'+interval.value
function saveTemplate(){
  try{
    localStorage.setItem(templateKey(),JSON.stringify(opts.value))
    tell('已为本周期保存匹配模板')
  }catch{tell('浏览器存储不可用')}
}
function restoreTemplate(){
  try{
    const current=localStorage.getItem(templateKey())
    const t=current||localStorage.getItem('btc-template')
    if(!t)return tell('还没有模板')
    const config=JSON.parse(t)
    if(!current){
      // A legacy template had no interval and saved UTC wall-clock controls.
      if(config.end)config.end=inputDate(Date.parse(config.end+'Z'))
      for(const name of ['from','to']){
        const day=config.filters?.[name]
        if(day)config.filters[name]=dt(Date.parse(day+(name==='to'?'T23:59:59Z':'T00:00:00Z')),false)
      }
    }
    const next=initialOptions()
    for(const k of Object.keys(next))if(k in config)next[k]=config[k]
    next.focusR=Math.min(fixedLength.value,next.focusR)
    next.focusL=Math.min(next.focusL,next.focusR)
    if(preview.value)next.end=''
    view.value.opts=reactive(next)
    tell(current?'已恢复本周期参数，点击开始匹配应用':'已换算旧模板时间，日期筛选按北京时间整日生效。请核对后匹配。')
  }catch{tell('无法读取模板，请重新保存')}
}
async function bookmark(){
  const r=result.value
  if(!r||r.preview||preview.value)return
  try{
    // Re-saving a restored bookmark creates a copy, retaining the full legacy
    // selection and its original rank even when only ten entries are drawn.
    const original=view.value.original
    const position=original?original.matches.indexOf(chosen.value):index.value
    if(position<0)return tell('原收藏中没有对应的历史片段，请重新打开快照')
    const item={id:original?crypto.randomUUID():r.id+'-'+position,note:view.value.note,created:Date.now(),
      result:original??r,index:position,actual:revealed.value}
    books.value=await saveBook(item)
    tell('已保存在此浏览器的收藏夹')
    if(r===result.value)view.value.note=''
  }catch{tell('本地存储不可用或空间不足')}
}
function bookmarkView(b:Bookmark){
  const raw=b.result
  const matches:Dict[]=raw.matches.slice(0,sampleLimit)
  if(b.index>=sampleLimit)matches[sampleLimit-1]=raw.matches[b.index]
  const result:Dict={...raw,matches,effective_count:matches.length,heatmap:bjtHeatmap(matches)}
  if(raw.matches.length>sampleLimit){
    // Compute the distribution from the bars actually on screen. Do not carry
    // a twenty-path summary onto a ten-path chart or change the archived data.
    result.stats=(raw.stats||[]).flatMap(({horizon:h}:Dict)=>{
      const values=matches.map(m=>100*(m.future[h-1]?.[4]/m.bars.at(-1)?.[4]-1)).sort((a,b)=>a-b)
      if(!values.every(Number.isFinite))return []
      const n=values.length,up=values.filter(v=>v>0).length,down=values.filter(v=>v<0).length
      const quantile=(p:number)=>{
        const x=p*(n-1),i=Math.floor(x)
        return values[i]+(values[Math.ceil(x)]-values[i])*(x-i)
      }
      return [{horizon:h,count:n,up,down,up_rate:100*up/n,mean:values.reduce((a,b)=>a+b,0)/n,
        p10:quantile(.1),median:quantile(.5),p90:quantile(.9)}]
    })
  }
  return result
}
function restore(b:Bookmark){
  if(b.result.preview||b.result.options.preview)return tell('实时预览无法用于回放')
  const p=b.result.options
  if(!lengthFor(p.interval))return tell('请等候周期设置加载完成后打开收藏')
  cancel();inspect.value=undefined;interval.value=p.interval;page.value=2
  const target=view.value
  const filters={...p.filters}
  for(const name of ['from','to'])if(filters[name]!=null)filters[name]=dt(filters[name],false)
  resetSearch()
  Object.assign(target.opts,{end:inputDate(b.result.asof),mode:p.mode,
    min_score:p.min_score??0,weights:{...defaults,...p.weights},filters})
  if(typeof p.emphasis==='string')target.opts.emphasis=p.emphasis
  Object.assign(target,{snapshot:true,index:Math.min(b.index,sampleLimit-1),context:[],expanded:false,report:undefined,
    reportError:'',error:'',note:b.note,actual:b.actual,reveal:b.actual.length,
    original:b.result,result:bookmarkView(b)})
  drawer.value=false;void earlier();tell('已打开保存的历史快照')
}
async function importBook(e:Event){
  const el=e.target as HTMLInputElement
  try{
    const f=el.files?.[0];if(!f)return
    if(f.size>16000000)throw Error()
    const b=JSON.parse(await f.text())
    const valid=(a:unknown)=>Array.isArray(a)&&a.length<=1500&&a.every(v=>Array.isArray(v)&&v.length===6&&v.every(Number.isFinite))
    if(!b?.result?.matches?.[b.index]||b.result.preview||b.result.options.preview||!valid(b.actual)||!valid(b.result.query)||!Array.isArray(b.result.matches)||b.result.matches.length>30||
        !b.result.matches.every((m:Dict)=>valid(m.bars)&&valid(m.future))||b.result.options.market!=='spot'||
        !timeframes.includes(b.result.options.interval)||!Number.isInteger(b.index)||!b.result.query.length||!Number.isFinite(b.result.asof))throw Error()
    books.value=await saveBook({...b,created:Date.now(),id:crypto.randomUUID()});tell('导入成功')
  }catch{tell('请选择有效的单条收藏 JSON 文件')}finally{el.value=''}
}
function tick(){
  clock.value=Date.now()+offset
  if(live.value&&!quoteFresh(live.value.time,clock.value))live.value=undefined
  if(preview.value&&clock.value%60000>=3000&&minute()>view.value.attemptMinute)ensureCurrent()
}
function visible(){if(!document.hidden){tick();void refresh()}}
onMounted(()=>{
  void refresh();connect();ticker=window.setInterval(()=>refresh(),20000)
  secondsTimer=window.setInterval(tick,1000)
  document.addEventListener('visibilitychange',visible)
  saveBook().then(b=>books.value=b).catch(()=>tell('本机收藏不可用'))
})
onUnmounted(()=>{
  cancel();event?.close();clearInterval(ticker);clearInterval(secondsTimer);clearTimeout(noticeTimer)
  document.removeEventListener('visibilitychange',visible)
})
</script>
<template>
<header>
 <div class="wrap mast">
  <a class="logo" href="./" aria-label="刻舟求剑首页">
   <svg viewBox="0 0 40 40" width="34" height="34" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M4 23h28l-7 9H11zM9 18l8-9v9m7-13v13l10-8"/><path d="M5 36h25" opacity=".45"/></svg>
   刻舟求剑
  </a>
  <nav><button v-for="(p,i) in pages" :class="{active:page===i+1}" :aria-pressed="page===i+1" @click="navigate(i+1)"><component :is="icons[i]" :size="16"/>{{p}}</button></nav>
  <button class="shelf" @click="drawer=true"><BookMarked :size="16"/>收藏夹 <b v-if="books.length">{{books.length}}</b></button>
 </div>
</header>
<main class="wrap">
 <MarketHeadline :feed="feed" :interval="interval" :status="status" :last="last" :realtime="realtime"
   :historical="historical" :preview="preview" :health="topStatus" @inspect="navigate(3)" @refresh="refresh(true)"/>

 <div v-if="feedError" class="warn" role="alert">{{feedError}}<button @click="refresh()">重试</button></div>
 <template v-if="page!==3">
 <div v-if="inspect" class="panel inspection flex">
   <div><strong>周期共振 · {{timeframe[interval]}} 历史片段</strong>
    <small>{{dt(inspect.row.start)}} — {{dt(inspect.row.end)}} 北京时间 · 价格走势首名</small>
   </div>
   <button @click="navigate(1,inspect.from)">返回 {{timeframe[inspect.from]}} 分析</button>
 </div>
 <template v-else>
  <div v-if="realtime" class="board-title">
   <div class="flex"><ScanLine :size="16"/><strong>六周期扫描</strong><small>已收盘 · 价格走势首名</small></div>
   <span class="scan-progress"><progress max="6" :value="board.rows.length"/>{{board.pending?'扫描中 · '+board.pending:board.version==null?'加载中':'已完成 · '+board.rows.length}}</span>
  </div>
  <div v-if="realtime&&board.error" class="alertline">{{board.error}}</div>
  <div class="hlevels" role="group" aria-label="独立分析周期" :class="{compact:!realtime}">
   <button v-for="h in hierarchy" :key="h.it" :class="{focus:interval===h.it}" :aria-pressed="interval===h.it" :data-interval="h.it" @click="navigate(page,h.it)"
     :title="realtime&&h.best?'历史 '+dt(h.best.end)+' · 随后 '+duration(h.best.horizon,h.it)+' · '+(h.best.percentile==null?'分位待校准':'历史分位 '+fmt(h.best.percentile,0)+'%'):timeframe[h.it]">
    <div class="celltitle"><b>{{timeframe[h.it]}}</b><span v-if="realtime">{{h.length?h.length+' 根':'—'}}</span></div>
    <template v-if="realtime">
     <div class="svalue">{{fmt(h.best?.score,1)}}<em v-if="h.best"> 分</em>
       <span v-if="h.best" :class="{amber:h.best.rare}">{{h.best.rare?'仅 ':''}}{{h.best.count}} 段</span>
     </div>
     <div class="subrow" v-if="h.best"><span>{{dt(h.best.end,false)}}</span><span :class="side(h.best.ret)">{{pct(h.best.ret)}}</span></div>
     <div class="subrow" v-else>{{board.version==null?'加载中…':!h.status?.count?'待同步':board.pending?'扫描中…':'样本不足'}}</div>
    </template>
   </button>
  </div>
  <div class="board-caption" v-if="realtime">
   <small>历史终点及随后涨跌 · 相似分不代表上涨概率</small>
   <div class="consensus">
    <strong>周期共振</strong>
    <small v-if="!consensus.length">{{board.pending||board.version==null?'扫描中…':'暂无重合时段'}}</small>
    <div v-for="c in consensus" :key="c.start+'-'+c.end" class="overlap">
     <small>{{dt(c.start,false)}} — {{dt(c.end,false)}}</small>
     <button v-for="it in c.intervals" :key="it" @click="showConsensus(it)" :title="'查看 '+timeframe[it]+' 历史片段'">{{timeframe[it]}}<ChevronRight :size="12"/></button>
    </div>
   </div>
  </div>
 </template>
 <section class="panel toolbar" v-if="!inspect&&fixedLength">
  <form @submit.prevent="run()">
   <div class="command-bar">
    <div class="preview-toggle" role="group" aria-label="行情口径" v-if="page===1">
     <button type="button" data-view="closed" :aria-pressed="!preview" @click="togglePreview(false)">已收盘</button>
     <button type="button" data-view="preview" :aria-pressed="preview" :disabled="historical||!!opts.end" :title="historical||opts.end?'请先回到最新已收盘行情':'按完整分钟预览正在形成的 K 线'" @click="togglePreview(true)">实时预览</button>
    </div>
    <div class="mode-tabs" role="group" aria-label="匹配模式">
     <button v-for="m in quickModes" :key="m" type="button" :data-mode="m" :aria-pressed="m===opts.mode" @click="setMode(m)">{{labels[m]}}</button>
    </div>
    <div class="actions">
     <button type="button" @click="view.expanded=!view.expanded" :aria-expanded="view.expanded" :class="{selected:view.expanded}"><SlidersHorizontal :size="15"/>筛选</button>
     <button class="primary" :disabled="busy"><Search :size="16"/>开始匹配</button>
    </div>
   </div>
   <div class="scope">
    <div><strong>{{timeframe[interval]}} · 固定 {{fixedLength}} 根</strong><small>回看 {{duration(fixedLength)}} · 随后观察 {{horizon(fixedLength)}} 根（{{duration(horizon(fixedLength))}}）</small></div>
    <div v-if="!preview" class="cutoff">
     <label>截止开盘 · 北京时间<input type="datetime-local" v-model="opts.end" :max="inputDate(status?.last_time)" :min="inputDate(status?.first_time)"></label>
     <button v-if="opts.end||saved.end" type="button" @click="opts.end='';run()" class="link">最新已收盘</button>
    </div>
    <button class="ghost" type="button" @click="resetSearch();run()"><RotateCcw :size="13"/>重置</button>
   </div>
   <div v-if="view.expanded" class="controls fields">
    <button data-mode="vector" type="button" :aria-pressed="opts.mode==='vector'" @click="setMode('vector')">{{labels.vector}}</button>
    <label>最低相似分<input v-model.number="opts.min_score" type="number" min="0" max="100" step="0.1"></label>
    <label>片段权重<select v-model="opts.emphasis"><option value="uniform">整体均匀</option><option value="recent">近期优先</option><option value="early">开头优先</option><option value="middle">中间优先</option><option value="focus">自定义重点区间</option></select></label>
    <template v-if="opts.emphasis==='focus'"><label v-for="(label,key) in {focusL:'重点起始根',focusR:'重点结束根'}">{{label}}<input type="number" min="1" :max="fixedLength" v-model.number="opts[key]"></label></template>
    <label>历史形态<select v-model="opts.filters.pattern"><option :value="undefined">全部形态</option><option v-for="name in data.patterns">{{name}}</option></select></label>
    <label v-for="[k,title,values] in tools">{{title}}<select v-model="opts.filters[k]"><option :value="undefined">不限</option><option v-for="(s,v) in values" :value="v">{{s}}</option></select></label>
    <label>历史范围起点<input type="date" v-model="opts.filters.from"></label>
    <label>历史范围终点<input type="date" v-model="opts.filters.to"></label>
   </div>
   <div class="controls fields" v-if="opts.mode==='combined'">
    <label v-for="(_,k) in defaults">{{labels[k]}} · {{opts.weights[k]}}<input type="range" min="0" max="100" v-model.number="opts.weights[k]"></label>
   </div>
   <div class="flex presets" v-if="view.expanded||opts.mode==='combined'">
    <button type="button" @click="saveTemplate">保存模板</button><button type="button" @click="restoreTemplate">载入模板</button>
    <span>日期按北京时间整日筛选 · 重点区间权重 ×4 · 组合权重自动归一化</span>
   </div>
  </form>
 </section>
 <PreviewInfo v-if="preview&&result" :result="result" :feed="feed" :closed="closed" :paused="frozen"/>
 <div v-else-if="preview" class="preview-status hint">实时预览 · 只用已完成的分钟，每分钟更新一次，缺失分钟不推算。</div>
 <div v-if="view.error" class="warn" role="alert"><TriangleAlert :size="16"/>{{view.error}} <button @click="run()">重试</button></div>
 <div class="workspace" :class="{wide:!chosen}">
  <div class="panel graph">
   <div v-if="(busy||!fixedLength)&&!result" class="pending"><RefreshCw class="spin"/>正在检索 {{timeframe[interval]}} · {{fixedLength}} 根历史窗口…</div>
   <template v-if="result">
    <div class="dividerTitle">
     <h2><span class="dot"></span>{{timeframe[interval]}} · {{query.length}} 根 <span class="label">{{labels[result.engine]}}</span></h2>
     <div class="flex" v-if="!preview">
      <button class="ghost" @click="bookmark"><BookmarkPlus :size="15"/>收藏</button>
     </div>
    </div>
    <div class="dates">
     <span v-if="view.snapshot" class="label">收藏快照 · 重新匹配采用 {{fixedLength}} 根</span>
     <span v-else-if="page!==2&&frozen&&!inspect" class="label">已暂停跟随 <button class="link" @click="opts.end='';run()">回到最新</button></span>
     <small v-else-if="busy">更新中…</small>
     <span>查询 {{dt(query[0]?.[0])}} — {{dt(result.asof)}}</span>
     <span class="amber" v-if="chosen">历史 #{{index+1}}　{{dt(chosen.start)}} — {{dt(chosen.end)}}</span>
    </div>
    <p v-if="legacyNote" class="legacy-note">{{legacyNote}}</p>
    <PatternChart :key="key+(preview?query[0]?.[0]:result.id)" :state-key="key" :fixed-length="fixedLength"
     :query="query" :matches="result.matches" :history="chosen?.bars" :future="chosen?.future" :actual="revealed" :context="view.context"
     :interval="interval" :replay="page===2" :live-bar="liveBar" :preview="preview" :read-only="!!inspect"
     @choose="choose($event,true)" @select="brush" @focus-range="focus" @load-earlier="earlier"/>
    <div class="transport flex" v-if="page===2">
      <button @click="stop();view.reveal=0" title="重新开始"><RotateCcw :size="15"/></button>
      <button class="primary" @click="playing?stop():step('play')"><component :is="playing?Pause:Play" :size="15"/>{{playing?'暂停':'播放实际走势'}}</button>
      <button @click="step('next')"><StepForward :size="15"/>下一根</button>
      <select v-model.number="view.speed" @change="stop()"><option v-for="s in [1,2,4,8]" :value="s">{{s}}×</option></select>
      <button @click="step('all')">揭晓后续</button>
      <span>{{view.reveal}} / {{saved.horizon}} 根</span>
      <b v-if="view.reveal&&last">实际 {{pct((revealed.at(-1)![4]/last[4]-1)*100)}}</b>
    </div>
    <div v-for="w in result.warnings" class="alertline">{{w}}</div>
    <p v-if="preview" class="hint">预览以历史同进度快照价为基准，后续从下一根完整 K 线开始计算。预览统计与闭线结果分开。</p>
    <div v-if="chosen" class="summary">
     <div><small>相似度</small><strong class="amber">{{fmt(chosen.score,1)}} <em>/ 100</em></strong></div>
     <div><small>历史后续 {{duration(saved.horizon)}}</small><strong :class="side(chosen.ret)">{{pct(chosen.ret)}}</strong></div>
     <div><small>最大上涨</small><strong class="pos">{{pct(chosen.mfe)}}</strong><small v-if="extremes">高点 {{dt(extremes.high[0])}}</small></div>
     <div><small>最大下跌</small><strong class="neg">{{pct(chosen.mae)}}</strong><small v-if="extremes">低点 {{dt(extremes.low[0])}}</small></div>
     <div><small>收盘最大回撤</small><strong>{{pct(chosen.drawdown)}}</strong></div>
    </div>
   </template>
   <div v-else-if="!busy" class="pending">等待该周期的可用行情</div>
  </div>
  <aside class="panel scanner" v-if="result&&chosen">
   <div class="dividerTitle">
    <h2><Layers3 :size="17"/> {{timeframe[interval]}} {{preview?'预览排名':'历史排名'}}</h2>
    <button class="ghost" @click="exportCsv"><Download :size="14"/> CSV</button>
   </div>
   <small class="sample-count">独立样本 {{result.matches.length}} / {{sampleLimit}} 段 · {{fmt(result.candidates,0)}} 个候选</small>
   <div class="scroll matchtable rail" ref="rail">
    <table>
     <thead><tr><th>#</th><th>历史终点 · 北京时间</th><th>相似分</th><th>随后 {{saved.horizon}} 根</th></tr></thead>
     <tbody>
      <tr v-for="(r,i) in result.matches" :key="r.end" tabindex="0" :class="{picked:index===Number(i)}"
       :aria-current="index===Number(i)" @click="choose(Number(i))" @keydown.enter="choose(Number(i))" @keydown.space.prevent="choose(Number(i))">
       <td :style="{'--path-color':index===Number(i)?'var(--gold)':sampleColor(Number(i)+1)}">{{String(Number(i)+1).padStart(2,'0')}}</td><td>{{dt(r.end)}}</td>
       <td class="amber">{{fmt(r.score,1)}}</td><td :class="side(r.ret)">{{pct(r.ret)}}</td>
       <td class="risk-row"><span>{{r.pattern?.name}} · {{r.length}} 根</span><span>最大下跌 {{pct(r.mae)}}　回撤 {{pct(r.drawdown)}}</span></td>
      </tr>
     </tbody>
    </table>
   </div>
   <p class="hint">按相似分排序 · 选中样本用金色蜡烛显示<span v-if="result.matches.length>1">，其余 {{result.matches.length-1}} 段用曲线显示</span></p>
  </aside>
 </div>
 <section class="panel" v-if="page===2&&result">
  <div class="dividerTitle"><h2>滚动历史验证</h2><div class="flex"><select v-model.number="opts.samples"><option v-for="n in [10,20,40,80,100]" :value="n">最多 {{n}} 次</option></select><button class="primary" @click="check" :disabled="pendingReport">{{pendingReport?'验证中…':'运行验证'}}</button></div></div>
  <p>使用图上这组参数，按时间保留最后 20% 作样本外验证。每个时点只检索当时已知的完整历史。Brier 分数和误差越低越好。</p>
  <p v-if="view.reportError" class="amber">{{view.reportError}}</p>
  <template v-if="report">
   <h3>有效 {{report.samples}} / {{report.attempts}} 次 · 测试从 {{dt(report.split)}} 开始</h3>
   <p>窗口自 {{dt(report.history_start)}} 起，最多取 {{fmt(report.bar_limit,0)}} 根。<span v-for="w in report.warnings">{{w}} </span></p>
   <div class="scroll"><table><thead><tr><th>随后</th><th>次数</th><th>方向一致</th><th>绝对误差</th><th>路径误差</th><th>持平误差</th><th>Brier</th><th>历史基准</th><th>同环境</th><th>相对基准改善 95% 区间</th></tr></thead><tbody>
    <tr v-for="m in report.metrics"><td>{{m.horizon}} 根</td><td>{{m.n}}</td><td>{{fmt(m.hit_rate,1)}}%</td><td>{{fmt(m.mae)}}pp</td><td>{{fmt(m.path_mae)}}pp</td><td>{{fmt(m.flat_mae)}}pp</td><td>{{fmt(m.brier,3)}}</td><td>{{fmt(m.baseline_brier,3)}}</td><td>{{fmt(m.regime_brier,3)}}</td><td>{{m.delta_ci?.map((n:number)=>fmt(n,3)).join(' 至 ')??'证据不足'}}</td></tr>
   </tbody></table></div>
   <h3><span class="pos">实际收益</span> / <span class="amber">历史中位映射</span>　·　观察 {{saved.horizon}} 根</h3>
   <AnalysisPlot v-if="report.points.length" :data="report.points" report/>
   <div class="triples">
    <div v-for="(items,k) in {样本排名:recentMetric?.top,年份:report.years,首名分段:report.by_score}"><h3>{{k}}</h3>
     <div class="flex breakdown" v-for="g in items"><span>{{g.year??(g.k?'前 '+g.k:g.low+'–'+g.high)}} · {{g.n}} 次</span><b>{{fmt(g.hit_rate,1)}}% 同向</b><span>路径误差 {{fmt(g.path_mae)}}pp</span></div>
    </div>
   </div>
  </template>
 </section>
 <details class="panel more" v-if="result&&chosen" :key="key" :open="view.more" @toggle="toggleDetails">
  <summary><ChevronDown :size="17"/>{{preview?'更多预览分析':'更多分析'}}<small>相似度构成 · 后续分布 · 样本月份</small></summary>
  <div class="bottomRows">
   <section>
   <div class="dividerTitle"><h2>为什么相似</h2><span class="label">#{{index+1}} · {{chosen.length}} 根</span></div>
   <p>当前 {{result.pattern?.name}}　<ArrowRight :size="12"/>　历史 {{chosen.pattern?.name}}</p>
   <div class="part" v-for="(v,k) in chosen.parts"><span>{{labels[k]??k}}</span><div><i :style="{width:Math.min(100,Number(v))+'%'}"></i></div><b>{{fmt(v,1)}}</b></div>
   <p class="note" v-for="n in chosen.notes">{{n}}</p>
   <div v-if="!preview" class="flex"><input v-model="view.note" placeholder="添加本地备注" maxlength="200"><button @click="bookmark"><BookmarkPlus :size="15"/>保存</button></div>
   </section>
   <section>
  <div class="dividerTitle"><h2>{{preview?'预览样本后续分布':'历史后续分布'}}</h2><small>去重后 {{result.matches.length}} 段 · 收盘涨跌幅</small></div>
  <div class="scroll"><table><thead><tr><th>观察期</th><th>上涨 / 下跌</th><th>上涨 / 下跌比例</th><th>中位涨跌</th><th>平均涨跌</th><th>第 10 – 90 百分位</th></tr></thead>
  <tbody><tr v-for="r in visibleStats"><td>{{duration(r.horizon)}} · {{r.horizon}} 根</td><td>{{r.up}} / {{r.down}}</td><td>{{fmt(r.up_rate,1)}}% / {{fmt(100*r.down/r.count,1)}}%</td><td :class="side(r.median)">{{pct(r.median)}}</td><td>{{pct(r.mean)}}</td><td>{{pct(r.p10)}} — {{pct(r.p90)}}</td></tr></tbody></table></div>
  <h3>入选样本月份 <small>点击月份查看当月排名最高的片段</small></h3><AnalysisPlot v-if="view.more" :data="result.heatmap" @jump="jump"/>
   </section>
  </div>
 </details>
 </template>
 <section v-else class="panel">
  <div class="dividerTitle"><h2>币安现货 · 历史覆盖</h2><button @click="refresh()"><RefreshCw :size="14"/>刷新</button></div>
  <div v-if="data.health" class="metrics">
    <div><small>实时采集</small><b :class="data.health.collector_ok?'pos':'amber'">{{data.health.collector_ok?'正常':'待检查'}}</b></div>
    <div><small>最近备份</small><b>{{dt(data.health.last_backup)}}</b></div>
    <div><small>可用磁盘</small><b>{{fmt(data.health.free_bytes/2**30,1)}} GiB</b></div>
    <div><small>已隔离异常记录</small><b>{{fmt(data.health.quarantined,0)}}</b></div>
  </div>
  <p>北京时间 · 日线每天 08:00 开盘，周线和月线分别于周一和每月 1 日 08:00 开盘。1m 底库仅用于聚合、回补和校验。CSV 保留毫秒时间戳。</p>
  <div class="scroll"><table><thead><tr><th>周期</th><th>已入库 / 应有</th><th>覆盖率</th><th>最早开盘</th><th>最近开盘</th><th>内部缺口</th><th>未覆盖总数</th><th>最新闭线</th><th>数据</th></tr></thead>
   <tbody><tr v-for="s in [...rows].sort((a,b)=>[...timeframes,'1m'].indexOf(a.interval)-[...timeframes,'1m'].indexOf(b.interval))" :key="s.interval">
    <td>{{timeframe[s.interval]||'1m 底库'}}</td>
    <td>{{fmt(s.count,0)}} / {{fmt(s.expected,0)}}</td>
    <td>{{s.coverage==null?'—':s.missing&&s.coverage>99.99?'<100%':fmt(s.coverage,2)+'%'}}</td>
    <td>{{dt(s.first_time)}}</td><td>{{dt(s.last_time)}}</td>
    <td :class="{amber:s.gaps}">{{fmt(s.gaps,0)}}</td><td :class="{amber:s.missing}">{{fmt(s.missing,0)}}</td>
    <td :class="s.stale?'amber':'pos'">{{!s.count?'待回补':s.stale?'滞后':'已同步'}}</td>
    <td><a v-if="s.count&&s.interval!=='1m'" :href="url('export/'+s.interval)" download>CSV ↓</a><span v-else>—</span></td>
   </tr></tbody>
  </table></div>
  <p v-if="data.revision">版本 {{data.revision.slice(0,12)}} · 现货上市于 2017-08-17 12:00 北京时间。首根日、周、月 K 仅含上市后的成交。</p>
  <p>采集心跳 {{dt(rows[0]?.heartbeat)}} · 覆盖率按上市以来应有的已收盘根数计算。内部缺口仅统计首尾之间的缺失，未覆盖总数另含首尾待补数据。异常隔离记录可能重复，不能直接等同于缺口。未核实的缺口不判定为交易所停盘。</p>
  <p>数据来自币安公开 K 线。缺失记录不前向填充，跨缺口的片段不参与匹配。</p>
  <p v-for="err in rows[0]?.errors" class="amber">{{err}}</p>
 </section>
 <footer>BTCUSDT · Binance Spot　 /　北京时间　 /　历史路径仅供对照，未来走势可能完全不同。</footer>
</main>
<div v-if="message" class="toast" role="status">{{message}}</div>
<div v-if="drawer" class="overlay" @click.self="drawer=false">
 <section class="drawer panel">
  <div class="dividerTitle"><h2>我的收藏</h2><button @click="drawer=false"><X :size="18"/></button></div>
  <div class="flex"><label class="file"><FolderOpen :size="16"/> 导入 JSON<input type="file" accept=".json" @change="importBook"></label><small>仅存储在当前浏览器</small></div>
  <p v-if="!books.length">在图表右上角收藏一次完整匹配。</p>
  <article v-for="b in books" :key="b.id">
   <button class="openmark" @click="restore(b)">{{timeframe[b.result.options.interval]}} · {{dt(b.result.asof)}}　#{{b.index+1}} <ChevronRight :size="14"/></button>
   <p>{{b.note||labels[b.result.options.mode]}}</p>
   <small>保存于 {{dt(b.created)}}</small>
   <div class="flex"><button @click="download('btc-'+b.created+'.json',JSON.stringify(b))">导出 JSON</button><button class="ghost" @click="saveBook(undefined,b.id).then(all=>books=all)">移除收藏</button></div>
  </article>
 </section>
</div>
</template>
