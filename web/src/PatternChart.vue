<script lang="ts">
import type { Mapping } from './chartModel'

// Match results remount the chart. Keep display choices for this tab only.
function chartDefaults() {
  return {
    mapping:'ratio' as Mapping, showCurrent:true, showHistory:true, showVolume:true,
    overlayCandles:true, split:false, log:false, stretch:false,
  }
}
const chartViews=new Map<string,ReturnType<typeof chartDefaults>>()
</script>

<script setup lang="ts">
import { computed, getCurrentInstance, nextTick, onBeforeUnmount, onMounted, reactive, ref, toRefs, watch } from 'vue'
import {
  createChart, CandlestickSeries, ColorType, CrosshairMode, HistogramSeries, LineSeries, LineStyle,
  PriceScaleMode, createSeriesMarkers, type Time, type IChartApi, type ISeriesApi, type IPriceLine, type UTCTimestamp,
} from 'lightweight-charts'
import { Camera, ChevronLeft, Maximize2, Minimize2, MoveHorizontal, RotateCcw, ZoomIn, ZoomOut, Check, X } from 'lucide-vue-next'
import { last, project, projectLive, endingWindow, type Bar, type Point, type Landmark, type Sample } from './chartModel'
import { dt as date, type Dict } from './api'

const props = withDefaults(defineProps<{
  query: Bar[], history?: Bar[], future?: Bar[], actual?: Bar[], context?: Bar[], interval: string, replay?: boolean
  fixedLength?:number, stateKey?:string, liveBar?:Bar, preview?:boolean, readOnly?:boolean, matches?:Dict[]
}>(), { history:()=>[], future:()=>[], actual:()=>[], context:()=>[], matches:()=>[], replay:false })
const emit = defineEmits<{
  select:[range:{start:number,end:number,length:number}],
  focusRange:[range:{from:number,to:number}],
  choose:[index:number],
  loadEarlier:[]
}>()
const canLoad = !!getCurrentInstance()?.vnode.props?.onLoadEarlier
const canFocus = !!getCurrentInstance()?.vnode.props?.onFocusRange

const utc = (ms:number) => (ms/1000) as UTCTimestamp
const fmt = (v:number) => Number.isFinite(v) ? v.toLocaleString('en-US',{ maximumFractionDigits:2, minimumFractionDigits:2 }) : '—'
const pct = (v:number) => (v>0?'+':'')+v.toFixed(2)+'%'
const cash = (v:number) => mapping.value === 'percent' ? pct(v) : fmt(v)
const candle = (p:Point) => ({ time:utc(p.time),open:p.candle[1],high:p.candle[2],low:p.candle[3],close:p.candle[4] })
const line = (p:Point) => ({time:utc(p.time),value:p.candle[4]})
const host = ref<HTMLDivElement>()
const viewKey=computed(()=>props.stateKey??props.interval+':analyze')
const view=reactive({...chartDefaults(),...chartViews.get(viewKey.value)})
const {mapping,showCurrent,showHistory,showVolume,overlayCandles,split,log,stretch}=toRefs(view)
watch(viewKey,(next,previous)=>{
  chartViews.set(previous,{...view})
  Object.assign(view,chartViews.get(next)??chartDefaults())
})
const expanded = ref(false), drawing = ref(false), cursor = ref<number>(), pointed = ref<Landmark>()
const divider = ref(-1), marker = ref(-1), leftEdge=ref(0), rightEdge=ref(0)
const startIx = ref(-1), endIx = ref(-1), spanStart = ref(0), spanEnd = ref(0)
const imageWarning = ref('')
const hasMatch = computed(() => !!props.history.length)
const dual = computed(()=>split.value && showCurrent.value && showHistory.value && hasMatch.value)
const elastic = computed(()=>hasMatch.value && (props.history.length !== props.query.length ||
  props.matches.some(r=>r.bars?.length && r.bars.length!==props.query.length)))
const model = computed(()=>project(props, mapping.value, stretch.value && elastic.value))
const selectedRank=computed(()=>model.value.samples.find(s=>s.selected)?.rank)
const live = computed(()=>showCurrent.value && !props.readOnly ? projectLive(props,mapping.value) : undefined)
const locked = computed(()=>props.preview || props.readOnly)
const recent = computed(()=>cursor.value ?? last(model.value.now)?.time ?? model.value.end)
const atMarket = computed(()=>model.value.now.find(b=>b.time===recent.value)?.source ??
  (live.value?.time===recent.value ? live.value.source : undefined))
