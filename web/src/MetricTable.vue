<script setup lang="ts">
import {fmt,type Dict} from './api'

withDefaults(defineProps<{rows:readonly Dict[],caption?:string}>(),{caption:'验证指标'})

function score(n:number,signed=false){
  if(!Number.isFinite(n))return '—'
  const digits=n!==0&&Math.abs(n)<.0001?6:4
  return (signed&&n>0?'+':'')+fmt(n,digits)
}
function interval(pair:unknown,n:number){
  if(!n)return '—'
  return Array.isArray(pair)&&pair.length===2&&pair.every(Number.isFinite)
    ?score(pair[0])+' 至 '+score(pair[1]):'证据不足'
}
const rate=(n:number)=>Number.isFinite(n)?fmt(n)+'%':'—'
</script>

<template>
 <div class="metric-table" :aria-label="caption" role="region" tabindex="0">
  <table v-if="rows.length" :aria-label="caption">
   <thead>
    <tr>
     <th scope="col">分组</th>
     <th scope="col" title="有有效结果的回放时点数">有效 n</th>
     <th scope="col">Brier</th>
     <th scope="col" title="相同时点的历史基准 Brier 减模型 Brier">对历史改善<small>95% 区间</small></th>
     <th scope="col" title="仅统计存在同环境基准的有效时点">同环境 n</th>
     <th scope="col" title="仅在有同环境基准的时点配对计算">对同环境改善<small>95% 区间</small></th>
     <th scope="col">方向一致</th>
     <th scope="col">绝对误差<small>百分点</small></th>
     <th scope="col">路径误差<small>百分点</small></th>
     <th scope="col">持平误差<small>百分点</small></th>
     <th scope="col">历史基准<small>Brier</small></th>
     <th scope="col">同环境基准<small>Brier</small></th>
    </tr>
   </thead>
   <tbody>
    <tr v-for="r in rows" :key="r.name" :class="{empty:!r.n}">
     <th class="metric-name" scope="row">{{r.name}}</th>
     <td class="metric-n">{{fmt(r.n,0)}}</td>
     <td>{{score(r.brier)}}</td>
     <td><b class="metric-delta">{{score(r.delta,true)}}</b>
      <small class="metric-ci">{{interval(r.delta_ci,r.n)}}</small></td>
     <td class="metric-regime-n">{{fmt(r.regime_n,0)}}</td>
     <!-- The conditional comparison is paired on a subset. Never subtract the two displayed means. -->
     <td><b class="metric-regime-delta">{{score(r.regime_delta,true)}}</b>
      <small class="metric-regime-ci">{{interval(r.regime_ci,r.regime_n)}}</small></td>
     <td>{{rate(r.hit_rate)}}</td>
     <td>{{fmt(r.mae)}}</td>
     <td>{{fmt(r.path_mae)}}</td>
     <td>{{fmt(r.flat_mae)}}</td>
     <td>{{score(r.baseline_brier)}}</td>
     <td>{{score(r.regime_brier)}}</td>
    </tr>
   </tbody>
  </table>
  <p v-else>暂无可比较的记录。</p>
 </div>
</template>

<style scoped>
.metric-table{
  min-width:0;max-width:100%;overflow-x:auto;overscroll-behavior-inline:contain;
  scrollbar-width:thin;scrollbar-color:#44596a transparent;
  border:1px solid var(--border);border-radius:9px;background:#0e1720;
}
table{
  width:100%;border-collapse:separate;border-spacing:0;text-align:right;white-space:nowrap;
  font-size:12px;line-height:1.5;font-variant-numeric:tabular-nums;
}
th,td{padding:8px 12px;border:0;border-bottom:1px solid var(--border)}
th{position:static;background:#15232f;color:#b9ccdd;font-size:12px;font-weight:500}
th:first-child{position:sticky;left:0;z-index:1;text-align:left;box-shadow:1px 0 var(--border)}
.metric-name{color:#dce8f2;background:#121e28;white-space:normal;overflow-wrap:anywhere;min-width:72px;max-width:136px}
tbody tr:last-child>*{border-bottom:0}
tbody tr:hover>*{background:#182832}
td{color:#d2e0eb}
td b{font-weight:600;color:#f2f6fa}
small{display:block;color:var(--soft);font-size:11px;line-height:1.55}
.empty :is(td,b){color:var(--soft)}
p{padding:0 12px}
@media(max-width:735px){
  th,td{padding:7px 9px}
  .metric-name{max-width:96px}
}
</style>
