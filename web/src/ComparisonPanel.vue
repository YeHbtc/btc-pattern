<script setup lang="ts">
import {computed,onUnmounted,ref,shallowRef} from 'vue'
import {api,dt,fmt,labels,timeframe,type Dict} from './api'
import {advance} from './chartModel'
import MetricTable from './MetricTable.vue'

const props=defineProps<{interval:string,asof:number,disabled:boolean}>()
type Kind='modes'|'periods'
const through=computed(()=>advance(props.asof,props.interval,1))
const active=ref<Kind>(),busy=ref(false),error=ref('')
const reports=shallowRef<Partial<Record<Kind,Dict>>>({})
const current=computed(()=>active.value&&reports.value[active.value])
const groups=computed<Dict[]>(()=>{
  const r=current.value
  if(!r)return []
  return (r.groups||[r]).map((g:Dict)=>({
    ...g,title:r.kind==='modes'?timeframe[props.interval]+' · 六种模式':g.rows.length===6?'六周期共同收盘':'日线、4H、1H 与 15m 共同收盘',
    rows:g.rows.map((m:Dict)=>({...m,name:m.mode?labels[m.mode]:timeframe[m.interval]+' · '+m.horizon+' 根'}))
  }))
})
const control=new AbortController()
onUnmounted(()=>control.abort())
async function compare(kind:Kind){
  if(busy.value||props.disabled)return
  active.value=kind
  error.value=''
  if(reports.value[kind])return
  busy.value=true
  try{
    const r=await api('compare',{interval:props.interval,kind,through:through.value},control.signal)
    if(!control.signal.aborted)reports.value={...reports.value,[kind]:r}
  }catch(e:any){if(!control.signal.aborted)error.value=e.message}
  finally{busy.value=false}
}
</script>
<template>
 <div class="comparisons">
  <h3>同一时点对比</h3>
  <p>截至 {{dt(through)}} 北京时间，以各周期默认根数和内置权重回放，忽略自定义筛选。每个时点按各组中最少的可用样本数统一取样，最多 10 段。</p>
  <div class="flex">
   <button data-compare="modes" :aria-pressed="active==='modes'" :disabled="busy||disabled" @click="compare('modes')">比较六种模式</button>
   <button data-compare="periods" :aria-pressed="active==='periods'" :disabled="busy||disabled" @click="compare('periods')">比较不同周期</button>
   <small v-if="busy" role="status">正在逐项回放…</small>
  </div>
  <p v-if="error" class="amber">{{error}}</p>
  <template v-if="current">
   <p>每周期最多取 {{fmt(current.bar_limit,0)}} 根闭线，限定末尾 20% 的共同回放时点。Brier 越低越好，改善为正表示误差较基准更小。区间跨零或证据不足时，无法确认优势。</p>
   <p v-if="current.kind==='periods'">月线与周线需在同一个周一月初收盘，共同时点很少。另列四个短周期供参考。各周期观察时长不同，不能据此判定哪个周期更可靠。</p>
   <p v-else>观察随后 {{current.horizon}} 根，最多回放 10 个时点。<span v-for="w in current.warnings" :key="w">{{w}} </span></p>
   <section v-for="g in groups" :key="g.title" class="comparison-result">
    <h3>{{g.title}}　<small>有效 {{g.samples}} / {{g.attempts}} 次</small></h3>
    <template v-if="g.samples">
     <MetricTable :rows="g.rows" :caption="g.title"/>
     <details>
      <summary>{{current.kind==='modes'?'查看查询末根开盘时间':'查看共同收盘时间'}}与样本数</summary>
      <div class="flex"><small v-for="point in g.points" :key="point.time">{{dt(point.time)}} · {{point.count}} 段</small></div>
     </details>
    </template>
    <p v-else>没有满足全部条件的共同回放时点，无法比较。</p>
   </section>
  </template>
 </div>
</template>
<style scoped>
.comparisons{border-top:1px solid var(--border);margin-top:18px;min-width:0}
.flex{flex-wrap:wrap;gap:8px}
button[aria-pressed=true]{border-color:#315d59;background:#133330;color:var(--mint)}
summary{margin:10px 0;color:var(--mint);cursor:pointer;font-size:12px}
details small{padding:3px 8px;border-radius:5px;background:var(--body)}
</style>
