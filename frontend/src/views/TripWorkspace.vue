<template>
  <main class="brand-page"><div class="brand-shell workspace">
    <div class="glass-panel panel">
      <div class="top"><div><p class="eyebrow">TRIPWEAVER 2.0</p><h1>让下一段旅途，有据可依</h1>
        <p>填写需求，查看研究与规划进度，在同一行程中继续调整。</p></div>
        <a-button v-if="trip" @click="router.push('/planner')">新建旅行</a-button></div>
      <a-alert v-if="capabilities?.web_search === false" type="info" message="网页搜索尚未配置 Key，营业时间和费用资料可能不完整。" show-icon />
      <a-alert v-if="capabilities?.official_fact_verification === false" type="info" message="尚未启用事实核验来源，相关未知项会作为建议方案的待核实内容展示。" show-icon />
      <p v-else-if="capabilities?.official_fact_verification" class="capability-note">{{ capabilities.auto_government_sources ? '核验来源包含政府网站及配置允许的域名' : '核验来源使用配置允许的域名' }}；仍会逐项检查页面原文、地点和适用日期。</p>
      <RequirementsForm :form="form" :has-trip="Boolean(trip)" :active="active" :busy="busy"
        v-model:preferences="preferences" v-model:budget-amount="budgetAmount" v-model:budget-basis="budgetBasis"
        v-model:budget-includes="budgetIncludes" v-model:message-text="messageText" v-model:confirm-changes="confirmChanges"
        @create="create" @send="send" @cancel="cancel" @save-preferences="savePreferences" @add-constraint="addConstraint" />
      <div v-if="pendingIntent" class="pending"><p>上次提交尚未收到确认，可使用原请求标识恢复，避免重复创建旅行。</p><a-button :loading="busy" @click="retryPending">恢复上次提交</a-button></div>
      <a-alert v-if="error" type="error" :message="error" show-icon />
    </div>
    <template v-if="trip">
      <section class="glass-panel panel results-entry">
        <div><h2>规划结果</h2><p>查看每次保存的方案，包括初稿与返工稿。未通过校验的安排也会保留。</p></div>
        <a-button type="primary" @click="router.push(`/trips/${trip.id}/results`)">查看全部规划结果 →</a-button>
      </section>
      <section class="glass-panel panel" aria-live="polite">
        <h2>规划进度 <a-tag :color="statusColor">{{ statusLabel }}</a-tag></h2>
        <p v-if="run">{{ stageLabel }} <a-spin v-if="active" size="small" /></p>
        <p v-if="active && researchNote">{{ researchNote }}</p>
        <p v-if="run?.outcome?.summary">{{ run.outcome.summary }}</p>
        <a-alert v-if="run?.error || run?.status === 'FAILED'" type="warning" :message="run?.error || '本次执行未能完成，请查看执行记录后重试。'" show-icon />
        <p v-if="run?.failure">{{ run.failure.code }} · {{ labels[run.failure.stage] || run.failure.stage }} · 用时 {{ run.failure.elapsed_seconds }} 秒</p>
        <details v-if="run?.research && run.status !== 'COMPLETED'" :open="!run.draft"><summary>查看候选地点与研究记录</summary><p>{{ run.research.summary }}</p>
          <template v-if="run.research.groups"><p v-for="(places, role) in run.research.groups" :key="role">{{ candidateLabels[String(role)] || role }}：{{ candidateListText(places, run.research.group_statuses?.[String(role)] || run.research.candidate_selection?.coverage.find(c => c.category === role)?.status) }}</p></template>
          <p v-else>已保存候选：{{ run.research.places.map(p => p.name).join('、') || '暂无地点' }}</p><p>候选来自已保存的查询资料，尚未完成方案验证。</p>
          <template v-if="run.research.candidate_selection"><p>Research选择理由：{{ run.research.candidate_selection.rationale }}</p>
            <ul><li v-for="coverage in run.research.candidate_selection.coverage" :key="coverage.category">{{ candidateLabels[coverage.category] }}：{{ coverageLabels[coverage.status] }} · {{ coverage.reason }}</li></ul>
            <details><summary>查看每个候选的保留理由</summary><ul><li v-for="choice in run.research.candidate_selection.candidates" :key="choice.place_id">{{ run.research.places.find(p => p.id === choice.place_id)?.name || choice.place_id }}：{{ choice.reason }}</li></ul></details></template>
          <p v-else>Research尚未提交候选取舍与数量评估，以上仅为预筛资料。</p>
          <ul v-if="!run.gap_resolution"><li v-for="fact in run.research.missing_facts" :key="fact">待核实：{{ fact }}</li></ul></details>
        <ul v-if="run?.outcome?.questions?.length"><li v-for="question in run.outcome.questions" :key="question">{{ question }}</li></ul>
        <p v-if="run?.status === 'WAITING_USER'">请在上方表单补齐信息并提交，系统将接续这趟旅行。</p>
        <p v-if="connectionNote">{{ connectionNote }}</p>
        <GapResolutionPanel v-if="run?.gap_resolution" :resolution="run.gap_resolution"
          :summarize-routine="completedSuggestion" :places="evidence.places" :facts="evidence.facts" />
        <details><summary>查看执行记录（{{ businessEvents.length }} 条）</summary><ol><li v-for="event in businessEvents" :key="event.id">{{ eventLabel(event) }}</li></ol></details>
        <details v-if="technicalEvents.length"><summary>模型耗时与保存明细（{{ technicalEvents.length }} 条）</summary><ol><li v-for="event in technicalEvents" :key="event.id">{{ eventLabel(event) }}</li></ol></details>
      </section>
      <section v-if="trip.versions.length" class="glass-panel panel">
        <h2>方案版本</h2><div class="actions"><select v-model.number="selectedVersion" @change="chooseVersion"><option v-for="version in trip.versions" :key="version.version" :value="version.version">版本 {{ version.version }}</option></select>
          <a-button :disabled="selectedVersion <= 1" @click="compare">与前一版本比较</a-button>
          <a-button :disabled="active || selectedVersion === trip.current_version" @click="restoreVersion">以此版本为基础恢复</a-button></div>
        <VersionDiff v-if="comparison" :comparison="comparison" />
      </section>
      <section v-if="shownPlan" class="glass-panel panel">
        <a-button v-if="canSwitchToDraft" @click="viewDraft = !viewDraft">{{ viewDraft ? '查看已验证方案' : '查看本次方案' }}</a-button>
        <h2>{{ shownPlan.title }}
          <a-tag v-if="!showingDraft" color="green">已验证版本 {{ selectedVersion }}</a-tag>
          <a-tag v-else-if="run?.delivery_level === 'VERIFIED'" color="green">已验证方案</a-tag>
          <a-tag v-else-if="run?.delivery_level === 'BLOCKED' && runHasConflict" color="red">存在冲突</a-tag>
          <a-tag v-else-if="run?.delivery_level === 'BLOCKED'" color="orange">关键条件待确认</a-tag>
          <a-tag v-else-if="run?.delivery_level === 'SUGGESTED'" color="orange">建议方案</a-tag>
          <a-tag v-else color="orange">未验证草案</a-tag>
        </h2>
        <template v-if="showingDraft && run?.delivery_level === 'BLOCKED'">
          <a-alert v-if="runHasConflict" type="error" message="发现硬性要求或日程冲突，请查看校验详情并修正。" show-icon />
          <a-alert v-else type="warning" message="部分关键条件尚未确认，请查看校验详情。" show-icon />
        </template>
        <PlanItinerary :plan="shownPlan" :quality="shownQuality" :validations="shownValidations" />
      </section>
      <section v-if="evidence.places.length" class="glass-panel panel"><h2>地点与资料来源</h2>
        <label class="confirmation"><input v-model="showCandidates" type="checkbox" />显示全部研究候选（含未采用地点）</label>
        <p>{{ showCandidates ? '研究候选图层，包含未采用的地点。' : shownPlan ? '当前查看方案采用的地点，编号对应逐日顺序。' : 'Research 当前选择的地点。' }}</p>
        <TripPlacesMap :places="mapPlaces" :order="mapOrder" />
        <details><summary>查看来源与有效期</summary><ul><li v-for="fact in shownFacts" :key="fact.id"><a v-if="fact.source_url?.startsWith('https://')" :href="fact.source_url" target="_blank" rel="noopener noreferrer">{{ fact.field }} · {{ fact.entity_id }}</a><span v-else>{{ fact.field }}</span> · {{ fact.status }} · 有效至 {{ fact.expires_at ? new Date(fact.expires_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '未知' }}</li></ul></details>
      </section>
    </template>
    <section v-if="history.length" id="my-trips" class="glass-panel panel"><h2>我的旅行</h2><ul class="history"><li v-for="item in history" :key="item.trip_id"><router-link :to="`/trips/${item.trip_id}`">{{ item.requirements.destination || '待确认目的地' }} · {{ item.requirements.start_date || '待确认日期' }} · {{ item.current_version ? `v${item.current_version}` : '尚未发布' }}</router-link><router-link class="history-results" :to="`/trips/${item.trip_id}/results`">查看规划结果 →</router-link></li></ul></section>
  </div></main>
</template>

<script setup lang="ts">
import TripPlacesMap from '@/components/TripPlacesMap.vue'
import RequirementsForm from '@/components/RequirementsForm.vue'
import GapResolutionPanel from '@/components/GapResolutionPanel.vue'
import VersionDiff from '@/components/VersionDiff.vue'
import { useTripWorkspace } from '@/composables/useTripWorkspace'
import { candidateListText } from '@/services/gapPresentation'
import PlanItinerary from '@/components/PlanItinerary.vue'
const { router, form, trip, run, history, businessEvents, technicalEvents, candidateLabels,
coverageLabels, busy, error, connectionNote, messageText, preferences, researchNote, viewDraft, evidence, budgetIncludes, completedSuggestion,
showCandidates, budgetAmount, budgetBasis, confirmChanges, selectedVersion, comparison, active, showingDraft, shownPlan,
mapOrder, mapPlaces, shownFacts, labels, statusLabel, stageLabel, statusColor, pendingIntent,
addConstraint, eventLabel, create, savePreferences, send, cancel, compare, restoreVersion, retryPending, chooseVersion, shownQuality, shownValidations, runHasConflict, canSwitchToDraft, capabilities } = useTripWorkspace()
</script>

<style scoped>
.results-entry{display:flex;align-items:center;justify-content:space-between;gap:20px;flex-wrap:wrap}.results-entry h2{margin:0}.results-entry p{margin:6px 0 0;font-size:14px;color:var(--brand-muted)}.history li{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap}.history-results{font-size:14px}
.workspace{display:grid;gap:22px;padding-top:28px;padding-bottom:50px}.panel{padding:28px}.top,.actions,.constraint{display:flex;gap:12px;align-items:center;flex-wrap:wrap}.top{justify-content:space-between}.eyebrow{letter-spacing:.18em;color:#547e74;font-size:12px}.requirements{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:18px;margin:24px 0}label{display:flex;flex-direction:column;gap:8px;color:#38504f;font-size:14px}.wide{grid-column:1/-1}input,select,textarea{font:inherit;border:1px solid #d6e1dc;border-radius:10px;padding:10px;background:#fff;color:#173b37;max-width:100%;box-sizing:border-box}.constraint{margin-bottom:10px}.constraint input{flex:1}.choices{display:flex;gap:14px;flex-wrap:wrap;align-items:center}.choices label{display:flex;flex-direction:row;align-items:center}.pending{padding:12px;background:#fff8e6;border-radius:8px}.confirmation{flex-direction:row;align-items:center}.confirmation input{width:auto}.actions span,small{font-size:12px;color:#687c77}.day{border-top:1px solid #dce5df;margin-top:25px;padding-top:16px}.activity{display:grid;grid-template-columns:120px 1fr;gap:20px;padding:15px 0}.time{color:#4f7b6f;font-variant-numeric:tabular-nums}.activity p{margin:8px 0}.route{font-size:13px;color:#617b75}.history{display:grid;gap:12px}details{margin-top:18px}summary{cursor:pointer}@media(max-width:800px){.requirements{grid-template-columns:repeat(2,minmax(0,1fr))}.panel{padding:18px}.activity{grid-template-columns:1fr;gap:4px}}@media(max-width:480px){.requirements{grid-template-columns:1fr}}
</style>
