<script setup lang="ts">
import {ref, watch,onMounted,onBeforeUnmount} from 'vue'
import {init,use,type ECharts} from 'echarts/core'
import {HeatmapChart,LineChart} from 'echarts/charts'
import {GridComponent,TooltipComponent,VisualMapComponent} from 'echarts/components'
import {CanvasRenderer} from 'echarts/renderers'
import {dt,type Dict} from './api'
use([HeatmapChart,LineChart,GridComponent,TooltipComponent,VisualMapComponent,CanvasRenderer])
const props=defineProps<{data:Dict[],report?:boolean}>()
const emit=defineEmits<{jump:[number]}>()
const root=ref<HTMLElement>()
let plot:ECharts,observer:ResizeObserver
function render(){
  if(!plot)return
  const years=Array.from(new Set(props.data.map(d=>String(d.year)))).sort()
  const axis={axisLine:{show:false},axisTick:{show:false},axisLabel:{color:'#8da0b2'},splitLine:{lineStyle:{color:'#24313e'}}}
  const common={animation:false,grid:{top:12,bottom:30,left:54,right:20},tooltip:{renderMode:'richText',backgroundColor:'#1a2634',borderColor:'#354558',textStyle:{color:'#e0ebf4'}}}
  plot.setOption(props.report?{
    ...common,tooltip:{...common.tooltip,trigger:'axis'},
    xAxis:{...axis,type:'category',data:props.data.map(d=>dt(d.time))},
    yAxis:{...axis,type:'value',axisLabel:{...axis.axisLabel,formatter:'{value}%'}},
    series:['actual','predicted'].map((k,i)=>({type:'line',name:i?'历史映射':'实际后续',data:props.data.map(d=>d[k]),showSymbol:false,color:i?'#f8b85a':'#22cbaa'}))
  }:{
    ...common,tooltip:{...common.tooltip,formatter:(p:any)=>years[p.value[1]]+' 年 '+(p.value[0]+1)+' 月 · '+p.value[2]+' 段'},
    xAxis:{...axis,type:'category',data:Array.from({length:12},(_,i)=>i+1+'月')},
    yAxis:{...axis,type:'category',data:years},
    visualMap:{show:false,min:0,max:Math.max(2,...props.data.map(d=>d.count)),inRange:{color:['#192633','#1e716c','#52e6c2']}},
    series:[{type:'heatmap',itemStyle:{borderColor:'#111922',borderWidth:3,borderRadius:5},label:{show:true,color:'#daf7f1'},
      data:props.data.map(d=>[Number(d.month)-1,years.indexOf(String(d.year)),d.count])}]
  },true)
}
onMounted(()=>{
  plot=init(root.value!)
  plot.on('click',e=>emit('jump',e.dataIndex))
  observer=new ResizeObserver(()=>plot.resize());observer.observe(root.value!);render()
})
watch(()=>props.data,render)
onBeforeUnmount(()=>{observer?.disconnect();plot?.dispose()})
</script>
<template><div ref="root" :style="{height:report?'240px':Math.max(135,new Set(data.map(r=>r.year)).size*34+55)+'px'}"></div></template>
