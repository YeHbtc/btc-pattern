<script setup lang="ts">
import {computed} from 'vue'
import {dt,fmt,type Dict} from './api'
import AnalysisPlot from './AnalysisPlot.vue'
import MetricTable from './MetricTable.vue'

const props=defineProps<{report:Dict,horizon:number}>()
const terminal=computed(()=>props.report.metrics?.find((m:Dict)=>m.horizon===props.horizon))
function named(rows:Dict[]|undefined,label:(row:Dict)=>string):Dict[]{
  return (rows??[]).map(row=>({...row,name:label(row)}))
}
const periods=computed(()=>named(props.report.metrics,r=>r.horizon+' 根'))
const rank=(r:Dict)=>'前 '+r.k+' 名'
const paired=computed(()=>named(terminal.value?.paired_top,rank))
const unpaired=computed(()=>named(terminal.value?.top,rank))
const trends=computed(()=>named(props.report.by_regime,r=>r.label))
const years=computed(()=>named(props.report.years,r=>r.year+' 年'))
const scores=computed(()=>named(props.report.by_score,r=>r.low+' 至 '+(r.high===100?'':'不足 ')+r.high+' 分'))
</script>

<template>
 <div class="validation-tables">
  <div class="coverage">
   <strong>有效 {{report.samples}} / {{report.attempts}} 次</strong>
   <span v-if="report.split!=null">测试从 {{dt(report.split)}} 开始 · 北京时间</span>
  </div>
  <p v-if="report.history_start!=null">历史窗口从 {{dt(report.history_start)}} 开始，最多取 {{fmt(report.bar_limit,0)}} 根。</p>
  <p v-if="report.skipped&&report.samples<report.attempts">跳过的时点中，行情缺口 {{report.skipped.gap}} 次，历史不足 {{report.skipped.history}} 次，无匹配 {{report.skipped.no_match}} 次。</p>
  <ul v-if="report.warnings?.length" class="notes">
   <li v-for="warning in report.warnings" :key="warning">{{warning}}</li>
  </ul>
  <p v-if="!report.samples" class="validation-empty">暂无有效回放时点。请检查历史范围和筛选条件。</p>
  <template v-else>
   <section class="validation-periods">
    <h3>各观察期表现</h3>
    <p>改善值等于基准 Brier 减去匹配 Brier。正值代表匹配误差较小。95% 区间包含零时，改善尚不确定。同环境比较只计入有对应基准的时点。</p>
    <MetricTable :rows="periods" caption="各观察期表现"/>
   </section>
   <section v-if="report.points?.length" class="validation-plot">
    <h3><span class="pos">实际收益</span> / <span class="amber">历史中位映射</span> · 随后 {{horizon}} 根</h3>
    <AnalysisPlot :data="report.points" :report="true"/>
   </section>
   <section class="validation-paired">
    <h3>相同时点的样本排名对比 · 随后 {{horizon}} 根</h3>
    <p v-if="!paired[0]?.n">没有同时具备 10 个候选的时点，无法作配对比较。</p>
    <MetricTable :rows="paired" caption="共同回放时点的排名对比"/>
   </section>
   <section class="validation-trends">
    <h3>按查询时的趋势分组 · 随后 {{horizon}} 根</h3>
    <MetricTable :rows="trends" caption="查询趋势分组"/>
   </section>
   <details class="validation-years">
    <summary>按查询年份查看</summary>
    <MetricTable :rows="years" caption="查询年份分组"/>
   </details>
   <details class="validation-scores">
    <summary>按首名相似分查看</summary>
    <p>这里只检验排名第一的历史片段。不同分数段的时点和样本量可能不同。</p>
    <MetricTable :rows="scores" caption="首名相似分分组"/>
   </details>
   <details class="validation-unpaired">
    <summary>各排名可用的全部时点</summary>
    <p>每组分别使用候选数足够的时点。直接比较时请以相同时点的配对结果为准。</p>
    <MetricTable :rows="unpaired" caption="各排名的非配对结果"/>
   </details>
  </template>
 </div>
</template>

<style scoped>
.validation-tables,section,details{min-width:0;max-width:100%}
.coverage{display:flex;flex-wrap:wrap;align-items:center;gap:4px 16px;border-top:1px solid var(--border);padding-top:14px;margin-top:14px}
.coverage strong{font-size:15px;color:var(--mint)}
.coverage span,.notes{color:var(--soft);font-size:12px}
.notes{padding-left:18px;line-height:1.7;margin:10px 0}
.notes li::marker{color:#607789}
.validation-empty{color:var(--gold)}
details{margin-top:14px;border-top:1px solid var(--border)}
summary{cursor:pointer;padding:12px 0 0;font-weight:550}
summary::marker{color:var(--soft)}
details[open] summary{padding-bottom:10px}
details p{margin-top:0}
h3{line-height:1.6}
@media(max-width:735px){
  .coverage span{flex-basis:100%}
  h3,summary{font-size:13px}
}
</style>
