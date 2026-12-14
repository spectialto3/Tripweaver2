<template>
  <form class="req-form" @submit.prevent="emit('create')">
    <div class="req-grid">
      <label class="field">
        <span class="field-label">目的地</span>
        <input v-model="form.destination" placeholder="例如：杭州" />
      </label>
      <label class="field">
        <span class="field-label">出发日期</span>
        <input v-model="form.start_date" type="date" />
      </label>
      <label class="field">
        <span class="field-label">结束日期</span>
        <input v-model="form.end_date" type="date" />
      </label>
      <label class="field">
        <span class="field-label">同行人数</span>
        <input v-model.number="form.travelers" type="number" min="1" max="100" />
      </label>
      <label class="field">
        <span class="field-label">交通方式</span>
        <select v-model="form.transportation">
          <option value="transit">公共交通</option>
          <option value="walking">步行</option>
          <option value="driving">驾车</option>
        </select>
      </label>
      <label class="field">
        <span class="field-label">行程节奏</span>
        <select v-model="form.pace">
          <option value="relaxed">轻松</option>
          <option value="balanced">适中</option>
          <option value="intensive">紧凑</option>
        </select>
      </label>
      <label class="field field--span2">
        <span class="field-label">兴趣偏好</span>
        <input v-model="preferences" placeholder="自然、博物馆、美食，用逗号分隔" />
      </label>
    </div>

    <p v-if="pastSameDayStart" class="time-warning">
      今天选择的开始时间已经过去。提交后需先确认新的开始时间或出行日期，系统会保留你填写的时间。
    </p>

    <details class="advanced-box" :open="hasTrip">
      <summary>
        <span>精细设置（时段、餐次、住宿、预算与硬性要求）</span>
        <span class="summary-meta">{{ form.daily_start }}–{{ form.daily_end }} · {{ form.meals?.length || 0 }} 餐次{{ budgetAmount ? ` · 预算 ¥${budgetAmount}` : '' }}{{ form.hard_constraints.length ? ` · ${form.hard_constraints.length} 条硬要求` : '' }}</span>
      </summary>
      <div class="advanced-body">
        <div class="req-grid">
          <label class="field">
            <span class="field-label">每日开始</span>
            <input v-model="form.daily_start" type="time" />
          </label>
          <label class="field">
            <span class="field-label">每日结束</span>
            <input v-model="form.daily_end" type="time" />
          </label>
          <label class="field">
            <span class="field-label">住宿需求</span>
            <select v-model="form.overnight">
              <option :value="null">按行程天数安排</option>
              <option :value="false">无需住宿</option>
              <option :value="true">需要住宿</option>
            </select>
          </label>
          <label v-if="form.overnight !== false" class="field">
            <span class="field-label">住宿房间数</span>
            <input v-model.number="form.rooms" type="number" min="1" max="100" />
          </label>
          <label class="field">
            <span class="field-label">当地预算上限（元，可选）</span>
            <input v-model.number="budgetAmount" type="number" min="1" placeholder="留空表示不设硬上限" />
          </label>
          <label class="field">
            <span class="field-label">预算口径</span>
            <select v-model="budgetBasis">
              <option value="total">所有人合计</option>
              <option value="per_person">每人</option>
            </select>
          </label>
        </div>

        <div class="choices-row">
          <span class="field-label">规划内容</span>
          <div class="pill-checks">
            <label v-for="(label, meal) in mealLabels" :key="meal" class="pill-check" :class="{ 'pill-check--on': form.meals?.includes(meal) }">
              <input v-model="form.meals" type="checkbox" :value="meal" />
              <span>{{ label }}</span>
            </label>
            <label class="pill-check" :class="{ 'pill-check--on': form.activity_required }">
              <input v-model="form.activity_required" type="checkbox" />
              <span>安排游览活动</span>
            </label>
          </div>
        </div>

        <div v-if="budgetAmount" class="choices-row">
          <span class="field-label">预算包含</span>
          <div class="pill-checks">
            <label v-for="(label, category) in budgetLabels" :key="category" class="pill-check" :class="{ 'pill-check--on': budgetIncludes.includes(category) }">
              <input v-model="budgetIncludes" type="checkbox" :value="category" />
              <span>{{ label }}</span>
            </label>
          </div>
        </div>

        <div class="pref-save-row">
          <a-button size="small" @click="emit('savePreferences')">将当前兴趣保存为长期偏好</a-button>
          <small>仅在你点击保存后用于之后的旅行</small>
        </div>

        <div class="constraints-section">
          <div class="constraints-head">
            <span class="field-label">必须满足的硬性要求</span>
            <a-button size="small" @click="emit('addConstraint')">+ 添加要求</a-button>
          </div>
          <div v-for="(constraint, index) in form.hard_constraints" :key="constraint.id" class="constraint-row">
            <select v-model="constraint.kind">
              <option value="keep">必须保留</option>
              <option value="exclude">必须排除</option>
              <option value="dietary">饮食限制</option>
              <option value="accessibility">无障碍要求</option>
              <option value="max_walking_km">每日步行上限（公里）</option>
              <option value="other">其他硬性要求</option>
            </select>
            <input v-model="constraint.value" placeholder="具体地点或要求" />
            <a-button size="small" @click="form.hard_constraints.splice(index, 1)">移除</a-button>
          </div>
        </div>
      </div>
    </details>

    <label class="field">
      <span class="field-label">{{ hasTrip ? '补充或文字修改指令' : '想怎样旅行（补充说明）' }}</span>
      <textarea v-model="messageText" rows="2" placeholder="例如：上午优先西湖自然线，午餐别太晚，或第二天轻松一些" />
    </label>

    <label v-if="hasTrip" class="confirmation-row">
      <input v-model="confirmChanges" type="checkbox" />
      <span>我确认以上表单中对既有日期、人数、预算或硬性要求的修改</span>
    </label>

    <div class="actions-bar">
      <a-button v-if="!hasTrip" type="primary" size="large" html-type="submit" :loading="busy">开始规划行程</a-button>
      <a-button v-else type="primary" :loading="busy" :disabled="active" @click="emit('send')">提交补充 / 修改</a-button>
      <a-button v-if="active" danger @click="emit('cancel')">取消本次任务</a-button>
      <small class="budget-hint">预算按勾选范围核对，不含往返大交通；未核实价格会明确标注。</small>
    </div>
  </form>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { Requirements } from '@/services/tripsV2'
