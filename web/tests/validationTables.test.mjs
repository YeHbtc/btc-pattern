// In-memory server rendering uses the Vue templates and the actual shared table.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {parse,compileScript,compileStyle} from 'vue/compiler-sfc'
import * as vue from 'vue'
import * as renderer from 'vue/server-renderer'
import ts from 'typescript'
import * as api from '../src/api.ts'

const imports={vue,'vue/server-renderer':renderer,'./api':api}
function component(filename){
  const source=readFileSync(new URL('../src/'+filename,import.meta.url),'utf8')
  const {descriptor}=parse(source,{filename})
  const {content}=compileScript(descriptor,{id:'validation',inlineTemplate:true,templateOptions:{ssr:true}})
  const style=compileStyle({source:descriptor.styles[0].content,filename,id:'data-v-check',scoped:true})
  assert.deepEqual(style.errors,[])
  const code=ts.transpileModule(content,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
  const exports={}
  runInNewContext(code,{exports,require:key=>imports[key]},{filename})
  imports['./'+filename]=exports
  return exports.default
}
const MetricTable=component('MetricTable.vue')
// The canvas has no DOM in Node. Check its report/data interface at the boundary.
imports['./AnalysisPlot.vue']={__esModule:true,default:{
  props:['data','report'],render(){return vue.h('div',{'data-report':String(this.report),'data-points':this.data.length})}
}}
const ValidationTables=component('ValidationTables.vue')
const render=(c,p)=>renderer.renderToString(vue.createSSRApp(c,p))
const text=html=>html.replace(/<[^>]+>/g,'').replace(/\s/g,'')
const metric={name:'价格走势',n:20,hit_rate:60.25,mae:2.76,path_mae:3.2,flat_mae:4.1,
  brier:.5,baseline_brier:.25,regime_brier:.5625,delta:-.25,delta_ci:[-.4,-.1],
  regime_n:10,regime_delta:.5625,regime_ci:[.5,.625]}
const rows=n=>[1,5,10].map((k,i)=>({...metric,k,n:n[i]}))
const report={samples:5,attempts:8,history_start:Date.UTC(2021,11,31,16),split:Date.UTC(2024,0,1),
  bar_limit:250000,skipped:{gap:1,no_match:2,history:0},warnings:['测试警告'],
  metrics:[{...metric,horizon:1,paired_top:rows([1,1,1])},
           {...metric,horizon:72,paired_top:rows([2,2,2]),top:rows([5,4,2])}],
  by_regime:[{...metric,label:'上涨',n:3},{label:'下跌',n:0,regime_n:0},{...metric,label:'震荡',n:2}],
  years:[{...metric,year:2024}],by_score:[{...metric,low:60,high:75},{...metric,low:90,high:100}],
  points:[{time:10,actual:1,predicted:2},{time:20,actual:1,predicted:2}]}

test('shared metric table keeps the paired regime difference and its own denominator',async()=>{
  const html=await render(MetricTable,{rows:[metric],caption:'多模式比较'})
  assert.match(html,/多模式比较/)
  assert.match(html,/class="metric-n"[^>]*>20</)
  assert.match(html,/class="metric-regime-n"[^>]*>10</)
  assert.match(text(html),/价格走势.*-0\.2500.*-0\.4000至-0\.1000.*\+0\.5625.*0\.5000至0\.6250/)
  assert.match(text(html),/60\.25%/)
  assert.match(text(html),/2\.76.*3\.20.*4\.10/)
})
test('zero is a real score and an unavailable interval is not a zero',async()=>{
  const t=text(await render(MetricTable,{rows:[{...metric,name:'零值',delta:0,brier:0,delta_ci:null,
    regime_n:0,regime_brier:null,regime_delta:null,regime_ci:null},{name:'空组',n:0,regime_n:0}]}))
  assert.match(t,/零值.*0\.0000.*证据不足/)
  assert.match(t,/空组0/)
  assert.doesNotMatch(t,/undefined|NaN|null|—%|—pp/)
  assert.match(text(await render(MetricTable,{rows:[]})),/暂无/)
})
test('report keeps horizons, actual return chart, Beijing metadata, skip counts, and warnings',async()=>{
  const html=await render(ValidationTables,{report,horizon:72})
  const t=text(html)
  assert.match(t,/有效5\/8次/)
  assert.match(t,/2024-01-0108:00/)
  assert.match(t,/2022-01-0100:00/)
  assert.match(t,/250,000根/)
  assert.match(t,/缺口1.*无匹配2/)
  assert.match(t,/测试警告/)
  assert.match(t,/1根.*72根/)
  assert.match(html,/data-report="true" data-points="2"/)
})
test('common and non-common top groups stay distinct and empty trends remain visible',async()=>{
  const html=await render(ValidationTables,{report,horizon:72})
  const extract=name=>html.split('class="validation-'+name+'"')[1].split('</table>')[0]
  const counts=name=>[...extract(name).matchAll(/class="metric-n"[^>]*>(\d+)</g)].map(m=>Number(m[1]))
  assert.deepEqual(counts('paired'),[2,2,2])
  assert.deepEqual(counts('unpaired'),[5,4,2])
  assert.deepEqual(counts('trends'),[3,0,2])
  assert.match(text(extract('paired')),/前1.*前5.*前10/)
  assert.match(text(extract('trends')),/上涨.*下跌.*震荡/)
  assert.match(text(extract('years')),/2024/)
  assert.match(text(extract('scores')),/60.*75.*90.*100/)
  assert.match(text(html),/正值.*误差/)
})
test('empty reports have no chart or fabricated metrics',async()=>{
  const html=await render(ValidationTables,{report:{samples:0,attempts:3,metrics:[],points:[]},horizon:3})
  assert.match(html,/validation-empty/)
  assert.doesNotMatch(html,/data-points=|NaN|null|undefined|0\.0000/)
})
