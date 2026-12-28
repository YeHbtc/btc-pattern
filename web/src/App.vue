<script setup lang="ts">
import { ref, shallowRef, reactive, computed, onMounted, onUnmounted, defineAsyncComponent } from 'vue'
import {ScanLine,Layers3,History,Database,ArrowRight,BookmarkPlus,BookMarked,Download,SlidersHorizontal,RotateCcw,Search,ChevronRight,RefreshCw,TriangleAlert,PanelRightOpen,X,Play,Pause,StepForward,FolderOpen,Radio} from 'lucide-vue-next'
import PatternChart from './PatternChart.vue'
import {advance} from './chartModel'
import {timeframes,timeframe,api,labels,bars,defaults,saveBook,modes,dt,pct,inputDate,fmt,side,utc,url,download,type Bar,type Dict,type Market,type Bookmark} from './api'
const AnalysisPlot=defineAsyncComponent(()=>import('./AnalysisPlot.vue'))
const pages=['六周期扫描','刻舟求剑','历史验证','数据中心']
const icons=[ScanLine,Layers3,History,Database]
const page=ref(0), rank=ref(0), market=ref<Market>('spot'), interval=ref('1h')
const board=ref<Dict>({rows:[]}), data=ref<Dict>({rows:[],patterns:[],windows:{}})
const books=ref<Bookmark[]>([]), drawer=ref(false), note=ref(''), index=ref(0), expanded=ref(false)
const busy=ref(false), pendingReport=ref(false), message=ref(''),error=ref(''),reportError=ref('')
const result=shallowRef<Dict>(),report=shallowRef<Dict>(),context=shallowRef<Bar[]>([]),actual=shallowRef<Bar[]>([])
const live=ref<Dict>(),reveal=ref(0),playing=ref(false), speed=ref(1), follow=ref(true),autoPick=ref(true)
const opts=reactive<Dict>({length:168,horizon:72,mode:'price',emphasis:'uniform',min_score:0,count:20,end:'',start:'',samples:40,weights:{...defaults},filters:{},focusL:1,focusR:12})
const hierarchy=computed(()=>timeframes.map(it=>{
  const a=board.value.rows.filter((b:Dict)=>b.interval===it)
  return {it,best:a.find((v:Dict)=>!v.rare)??a[0],status:rows.value.find(r=>r.interval===it)}
}))
const selectedScan=computed(()=>board.value.rows.find((v:Dict)=>v.interval===interval.value&&v.length===saved.value.length))
const visibleStats=computed<Dict[]>(()=>result.value?.stats||[])
const recentMetric=computed<Dict|undefined>(()=>report.value?.metrics?.at(-1))
const ranks=['最相似','共振','新出现','分歧大','稀少']
const list=computed<Dict[]>(()=>{
  const rows:Dict[]=board.value.rows
  if(rank.value===4)return rows.filter(r=>r.rare)
  const common=rows.filter(r=>!r.rare)
  if(rank.value===1){
    const chosen:Dict[]=[]
    for(const r of common.filter(r=>r.consensus.intervals.length>=2).sort((a,b)=>b.consensus.intervals.length-a.consensus.intervals.length)){
      if(chosen.every(s=>r.consensus.start>s.consensus.end || s.consensus.start>r.consensus.end))chosen.push(r)
    }
    return chosen
  }
  if(rank.value===2)return common.filter(r=>r.new)
  if(rank.value===3)return common.sort((a,b)=>b.spread-a.spread)
  return common
})
const rows=computed<Dict[]>(()=>data.value.rows.filter((r:Dict)=>r.market===market.value))
const status=computed(()=>rows.value.find(r=>r.interval===interval.value))
const chosen=computed<Dict|undefined>(()=>result.value?.matches[index.value])
const query=computed<Bar[]>(()=>result.value?.query||[])
const revealed=computed(()=>actual.value.slice(0,reveal.value))
const last=computed(()=>query.value.at(-1))
const saved=computed(()=>result.value?.options||{})
const duration=(n:number,itv=interval.value)=>itv==='1M'?n+' 月':(v=>v%1440===0?v/1440+' 天':v%60===0?v/60+' 小时':v+' 分钟')(
  n*parseInt(itv)*({m:1,h:60,d:1440,w:10080} as Dict)[itv.slice(-1)])