import { hasPastSameDayStart } from '@/services/gapPresentation'

const props = defineProps<{ form: Requirements; hasTrip: boolean; active: boolean; busy: boolean }>()
const pastSameDayStart = computed(() => hasPastSameDayStart(props.form))
const preferences = defineModel<string>('preferences', { required: true })
const budgetAmount = defineModel<number | ''>('budgetAmount', { required: true })
const budgetBasis = defineModel<string>('budgetBasis', { required: true })
const budgetIncludes = defineModel<string[]>('budgetIncludes', { required: true })
const messageText = defineModel<string>('messageText', { required: true })
const confirmChanges = defineModel<boolean>('confirmChanges', { required: true })
const emit = defineEmits<{ create: []; send: []; cancel: []; savePreferences: []; addConstraint: [] }>()
const mealLabels: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐' }
const budgetLabels: Record<string, string> = { activity: '景点', meal: '餐饮', hotel: '住宿', transport: '交通' }
</script>

<style scoped>
.req-form {
  display: grid;
  gap: 18px;
}

.req-grid {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 14px 16px;
}

.field {
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.field--span2 {
  grid-column: span 2;
}

.field-label {
  font-size: 13px;
  font-weight: 700;
  color: var(--brand-text-secondary);
}

input,
select,
textarea {
  width: 100%;
  border: 1px solid rgba(186, 213, 241, 0.55);
  border-radius: 14px;
  padding: 10px 13px;
  background: rgba(241, 247, 255, 0.86);
  color: var(--brand-text);
  font-size: 14px;
  box-shadow: inset 0 1px 2px rgba(45, 92, 150, 0.04);
  transition: background 0.18s, border-color 0.18s, box-shadow 0.18s;
}

input:focus,
select:focus,
textarea:focus {
  outline: none;
  background: #ffffff;
  border-color: rgba(45, 134, 231, 0.72);
  box-shadow: 0 0 0 4px rgba(45, 134, 231, 0.13);
}

textarea {
  resize: vertical;
  min-height: 70px;
}

.time-warning {
  margin: 0;
  padding: 11px 14px;
  border-radius: 14px;
  background: rgba(255, 250, 236, 0.92);
  border: 1px solid rgba(253, 224, 138, 0.75);
  color: var(--status-warn);
  font-size: 13px;
}

.advanced-box {
  border-radius: 18px;
  background: rgba(238, 246, 255, 0.65);
  border: 1px solid rgba(255, 255, 255, 0.85);
  padding: 13px 16px;
}

.advanced-box summary {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
  cursor: pointer;
  font-size: 13.5px;
  font-weight: 700;
  color: var(--brand-text);
  list-style: none;
}

.summary-meta {
  font-size: 12px;
  font-weight: 600;
  padding: 2px 10px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.78);
  color: var(--brand-muted);
}

.advanced-body {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid rgba(186, 214, 242, 0.5);
  display: grid;
  gap: 16px;
}

.choices-row {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.pill-checks {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.pill-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 6px 13px;
  border-radius: 999px;
  border: 1px solid rgba(190, 217, 245, 0.72);
  background: rgba(255, 255, 255, 0.84);
  font-size: 13px;
  font-weight: 600;
  color: var(--brand-text-secondary);
  cursor: pointer;
  transition: background 0.15s, border-color 0.15s, color 0.15s;
}

.pill-check--on {
  background: rgba(220, 238, 255, 0.92);
  border-color: rgba(45, 134, 231, 0.55);
  color: var(--brand-primary-deep);
}

.pill-check input {
  width: auto;
  margin: 0;
  box-shadow: none;
}

.pref-save-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.pref-save-row small,
.budget-hint {
  font-size: 12.5px;
  color: var(--brand-muted);
}

.constraints-section {
  display: grid;
  gap: 9px;
}

.constraints-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
}

.constraint-row {
  display: grid;
  grid-template-columns: 168px minmax(0, 1fr) auto;
  gap: 8px;
  align-items: center;
}

.confirmation-row {
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 13.5px;
  color: var(--brand-text-secondary);
  cursor: pointer;
}

.confirmation-row input {
  width: auto;
  margin: 0;
  box-shadow: none;
}

.actions-bar {
  display: flex;
  align-items: center;
  gap: 14px;
  flex-wrap: wrap;
}

@media (max-width: 900px) {
  .req-grid {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}

@media (max-width: 560px) {
  .req-grid {
    grid-template-columns: 1fr;
  }

  .field--span2 {
    grid-column: span 1;
  }

  .constraint-row {
    grid-template-columns: 1fr;
  }
}
</style>
