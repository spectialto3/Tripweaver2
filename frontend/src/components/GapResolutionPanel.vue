<template>
  <section v-if="resolution.all_gaps?.length" class="gap-panel">
    <p v-if="reminder" class="reminder">{{ reminder }}</p>
    <details>
      <summary>查看核验详情</summary>
      <section v-for="(gaps, group) in groups" :key="group" v-show="gaps.length">
        <h4>{{ groupLabels[group] }}</h4>
        <article v-for="gap in gaps" :key="gap.id">
          <p>{{ gap.message }}</p>
          <details v-if="gap.origins && gap.origins.length > 1">
            <summary>查看合并前的说明</summary>
            <ul><li v-for="origin in gap.origins" :key="origin">{{ origin }}</li></ul>
          </details>
          <small>地点：{{ placeName(gap.entity_id) }} · 字段：{{ fieldLabels[gap.field] || gap.field }} · 日期：{{ gap.date || '未限定日期' }}<template v-if="gap.category"> · 类别：{{ categoryLabels[gap.category] || gap.category }}</template></small>
          <p v-if="gap.resolved_by?.length" class="sources">解决依据：<span v-for="id in gap.resolved_by" :key="id"><a v-if="sourceUrl(id)" :href="sourceUrl(id)" target="_blank" rel="noopener noreferrer">{{ id }}</a><span v-else>{{ id }}</span> </span></p>
        </article>
      </section>
    </details>
  </section>
</template>
<script setup lang="ts">
import { computed } from 'vue'
import type { GapResolution } from '@/services/tripsV2'
import { gapGroups, routineGapReminder } from '@/services/gapPresentation'

const props = defineProps<{
  resolution: GapResolution
  summarizeRoutine?: boolean
  places: { id: string; name: string }[]
  facts: { id: string; source_url: string | null }[]
}>()
const groups = computed(() => gapGroups(props.resolution, props.summarizeRoutine))
const reminder = computed(() => routineGapReminder(groups.value.routine))
const groupLabels = { resolved: '已解决', critical: '需要确认', routine: '出发前参考', reference: '其他参考信息', irrelevant: '不适用于当前安排' }
const fieldLabels: Record<string, string> = { opening_hours: '营业时间', cost: '费用', route: '交通路线', weather: '天气', walking_distance: '步行距离', dietary: '饮食要求', accessibility: '无障碍设施', poi: '地点身份', booking: '预约', reservation: '预约规则', reservation_channel: '预约渠道', reservation_window: '预约窗口', reservation_availability: '实时预约名额', booking_confirmed: '本人预约确认' }
const categoryLabels: Record<string, string> = { activity: '游览', meal: '餐饮', hotel: '住宿', transport: '交通' }
const placeName = (id: string | null) => {
  if (!id) return '整趟行程'
  const place = props.places.find(p => p.id === id)
  if (place) return place.name
  const [from, to] = id.split(':')
  const left = props.places.find(p => p.id === from), right = props.places.find(p => p.id === to)
  return left && right ? `${left.name} → ${right.name}` : id
}
const sourceUrl = (id: string) => { const value = props.facts.find(f => f.id === id)?.source_url; return value?.startsWith('https://') ? value : undefined }
</script>
<style scoped>
.gap-panel { margin: 18px 0; padding: 14px; border: 1px solid #dce5df; border-radius: 10px; }
.reminder { margin: 0 0 8px; }
article { padding: 6px 0; border-bottom: 1px solid #e6eee9; }
small, .sources { font-size: 12px; color: #617b75; }
.sources { overflow-wrap: anywhere; }
summary { cursor: pointer; }
</style>
