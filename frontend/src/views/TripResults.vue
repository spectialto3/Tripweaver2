<template>
  <main class="brand-page"><div class="brand-shell results-page">
    <header class="page-heading">
      <div><router-link :to="`/trips/${tripId}`" class="back-link">← 返回规划工作台</router-link>
        <p class="eyebrow">YOUR JOURNEY, EVERY DRAFT</p>
        <h1>{{ trip?.requirements.destination || '旅行' }}的规划结果</h1>
        <p class="subtitle">每次保存的方案都在这里，校验结论与行程内容一起保留。</p>
      </div>
      <a-button :loading="refreshing" @click="refresh">刷新结果</a-button>
    </header>
    <a-alert v-if="error" type="warning" :message="error" show-icon />
    <div v-if="active" class="live-note" role="status"><span class="live-dot" />规划仍在进行，新保存的方案会自动出现在这里。<span v-if="!followLatest">当前保留你选中的草案。</span></div>
    <div v-if="loading" class="glass-panel empty"><a-spin /><p>正在读取已保存的规划…</p></div>
    <section v-else-if="!results.length && !error" class="glass-panel empty">
      <span class="empty-mark" aria-hidden="true">↗</span><h2>还没有保存的行程方案</h2>
      <p>{{ active ? 'Research 或 Planning 仍在处理。第一份方案保存后就会展示，无需等待校验通过。' : '这次执行尚未保存完整行程，可以回工作台查看已保存的研究资料和停止原因。' }}</p>
      <p v-if="trip?.latest_run?.outcome?.summary" class="last-summary">{{ trip.latest_run.outcome.summary }}</p>
      <router-link :to="`/trips/${tripId}`">查看规划进度与研究资料 →</router-link>
    </section>
    <div v-if="results.length" class="results-layout">
      <aside class="glass-panel result-list" aria-label="已保存的方案">
        <div class="list-heading"><h2>方案记录 <span>{{ results.length }}</span></h2><button v-if="!followLatest" class="text-button" @click="showLatest">自动选择</button></div>
        <p class="list-note">包括初稿、返工稿和已发布版本</p>
        <ol><li v-for="(result, index) in results" :key="result.artifact_id">
          <button class="result-option" :class="{ selected: selectedId === result.artifact_id }" :aria-current="selectedId === result.artifact_id ? 'true' : undefined" @click="chooseResult(result.artifact_id)">
            <div class="option-top"><span>方案 {{ results.length - index }}</span><span v-if="index === 0" class="latest-label">最新</span><span v-if="result.preferred" class="latest-label">推荐查看</span></div>
            <strong>{{ result.title }}</strong>
            <span class="saved-at">{{ savedAt(result.created_at) }} · {{ result.activity_count }} 个安排</span>
            <div class="option-tags"><a-tag :color="resultStatus(result).color">{{ resultStatus(result).label }}</a-tag><span v-if="result.version !== null" class="version-label">已发布 v{{ result.version }}</span></div>
          </button>
        </li></ol>
      </aside>
      <section class="glass-panel plan-panel" aria-live="polite" :aria-busy="detailLoading">
        <a-alert v-if="detailError" type="warning" :message="detailError" show-icon />
        <template v-if="current?.kind === 'planning_attempt'">
          <div class="plan-heading"><h2>{{ current.title }}</h2><a-tag color="red">草案需修正</a-tag></div>
          <p class="review-note conflict">这次编排存在错误。以下为原始时间安排，仅供查看。</p>
          <ul><li v-for="issue in current.issues" :key="issue.code">{{ issue.message }}</li></ul>
          <section v-for="day in current.preview_days" :key="day.date">
            <h3>{{ day.date }}</h3>
            <ol><li v-for="(activity, index) in day.activities" :key="index">
              {{ localTime(activity.start) }}–{{ localTime(activity.end) }}　{{ activity.title }}
            </li></ol>
          </section>
        </template>
        <template v-else-if="current?.plan">
          <div class="plan-heading">
            <div><p class="eyebrow">保存于 {{ savedAt(current.created_at) }}</p><h2>{{ current.plan.title }}</h2></div>
            <div class="plan-heading__right">
              <a-tag :color="resultStatus(current).color">{{ resultStatus(current).label }}</a-tag>
              <a-button type="primary" size="small" @click="router.push(`/trips/${tripId}?base=${current.artifact_id}`)">在卡片工作台编辑</a-button>
            </div>
          </div>
          <p v-if="current.verdict === 'FAIL'" class="review-note conflict">这份方案已保留，存在需要修正的冲突；可先查看安排，具体问题见下方校验详情。</p>
          <p v-else-if="current.verdict === 'UNKNOWN'" class="review-note pending">{{ visitStatusText(current.plan) }}</p>
          <p v-else-if="!current.verdict && current.version === null" class="review-note">这是已保存的草案，尚未完成校验。</p>
          <PlanItinerary :plan="current.plan" :validations="current.validations" />
          <footer class="plan-footer"><span>继续规划或提出修改需求</span><router-link :to="`/trips/${tripId}`">返回规划工作台 →</router-link></footer>
        </template>
        <div v-else-if="detailLoading" class="empty"><a-spin /><p>正在读取方案内容…</p></div>
        <div v-else-if="detailError" class="empty"><a-button @click="refresh">重新读取</a-button></div>
      </section>
    </div>
  </div></main>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import PlanItinerary from '@/components/PlanItinerary.vue'
