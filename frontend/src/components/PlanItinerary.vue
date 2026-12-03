<template>
  <div class="itinerary">
    <div class="overview">
      <span>{{ plan.requirements.start_date }}<template v-if="plan.requirements.end_date !== plan.requirements.start_date"> 至 {{ plan.requirements.end_date }}</template></span>
      <span>{{ plan.requirements.travelers }} 人</span>
      <span>{{ modes[plan.requirements.transportation] || plan.requirements.transportation }}</span>
      <span v-if="plan.requirements.budget">预算 {{ plan.requirements.budget.amount }} 元{{ plan.requirements.budget.basis === 'per_person' ? ' / 人' : ' / 合计' }}</span>
    </div>
    <p class="cost-note">{{ totalCost ? `已列费用小计：${totalCost}，未列项目未计入。` : '费用尚未提供报价。' }}</p>
    <section v-for="(day, index) in plan.days" :key="day.date" class="day">
      <h3><span>DAY {{ String(index + 1).padStart(2, '0') }}</span>{{ day.date }}</h3>
      <p v-if="!day.activities.length" class="muted">这一天尚未安排活动。</p>
      <ol class="timeline">
        <li v-for="activity in day.activities" :key="activity.id" class="stop">
          <div class="activity">
            <time>{{ time(activity.start) }}<span>— {{ time(activity.end) }}</span></time>
            <div class="activity-content"><span class="kind">{{ kinds[activity.kind] || '行程安排' }}</span>
              <h4>{{ activity.title }}</h4><p v-if="activity.description">{{ activity.description }}</p>
              <p v-if="activity.costs.length" class="muted">已列费用：{{ listedCostLabel(activity.costs) }}</p>
              <ul v-if="conditions(activity.place_id, day.date).length" class="entry-conditions">
                <li v-for="item in conditions(activity.place_id, day.date)" :key="item.field" :class="{ pending: item.status === 'UNKNOWN', action: item.status === 'ACTION_REQUIRED' }">
                  {{ item.status === 'UNKNOWN' ? '未查清：' : '' }}{{ item.message }}
                  <a v-for="url in item.source_urls" :key="url" :href="url" target="_blank" rel="noopener noreferrer">来源</a>
                </li>
              </ul>
              <p v-if="activity.alternative_place_id" class="muted">备选：{{ activity.alternative_name || '候选地点' }} · {{ activity.alternative_reason }}。切换前需重新确认路线与时段。</p>
            </div>
          </div>
          <p v-for="leg in day.routes.filter(route => route.from_activity_id === activity.id)" :key="leg.id" class="route">
            <span aria-hidden="true">↳</span> {{ modes[leg.mode] || leg.mode }}至{{ activityTitle(leg.to_activity_id) }} · {{ Math.ceil(leg.duration_minutes) }} 分钟 · {{ distance(leg.distance_meters) }} 公里
          </p>
        </li>
      </ol>
      <p v-for="leg in day.routes.filter(route => !day.activities.some(activity => activity.id === route.from_activity_id))" :key="leg.id" class="route">
        {{ activityTitle(leg.from_activity_id) }} → {{ activityTitle(leg.to_activity_id) }} · {{ modes[leg.mode] || leg.mode }} · {{ Math.ceil(leg.duration_minutes) }} 分钟
      </p>
    </section>
    <p v-if="!plan.days.length" class="muted">已保存方案尚未包含逐日安排。</p>
    <details v-if="quality"><summary>行程质量建议<span v-if="typeof quality.score === 'number'"> · {{ quality.score.toFixed(0) }} 分</span></summary>
      <ul><li v-for="note in qualityNotes" :key="note">{{ note }}</li></ul>
    </details>
    <details v-if="plan.missing_facts.length"><summary>补充说明（{{ plan.missing_facts.length }}）</summary>
      <ul><li v-for="fact in plan.missing_facts" :key="fact">{{ fact }}</li></ul>
    </details>
    <details v-if="validations.length"><summary>查看校验详情</summary>
      <div v-for="(validation, index) in validations" :key="index">
        <p>第 {{ index + 1 }} 次校验 · {{ verdicts[validation.verdict] || validation.verdict }}</p>
        <ul><li v-for="(issue, i) in validation.issues" :key="i"><span :class="{ failed: issue.verdict === 'FAIL' }">{{ verdicts[issue.verdict] || issue.verdict }}</span>：{{ issue.message }}</li></ul>
      </div>
    </details>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Plan, PlanValidation, Quality } from '@/services/tripsV2'