const atHistorical = computed(()=>model.value.match.find(b=>b.time===recent.value) ?? model.value.next.find(b=>b.time===recent.value))
const hover = computed(()=>showCurrent.value && atMarket.value || (showHistory.value && atHistorical.value?.source))
const brush = computed(()=>{
  if (!drawing.value || startIx.value<0 || endIx.value<0) return null
  const candles=model.value.candles
  const lo = Math.min(startIx.value,endIx.value), hi = Math.max(startIx.value,endIx.value)
  if (!candles[lo] || !candles[hi]) return null
  const prefix=model.value.prefix
  return {start:candles[lo][0],end:candles[hi][0],length:hi-lo+1,change:100*(candles[hi][4]/candles[lo][4]-1),
    from:lo-prefix+1,to:hi-prefix+1}
})
const lookback=computed(()=>props.fixedLength??props.query.length)
const windowAtEnd=computed(()=>brush.value
  ? endingWindow(model.value.candles,Math.max(startIx.value,endIx.value),lookback.value,props.interval)
  : null)
const validFocus = computed(()=>!!brush.value && brush.value.from>=1 && brush.value.to<=props.query.length && brush.value.length<props.query.length)

let chart:IChartApi|undefined
let current:ISeriesApi<'Candlestick'>|undefined, volume:ISeriesApi<'Histogram'>|undefined
let grid:ISeriesApi<'Line'>|undefined
const curves=new Map<number,ISeriesApi<'Line'>>()
let paintLive:(()=>void)|undefined
let ro:ResizeObserver|undefined, request=0, oldOverflow='', activePointer:number|undefined
const green='#22cbaa', red='#ef6473', gold='#f8b85a', amber='rgba(234,158,66,0.65)', snapshot='#94c6ff'

function emphasize(sample:Sample,on:boolean){
  curves.get(sample.rank)?.applyOptions({color:on?sample.color:sample.color+'99',lineWidth:on?2:1})
}
function choose(sample:Sample){
  if(sample.selected)overlayCandles.value=true
  else emit('choose',sample.rank-1)
}

function locate(){
  if(!chart) return
  const t = chart.timeScale()
  leftEdge.value = chart.priceScale('left').width()
  rightEdge.value = chart.priceScale('right').width()
  const x = (ts?:number) => {
    if(ts==null) return -1
    const pos=t.timeToCoordinate(utc(ts))
    return pos==null || pos<0 || pos>t.width() ? -1 : pos+leftEdge.value
  }
  divider.value=x(model.value.end)
  marker.value=x(pointed.value?.time)
  if(brush.value){
    const a=x(brush.value.start),b=x(brush.value.end)
    spanStart.value=Math.max(a,leftEdge.value)
    spanEnd.value=b<0?spanStart.value:b
  }
}
function schedule(){
  if(request) return
  request=requestAnimationFrame(()=>{request=0;locate()})
}
function reset(){
  const {prefix,grid} = model.value
  if(!chart || !grid.length) return
  const extra = Math.max(2,Math.round((grid.length-prefix)*.035))
  chart.timeScale().setVisibleLogicalRange({from:prefix-extra,to:grid.length-1+extra})
  chart.priceScale('right').applyOptions({autoScale:true})
  if(dual.value) chart.priceScale('right',1).applyOptions({autoScale:true})
  if(mapping.value==='raw' && !dual.value && showCurrent.value) chart.priceScale('left').applyOptions({autoScale:true})
  schedule()
}
function zoom(factor:number){
  if(!chart) return
  const view=chart.timeScale().getVisibleLogicalRange()
  if (!view) return
  const half=Math.max(4,(view.to-view.from)*factor/2), mid=(view.from+view.to)/2
  chart.timeScale().setVisibleLogicalRange({from:mid-half, to:mid+half})
}
function reveal(landmark:Landmark){
  if(pointed.value?.name===landmark.name){ pointed.value=undefined; schedule();return }
  pointed.value=landmark
  if(chart){
    const pos=chart.timeScale().timeToCoordinate(utc(landmark.time))
    if(pos==null || pos<0 || pos>chart.timeScale().width()) reset()
  }
  schedule()
}

