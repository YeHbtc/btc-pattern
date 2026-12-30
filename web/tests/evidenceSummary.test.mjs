// Render the actual Vue template in memory without a web server or a browser.
import {test} from 'node:test'
import assert from 'node:assert/strict'
import {readFileSync} from 'node:fs'
import {runInNewContext} from 'node:vm'
import {parse, compileScript} from 'vue/compiler-sfc'
import * as vue from 'vue'
import * as renderer from 'vue/server-renderer'
import ts from 'typescript'
import * as api from '../src/api.ts'

const filename='EvidenceSummary.vue'
const source=readFileSync(new URL('../src/'+filename,import.meta.url),'utf8')
const {descriptor}=parse(source,{filename})
const {content}=compileScript(descriptor,{id:'evidence',inlineTemplate:true,templateOptions:{ssr:true}})
const code=ts.transpileModule(content,{compilerOptions:{module:ts.ModuleKind.CommonJS,target:ts.ScriptTarget.ES2022}}).outputText
const imports={vue,'vue/server-renderer':renderer,'./api':api}
const moduleExports={}
runInNewContext(code,{exports:moduleExports,require:key=>imports[key]},{filename})

const references={
  history:{count:25431,up_rate:48.25,median:-0.1,mean:1.1},
  regime:{count:1200,up_rate:51.7,median:1.5,mean:2.1},
  random:{draws:1000,size:4,up_tail:37.5,median_tail:2.7,seed:29}
}
async function show(returns,extra={},includeDetails=true){
  const result={matches:returns.map(ret=>({ret})),options:{horizon:72},...extra}
  const html=await renderer.renderToString(vue.createSSRApp(moduleExports.default,{result}))
  const content=includeDetails?html:html.split('<details')[0]
  return content.replace(/<[^>]+>/g,'').replace(/\s/g,'')
}

test('visible terminal returns drive direction, median, mean and both extremes',async()=>{
  const t=await show([2,0,-1,5],{references,stats:[{count:4,horizon:1,mean:-99},{count:4,horizon:72,mean:1.5,median:1}]})
  assert.match(t,/后续72根/)
  assert.match(t,/上涨2下跌1持平1/)
  assert.match(t,/中位涨跌\+1\.00%平均涨跌\+1\.50%期末最好\+5\.00%期末最差-1\.00%/)
  assert.match(t,/时间不重叠不等于统计独立/)
  assert.match(t,/历史上涨占比不代表未来概率/)
})

test('sample and historical up rates are visible before opening the comparison panel',async()=>{
  const history={count:7987,up_rate:52.14}
  const t=await show([1,2,3,4,5,6,7,-2,0,0],{references:{...references,history}},false)
  assert.match(t,/样本上涨占比70\.00%全部历史上涨占比52\.14%/)
  assert.doesNotMatch(t,/同趋势与波动|随机对照|37\.50%/)
  const zero=await show([0,0,-1],{references:{history:{count:2,up_rate:0}}},false)
  assert.match(zero,/样本上涨占比0\.00%全部历史上涨占比0\.00%/)
})

test('no baseline is shown for previews, old records, or absent and invalid history rates',async()=>{
  for(const extra of [{preview:{cutoff:123},references},{},{references:{history:null}},
    {references:{history:{count:0,up_rate:0}}},{references:{history:{count:2,up_rate:104}}}]){
    const t=await show([1,-1,0],extra,false)
    assert.match(t,/样本上涨占比33\.33%/)
    assert.doesNotMatch(t,/全部历史上涨占比/)
  }
})

test('sample guidance changes at 5 and 10, including a zero return and all-negative periods',async()=>{
  for(const [n,label] of [[1,'样本极少'],[4,'样本极少'],[5,'样本有限'],[9,'样本有限'],[10,'已达到展示上限']]){
    const t=await show(Array(n).fill(-2))
    assert.ok(t.includes(n+'段')&&t.includes(label),n)
    assert.match(t,/期末最好-2\.00%期末最差-2\.00%/)
  }
  assert.match(await show([0]),/上涨0下跌0持平1/)
})

test('legacy summaries ignore hidden paths and statistics for a different sample set',async()=>{
  const t=await show([...Array(9).fill(1),-1,500],{stats:[{count:11,median:300,mean:400,horizon:72}]})
  assert.match(t,/上涨9下跌1持平0/)
  assert.match(t,/中位涨跌\+1\.00%平均涨跌\+0\.80%/)
  assert.doesNotMatch(t,/300\.00%|400\.00%|500\.00%/)
  assert.match(t,/未保存历史对照/)
})

test('reference percentages arrive scaled and random tails are inclusive',async()=>{
  const t=await show([2,0,-1,5],{references})
  assert.match(t,/全部历史25,431段上涨占比48\.25%中位涨跌-0\.10%平均涨跌\+1\.10%/)
  assert.match(t,/同趋势与波动1,200段上涨占比51\.70%中位涨跌\+1\.50%平均涨跌\+2\.10%/)
  assert.match(t,/1,000组.*每组4段.*组内.*不重叠/)
  assert.match(t,/上涨段数≥2.*37\.50%/)
  assert.match(t,/中位涨跌≥\+1\.00%.*2\.70%/)
  assert.match(t,/允许.*重叠/)
})

test('preview never borrows closed comparisons, and missing baselines are honest',async()=>{
  for(const flag of [{preview:{cutoff:123}},{options:{preview:true}}]){
    const t=await show([2,0,-1,5],{...flag,references})
    assert.match(t,/预览.*不与已收盘/)
    assert.doesNotMatch(t,/25,431|37\.50%/)
  }
  const t=await show([2],{references:{history:references.history,regime:null,random:null}})
  assert.match(t,/全部历史25,431段/)
  assert.match(t,/同趋势与波动.*暂无/)
  assert.match(t,/随机对照.*暂无/)
  assert.doesNotMatch(t,/NaN|undefined|null/)
})

test('empty or invalid values cannot produce a sample or a mismatched random comparison',async()=>{
  for(const returns of [[],[undefined,null,NaN]]) {
    const t=await show(returns,{references})
    assert.match(t,/暂无可统计/)
    assert.doesNotMatch(t,/NaN|25,431|上涨0|0\.00%/)
  }
  assert.doesNotMatch(await show([5,4,2],{references}),/37\.50%/)
})
