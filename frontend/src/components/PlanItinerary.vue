<template>
  <div class="itinerary-cards">
    <div class="overview-chips">
      <span class="brand-chip">
        {{ plan.requirements.start_date }}
        <template v-if="plan.requirements.end_date && plan.requirements.end_date !== plan.requirements.start_date">
          至 {{ plan.requirements.end_date }}
        </template>
      </span>
      <span class="brand-chip">{{ plan.requirements.travelers }} 人</span>
      <span class="brand-chip">{{ modes[plan.requirements.transportation] || plan.requirements.transportation }}</span>
      <span v-if="plan.requirements.budget" class="brand-chip">
        预算 ¥{{ plan.requirements.budget.amount }}{{ plan.requirements.budget.basis === 'per_person' ? ' / 人' : ' / 合计' }}
      </span>
      <span class="brand-chip">{{ totalCost ? `已列费用 ${totalCost}` : '费用尚未提供报价' }}</span>
    </div>

    <ItineraryCardBoard
      v-if="readonlyDays.length"
      :days="readonlyDays"
      :active-date="readonlyDays[0]?.date || ''"
      :timezone="plan.requirements.timezone"
      :visit-conditions="plan.visit_conditions"
      :editable="false"
    />
    <p v-else class="muted">已保存方案尚未包含逐日安排。</p>

    <details v-if="quality && qualityNotes.length" class="meta-details">
      <summary>行程质量建议<span v-if="typeof quality.score === 'number'"> · {{ quality.score.toFixed(0) }} 分</span></summary>
      <ul><li v-for="note in qualityNotes" :key="note">{{ note }}</li></ul>
    </details>
    <details v-if="plan.missing_facts.length" class="meta-details">
      <summary>补充说明（{{ plan.missing_facts.length }}）</summary>
      <ul><li v-for="fact in plan.missing_facts" :key="fact">{{ fact }}</li></ul>
    </details>
    <details v-if="validations.length" class="meta-details">
      <summary>查看校验详情（{{ validations.length }} 次校验）</summary>
      <div v-for="(validation, index) in validations" :key="index" class="val-group">
        <p class="val-heading">第 {{ index + 1 }} 次校验 · {{ verdicts[validation.verdict] || validation.verdict }}</p>
        <ul>
          <li v-for="(issue, i) in validation.issues" :key="i">
            <span :class="{ failed: issue.verdict === 'FAIL' }">{{ verdicts[issue.verdict] || issue.verdict }}</span>：{{ issue.message }}
          </li>
        </ul>
      </div>
    </details>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import ItineraryCardBoard from '@/components/ItineraryCardBoard.vue'
import { buildBoardFromPlan } from '@/services/cardBoard'
import type { Plan, PlanValidation, Quality } from '@/services/tripsV2'
import { listedCostLabel } from '@/services/planPresentation'

const props = withDefaults(
  defineProps<{ plan: Plan; quality?: Quality | null; validations?: PlanValidation[] | null }>(),
  { quality: null, validations: () => [] },
)

const validations = computed(() => props.validations || [])
const modes: Record<string, string> = { transit: '公共交通', driving: '驾车', walking: '步行' }
const verdicts: Record<string, string> = { PASS: '通过', FAIL: '未通过', UNKNOWN: '待确认' }
const readonlyDays = computed(() => buildBoardFromPlan(props.plan))
const totalCost = computed(() => listedCostLabel(props.plan.days.flatMap(day => [
  ...day.activities.flatMap(activity => activity.costs),
  ...day.routes.flatMap(route => route.costs || []),
])))
const qualityNotes = computed(() => [...new Set([
  ...(props.quality?.issues || []).map(issue => issue.message),
  ...(props.quality?.suggestions || []),
])])
</script>

<style scoped>
.itinerary-cards {
  display: grid;
  gap: 16px;
}

.overview-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.muted {
  font-size: 13px;
  color: var(--brand-muted);
}

.meta-details {
  padding: 14px 18px;
  border-radius: 18px;
  background: rgba(255, 255, 255, 0.72);
  border: 1px solid rgba(255, 255, 255, 0.85);
  box-shadow: var(--brand-shadow-soft);
  font-size: 13.5px;
}

.meta-details summary {
  cursor: pointer;
  font-weight: 700;
  color: var(--brand-text);
}

.meta-details ul {
  margin: 8px 0 0;
  padding-left: 20px;
  color: var(--brand-text-secondary);
}

.val-group {
  margin-top: 8px;
}

.val-heading {
  margin: 0;
  font-weight: 700;
  font-size: 13px;
}

.failed {
  color: var(--status-danger);
  font-weight: 700;
}
</style>
