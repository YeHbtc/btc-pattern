<script setup lang="ts">
import {computed} from 'vue'
import {fmt,pct,side,type Dict} from './api'

const props=defineProps<{result:Dict}>()
const preview=computed(()=>!!(props.result.preview||props.result.options?.preview))
const sample=computed(()=>{
  const rows:Dict[]=props.result.matches?.slice(0,10)??[]
  const values=rows.map(m=>m.ret as number).filter(Number.isFinite).sort((a,b)=>a-b)
  const count=values.length
  if(!count)return
  const last=props.result.stats?.at(-1)
  const horizon=props.result.options?.horizon??last?.horizon??rows[0]?.future?.length
  const up=values.filter(v=>v>0).length,down=values.filter(v=>v<0).length
  // Archived summaries can cover more paths than are visible. Only use the
  // server's unrounded-bar statistics when they agree with the displayed set.
  function terminal(name:'median'|'mean',value:number){
    const stat=last?.[name]
    return last?.count===count&&last.horizon===horizon&&Number.isFinite(stat)&&Math.abs(stat-value)<=1e-6?stat:value
  }
  const mid=Math.floor(count/2)
  const median=terminal('median',(values[mid]+values[Math.floor((count-1)/2)])/2)
  const mean=terminal('mean',values.reduce((a,b)=>a+b,0)/count)
  const metrics=[
    {label:'中位涨跌',value:median},{label:'平均涨跌',value:mean},
    {label:'期末最好',value:values[count-1]},{label:'期末最差',value:values[0]}
  ]
  return {count,up,down,flat:count-up-down,horizon,median,metrics,omitted:rows.length-count,
    hint:count<5?'样本极少':count<10?'样本有限':'已达到展示上限'}
})
const references=computed(()=>preview.value?undefined:props.result.references)
const groups=computed(()=>[
  {label:'全部历史',value:references.value?.history},
  {label:'同趋势与波动',value:references.value?.regime}
])
const random=computed(()=>{
  const r=references.value?.random,s=sample.value
  if(s&&!s.omitted&&r?.draws>0&&r.size===s.count&&s.count===props.result.matches.length)return r
})
const validRate=(n:number)=>Number.isFinite(n)&&n>=0&&n<=100
const rate=(n:number)=>validRate(n)?fmt(n)+'%':'—'
const historyRate=computed(()=>{
  const h=references.value?.history
  if(h?.count>0&&validRate(h.up_rate))return h.up_rate
})
</script>

<template>
 <section class="evidence-summary" aria-label="历史样本摘要">
  <template v-if="sample">
   <div class="evidence-top">
    <strong>{{preview?'预览样本':'历史样本'}}<template v-if="sample.horizon"> · 后续 {{sample.horizon}} 根</template></strong>
    <span class="evidence-count" :class="{scarce:sample.count<10}">{{sample.count}} 段 · {{sample.hint}}</span>
    <span v-if="sample.omitted">另有 {{sample.omitted}} 段缺少期末涨跌，未计入</span>
    <div class="evidence-rates">
     <span class="sample-rate">样本上涨占比 <b>{{rate(100*sample.up/sample.count)}}</b></span>
     <span v-if="historyRate!=null" class="history-rate">全部历史上涨占比 <b>{{rate(historyRate)}}</b></span>
    </div>
   </div>
   <div class="evidence-body">
    <div class="evidence-directions">
     <span>上涨 <b class="pos">{{sample.up}}</b></span>
     <span>下跌 <b class="neg">{{sample.down}}</b></span>
     <span>持平 <b>{{sample.flat}}</b></span>
    </div>
    <dl class="evidence-metrics">
     <div v-for="m in sample.metrics" :key="m.label">
      <dt>{{m.label}}</dt><dd :class="side(m.value)">{{pct(m.value)}}</dd>
     </div>
    </dl>
   </div>
   <div class="evidence-foot">
    <span>时间不重叠不等于统计独立。历史上涨占比不代表未来概率。</span>
    <span v-if="!references" class="evidence-unavailable">{{preview?'实时预览不与已收盘窗口比较。':'该快照未保存历史对照，无法比较。'}}</span>
   </div>
   <details v-if="references" class="evidence-references">
    <summary>查看历史与随机对照</summary>
    <p>下列连续窗口采用相同的回看根数和观察期，允许相互重叠。</p>
    <div v-for="g in groups" :key="g.label" class="evidence-group">
     <div><strong>{{g.label}}</strong> <span v-if="g.value?.count>0">{{fmt(g.value.count,0)}} 段</span></div>
     <dl v-if="g.value?.count>0">
      <div><dt>上涨占比</dt><dd>{{rate(g.value.up_rate)}}</dd></div>
      <div><dt>中位涨跌</dt><dd>{{pct(g.value.median)}}</dd></div>
      <div><dt>平均涨跌</dt><dd>{{pct(g.value.mean)}}</dd></div>
     </dl>
     <span v-else>暂无可用窗口</span>
    </div>
    <div class="evidence-random">
     <strong>随机对照</strong>
     <template v-if="random">
      <span>{{fmt(random.draws,0)}} 组，每组 {{random.size}} 段，组内时间不重叠</span>
      <dl>
       <div><dt>上涨段数 ≥ {{sample.up}} 的组占比</dt><dd>{{rate(random.up_tail)}}</dd></div>
       <div><dt>中位涨跌 ≥ {{pct(sample.median)}} 的组占比</dt><dd>{{rate(random.median_tail)}}</dd></div>
      </dl>
     </template>
     <span v-else>暂无同样本量的随机组</span>
    </div>
   </details>
  </template>
  <span v-else>暂无可统计的期末结果</span>
 </section>
