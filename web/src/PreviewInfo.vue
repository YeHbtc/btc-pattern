<script setup lang="ts">
import {computed} from 'vue'
import {dt,fmt,labels, type Feed, type Dict} from './api'
const props=defineProps<{feed:Feed,closed?:Dict,result:Dict,paused:boolean}>()
const info=computed(()=>props.result.preview)
const seconds=computed(()=>Math.max(0,Math.floor((props.feed.clock.value-info.value.cutoff)/1000)))
</script>
<template>
 <section class="preview-info" v-if="info">
  <div class="preview-status">
   <strong>未收盘 · 仅供预览</strong>
   <span>匹配截至 {{dt(info.cutoff)}} 北京时间 · 距今 {{seconds}} 秒</span>
   <span>已完成 {{fmt(info.minutes,0)}} / {{fmt(info.total_minutes,0)}} 分钟 · 排除 {{fmt(info.excluded,0)}} 段</span>
   <span>{{paused?'当前历史排名已暂停跟随。':'匹配每分钟更新，图中形成中的蜡烛可含最新成交。'}}预览不用于验证或收藏。</span>
  </div>
  <div class="comparison">
   <div v-for="(r,i) in [closed,result]" :key="i">
    <span>{{i?'预览首名':'上次闭线首名'}}{{r?' · '+labels[r.engine]:''}}</span>
    <template v-if="r?.matches?.[0]">
     <strong>{{fmt(r.matches[0].score,1)}} 分</strong>
     <span>历史 {{dt(r.matches[0].end)}}</span>
     <small>查询开盘 {{dt(r.asof)}}</small>
    </template>
    <span v-else>{{r?'没有符合条件的样本':'暂无已收盘结果'}}</span>
   </div>
  </div>
 </section>
</template>
