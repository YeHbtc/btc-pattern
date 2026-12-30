<script setup lang="ts">
import {computed} from 'vue'
import {Radio,RefreshCw} from 'lucide-vue-next'
import {advance} from './chartModel'
import {dt,fmt,priceText,pct,side,timeframe,countdown,openAt,type Bar,type Dict,type Feed} from './api'

const props=defineProps<{
  feed:Feed, interval:string, last?:Bar, status?:Dict, realtime:boolean, preview:boolean,
  historical:boolean, health:string
}>()
defineEmits<{refresh:[],inspect:[]}>()
// Only the header clock and the optional preview caption need one-second ticks.
const now=computed(()=>props.feed.clock.value)
const quote=computed(()=>props.realtime?props.feed.quote.value:undefined)
const age=computed(()=>quote.value?Math.max(0,Math.floor((now.value-quote.value.time)/1000)):0)
const deadline=computed(()=>advance(openAt(now.value,props.interval),props.interval,1))
const metrics=computed(()=>{
  const q=quote.value
  return q?[
    ['24h 涨跌',pct(q.change24!),side(q.change24!)],
    ['24h 最高',priceText(q.high24)],['24h 最低',priceText(q.low24)],['24h 成交量 · BTC',fmt(q.volume24!,1)]
  ]:[]
})
</script>
<template>
 <div class="headline flex">
  <div class="flex group">
   <span class="bitcoin">₿</span>
   <div><h1>BTC<span>/</span>USDT <small>现货</small></h1><span class="muted">Binance · 北京时间</span></div>
   <div class="quote" v-if="quote">
    <strong>{{priceText(quote.price)}}</strong>
    <span :class="{amber:age>5}">最新成交 · {{age}} 秒前</span>
   </div>
   <div v-else-if="last" class="quote">
    <strong>{{priceText(last[4])}}</strong>
    <span>{{preview?'分钟快照':timeframe[interval]+' 查询收盘'}} · {{realtime?'实时暂缺':'USDT'}}</span>
   </div>
  </div>
  <div v-if="quote" class="market-metrics">
   <div v-for="metric in metrics" :key="metric[0]">
    <small>{{metric[0]}}</small><strong :class="metric[2]">{{metric[1]}}</strong>
   </div>
  </div>
  <div class="flex health">
   <span v-if="historical" class="label">历史查询 · 实时行情已隐藏</span>
   <div v-if="realtime" class="countdown">
    <strong>{{countdown(deadline-now)}}</strong>
    <small>{{timeframe[interval]}} 收盘倒计时</small>
   </div>
   <div v-if="!historical" class="health-detail">
    <b>{{dt(status?.last_time)}}</b>
    <small>最新闭线开盘时间 · {{timeframe[interval]}}</small>
   </div>
   <button class="status" v-if="!historical" @click="$emit('inspect')" :class="!status?.count||status.stale||status.gaps?'amber':'pos'">
    <Radio :size="15"/>{{health}}
   </button>
   <button title="刷新数据" aria-label="刷新数据" class="ghost" @click="$emit('refresh')"><RefreshCw :size="15"/></button>
  </div>
 </div>
</template>