// The live series always belongs to the query pane and shares its price scale.
// Only the one forming candle and volume column change on a tick. The snapshot,
// chart viewport, time grid and historical series stay untouched.
function attachLive(c:IChartApi,source:ISeriesApi<'Candlestick'>){
  const forming=c.addSeries(CandlestickSeries,{
    priceFormat:source.options().priceFormat,priceLineVisible:false,lastValueVisible:false,
    upColor:'rgba(34,203,170,.42)',downColor:'rgba(239,100,115,.42)',
    wickUpColor:green,wickDownColor:red,borderUpColor:green,borderDownColor:red,
  })
  const quantity=showVolume.value ? c.addSeries(HistogramSeries,{
    priceScaleId:'volume',priceFormat:{type:'volume'},lastValueVisible:false,priceLineVisible:false,
  }) : undefined
  const marker=createSeriesMarkers(forming,[],{zOrder:'aboveSeries'})
  let priceLine:IPriceLine|undefined, lastTime:number|undefined, lastColor:string|undefined
  return ()=>{
    const p=live.value
    if(lastTime!=null && p?.time!==lastTime){
      marker.setMarkers([])
      forming.setData([])
      quantity?.setData([])
      if(priceLine)source.removePriceLine(priceLine)
      priceLine=undefined; lastTime=undefined; lastColor=undefined
      schedule()
    }
    if(!p)return
    const up=p.source[4]>=p.source[1],color=up?green:red
    forming.update(candle(p))
    quantity?.update({time:utc(p.time),value:p.source[5],color:up?'rgba(34,203,170,.6)':'rgba(239,100,115,.6)'})
    const price=p.candle[4]
    if(priceLine)priceLine.applyOptions({price,color})
    else priceLine=source.createPriceLine({price,color,title:'现价',lineStyle:LineStyle.Dashed,lineWidth:1,axisLabelVisible:true})
    if(color!==lastColor){
      marker.setMarkers([{time:utc(p.time),position:'aboveBar',shape:'circle',color,text:'形成中',size:.55}])
      lastColor=color
    }
    lastTime=p.time
    schedule()
  }
}
function updateLive(){
  if(!paintLive && chart && current && live.value)paintLive=attachLive(chart,current)
  paintLive?.()
}
function updateActual(){
  const m=model.value
  grid?.setData(m.grid.map(t=>({time:utc(t)})))
  const isSnapshot=(p:Point)=>props.preview && p.time===m.end
  current?.setData(m.now.map(p=>isSnapshot(p)
    ? {...candle(p),color:'rgba(148,198,255,.2)',wickColor:snapshot,borderColor:snapshot} : candle(p)))
  volume?.setData(m.now.map(p=>({time:utc(p.time),value:p.source[5],color:isSnapshot(p)
    ? 'rgba(148,198,255,.25)' : p.source[4]>=p.source[1]?'rgba(34,203,170,.33)':'rgba(239,100,115,.33)'})))
  schedule()
}
function rebuild(keepView=false){
  if (!host.value) return
  const prev=keepView ? chart?.timeScale().getVisibleLogicalRange() : null
  chart?.remove()
  curves.clear()
  chart=undefined; current=undefined; volume=undefined; grid=undefined; paintLive=undefined
  cursor.value=undefined; pointed.value=undefined; drawing.value=false
  startIx.value=endIx.value=-1
  if(!props.query.length) return
  if(!hasMatch.value) showCurrent.value=true
  const m=model.value
  const percent=mapping.value==='percent'
  const originalAxis=mapping.value==='raw' && !dual.value && showCurrent.value && showHistory.value && hasMatch.value
  const scales = { borderVisible:false, mode:log.value && !percent ? PriceScaleMode.Logarithmic : PriceScaleMode.Normal,
    scaleMargins:{top:.1,bottom:showVolume.value && showCurrent.value ? .24 : .09} }
  const priceFormat = percent ? {type:'custom' as const, formatter:pct, minMove:0.001} : {type:'price' as const, precision:2,minMove:.01}
  const common = {priceLineVisible:false,lastValueVisible:false,priceFormat}
  chart=createChart(host.value,{
    width:host.value.clientWidth,height:host.value.clientHeight,
    layout:{textColor:'#91a4b6',fontSize:11,fontFamily:'system-ui, sans-serif',background:{type:ColorType.Solid,color:'#111922'},
      panes:{separatorColor:'#293745',separatorHoverColor:'#495969'}},
    grid:{vertLines:{color:'#192633'},horzLines:{color:'#202f3c'}},
    crosshair:{mode:CrosshairMode.Normal,vertLine:{color:'#687e94',labelBackgroundColor:'#314253'},
      horzLine:{color:'#687e94',labelBackgroundColor:'#314253'}},
    localization:{locale:'zh-CN',timeFormatter:(t:Time)=>date(Number(t)*1000)+' 北京时间'},
    rightPriceScale:scales,leftPriceScale:{...scales,visible:originalAxis,textColor:gold},
    timeScale:{timeVisible:true,secondsVisible:false,borderColor:'#23313e',minBarSpacing:.1,
      shiftVisibleRangeOnNewBar:false,lockVisibleTimeRangeOnResize:true,
      tickMarkFormatter:(t:Time)=>{
        const dt=date(Number(t)*1000)
        return /[mh]$/.test(props.interval)?dt.slice(8,10)+'日 '+dt.slice(11,16):dt.slice(2,10)
      }},
  })
  // Whitespace keeps historical-only, hidden layers and replay frames on the same timeline.
  grid=chart.addSeries(LineSeries,{...common,visible:false})
  const historical={...common,priceScaleId:originalAxis?'left':'right'}
  const pane=dual.value ? 1 : 0
  // Draw alternatives first so neither the query nor the selected candles
  // are obscured. Each line spans the match and its own historical follow-up.
  if(showHistory.value){
    for(const sample of m.samples){
      if(sample.selected)continue
      const curve=chart.addSeries(LineSeries,{...historical,color:sample.color+'99',lineWidth:1,crosshairMarkerVisible:false},pane)
      curve.setData(sample.closes.map(p=>({time:utc(p.time),value:p.value})))
      curves.set(sample.rank,curve)
    }
  }
  if(showCurrent.value){
    if(showVolume.value){
      volume=chart.addSeries(HistogramSeries,{priceScaleId:'volume',priceFormat:{type:'volume'},lastValueVisible:false,priceLineVisible:false})
      volume.priceScale().applyOptions({scaleMargins:{top:.83,bottom:.015}})
    }
    current=chart.addSeries(CandlestickSeries,{...common,upColor:green,downColor:red,wickUpColor:green,wickDownColor:red,borderVisible:false})
    current.createPriceLine({price:m.anchor, color:props.preview?snapshot:green, lineWidth:1,lineStyle:LineStyle.Dotted,
      axisLabelVisible:true,title:props.preview?'快照':''})
  }
  updateActual()
  if(showHistory.value && m.match.length){
    const shade=dual.value || !showCurrent.value ? '#ecac63' : amber
    if (overlayCandles.value){
      const old=chart.addSeries(CandlestickSeries,{...historical,upColor:'transparent',downColor:shade,
        wickUpColor:shade,wickDownColor:shade,borderUpColor:shade,borderDownColor:shade},pane)
      old.setData(m.match.map(candle))
      const later=chart.addSeries(CandlestickSeries,{...historical,upColor:'transparent',downColor:gold,
        wickUpColor:gold,wickDownColor:gold,borderUpColor:gold,borderDownColor:gold},pane)
      later.setData(m.next.map(candle))
      if(m.next.length) createSeriesMarkers(later,m.levels.slice(0,2).sort((a,b)=>a.time-b.time).map(l=>({
        time:utc(l.time),position:l.high?'aboveBar' as const:'belowBar' as const,shape:'circle' as const,color:gold,size:.55
      })))
    } else {
      const old=chart.addSeries(LineSeries,{...historical,color:shade,lineWidth:2,crosshairMarkerRadius:3},pane)
      old.setData(m.match.map(line))
      const later=chart.addSeries(LineSeries,{...historical,color:gold,lineWidth:2,crosshairMarkerRadius:3},pane)
      later.setData([last(m.match),...m.next].map(line))
    }
    if(dual.value){
      chart.panes()[0].setStretchFactor(1.4)
      chart.priceScale('right',1).applyOptions({...scales,scaleMargins:{top:.09,bottom:.09}})
    }
  }
  updateLive()
  chart.subscribeCrosshairMove(p=>{cursor.value=p.time==null?undefined:Number(p.time)*1000})
  chart.timeScale().subscribeVisibleLogicalRangeChange(schedule)
  if(prev) chart.timeScale().setVisibleLogicalRange(prev)
  else reset()
  schedule()
}
function cancelSelect(){drawing.value=false;startIx.value=endIx.value=-1;activePointer=undefined}
function toggleSelect(){
  if(locked.value)return
  if (drawing.value) return cancelSelect()
  if(!showCurrent.value){showCurrent.value=true;nextTick(()=>{drawing.value=true})}
  else drawing.value=true
}
function index(e:PointerEvent){
  if(!chart || !host.value) return -1
  const pos=chart.timeScale().coordinateToLogical(e.clientX-host.value.getBoundingClientRect().left-leftEdge.value)
  return Math.min(model.value.candles.length-1,Math.max(0,Math.round(pos??0)))
}
function begin(e:PointerEvent){
  if(!e.isPrimary || e.button!==0) return
  activePointer=e.pointerId
  ;(e.currentTarget as HTMLElement).setPointerCapture(e.pointerId)
  startIx.value=endIx.value=index(e)
  locate()
}
function drag(e:PointerEvent){
  if(e.pointerId===activePointer){endIx.value=index(e);locate()}
}
function confirm(){
  const cut=windowAtEnd.value
  if(locked.value || !cut) return
  emit('select',cut)
  cancelSelect()
}
function focusSelection(){
  const cut=brush.value
  if(locked.value || !cut || !validFocus.value) return
  emit('focusRange',{from:cut.from,to:cut.to})
  cancelSelect()
}
function save(){
  if(!chart || !host.value) return
  const snap=chart.takeScreenshot(false)
  const output=document.createElement('canvas')
  const scale=snap.width/host.value.clientWidth
  output.width=snap.width; output.height=Math.ceil(snap.height+62*scale)
  const pen=output.getContext('2d')!
  pen.fillStyle='#111922';pen.fillRect(0,0,output.width,output.height)
  pen.drawImage(snap,0,62*scale)
  pen.scale(scale,scale)
  pen.fillStyle='#e6edf4';pen.font='bold 14px sans-serif'
  const maxWidth=output.width/scale-20
  pen.fillText('BTCUSDT · '+props.interval+'   '+(props.preview?'匹配快照 ':'')+date(model.value.end)+' 北京时间',10,22,maxWidth)
  pen.font='12px sans-serif';pen.fillStyle=gold
  const legend=showHistory.value&&props.history.length
    ? '历史 '+model.value.samples.length+' 段 · 金色 #'+selectedRank.value+' · '+date(props.history[0][0])+' 北京时间 · 右侧为历史后续'
    : '查询行情'
  pen.fillText(legend+(live.value?' · 形成中 '+fmt(live.value.source[4])+' USDT':''),10,44,maxWidth)
  if(divider.value>=0){
    pen.strokeStyle='#8597a9';pen.setLineDash([5,4]);pen.beginPath()
    pen.moveTo(divider.value,62);pen.lineTo(divider.value,output.height/scale-28);pen.stroke()
  }
  const a=document.createElement('a')
  a.download='BTC-'+props.interval+'-'+model.value.end+'.png'
  try{a.href=output.toDataURL('image/png');a.click()}catch{imageWarning.value='截图失败，请使用系统截图'}
}
function toggleSize(){
  if(expanded.value){expanded.value=false;document.body.style.overflow=oldOverflow}
  else{oldOverflow=document.body.style.overflow;document.body.style.overflow='hidden';expanded.value=true}
}
function key(e:KeyboardEvent){
  if(e.key!=='Escape') return
  if(drawing.value) cancelSelect()
  else if(expanded.value) toggleSize()
}
watch(selectedRank,()=>{overlayCandles.value=true})
watch(()=>[props.query,props.context,stretch.value,props.history,props.future,props.matches,props.interval,
  props.preview,props.replay,props.readOnly,mapping.value,showHistory.value,showCurrent.value,
  showVolume.value,overlayCandles.value,split.value,log.value] as const,
  ([q,context,scale],[previous,oldContext,oldScale])=>{
    // Switching the selected rank only changes the rendering, not the window.
    const sameQuery=q===previous || (props.preview && q[0]?.[0]===previous[0]?.[0])
    rebuild(sameQuery && context===oldContext && scale===oldScale)
  },{flush:'post'})
