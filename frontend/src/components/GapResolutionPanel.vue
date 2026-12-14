<template>
  <section v-if="resolution.all_gaps?.length" class="gap-panel">
    <p v-if="reminder" class="reminder">{{ reminder }}</p>
    <details>
      <summary>查看核验缺口明细（{{ resolution.unresolved.length }} 待核实 · {{ resolution.resolved.length }} 已解决）</summary>
      <div class="gap-groups">
        <section v-for="(gaps, group) in groups" :key="group" v-show="gaps.length" class="gap-group">
          <h4>{{ groupLabels[group] }} <span>{{ gaps.length }}</span></h4>
          <article v-for="gap in gaps" :key="gap.id" class="gap-item">
            <p class="gap-msg">{{ gap.message }}</p>
            <details v-if="gap.origins && gap.origins.length > 1" class="origin-details">
              <summary>查看合并前的说明</summary>
              <ul><li v-for="origin in gap.origins" :key="origin">{{ origin }}</li></ul>
            </details>
            <small class="gap-meta">
              {{ placeName(gap.entity_id) }} · {{ fieldLabels[gap.field] || gap.field }} · {{ gap.date || '未限定日期' }}
              <template v-if="gap.category"> · {{ categoryLabels[gap.category] || gap.category }}</template>
            </small>
            <p v-if="gap.resolved_by?.length" class="sources">
              解决依据：
              <span v-for="id in gap.resolved_by" :key="id">
                <a v-if="sourceUrl(id)" :href="sourceUrl(id)" target="_blank" rel="noopener noreferrer">{{ id }}</a>
                <span v-else>{{ id }}</span>
              </span>
            </p>
          </article>
        </section>
      </div>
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
const groupLabels = { resolved: '已解决', critical: '关键待确认', routine: '出发前参考', reference: '其他参考信息', irrelevant: '不适用于当前安排' }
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
.gap-panel {
  padding: 14px 16px;
  border-radius: 18px;
  background: rgba(237, 245, 255, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.85);
}

.reminder {
  margin: 0 0 8px;
  font-size: 13px;
  color: var(--brand-text-secondary);
}

summary {
  cursor: pointer;
  font-size: 13px;
  font-weight: 700;
  color: var(--brand-primary-deep);
}

.gap-groups {
  margin-top: 12px;
  display: grid;
  gap: 12px;
}

.gap-group h4 {
  margin: 0 0 7px;
  font-size: 12.5px;
  font-weight: 700;
  color: var(--brand-text);
  display: flex;
  align-items: center;
  gap: 6px;
}

.gap-group h4 span {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
}

.gap-item {
  padding: 10px 12px;
  border-radius: 13px;
  background: rgba(255, 255, 255, 0.92);
  box-shadow: 0 4px 12px rgba(56, 108, 170, 0.06);
  margin-bottom: 7px;
}

.gap-msg {
  margin: 0 0 4px;
  font-size: 13px;
  color: var(--brand-text);
}

.gap-meta,
.sources {
  display: block;
  font-size: 12px;
  color: var(--brand-muted);
  overflow-wrap: anywhere;
}

.sources {
  margin: 4px 0 0;
}

.origin-details {
  margin: 4px 0;
  font-size: 12px;
}
</style>