import { listedCostLabel } from '@/services/planPresentation'

const props = withDefaults(defineProps<{ plan: Plan; quality?: Quality | null; validations?: PlanValidation[] | null }>(), { quality: null, validations: () => [] })
const validations = computed(() => props.validations || [])
const modes: Record<string, string> = { transit: '公共交通', driving: '驾车', walking: '步行' }
const kinds: Record<string, string> = { attraction: '游览', activity: '游览', visit: '游览', meal: '餐饮', hotel: '住宿', rest: '休息', transport: '交通' }
const verdicts: Record<string, string> = { PASS: '通过', FAIL: '未通过', UNKNOWN: '待确认' }
const totalCost = computed(() => listedCostLabel(props.plan.days.flatMap(day => [
  ...day.activities.flatMap(activity => activity.costs), ...day.routes.flatMap(route => route.costs || []),
])))
const qualityNotes = computed(() => [...new Set([
  ...(props.quality?.issues || []).map(issue => issue.message), ...(props.quality?.suggestions || []),
])])
const time = (value: string) => new Date(value).toLocaleTimeString('zh-CN', { timeZone: props.plan.requirements.timezone || 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' })
const distance = (meters: number) => (meters / 1000).toFixed(1)
const conditions = (placeId: string, date: string) => (props.plan.visit_conditions || []).find(row => row.place_id === placeId && row.date === date)?.items || []
const activityTitle = (id: string) => props.plan.days.flatMap(day => day.activities).find(activity => activity.id === id)?.title || '下一地点'
</script>

<style scoped>
.entry-conditions { padding-left:18px; font-size:13px; color:var(--brand-muted); }
.entry-conditions li { margin:5px 0; }
.entry-conditions .action { color:#8a5c00; }
.entry-conditions .pending { color:#806c53; }
.entry-conditions a { margin-left:8px; }
.overview {
  display:flex;
  flex-wrap:wrap;
  gap:8px 22px;
  font-size:14px;
  color:var(--brand-muted);
}

.cost-note,.muted {
  font-size:13px;
  color:var(--brand-muted);
}

.day {
  border-top:1px solid var(--brand-line);
  margin-top:26px;
  padding-top:22px;
}

.day h3 {
  display:flex;
  align-items:center;
  gap:16px;
  font-size:18px;
}

.day h3 span {
  font-size:12px;
  letter-spacing:.12em;
  color:var(--brand-primary-deep);
}

.timeline {
  list-style:none;
  padding:0;
  margin:24px 0 0;
}

.stop {
  position:relative;
  padding-left:25px;
  border-left:1px solid #c9dced;
  margin-left:6px;
  padding-bottom:24px;
}

.stop:last-child {
  border-left-color:transparent;
  padding-bottom:0;
}

.stop::before {
  content:'';
  position:absolute;
  left:-5px;
  top:8px;
  width:9px;
  height:9px;
  border-radius:50%;
  background:var(--brand-primary);
  box-shadow:0 0 0 4px #edf5fc;
}

.activity {
  display:grid;
  grid-template-columns:106px 1fr;
  gap:20px;
}

.activity time {
  font-size:15px;
  font-weight:600;
  font-variant-numeric:tabular-nums;
}

.activity time span {
  display:block;
  font-size:13px;
  color:var(--brand-muted);
  font-weight:400;
}

.kind {
  font-size:11px;
  letter-spacing:.08em;
  color:var(--brand-muted);
}

.activity h4 {
  font-size:20px;
  margin:0 0 8px;
}

.activity p {
  font-size:15px;
  margin:8px 0;
  white-space:pre-line;
  overflow-wrap:anywhere;
}

.route {
  font-size:13px;
  color:var(--brand-muted);
  background:rgba(221,237,250,.5);
  padding:8px 12px;
  margin:18px 0 0 126px;
  border-radius:10px;
}

.route span {
  margin-right:6px;
  color:var(--brand-primary);
}

details {
  margin-top:20px;
  border-top:1px solid var(--brand-line);
  padding-top:16px;
  font-size:14px;
}

summary {
  cursor:pointer;
  font-weight:600;
}

details ul {
  padding-left:22px;
}

.failed {
  color:#ba3b32;
}

@media(max-width:600px) {
  .activity {
    grid-template-columns:1fr;
    gap:6px;
  }
  .activity time span {
    display:inline;
    margin-left:4px;
  }
  .route {
    margin-left:0;
  }
  .activity h4 {
    font-size:18px;
  }
  .overview {
    gap:6px 14px;
  }
}
</style>