const topStatus=computed(()=>status.value?.count?(status.value.stale?'快照滞后':status.value.gaps?'存在缺口':'已同步'):'待同步')
const tools=[
 ['trend','趋势',{up:'上涨',down:'下跌',flat:'横盘',same:'与当前相同'}],
 ['volatility','相对波动',{low:'低',medium:'相近',high:'高'}],
 ['volume','成交量',{high:'放量',low:'缩量',same:'与当前相近'}],
 ['ma','均线结构',{bull:'多头',bear:'空头',mixed:'缠绕'}],
 ['position','区间位置',{high:'高位',middle:'中位',low:'低位'}],
] as [string,string,Record<string,string>][]
let event:EventSource|undefined, ticker:number, timer:number, noticeTimer:number, seq=0,ctrl:AbortController|undefined,validationCtrl:AbortController|undefined
const tell=(text:string)=>{message.value=text;clearTimeout(noticeTimer);noticeTimer=window.setTimeout(()=>message.value='',4500)}
const fail=(e:any)=>{if(e.name!=='AbortError')error.value=e.message||'请求未完成'}
function stop(){clearInterval(timer);playing.value=false}
function resetPlay(){stop();actual.value=[];reveal.value=0}
function resetSearch(){
  opts.filters={};opts.emphasis='uniform';opts.mode='price'
  opts.count=20;opts.min_score=0;opts.weights={...defaults};opts.start='';opts.end=''
}
function setWindow(n:number){
  opts.length=n;opts.horizon=Math.max(3,Math.min(72,Math.round(n*3/7)));opts.start=''
}
function clickSummary(it:string, best?:Dict){
  if(best&&page.value===0) pick(best)
  else setIntervalView(it)
}
function pick(r:Dict){
  autoPick.value=false
  interval.value=r.interval;resetSearch();setWindow(r.length);opts.horizon=r.horizon
  follow.value=true;run()
}
function details(){
  if(page.value===0)page.value=1
  expanded.value=!expanded.value
}
async function setPage(i:number){
  if(i===page.value)return
  const before=page.value
  stop();page.value=i;autoPick.value=false;expanded.value=false
  if(i===3){await refresh(false);return}
  if(i===0){
    rank.value=0;autoPick.value=true;follow.value=true
    if(list.value.length){pick(list.value[0]);return}
    resetSearch();interval.value='1h';setWindow(168)
  }else if(i===2){
    follow.value=false;opts.start=''
    const v=status.value
    if(v?.count) opts.end=inputDate(advance(v.last_time,interval.value,-Math.min(opts.horizon*2,Math.floor(v.count/5))))
  }else if(before===0&&result.value)return
  await run()
}
function setDefaultLength(s:string){
  const wins=data.value.windows[s]
  if(wins)setWindow(s==='1h'?168:s==='1M'||s==='1w'?wins[0]:wins[Math.min(1,wins.length-1)])
}
function setIntervalView(s:string){
  autoPick.value=false
  interval.value=s
  setDefaultLength(s)
  if(page.value===2&&status.value?.last_time)opts.end=inputDate(advance(status.value.last_time,s,-opts.horizon))
  run()
}
function connect(){
  event?.close()
  event=new EventSource(url('events?market='+market.value))
  event.onmessage=e=>{
    const v=JSON.parse(e.data)
    live.value=v.quote && Math.abs(Date.now()-v.quote.time)<60000?v.quote:undefined
    if(v.version!==board.value.version&&page.value===0)syncBoard()
  }
}
let refreshing=false
async function syncBoard(){
  if(refreshing)return
  refreshing=true
  try{
    const m=market.value, b=await api('scanner?market='+m)
    if(m!==market.value)return
    board.value=b
    if(page.value===0&&autoPick.value&&list.value.length&&data.value.rows.length&&(!b.pending||!result.value&&!busy.value)){
      pick(list.value[0]);autoPick.value=!!b.pending
    }
  }catch(e){fail(e)}finally{refreshing=false}
}
async function refresh(initial=false){
  const m=market.value
  try{
    data.value=await api('data-status')
    if(m!==market.value)return
    const token=seq
    await syncBoard()
    if(page.value===3||token!==seq||busy.value)return
    const latest=status.value?.last_time
    if(initial || follow.value&&latest&&latest!==result.value?.asof&&page.value!==2)await run()
  }catch(e){fail(e)}
}
function request(){
  const f:Dict={}
  for(const [k,v] of Object.entries(opts.filters)){
    if(v)f[k]=k==='from'||k==='to'?Date.parse(String(v)+(k==='to'?'T23:59:59Z':'T00:00:00Z')):v
  }
  const {length,horizon,count,mode,min_score,samples}=opts
  const p:Dict={market:market.value,interval:interval.value,length,horizon,count,mode,min_score,samples,filters:f,end:utc(opts.end)}
  if(mode==='combined')p.weights={...opts.weights}
  p.emphasis=opts.emphasis==='focus'?Array.from({length:Math.min(1000,Number(length))},(_,i)=>i+1>=opts.focusL&&i+1<=opts.focusR?4:1):opts.emphasis
  return p
}
async function run(){
  const id=++seq
  ctrl?.abort();ctrl=new AbortController()
  validationCtrl?.abort();pendingReport.value=false;report.value=undefined;reportError.value=''
  busy.value=true;error.value='';resetPlay()
  result.value=undefined;context.value=[];index.value=0
  try{
    if(!status.value?.count)throw Error('该周期尚无数据，等待分钟历史归档同步。')
    if(opts.start){
      const part=await bars(market.value,interval.value,{start:utc(opts.start),end:utc(opts.end)??status.value.last_time,limit:1001})
      if(seq!==id)return
      if(!part.length||part.length>1000)throw Error('请调整起止日期，选取 12 至 1,000 根 K 线。')
      opts.length=part.length
    }
    if(opts.length>1000||!opts.length||!opts.horizon||opts.horizon>500)throw Error('匹配长度限 1,000 根，后续观察限 1 至 500 根。')
    const p=request()
    follow.value=!opts.end&&page.value!==2
    const r=await api('matches',p,ctrl.signal)
    if(seq!==id)return
    result.value=r
    if(!opts.end && r.asof>status.value?.last_time){
      const updated=await api('data-status',undefined,ctrl.signal)
      if(seq===id)data.value=updated
    }
    await earlier()
  }catch(e){if(seq===id)fail(e)}
  finally{if(seq===id)busy.value=false}
}
async function earlier(){
  const r=result.value;if(!r)return
  const end=(context.value[0]||query.value[0])?.[0]
  if(!end)return
  const more=await bars(r.options.market,r.options.interval,{end:end-1,limit:500})
  if(r===result.value){
    if(!more.length&&context.value.length)tell('已到历史起点')
    context.value=more.concat(context.value).slice(0,8000)
  }
}
async function submit(){
  autoPick.value=false
  if(page.value===0)page.value=1
  await run()
}
function brush(v:{start:number,end:number,length:number}){
  if(v.length<12||v.length>1000)return tell('请框选 12 至 1,000 根 K 线')
  opts.start=inputDate(v.start);opts.end=inputDate(v.end);opts.length=v.length
  submit()
}
function focus(v:{from:number,to:number}){
  opts.emphasis='focus';opts.focusL=v.from;opts.focusR=v.to
  submit()
}
function choose(i:number){
  index.value=i
  if(window.innerWidth<850)document.querySelector('.graph')?.scrollIntoView({behavior:'smooth'})
}
async function check(){
  if(!result.value)return
  const control=new AbortController()
  validationCtrl?.abort();validationCtrl=control;pendingReport.value=true;reportError.value='';report.value=undefined
  try{
    const v=await api('validation',{...saved.value,samples:opts.samples},control.signal)
    if(!control.signal.aborted)report.value=v
  }catch(e:any){if(!control.signal.aborted)reportError.value=e.message}
  finally{if(control===validationCtrl)pendingReport.value=false}
}
async function step(command:'all'|'next'|'play'){
  stop()
  const r=result.value;if(!r)return
  if(!actual.value.length){
    try{
      const future=await bars(r.options.market,r.options.interval,{start:r.asof+1,limit:r.options.horizon})
      if(result.value!==r)return
      const ix=future.findIndex((b,i)=>b[0]!==advance(r.asof,r.options.interval,i+1))
      actual.value=ix<0?future:future.slice(0,ix)
    }catch(e){fail(e);return}
  }
  const max=actual.value.length
  if(!max)return tell('该时点之后没有连续的已收盘行情，试试更早的日期。')
  if(command==='all')reveal.value=max
  if(command==='next')reveal.value=Math.min(max,reveal.value+1)
  if(command==='play'){
    if(reveal.value===max)reveal.value=0
    playing.value=true
    timer=window.setInterval(()=>{reveal.value++;if(reveal.value>=max)stop()},800/speed.value)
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
  download('BTCUSDT-'+interval.value+'.csv','\uFEFF'+fields.join(',')+'\n'+result.value?.matches.map((r:Dict)=>fields.map(k=>Number(r[k])).join(',')).join('\n'),'text/csv')
}
function saveTemplate(){
  localStorage.setItem('btc-template',JSON.stringify(opts));tell('已在本机保存匹配模板')
}
function restoreTemplate(){
  const t=localStorage.getItem('btc-template')
  if(!t)return tell('还没有模板')
  Object.assign(opts,JSON.parse(t));tell('已恢复参数，点击检索应用')
}
async function bookmark(){
  if(!result.value)return
  try{
    const item={id:result.value.id+'-'+index.value,note:note.value,created:Date.now(),result:result.value,index:index.value,actual:actual.value.slice(0,reveal.value)}
    books.value=await saveBook(item)
    tell('已保存在此浏览器的收藏夹');note.value=''
  }catch{tell('本地存储不可用或空间不足')}
}
function restore(b:Bookmark){
  ctrl?.abort();seq++;busy.value=false;error.value='';stop();autoPick.value=false;follow.value=false
  const p=b.result.options
  market.value=p.market;interval.value=p.interval;page.value=2;context.value=[];index.value=b.index
  resetSearch();Object.assign(opts,{end:inputDate(b.result.asof),mode:p.mode,length:p.length,horizon:p.horizon,count:p.count})
  result.value=b.result;actual.value=b.actual;reveal.value=b.actual.length;note.value=b.note;report.value=undefined
  drawer.value=false;expanded.value=false;live.value=undefined;connect();earlier().catch(fail);tell('已打开保存的历史快照')
}
async function importBook(e:Event){
  const el=e.target as HTMLInputElement
  try{
    const f=el.files?.[0];if(!f)return
    if(f.size>16000000)throw Error()
    const b=JSON.parse(await f.text())
    const valid=(a:unknown)=>Array.isArray(a)&&a.length<=1500&&a.every(v=>Array.isArray(v)&&v.length===6&&v.every(Number.isFinite))
    if(!b?.result?.matches?.[b.index]||!valid(b.actual)||!valid(b.result.query)||!Array.isArray(b.result.matches)||b.result.matches.length>30||
        !b.result.matches.every((m:Dict)=>valid(m.bars)&&valid(m.future))||b.result.options.market!=='spot'||
        !Object.keys(data.value.windows).includes(b.result.options.interval))throw Error()
    books.value=await saveBook({...b,created:Date.now(),id:crypto.randomUUID()});tell('导入成功')
  }catch{tell('请选择有效的单条收藏 JSON 文件')}finally{el.value=''}
}
onMounted(()=>{
  refresh(true);connect();ticker=window.setInterval(()=>refresh(),20000)
  saveBook().then(b=>books.value=b).catch(()=>tell('本机收藏不可用'))
})
onUnmounted(()=>{ctrl?.abort();validationCtrl?.abort();event?.close();clearInterval(ticker);stop()})
</script>

<template>
<header>
 <div class="wrap mast">
  <a class="logo" href="./" aria-label="刻舟求剑首页">
   <svg viewBox="0 0 40 40" width="34" height="34" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round"><path d="M4 23h28l-7 9H11zM9 18l8-9v9m7-13v13l10-8"/><path d="M5 36h25" opacity=".45"/></svg>
   刻舟求剑
  </a>
  <nav><button v-for="(p,i) in pages" :class="{active:page===i}" @click="setPage(i)"><component :is="icons[i]" :size="16"/>{{p}}</button></nav>
  <button class="shelf" @click="drawer=true"><BookMarked :size="16"/>收藏夹 <b v-if="books.length">{{books.length}}</b></button>
 </div>
</header>
<main class="wrap">
 <div class="headline flex">
  <div class="flex group"><span class="bitcoin">₿</span><div><h1>BTC<span>/</span>USDT <small>现货</small></h1><span class="muted">Binance · 币安</span></div>
   <div class="quote" v-if="live||last"><strong>{{fmt(live?.price??last?.[4])}}</strong><span>{{live?'最新成交':timeframe[interval]+' 查询收盘'}} · USDT</span></div>
  </div>
  <div class="flex health">
   <button class="status" @click="setPage(3)" :class="!status?.count||status.stale||status.gaps?'amber':'pos'"><Radio :size="16"/>{{topStatus}}</button>
   <div><b>{{dt(status?.last_time)}} UTC</b><small>{{timeframe[interval]}} · 最近已收盘 K 线开盘</small></div>
   <button title="刷新数据" aria-label="刷新数据" class="ghost" @click="refresh(true)"><RefreshCw :size="15"/></button>
  </div>
 </div>

 <template v-if="page!==3">
 <div class="hlevels" :class="{compact:page!==0}">
  <button v-for="h in hierarchy" :key="h.it" :class="{focus:interval===h.it}" @click="clickSummary(h.it,h.best)">
   <div class="celltitle"><b>{{timeframe[h.it]}}</b><span v-if="page===0" :class="h.best?.rare?'amber':''">{{h.best?.rare?'少样本':h.best?h.best.length+' 根':'—'}}</span></div>
   <template v-if="page===0">
    <div class="svalue">{{fmt(h.best?.score,1)}}<em v-if="h.best"> 分</em>
      <svg v-if="h.best" width="45" height="18" viewBox="0 0 45 18" aria-hidden="true"><path d="M0 15H45" stroke="#354252" stroke-width="3"/><path :d="'M0 15H'+h.best.score*.45" stroke="currentColor" stroke-width="3"/></svg>
    </div>
    <div class="subrow" v-if="h.best"><span>{{dt(h.best.end,false)}}</span><span :class="side(h.best.ret)">{{pct(h.best.ret)}}</span></div>
    <div class="subrow" v-else>{{!h.status?.count?'待同步':board.pending?'扫描中…':'样本不足'}}</div>
   </template>
  </button>
 </div>
 <div v-if="page===0" class="hint">从月线到 15 分钟逐级对照。每格显示该周期的代表匹配、历史终点及随后涨跌，点击查看完整历史。<span> 评分不代表上涨概率。</span></div>

 <section class="panel toolbar" v-if="page!==0">
  <div class="dividerTitle"><h2>{{page===2?'历史穿越':'自定义匹配'}}</h2><button class="link" @click="resetSearch();setDefaultLength(interval)">重置参数</button></div>
  <form @submit.prevent="submit">
   <div class="controls">
    <label>匹配模式<select v-model="opts.mode"><option v-for="m in modes" :value="m">{{labels[m]}}</option></select></label>
    <label>匹配根数<input v-model.number="opts.length" type="number" :min="interval==='1M'?6:interval==='1w'?8:12" max="1000" @input="opts.start=''" required></label>
    <label>后续观察根数<input v-model.number="opts.horizon" type="number" min="1" max="500" required></label>
    <label>截止开盘时间 · UTC<input type="datetime-local" v-model="opts.end" :max="inputDate(status?.last_time)" :min="inputDate(status?.first_time)"></label>
    <button type="button" @click="details()" :class="{selected:expanded}"><SlidersHorizontal :size="15"/>筛选</button>
    <button class="primary" :disabled="busy"><Search :size="16"/>{{busy?'搜索中':'开始匹配'}}</button>
   </div>
   <div class="flex presets"><span>常用长度</span><button type="button" v-for="n in data.windows[interval]" :class="{selected:n===opts.length}" @click="setWindow(n)">{{n}} 根</button>
    <button type="button" @click="opts.end='';opts.start='';submit()" class="link">最新已收盘</button>
   </div>
   <div v-if="expanded" class="controls fields">
    <label>从此时间框选 · UTC<input type="datetime-local" v-model="opts.start" :max="opts.end||inputDate(status?.last_time)"></label>
    <label>最多保留<select v-model.number="opts.count"><option v-for="x in [1,5,10,20,30]" :value="x">{{x}} 个样本</option></select></label>
    <label>最低相似分<input v-model.number="opts.min_score" type="number" min="0" max="100" step="0.1"></label>
    <label>片段权重<select v-model="opts.emphasis"><option value="uniform">整体均匀</option><option value="recent">近期优先</option><option value="early">开头优先</option><option value="middle">中间优先</option><option value="focus">自定义重点区间</option></select></label>
    <template v-if="opts.emphasis==='focus'"><label v-for="(label,key) in {focusL:'重点起始根',focusR:'重点结束根'}">{{label}}<input type="number" min="1" :max="opts.length" v-model.number="opts[key]"></label></template>
    <label>历史形态<select v-model="opts.filters.pattern"><option :value="undefined">全部形态</option><option v-for="name in data.patterns">{{name}}</option></select></label>
    <label v-for="[k,title,values] in tools">{{title}}<select v-model="opts.filters[k]"><option :value="undefined">不限</option><option v-for="(s,v) in values" :value="v">{{s}}</option></select></label>
    <label>历史范围起点<input type="date" v-model="opts.filters.from"></label>
    <label>历史范围终点<input type="date" v-model="opts.filters.to"></label>
   </div>
   <div class="controls fields" v-if="opts.mode==='combined'">
    <label v-for="(_,k) in defaults">{{labels[k]}} · {{opts.weights[k]}}<input type="range" min="0" max="100" v-model.number="opts.weights[k]"></label>
   </div>
   <div class="flex presets" v-if="expanded||opts.mode==='combined'">
    <button type="button" @click="saveTemplate">保存模板</button><button type="button" @click="restoreTemplate">载入模板</button>
    <span>起止时间优先于根数。重点区间内权重 ×4，组合权重自动归一化。</span>
   </div>
  </form>
 </section>
 <div v-if="error" class="warn" role="alert"><TriangleAlert :size="16"/>{{error}} <button @click="run()">重试</button></div>
 <div :class="['workspace',{wide:page!==0}]">
  <div class="panel graph">
   <div v-if="busy&&!result" class="pending"><RefreshCw class="spin"/>正在检索 {{timeframe[interval]}} · {{opts.length}} 根历史窗口…</div>
   <template v-if="result">
    <div class="dividerTitle">
     <h2><span class="dot"></span>{{timeframe[interval]}} · {{query.length}} 根 <span class="label">{{labels[result.engine]}}</span></h2>
     <div class="flex">
      <button class="ghost" @click="details()"><SlidersHorizontal :size="15"/>调整匹配</button>
      <button class="ghost" @click="bookmark"><BookmarkPlus :size="15"/>收藏</button>
     </div>
    </div>
    <div class="dates">
     <span>查询 {{dt(query[0]?.[0])}} — {{dt(result.asof)}}</span>
     <span class="amber" v-if="chosen">历史 #{{index+1}}　{{dt(chosen.start)}} — {{dt(chosen.end)}}</span>
    </div>
    <PatternChart :key="result.id" :query="query" :history="chosen?.bars" :future="chosen?.future" :actual="revealed" :context="context" :interval="interval" :replay="page===2" @select="brush" @focus-range="focus" @load-earlier="earlier"/>
    <div class="transport flex" v-if="page===2">
      <button @click="stop();reveal=0" title="重新开始"><RotateCcw :size="15"/></button>
      <button class="primary" @click="playing?stop():step('play')"><component :is="playing?Pause:Play" :size="15"/>{{playing?'暂停':'播放实际走势'}}</button>
      <button @click="step('next')"><StepForward :size="15"/>下一根</button>
      <select v-model.number="speed" @change="stop()"><option v-for="s in [1,2,4,8]" :value="s">{{s}}×</option></select>
      <button @click="step('all')">揭晓后续</button>
      <span>{{reveal}} / {{saved.horizon}} 根</span>
      <b v-if="reveal&&last">实际 {{pct((revealed.at(-1)![4]/last[4]-1)*100)}}</b>
    </div>
    <div v-for="w in result.warnings" class="alertline">{{w}}</div>
    <div v-if="chosen" class="summary">
     <div><small>形态相似度</small><strong class="amber">{{fmt(chosen.score,1)}} <em>/ 100</em></strong></div>
     <div><small>历史后续 {{duration(saved.horizon)}}</small><strong :class="side(chosen.ret)">{{pct(chosen.ret)}}</strong></div>
     <div><small>最大上涨</small><strong class="pos">{{pct(chosen.mfe)}}</strong></div>
     <div><small>最大下跌</small><strong class="neg">{{pct(chosen.mae)}}</strong></div>
     <div><small>收盘最大回撤</small><strong>{{pct(chosen.drawdown)}}</strong></div>
    </div>
   </template>
   <div v-else-if="!busy" class="pending">请选择有足够历史的周期和区间</div>
  </div>
  <aside class="panel scanner" v-if="page===0">
   <div class="dividerTitle"><h2><ScanLine :size="18"/> 扫描排行</h2><small>{{board.pending?'扫描中 · '+board.pending:'已完成 · '+board.rows.length}}</small></div>
   <div class="rankTabs"><button v-for="(t,i) in ranks" :class="{selected:rank===i}" @click="rank=i">{{t}}</button></div>
   <div v-if="board.error" class="alertline">{{board.error}}</div>
   <div class="cols boardhead"><span>周期 / 长度</span><span>相似分</span><span>历史随后</span><span>样本</span></div>
   <div class="rail">
    <button v-for="r in list" :key="r.interval+r.length" class="scanrow" :class="{current:r.interval===interval&&r.length===saved.length&&saved.mode==='price'}" @click="pick(r)">
      <div class="cols"><span><b>{{timeframe[r.interval]}}</b> / {{r.length}}</span><b class="amber">{{fmt(r.score,1)}}</b><b :class="side(r.ret)">{{pct(r.ret)}}</b><span>{{r.count}}</span></div>
      <div class="flex micro"><span>{{dt(r.end,false)}} · {{duration(r.horizon,r.interval)}}</span>
       <span v-if="rank===3">分歧 {{fmt(r.spread,1)}}pp</span>
       <span v-else-if="rank===1">{{r.consensus.intervals.map((it:string)=>timeframe[it]).join(' / ')}}</span>
       <span v-else>{{r.percentile!=null?'分位 '+fmt(r.percentile,0)+'%':'待校准'}} · 低点 {{pct(r.mae)}}</span>
      </div>
    </button>
    <div class="pending short" v-if="!list.length">{{board.pending?'正在逐级扫描…':'暂无符合条件的匹配'}}</div>
   </div>
   <p class="hint">先按同周期同长度的历史分位排序，未校准结果排在后面。少于 10 段的匹配单列。</p>
  </aside>
 </div>
 <section class="panel" v-if="page===2&&result">
  <div class="dividerTitle"><h2>滚动历史验证</h2><div class="flex"><select v-model.number="opts.samples"><option v-for="n in [10,20,40,80,100]" :value="n">最多 {{n}} 次</option></select><button class="primary" @click="check" :disabled="pendingReport">{{pendingReport?'验证中…':'运行验证'}}</button></div></div>
  <p>使用图上这组参数，按时间保留最后 20% 作样本外验证。每个时点只检索当时已知的完整历史。Brier 分数和误差越低越好。</p>
  <p v-if="reportError" class="amber">{{reportError}}</p>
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
 <div class="bottomRows" v-if="result&&chosen">
  <section class="panel">
   <div class="dividerTitle"><h2>历史样本 <span class="label">{{result.effective_count}} / {{fmt(result.candidates,0)}} 个候选</span></h2>
    <button class="ghost" @click="exportCsv"><Download :size="14"/> CSV</button>
   </div>
   <div class="scroll matchtable">
    <table><thead><tr><th>排名</th><th>历史匹配终点 · UTC</th><th>形态</th><th>相似度</th><th>随后 {{saved.horizon}} 根</th><th>最大下跌</th></tr></thead>
     <tbody><tr v-for="(r,i) in result.matches" :key="r.end" tabindex="0" :class="{picked:index===Number(i)}" @click="choose(Number(i))" @keydown.enter="choose(Number(i))">
      <td>{{String(Number(i)+1).padStart(2,'0')}}</td><td>{{dt(r.end)}}</td><td>{{r.pattern?.name}}</td><td class="amber">{{fmt(r.score,1)}}</td><td :class="side(r.ret)">{{pct(r.ret)}}</td><td>{{pct(r.mae)}}</td>
     </tr></tbody>
    </table>
   </div>
  </section>
  <section class="panel">
   <div class="dividerTitle"><h2>为什么相似</h2><span class="label">#{{index+1}} · {{chosen.length}} 根</span></div>
   <p>当前 {{result.pattern?.name}}　<ArrowRight :size="12"/>　历史 {{chosen.pattern?.name}}</p>
   <div class="part" v-for="(v,k) in chosen.parts"><span>{{labels[k]??k}}</span><div><i :style="{width:Math.min(100,Number(v))+'%'}"></i></div><b>{{fmt(v,1)}}</b></div>
   <p class="note" v-for="n in chosen.notes">{{n}}</p>
   <p v-if="selectedScan?.consensus?.intervals.length>1&&page===0">共同区间 {{dt(selectedScan.consensus.start)}} — {{dt(selectedScan.consensus.end)}} · {{selectedScan.consensus.intervals.join(' / ')}}</p>
   <div class="flex"><input v-model="note" placeholder="添加本地备注" maxlength="200"><button @click="bookmark"><BookmarkPlus :size="15"/>保存</button></div>
  </section>
 </div>
 <section v-if="result?.matches?.length" class="panel">
  <div class="dividerTitle"><h2>历史后续分布</h2><small>去重后 {{result.matches.length}} 段 · 收盘涨跌幅</small></div>
  <div class="scroll"><table><thead><tr><th>观察期</th><th>上涨 / 下跌</th><th>上涨比例</th><th>中位涨跌</th><th>平均涨跌</th><th>第 10 – 90 百分位</th></tr></thead>
  <tbody><tr v-for="r in visibleStats"><td>{{duration(r.horizon)}} · {{r.horizon}} 根</td><td>{{r.up}} / {{r.down}}</td><td>{{fmt(r.up_rate,1)}}%</td><td :class="side(r.median)">{{pct(r.median)}}</td><td>{{pct(r.mean)}}</td><td>{{pct(r.p10)}} — {{pct(r.p90)}}</td></tr></tbody></table></div>
  <h3>入选样本月份 <small>点击月份查看当月排名最高的片段</small></h3><AnalysisPlot :data="result.heatmap" @jump="jump"/>
 </section>
 </template>
 <section v-else class="panel">
  <div class="dividerTitle"><h2>币安现货 · 历史覆盖</h2><button @click="refresh()"><RefreshCw :size="14"/>刷新</button></div>
  <p>时间统一为 UTC。六个分析周期自大到小排列，1m 是回补和校验用的底层数据。下载包含该周期已保存的全部合规记录。</p>
  <div class="scroll"><table><thead><tr><th>周期</th><th>已收盘</th><th>最早开盘</th><th>最近开盘</th><th>内部缺口</th><th>状态</th><th>数据</th></tr></thead>
   <tbody><tr v-for="s in [...rows].sort((a,b)=>timeframes.indexOf(b.interval)===-1?-1:timeframes.indexOf(a.interval)===-1?1:timeframes.indexOf(a.interval)-timeframes.indexOf(b.interval))">
    <td>{{timeframe[s.interval]||'1m 底库'}}</td><td>{{fmt(s.count,0)}}</td><td>{{dt(s.first_time)}}</td><td>{{dt(s.last_time)}}</td><td :class="{amber:s.gaps}">{{s.gaps}}</td><td :class="s.stale?'amber':'pos'">{{!s.count?'待回补':s.stale?'滞后':'已同步'}}</td><td><a v-if="s.count&&s.interval!=='1m'" :href="url('export/'+s.interval)" download>CSV ↓</a><span v-else>—</span></td>
   </tr></tbody>
  </table></div>
  <p v-if="data.revision">版本 {{data.revision.slice(0,12)}} · 现货上市于 2017-08-17 04:00 UTC。周、月 K 按日历起点标记，首根仅含上市后的成交。</p>
  <p>采集心跳 {{dt(rows[0]?.heartbeat)}} · 数据来自币安公开 K 线。缺失记录不前向填充，跨缺口的片段不参与匹配。</p>
  <p v-for="err in rows[0]?.errors" class="amber">{{err}}</p>
 </section>
 <footer>BTCUSDT · Binance Spot　 /　UTC　 /　历史路径仅供对照，未来走势可能完全不同。</footer>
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