import { useTripResults } from '@/composables/useTripResults'
import { resultStatus } from '@/services/planResults'
import { visitStatusText } from '@/services/visitConditions'

const clock = new Intl.DateTimeFormat('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
function localTime(value: string) {
  return /(?:Z|[+-]\d\d:\d\d)$/i.test(value) ? clock.format(new Date(value)) : value.slice(11, 16)
}

const route = useRoute()
const router = useRouter()
const tripId = computed(() => String(route.params.tripId))
const { trip, results, selectedId, current, followLatest, loading, refreshing, detailLoading, error, detailError, active, refresh, chooseResult, showLatest } = useTripResults()
const savedAt = (value: string) => new Date(value).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false })
</script>

<style scoped>
.results-page {
  max-width:1200px;
  padding-top:16px;
  padding-bottom:50px;
}

.page-heading {
  display:flex;
  justify-content:space-between;
  align-items:center;
  gap:20px;
  margin-bottom:24px;
}

.back-link {
  font-size:14px;
  color:var(--brand-muted);
}

.eyebrow {
  font-size:11px;
  letter-spacing:.13em;
  color:var(--brand-muted);
  margin:24px 0 8px;
}

.page-heading h1 {
  font-size:32px;
  letter-spacing:-.03em;
  margin:0;
}

.subtitle {
  font-size:15px;
  color:var(--brand-muted);
  margin:8px 0;
}

.results-layout {
  display:grid;
  grid-template-columns:290px minmax(0,1fr);
  gap:24px;
  align-items:start;
}

.result-list {
  padding:22px 12px;
  position:sticky;
  top:110px;
  max-height:calc(100vh - 140px);
  overflow-y:auto;
}

.list-heading {
  display:flex;
  align-items:center;
  justify-content:space-between;
  gap:8px;
  padding:0 10px;
}

.list-heading h2 {
  font-size:16px;
  margin:0;
}

.list-heading h2 span {
  font-size:12px;
  font-weight:400;
  margin-left:5px;
  color:var(--brand-muted);
}

.list-note {
  font-size:12px;
  color:var(--brand-muted);
  margin:7px 10px 18px;
}

.result-list ol {
  list-style:none;
  padding:0;
  margin:0;
  display:grid;
  gap:8px;
}

.result-option {
  display:block;
  width:100%;
  text-align:left;
  padding:16px;
  border:1px solid transparent;
  border-radius:16px;
  background:transparent;
  cursor:pointer;
  color:var(--brand-text);
  transition:background .18s,border-color .18s;
}

.result-option:hover {
  background:#edf5fd;
}

.result-option.selected {
  border-color:#a7c9ed;
  background:#edf5fd;
}

.result-option:focus-visible,.text-button:focus-visible {
  outline:2px solid var(--brand-primary);
  outline-offset:3px;
}

