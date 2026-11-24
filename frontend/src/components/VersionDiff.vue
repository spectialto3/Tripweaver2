<template>
  <div class="version-diff">
    <p>活动：新增 {{ comparison.added.length }} 项，移除 {{ comparison.removed.length }} 项，修改 {{ comparison.changed.length }} 项。</p>
    <p v-for="item in comparison.added" :key="'add' + item.id">新增：{{ item.title }}</p>
    <p v-for="item in comparison.removed" :key="'remove' + item.id">移除：{{ item.title }}</p>
    <p v-for="item in comparison.changed" :key="item.after.id">修改：{{ item.before.title }} → {{ item.after.title }}，{{ time(item.before.start) }} → {{ time(item.after.start) }}</p>
    <template v-if="comparison.routes">
      <p>交通：新增 {{ comparison.routes.added?.length || 0 }} 段，移除 {{ comparison.routes.removed?.length || 0 }} 段，修改 {{ comparison.routes.changed?.length || 0 }} 段。</p>
      <p v-for="(route, index) in comparison.routes.changed" :key="index">{{ mode(route.before.mode) }} → {{ mode(route.after.mode) }}，{{ route.before.duration_minutes }} → {{ route.after.duration_minutes }} 分钟</p>
    </template>
    <template v-if="comparison.requirements && Object.keys(comparison.requirements).length">
      <p>需求变化：</p><p v-for="(change, key) in comparison.requirements" :key="key">{{ names[String(key)] || key }}：{{ display(change.before) }} → {{ display(change.after) }}</p>
    </template>
    <template v-if="comparison.costs">
      <p>费用：新增 {{ comparison.costs.added?.length || 0 }} 项，移除 {{ comparison.costs.removed?.length || 0 }} 项，修改 {{ comparison.costs.changed?.length || 0 }} 项。</p>
      <p v-for="cost in comparison.costs.added" :key="'cost-add' + cost.id">新增{{ category(cost.category) }}费用：{{ amount(cost) }}</p>
      <p v-for="cost in comparison.costs.removed" :key="'cost-remove' + cost.id">移除{{ category(cost.category) }}费用：{{ amount(cost) }}</p>
      <p v-for="cost in comparison.costs.changed" :key="cost.after.id">{{ category(cost.after.category) }}费用：{{ amount(cost.before) }} → {{ amount(cost.after) }}</p>
    </template>
    <template v-if="newGaps.length || resolvedGaps.length">
      <p v-for="gap in newGaps" :key="'new' + gap">新增待核实：{{ gap }}</p>
      <p v-for="gap in resolvedGaps" :key="'resolved' + gap">已从待核实清单移除：{{ gap }}（以本版本校验结果为准）</p>
    </template>
  </div>
</template>
<script setup lang="ts">
import { computed } from 'vue'
import type { Cost, PlanDiff } from '@/services/tripsV2'
const props = defineProps<{ comparison: PlanDiff }>()
const names: Record<string, string> = { destination: '目的地', start_date: '出发日期', end_date: '结束日期', days: '天数', budget: '预算范围', transportation: '交通方式', travelers: '同行人数', rooms: '房间数', origin: '出发地', timezone: '时区', meals: '餐次', overnight: '住宿需求', pace: '节奏', preferences: '兴趣偏好', hard_constraints: '硬性要求', daily_start: '每日开始', daily_end: '每日结束', activity_required: '游览活动' }
const mode = (value: string) => ({ walking: '步行', driving: '驾车', transit: '公交' }[value] || value)
const category = (value: string) => ({ activity: '景点', meal: '餐饮', hotel: '住宿', transport: '交通' }[value] || value)
const amount = (cost: Cost) => `${cost.lower * cost.quantity * (cost.nights || 1)}–${cost.upper * cost.quantity * (cost.nights || 1)} 元`
const time = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' })
function display(value: unknown): string {
  if (value == null) return '自动 / 未设置'
  if (typeof value === 'boolean') return value ? '需要' : '不需要'
  if (Array.isArray(value)) return value.map(display).join('、') || '无'
  if (typeof value === 'object') {
    const item = value as Record<string, unknown>
    if ('amount' in item) return `${item.amount} 元（${item.basis === 'per_person' ? '每人' : '合计'}，${Array.isArray(item.includes) ? item.includes.map(c => category(String(c))).join('、') : '当地费用'}）`
    if ('value' in item) return String(item.value)
    return Object.entries(item).map(([k,v]) => `${names[k] || k} ${display(v)}`).join('，')
  }
  if (typeof value === 'string') return ({ breakfast: '早餐', lunch: '午餐', dinner: '晚餐', relaxed: '轻松', balanced: '适中', intensive: '紧凑' }[value] || mode(value))
  return String(value)
}
const newGaps = computed(() => props.comparison.missing_facts?.after.filter(g => !props.comparison.missing_facts?.before.includes(g)) || [])
const resolvedGaps = computed(() => props.comparison.missing_facts?.before.filter(g => !props.comparison.missing_facts?.after.includes(g)) || [])
</script>
<style scoped>pre{white-space:pre-wrap;overflow-wrap:anywhere}</style>
