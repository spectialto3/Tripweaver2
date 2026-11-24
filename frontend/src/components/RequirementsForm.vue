<template>
      <form class="requirements" @submit.prevent="emit('create')">
        <label>目的地<input v-model="form.destination" placeholder="例如：杭州" /></label>
        <label>出发日期<input v-model="form.start_date" type="date" /></label>
        <label>结束日期<input v-model="form.end_date" type="date" /></label>
        <label>同行人数<input v-model.number="form.travelers" type="number" min="1" max="100" /></label>
        <label>每日开始<input v-model="form.daily_start" type="time" /></label>
        <label>每日结束<input v-model="form.daily_end" type="time" /></label>
        <p v-if="pastSameDayStart" class="wide time-warning">今天选择的开始时间已经过去。提交后需先确认新的开始时间或出行日期，系统会保留你填写的时间。</p>
        <label>节奏<select v-model="form.pace"><option value="relaxed">轻松</option><option value="balanced">适中</option><option value="intensive">紧凑</option></select></label>
        <label>住宿需求<select v-model="form.overnight"><option :value="null">按行程天数安排</option><option :value="false">无需住宿</option><option :value="true">需要住宿</option></select></label>
        <label v-if="form.overnight !== false">住宿房间数<input v-model.number="form.rooms" type="number" min="1" max="100" /></label>
        <label>交通方式<select v-model="form.transportation"><option value="transit">公共交通</option><option value="walking">步行</option><option value="driving">驾车</option></select></label>
        <label>当地预算上限（人民币，可选）<input v-model.number="budgetAmount" type="number" min="1" placeholder="留空表示不设硬上限" /></label>
        <label>预算口径<select v-model="budgetBasis"><option value="total">所有人合计</option><option value="per_person">每人</option></select></label>
        <div class="wide choices"><span>需要安排的餐次</span><label v-for="(label, meal) in mealLabels" :key="meal"><input v-model="form.meals" type="checkbox" :value="meal" />{{ label }}</label>
          <label><input v-model="form.activity_required" type="checkbox" />安排游览活动</label></div>
        <div v-if="budgetAmount" class="wide choices"><span>预算包含</span><label v-for="(label, category) in budgetLabels" :key="category"><input v-model="budgetIncludes" type="checkbox" :value="category" />{{ label }}</label></div>
        <label class="wide">兴趣偏好<input v-model="preferences" placeholder="博物馆、美食、轻松节奏，用逗号分隔" /></label>
        <div class="wide"><a-button @click="emit('savePreferences')">将当前兴趣保存为长期偏好</a-button><small>仅在你点击保存后用于之后的旅行。</small></div>
        <div class="wide"><p>必须满足的要求</p><div v-for="(constraint, index) in form.hard_constraints" :key="constraint.id" class="constraint">
          <select v-model="constraint.kind"><option value="keep">必须保留</option><option value="exclude">必须排除</option><option value="dietary">饮食限制</option><option value="accessibility">无障碍要求</option><option value="max_walking_km">每日步行上限（公里）</option><option value="other">其他硬性要求</option></select>
          <input v-model="constraint.value" placeholder="具体地点或要求" /><a-button @click="form.hard_constraints.splice(index, 1)">移除</a-button>
        </div><a-button @click="emit('addConstraint')">添加要求</a-button></div>
        <label class="wide">{{ hasTrip ? '继续补充或修改' : '想怎样旅行' }}<textarea v-model="messageText" rows="3" placeholder="例如：第二天少安排两个景点，其他日期尽量保留" /></label>
        <label v-if="hasTrip" class="wide confirmation"><input v-model="confirmChanges" type="checkbox" />我确认以上表单中对既有日期、人数、预算或硬性要求的修改</label>
        <div class="wide actions"><a-button v-if="!hasTrip" type="primary" html-type="submit" :loading="busy">开始规划</a-button>
          <a-button v-else type="primary" :loading="busy" :disabled="active" @click="emit('send')">提交补充 / 修改</a-button>
          <a-button v-if="active" danger @click="emit('cancel')">取消本次任务</a-button>
          <span>预算按勾选范围核对；不含往返大交通。未知价格会明确标注。</span></div>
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
.requirements{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:18px;margin:24px 0}label{display:flex;flex-direction:column;gap:8px;color:#38504f;font-size:14px}.wide{grid-column:1/-1}input,select,textarea{font:inherit;border:1px solid #d6e1dc;border-radius:10px;padding:10px;background:#fff;color:#173b37;max-width:100%;box-sizing:border-box}.constraint,.actions{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.constraint{margin-bottom:10px}.constraint input{flex:1}.choices{display:flex;gap:14px;flex-wrap:wrap;align-items:center}.choices label,.confirmation{flex-direction:row;align-items:center}.choices input,.confirmation input{width:auto}.actions span,small{font-size:12px;color:#687c77}@media(max-width:800px){.requirements{grid-template-columns:repeat(2,minmax(0,1fr))}}@media(max-width:480px){.requirements{grid-template-columns:1fr}}
</style>