.option-top {
  display:flex;
  justify-content:space-between;
  align-items:center;
  font-size:12px;
  color:var(--brand-muted);
}

.latest-label {
  font-size:10px;
  color:var(--brand-primary-deep);
  background:#dcecff;
  border-radius:4px;
  padding:0 5px;
}

.result-option strong {
  display:block;
  font-size:15px;
  line-height:1.5;
  margin-top:7px;
  overflow-wrap:anywhere;
}

.saved-at {
  display:block;
  color:var(--brand-muted);
  font-size:11px;
  margin:7px 0 12px;
}

.option-tags {
  display:flex;
  flex-wrap:wrap;
  gap:4px;
  align-items:center;
}

.option-tags :deep(.ant-tag) {
  font-size:11px;
  margin:0;
}

.version-label {
  font-size:11px;
  color:var(--brand-muted);
}

.plan-panel {
  padding:30px 34px;
  min-width:0;
}

.plan-heading {
  display:flex;
  align-items:start;
  justify-content:space-between;
  gap:16px;
  flex-wrap:wrap;
  margin-bottom:20px;
}

.plan-heading__right {
  display:flex;
  align-items:center;
  gap:10px;
  flex-wrap:wrap;
}

.plan-heading .eyebrow {
  margin-top:0;
}

.plan-heading h2 {
  font-size:25px;
  line-height:1.45;
  margin:0;
}

.plan-heading :deep(.ant-tag) {
  flex-shrink:0;
  margin-top:4px;
}

.review-note {
  font-size:13px;
  padding:12px 15px;
  border-radius:12px;
  background:#eaf2fb;
  color:#4e6b8b;
  margin:0 0 20px;
}

.review-note.conflict {
  background:#fff0ed;
  color:#9b4b3e;
}

.review-note.pending {
  background:#fff6e5;
  color:#8e6a31;
}

.plan-footer {
  display:flex;
  justify-content:space-between;
  flex-wrap:wrap;
  gap:8px;
  border-top:1px solid var(--brand-line);
  margin-top:28px;
  padding-top:20px;
  font-size:13px;
  color:var(--brand-muted);
}

.text-button {
  border:0;
  background:none;
  cursor:pointer;
  font-size:12px;
  padding:0;
  color:var(--brand-primary-deep);
}

.live-note {
  display:flex;
  align-items:center;
  flex-wrap:wrap;
  gap:8px;
  font-size:13px;
  color:var(--brand-muted);
  padding:0 4px 18px;
}

.live-dot {
  width:7px;
  height:7px;
  border-radius:50%;
  background:#449875;
  box-shadow:0 0 0 4px #d9efe6;
}

.empty {
  text-align:center;
  padding:48px 25px;
  font-size:14px;
  color:var(--brand-muted);
  margin-top:16px;
}

.empty h2 {
  font-size:22px;
  color:var(--brand-text);
}

.empty-mark {
  font-size:34px;
  color:var(--brand-primary);
}

.empty p {
  max-width:580px;
  margin:14px auto;
}

.last-summary {
  font-size:13px;
}

.results-page>:deep(.ant-alert) {
  margin-bottom:20px;
}

@media(max-width:800px) {
  .results-layout {
    grid-template-columns:1fr;
  }
  .result-list {
    position:static;
    max-height:none;
  }
  .result-list ol {
    display:flex;
    overflow-x:auto;
    padding-bottom:8px;
  }
  .result-list li {
    flex:0 0 220px;
  }
  .plan-panel {
    padding:24px;
  }
  .page-heading h1 {
    font-size:26px;
  }
}

@media(max-width:480px) {
  .plan-panel {
    padding:20px 16px;
  }
  .page-heading {
    align-items:flex-start;
  }
  .page-heading h1 {
    font-size:23px;
  }
  .plan-heading {
    display:block;
  }
  .plan-heading h2 {
    font-size:22px;
  }
  .plan-heading :deep(.ant-tag) {
    margin-top:12px;
  }
  .subtitle {
    font-size:13px;
  }
}
</style>