watch(()=>props.actual,updateActual,{deep:true,flush:'post'})
watch(live,updateLive,{flush:'post'})
onMounted(()=>{
  rebuild()
  ro=new ResizeObserver(()=>{
    if(!host.value || !host.value.clientWidth || !host.value.clientHeight) return
    chart?.resize(host.value.clientWidth,host.value.clientHeight)
    schedule()
  })
  if(host.value) ro.observe(host.value)
  document.addEventListener('keydown',key)
})
onBeforeUnmount(()=>{
  chartViews.set(viewKey.value,{...view})
  if(expanded.value) toggleSize()
  ro?.disconnect();chart?.remove();cancelAnimationFrame(request)
  document.removeEventListener('keydown',key)
})
</script>

<template>
  <div class="pc" :class="{ expanded, dual }">
    <div class="pc-tools">
      <div class="pc-row">
        <button class="pc-layer" :disabled="!showHistory||!hasMatch" :aria-pressed="showCurrent" @click="showCurrent=!showCurrent"><i class="pc-now"></i>查询</button>
        <button class="pc-layer" :disabled="!showCurrent||!hasMatch" :aria-pressed="showHistory&&hasMatch" @click="showHistory=!showHistory"><i class="pc-old"></i>历史</button>
        <select v-model="mapping" aria-label="历史映射方式" title="历史映射方式">
          <option value="ratio">等比例映射</option><option value="vol">波动率映射</option><option value="raw">原始价格</option><option value="percent">百分比</option>
        </select>
        <button :aria-pressed="overlayCandles" title="在历史蜡烛和折线之间切换" :disabled="!hasMatch" @click="overlayCandles=!overlayCandles">{{overlayCandles?'历史蜡烛':'历史折线'}}</button>
        <button :aria-pressed="split" :disabled="!hasMatch" @click="split=!split;showCurrent=true;showHistory=true">双图</button>
        <button :aria-pressed="showVolume" @click="showVolume=!showVolume">量</button>
        <button :aria-pressed="log&&mapping!=='percent'" :disabled="mapping==='percent'" @click="log=!log">对数</button>
        <button v-if="elastic" :aria-pressed="stretch" @click="stretch=!stretch">后续{{stretch?'缩放':'原速'}}</button>
      </div>
      <div class="pc-row">
        <button v-if="canLoad" title="加载更早的行情" @click="emit('loadEarlier')"><ChevronLeft :size="14"/>更早</button>
        <button :aria-pressed="drawing" :disabled="!query.length||locked" :title="locked?'切回已收盘匹配后可框选':undefined" @click="toggleSelect"><MoveHorizontal :size="15"/>框选</button>
        <button title="放大" aria-label="放大" @click="zoom(.72)"><ZoomIn :size="16"/></button>
        <button title="缩小" aria-label="缩小" @click="zoom(1.35)"><ZoomOut :size="16"/></button>
        <button title="还原视野" aria-label="还原视野" @click="reset"><RotateCcw :size="15"/></button>
        <button title="保存图表" aria-label="保存图表" @click="save"><Camera :size="16"/></button>
        <button :title="expanded?'退出全屏':'全屏'" aria-label="全屏切换" @click="toggleSize"><component :is="expanded?Minimize2:Maximize2" :size="16"/></button>
      </div>
    </div>
    <div v-if="showHistory&&model.samples.length" class="pc-samples" role="group" aria-label="历史样本图例">
      <span class="pc-count">{{model.samples.length}} 个历史样本</span>
      <div class="pc-ranks">
        <button v-for="s in model.samples" :key="s.rank" type="button" :data-rank="s.rank"
          :class="s.selected?'pc-selected':'pc-curve'" :style="{'--sample':s.color}" :aria-pressed="s.selected"
          :title="'历史 #'+s.rank+' · '+date(s.end)+' 北京时间'" :aria-label="'选择历史样本第 '+s.rank+' 名'"
          @mouseenter="emphasize(s,true)" @mouseleave="emphasize(s,false)" @focus="emphasize(s,true)" @blur="emphasize(s,false)"
          @click="choose(s)">
          <i :class="{stick:s.selected&&overlayCandles}"></i>{{s.rank}}
        </button>
      </div>
      <span class="pc-key">金色 #{{selectedRank}} {{overlayCandles?'蜡烛':'折线'}}<template v-if="model.samples.length>1"> · 其余 {{model.samples.length-1}} 条收盘价曲线</template></span>
    </div>
    <div v-if="drawing" class="pc-brush-info">
      <template v-if="brush">
        <span>{{date(brush.start)}} 至 {{date(brush.end)}} · {{brush.length}} 根 · {{pct(brush.change)}}</span>
        <span v-if="windowAtEnd">匹配范围 {{date(windowAtEnd.start)}} 至 {{date(windowAtEnd.end)}} 北京时间</span>
        <span v-else>截至选区右端，图上不足连续 {{lookback}} 根，可加载更早行情或调整终点</span>
        <button :disabled="!windowAtEnd" @click="confirm" title="以选区右端为截止开盘时间"><Check :size="15"/>匹配前 {{lookback}} 根</button>
        <button v-if="canFocus" :disabled="!validFocus" @click="focusSelection" title="保留当前查询长度，提高选中片段的权重">重点匹配</button>
      </template>
      <span v-else>点选或拖动，以选区右端为终点匹配 {{lookback}} 根（含终点）<span v-if="canFocus">，也可在原查询范围内框选重点片段</span></span>
      <button @click="cancelSelect"><X :size="15"/>取消</button>
    </div>
    <div v-else class="pc-readout">
      <span v-if="preview&&showCurrent&&recent===model.end" class="pc-snapshot">匹配快照</span>
      <span v-else-if="live&&recent===live.time" :class="live.source[4]>=live.source[1]?'up':'down'">形成中</span>
      <span v-if="hover">{{date(hover[0])}} 北京时间</span>
      <template v-if="hover">
        <span v-if="!showCurrent||!atMarket" class="pc-amber">历史原价</span>
        <span v-for="(label,i) in ['开','高','低',live&&hover===live.source?'现':'收']" :key="label">{{label}} <b :class="hover[4]>=hover[1]?'up':'down'">{{fmt(hover[i+1])}}</b></span>
        <span v-if="showVolume">量 <b>{{fmt(hover[5])}}</b></span>
      </template>
      <span v-if="atHistorical&&showHistory&&showCurrent&&atMarket" class="pc-amber">历史 {{date(atHistorical.source[0])}} · {{fmt(atHistorical.source[4])}}</span>
      <span v-if="atHistorical&&showHistory" class="pc-amber">映射 {{cash(atHistorical.candle[4])}}</span>
    </div>
    <div v-if="live&&!drawing" class="pc-live" :class="live.source[4]>=live.source[1]?'up':'down'">
      <strong>形成中</strong><span>{{date(live.time)}} 北京时间</span>
      <span v-for="(label,i) in ['开','高','低','现价']" :key="label">{{label}} <b>{{fmt(live.source[i+1])}}</b></span>
      <span v-if="showVolume">量 <b>{{fmt(live.source[5])}}</b></span>
    </div>
    <div class="pc-stage">
      <div ref="host" class="pc-host"></div>
      <div v-if="!query.length" class="pc-empty">暂无可用 K 线</div>
      <div v-if="divider>=0&&query.length" class="pc-line" :style="{left: divider+'px'}">
        <span v-if="showHistory&&hasMatch" :class="{back:divider>rightEdge+((host?.clientWidth||0)-rightEdge)*.7}">历史后续 →</span>
      </div>
      <div v-if="marker>=0&&pointed&&showHistory" class="pc-line event" :style="{left:marker+'px'}"></div>
      <div v-if="drawing" class="pc-draw" :style="{left:leftEdge+'px',right:rightEdge+'px'}"
        @pointerdown.prevent="begin" @pointermove="drag" @pointerup="drag($event);activePointer=undefined" @pointercancel="cancelSelect">
        <div v-if="brush" class="pc-span" :style="{left:spanStart-leftEdge+'px',width:Math.max(1,spanEnd-spanStart)+'px'}"></div>
      </div>
    </div>
    <div class="pc-foot" v-if="hasMatch&&showHistory">
      <div class="pc-events" v-if="model.levels.length">
        <span>历史后续</span>
        <button v-for="p in model.levels" :key="p.name" :title="date(p.sourceTime)+' 北京时间 · 第 '+p.offset+' 根 · '+pct(p.pct)" :aria-pressed="pointed?.name===p.name" @click="reveal(p)">
          {{p.name}} <strong>{{cash(p.price)}}</strong> <small>+{{p.offset}}根</small>
        </button>
      </div>
      <div class="pc-caption">
        <span v-if="pointed"><b>{{pointed.name}}</b> {{date(pointed.sourceTime)}} 北京时间 · 历史实际 {{pct(pointed.pct)}}</span>
        <span v-if="mapping==='vol'">对数波幅 × {{model.exponent.toFixed(2)}}，统计保留原值</span>
        <span v-if="mapping==='raw'&&!dual&&showCurrent">左轴为历史原价，右轴为查询价格</span>
        <span v-if="elastic">各段对齐查询 {{query.length}} 根，压缩时合并蜡烛</span>
        <span v-if="replay&&actual.length">已揭晓 {{actual.length}} 根</span>
        <span v-if="imageWarning">{{imageWarning}}</span>
        <span>金色为选中样本。虚线右侧的历史后续不代表预测。时间均为北京时间。</span>
      </div>
    </div>
    <div class="pc-attribution"><a href="https://www.tradingview.com/" rel="noopener noreferrer" target="_blank">TradingView Lightweight Charts™ © 2026 TradingView, Inc.</a></div>
  </div>