</template>

<style scoped>
.evidence-summary{
  container-type:inline-size;
  min-width:0;margin-top:12px;padding:12px 14px;border:1px solid var(--border);border-radius:9px;
  background:#0d161f;color:var(--soft);font-size:12px;line-height:1.5;font-variant-numeric:tabular-nums;
  overflow-wrap:anywhere;
}
.evidence-summary strong,b,dd{color:#dfeaf3;font-weight:550}
.evidence-top,.evidence-body,.evidence-directions,.evidence-foot,.evidence-group{
  display:flex;flex-wrap:wrap;align-items:center;gap:5px 14px;
}
.evidence-top strong{font-size:13px}
.evidence-rates{display:flex;align-items:baseline;flex-wrap:wrap;gap:3px 16px;margin-left:auto}
.evidence-rates b{margin-left:3px;font-size:15px}
.sample-rate b{color:var(--mint)}
.scarce{color:var(--gold)}
.evidence-body{margin-block:6px;gap:6px 24px}
.evidence-directions{gap:12px}
.evidence-directions b{font-size:16px;margin-left:2px}
dl{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:5px 12px;margin:0;min-width:0}
dd{margin:0;font-size:13px}
.evidence-metrics{flex:1;grid-template-columns:repeat(4,minmax(0,1fr));text-align:right}
.evidence-metrics dd{font-size:15px}
.evidence-foot{justify-content:space-between;gap:2px 10px}
.evidence-references{margin-top:5px}
summary{width:fit-content;max-width:100%;color:var(--mint);cursor:pointer;padding:4px 0}
summary:focus-visible{outline:2px solid var(--mint);outline-offset:2px}
p{margin:4px 0;font-size:12px}
.evidence-group,.evidence-random{border-top:1px solid var(--border);padding:8px 0}
.evidence-group>div{flex:1}
.evidence-group strong{margin-right:4px}
.evidence-group dl{flex:2;text-align:right}
.evidence-random{padding-bottom:0}
.evidence-random strong{margin-right:8px}
.evidence-random dl{grid-template-columns:repeat(2,minmax(0,1fr));margin-top:6px}
@container (max-width:590px){
  .evidence-rates{width:100%;gap:8px}
  .evidence-rates span{flex:1}
  .evidence-rates b{display:block;margin-left:0}
  .evidence-body,.evidence-group{align-items:stretch;flex-direction:column}
  .evidence-metrics,.evidence-group dl{text-align:left}
  .evidence-metrics{column-gap:5px}
  .evidence-metrics dd{font-size:13px}
  .evidence-directions{gap:18px}
  .evidence-top{gap:3px 10px}
}
@container (max-width:300px){
  .evidence-metrics{grid-template-columns:repeat(2,minmax(0,1fr))}
  .evidence-random dl{grid-template-columns:minmax(0,1fr)}
}
</style>