</template>

<style scoped>
.pc{--p-bg:#111922;--p-fg:#c1cfdd;--p-edge:#263645;--p-muted:#92a4b6;--p-up:#22cbaa;--p-gold:#f8b85a;display:flex;flex-direction:column;min-width:0;width:100%;background:var(--p-bg);color:var(--p-fg);font-size:12px;line-height:1.5;font-variant-numeric:tabular-nums}
.pc.expanded{position:fixed;inset:0;z-index:3000;width:100vw;height:100dvh;padding:12px;overflow:auto;box-sizing:border-box}
.pc-tools,.pc-row,.pc-readout,.pc-brush-info,.pc-events,.pc-caption{display:flex;align-items:center;flex-wrap:wrap;gap:6px}
.pc-tools{justify-content:space-between;padding:0 0 10px;border-bottom:1px solid var(--p-edge)}
.pc button,.pc select{display:inline-flex;align-items:center;justify-content:center;gap:5px;border:1px solid var(--p-edge);border-radius:6px;padding:0 8px;min-height:30px;background:#15202d;color:var(--p-fg);font:inherit;cursor:pointer;white-space:nowrap;line-height:1.2;width:auto;transition:background .14s,color .14s}
.pc select{padding:0 4px 0 7px}
.pc button:not(:disabled):hover,.pc select:hover{background:#203040;color:white}
.pc button:disabled{opacity:.45;cursor:default}
.pc button[aria-pressed=true]:not(.pc-layer){border-color:#23605a;background:#153635;color:#69deca}
.pc .pc-layer{padding:0 4px;border-color:transparent;background:transparent}
.pc .pc-layer[aria-pressed=false]{text-decoration:line-through;opacity:.5}
.pc .pc-layer[aria-pressed=true]{opacity:1}
.pc-now,.pc-old{height:9px;width:9px;border-radius:2px;background:var(--p-up)}
.pc-old{background:var(--p-gold)}
.pc-samples,.pc-ranks{display:flex;align-items:center;flex-wrap:wrap}
.pc-samples{padding-top:8px;gap:6px 12px;font-size:11px}
.pc-ranks{gap:3px}
.pc-samples button{gap:5px;padding:0 6px;min-height:26px;background:transparent;border-color:transparent}
.pc-samples button.pc-selected[aria-pressed=true]{color:var(--p-gold);background:#312923;border-color:#775630}
.pc-samples .pc-curve:hover,.pc-samples .pc-curve:focus-visible{color:var(--sample);border-color:var(--sample)}
.pc-samples i{display:block;position:relative;width:12px;height:2px;background:var(--sample)}
.pc-samples i.stick{width:6px;height:9px;margin-inline:3px}
.pc-samples i.stick:before{content:'';position:absolute;left:50%;top:-3px;bottom:-3px;width:1px;background:var(--sample)}
.pc-key{color:var(--p-muted)}
.pc-readout,.pc-brush-info{min-height:40px;padding:7px 0;gap:3px 12px;color:var(--p-muted);font-size:11px;box-sizing:border-box}
.pc-brush-info{color:#62d9c1}
.pc-readout b{font-weight:500}
.pc .up{color:var(--p-up)}.pc .down{color:#ef6473}
.pc-snapshot{color:#94c6ff}
.pc-live{display:flex;flex-wrap:wrap;align-items:center;gap:3px 12px;font-size:11px;margin:0 0 8px}
.pc-live strong{border:1px dashed currentColor;border-radius:4px;padding:0 5px;font-weight:600}
.pc-live span{white-space:nowrap;color:var(--p-muted)}
.pc-live b{font-weight:500;color:var(--p-fg)}
.pc-live.up b{color:var(--p-up)}.pc-live.down b{color:#ef6473}
.pc-amber{color:var(--p-gold)}
.pc-stage{position:relative;isolation:isolate;flex:1 0 auto;min-height:260px;height:clamp(325px,36vw,440px)}
.pc.dual .pc-stage{height:clamp(455px,49vw,595px)}
.pc.expanded .pc-stage{height:auto;flex-basis:260px}
.pc-host,.pc-empty,.pc-draw,.pc-line{position:absolute;inset:0;overflow:hidden}
.pc-empty{display:grid;place-items:center}
.pc-line{bottom:28px;right:auto;z-index:2;border-left:1px dashed #8597a9;pointer-events:none;overflow:visible}
.pc-line.event{border-left:1px dotted var(--p-gold)}
.pc-line span{position:absolute;left:6px;top:3px;white-space:nowrap;padding:3px 6px;background:#312923e8;color:#f8b85a;font-size:10px;border-radius:4px}
.pc-line span.back{left:auto;right:6px}
.pc-draw{z-index:3;bottom:29px;cursor:crosshair;touch-action:none;user-select:none;background:#1fb99c05;outline:1px dashed #226f61;outline-offset:-1px}
.pc-span{position:absolute;top:0;bottom:0;pointer-events:none;border-inline:1px solid var(--p-up);background:#22cbaa26}
.pc-foot{border-top:1px solid var(--p-edge);padding-top:10px;margin-top:5px}
.pc-events{color:var(--p-muted);font-size:11px}
.pc-events button{border-radius:5px;min-height:26px;padding:0 6px}
.pc-events strong{color:var(--p-gold);font-weight:500}
.pc-events small{font-size:10px;color:var(--p-muted)}
.pc-caption{color:var(--p-muted);margin-top:7px;gap:4px 12px;font-size:11px}
.pc-caption b{color:var(--p-gold)}
.pc-attribution{text-align:right;font-size:10px;margin-top:3px}
.pc-attribution a{color:#8091a5;text-decoration:none}
@media(max-width:720px){
.pc-row{gap:4px}.pc button,.pc select{padding-inline:6px;font-size:11px;min-height:32px}
.pc-samples{gap:4px 9px}
.pc-ranks{order:3;width:100%;display:grid;grid-template-columns:repeat(5,minmax(0,1fr))}
.pc-ranks button{border-color:var(--p-edge)}
.pc-readout{min-height:54px;gap:2px 9px;font-size:10px}
.pc-stage{height:320px}
.pc-events{display:flex;flex-wrap:nowrap;overflow-x:auto;scrollbar-width:thin;padding-bottom:5px}
.pc-events>*{flex:none}
.pc.dual .pc-stage{height:460px}
.pc-readout .pc-amber:last-child{display:none}
}
</style>
