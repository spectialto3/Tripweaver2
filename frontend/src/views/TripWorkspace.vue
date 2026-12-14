<template>
  <main class="brand-page">
    <div class="brand-shell workspace-shell">
      <!-- State 1: New Trip Creation Studio -->
      <template v-if="!trip">
        <section class="glass-panel create-hero">
          <div class="hero-sky-banner">
            <div class="hero-cloud hero-cloud--one" aria-hidden="true" />
            <div class="hero-cloud hero-cloud--two" aria-hidden="true" />
            <span class="hero-kicker">TRIPWEAVER 2.0 · 织途智能规划</span>
            <h1>让下一段旅途，有据可依</h1>
            <p class="hero-sub">
              输入城市、日期与偏好，系统实查真实地点与路线，为你生成可自由拖入拖出、随时重规划的卡片式行程。
            </p>
          </div>

          <div class="create-hero__body">
            <a-alert v-if="capabilities?.web_search === false" type="info" message="网页搜索尚未配置 Key，营业时间和费用资料可能不完整。" show-icon />
            <a-alert v-if="capabilities?.official_fact_verification === false" type="info" message="尚未启用事实核验来源，相关未知项会作为建议方案的待核实内容展示。" show-icon />
            <p v-else-if="capabilities?.official_fact_verification" class="capability-note">
              {{ capabilities.auto_government_sources ? '核验来源包含政府网站及配置允许的域名' : '核验来源使用配置允许的域名' }}；仍会逐项检查页面原文、地点和适用日期。
            </p>
            <RequirementsForm
              :form="form"
              :has-trip="false"
              :active="active"
              :busy="busy"
              v-model:preferences="preferences"
              v-model:budget-amount="budgetAmount"
              v-model:budget-basis="budgetBasis"
              v-model:budget-includes="budgetIncludes"
              v-model:message-text="messageText"
              v-model:confirm-changes="confirmChanges"
              @create="create"
              @send="send"
              @cancel="cancel"
              @save-preferences="savePreferences"
              @add-constraint="addConstraint"
            />
            <div v-if="pendingIntent" class="pending-box">
              <span>上次提交尚未收到确认，可使用原请求标识恢复，避免重复创建旅行。</span>
              <a-button size="small" :loading="busy" @click="retryPending">恢复上次提交</a-button>
            </div>
            <a-alert v-if="error" type="error" :message="error" show-icon />
          </div>
        </section>

        <section v-if="history.length" id="my-trips" class="trips-gallery">
          <div class="gallery-head">
            <h2>我的旅行 <span>{{ history.length }}</span></h2>
          </div>
          <div class="trip-cards-grid">
            <article v-for="item in history" :key="item.trip_id" class="trip-card">
              <div class="trip-card__top">
                <strong>{{ item.requirements.destination || '待确认目的地' }}</strong>
                <a-tag :color="item.current_version ? 'blue' : 'default'">
                  {{ item.current_version ? `已验证 v${item.current_version}` : '草案阶段' }}
                </a-tag>
              </div>
              <p class="trip-card__meta">
                {{ item.requirements.start_date || '待定日期' }}
                <template v-if="item.requirements.end_date && item.requirements.end_date !== item.requirements.start_date">
                  至 {{ item.requirements.end_date }}
                </template>
                · {{ item.requirements.travelers || 1 }} 人 · {{ modes[item.requirements.transportation] || item.requirements.transportation }}
              </p>
              <div class="trip-card__actions">
                <router-link :to="`/trips/${item.trip_id}`" class="card-link card-link--primary">打开卡片工作台</router-link>
                <router-link :to="`/trips/${item.trip_id}/results`" class="card-link">全部草案</router-link>
              </div>
            </article>
          </div>
        </section>
      </template>

      <!-- State 2: Active Trip Interactive Sky-Glass Card Studio -->
      <template v-else>
        <header class="glass-panel studio-header">
          <div class="studio-header__info">
            <div class="studio-title-row">
              <h1>{{ shownPlan?.title || `${trip.requirements.destination || '旅行'}规划工作台` }}</h1>
              <a-tag :color="statusColor">{{ statusLabel }}</a-tag>
              <a-tag v-if="shownPlan && !showingDraft" color="green">已验证版本 v{{ selectedVersion }}</a-tag>
              <a-tag v-else-if="customBaseArtifactId" color="blue">基于选定草案编辑</a-tag>
            </div>
            <div class="meta-chips">
              <span class="brand-chip">{{ trip.requirements.destination || '未设目的地' }}</span>
              <span class="brand-chip">
                {{ trip.requirements.start_date }}
                <template v-if="trip.requirements.end_date && trip.requirements.end_date !== trip.requirements.start_date">
                  至 {{ trip.requirements.end_date }}
                </template>
              </span>
              <span class="brand-chip">{{ trip.requirements.travelers }} 人 · {{ modes[trip.requirements.transportation] || trip.requirements.transportation }}</span>
              <span v-if="trip.requirements.budget" class="brand-chip">
                预算 ¥{{ trip.requirements.budget.amount }}{{ trip.requirements.budget.basis === 'per_person' ? '/人' : '' }}
              </span>
              <span v-if="planCost" class="brand-chip">已列费用 {{ planCost }}</span>
              <span v-if="typeof shownQuality?.score === 'number'" class="brand-chip">质量参考 {{ shownQuality.score.toFixed(0) }} 分</span>
            </div>
          </div>

          <div class="studio-header__actions">
            <a-button v-if="canSwitchToDraft" @click="viewDraft = !viewDraft">
              {{ viewDraft ? '查看已验证版本' : '查看最新草案' }}
            </a-button>
            <a-button @click="showRequirementsDrawer = true">编辑需求与约束</a-button>
            <a-button @click="router.push(`/trips/${trip.id}/results`)">历史方案与对比</a-button>
            <a-button v-if="active" danger @click="cancel">取消任务</a-button>
          </div>
        </header>

        <!-- Live Execution / Warning Banners -->
        <section v-if="active || error || run?.error || run?.status === 'WAITING_USER' || (showingDraft && run?.delivery_level === 'BLOCKED')" class="status-stack">
          <div v-if="active" class="live-banner" role="status">
            <a-spin size="small" />
            <div class="live-banner__text">
              <strong>{{ stageLabel || '规划进行中' }}</strong>
              <span v-if="researchNote">{{ researchNote }}</span>
              <span v-else>正在调用专家 Agent 研究与编排，完成后卡片看板将自动更新。</span>
            </div>
            <a-button size="small" @click="activeSideTab = 'progress'">查看实时日志</a-button>
          </div>
          <a-alert v-if="error" type="error" :message="error" show-icon />
          <a-alert v-if="run?.error || run?.status === 'FAILED'" type="warning" :message="run?.error || '本次执行未能完成，请查看右侧进度明细后重试。'" show-icon />
          <a-alert v-if="run?.status === 'WAITING_USER'" type="info" message="需要补充必要旅行信息，请点击右上角「编辑需求与约束」补齐后继续。" show-icon>
            <template #action><a-button size="small" type="primary" @click="showRequirementsDrawer = true">立即补齐</a-button></template>
          </a-alert>
          <a-alert v-if="showingDraft && run?.delivery_level === 'BLOCKED' && runHasConflict" type="error" message="当前方案存在硬性约束或时段冲突；你可以直接拖拽调整卡片后重规划，或展开下方校验详情查看原因。" show-icon />
          <a-alert v-else-if="showingDraft && run?.delivery_level === 'BLOCKED'" type="warning" message="部分关键条件尚未确认，可查看下方校验详情或调整卡片后重规划。" show-icon />
        </section>

        <!-- Published Versions Strip -->
        <section v-if="trip.versions.length" class="glass-panel version-strip">
          <div class="version-strip__controls">
            <strong>正式版本</strong>
            <select v-model.number="selectedVersion" class="version-select" @change="chooseVersion">
              <option v-for="version in trip.versions" :key="version.version" :value="version.version">版本 v{{ version.version }}</option>
            </select>
            <a-button size="small" :disabled="selectedVersion <= 1" @click="compare">与前一版本比较</a-button>
            <a-button size="small" :disabled="active || selectedVersion === trip.current_version" @click="restoreVersion">以此版本恢复</a-button>
          </div>
          <VersionDiff v-if="comparison" :comparison="comparison" />
        </section>

        <!-- Main Studio 2-Column Workspace -->
        <div class="studio-grid">
          <section class="studio-main">
            <template v-if="shownPlan">
              <ItineraryCardBoard
                :days="stagedDays"
                v-model:active-date="activeDate"
                :timezone="shownPlan.requirements.timezone"
                :visit-conditions="shownPlan.visit_conditions"
                :editable="!active"
                :highlighted-place-id="highlightedPlaceId"
                @focus-place="focusPlace"
                @toggle-lock="toggleLock"
                @move-card="moveCard"
                @stash-card="stashCard"
                @swap-alternative="swapAlternative"
                @reorder="reorderDay"
                @drop-into-day="dropIntoDay"
              />

              <ReplanActionBar
                :diff="boardDiff"
                :busy="busy"
                :disabled="active || busy"
                v-model:note="replanNote"
                v-model:exclude-removed="excludeRemoved"
                @reset="resetBoard"
                @submit="submitCardReplan"
              />

              <section v-if="shownQualityNotes.length || shownPlan.missing_facts.length || shownValidations?.length" class="glass-panel diag-panel">
                <details v-if="shownQualityNotes.length">
                  <summary>行程质量建议<span v-if="typeof shownQuality?.score === 'number'"> · {{ shownQuality.score.toFixed(0) }} 分</span></summary>
                  <ul><li v-for="note in shownQualityNotes" :key="note">{{ note }}</li></ul>
                </details>
                <details v-if="shownPlan.missing_facts.length">
                  <summary>方案补充说明（{{ shownPlan.missing_facts.length }}）</summary>
                  <ul><li v-for="fact in shownPlan.missing_facts" :key="fact">{{ fact }}</li></ul>
                </details>
                <details v-if="shownValidations?.length">
                  <summary>独立校验明细（{{ shownValidations.length }} 次校验）</summary>
                  <div v-for="(validation, idx) in shownValidations" :key="idx" class="val-block">
                    <p class="val-title">第 {{ idx + 1 }} 次校验 · {{ verdicts[validation.verdict] || validation.verdict }}</p>
                    <ul>
                      <li v-for="(issue, i) in validation.issues" :key="i">
                        <span :class="{ 'val-fail': issue.verdict === 'FAIL' }">{{ verdicts[issue.verdict] || issue.verdict }}</span>：{{ issue.message }}
                      </li>
                    </ul>
                  </div>
                </details>
              </section>
            </template>

            <section v-else class="glass-panel empty-board">
              <a-spin v-if="active" size="large" />
              <h2>{{ active ? '正在为你编排第一份卡片行程…' : '暂无可展示的行程草案' }}</h2>
              <p v-if="run?.outcome?.summary">{{ run.outcome.summary }}</p>
              <p v-else>{{ active ? '系统正在搜索真实地点、核验路线并组装逐日卡片，请稍候。' : '可在右侧「核验与进度」查看本次执行详情，或点击右上角重新调整需求。' }}</p>
              <ul v-if="run?.outcome?.questions?.length" class="question-list">
                <li v-for="q in run.outcome.questions" :key="q">{{ q }}</li>
              </ul>
            </section>
          </section>

          <!-- Right: Frosted Glass Side Dock -->
          <aside class="glass-panel side-dock">
            <div class="dock-tabs" role="tablist">
              <button
                type="button"
                class="dock-tab"
                :class="{ 'dock-tab--active': activeSideTab === 'pool' }"
                @click="activeSideTab = 'pool'"
              >
                卡片池
                <span class="dock-badge">{{ candidates.length }}</span>
              </button>
              <button
                type="button"
                class="dock-tab"
                :class="{ 'dock-tab--active': activeSideTab === 'map' }"
                @click="activeSideTab = 'map'"
              >
                地图
              </button>
              <button
                type="button"
                class="dock-tab"
                :class="{ 'dock-tab--active': activeSideTab === 'progress' }"
                @click="activeSideTab = 'progress'"
              >
                核验与进度
                <span v-if="active" class="live-dot" aria-hidden="true" />
              </button>
            </div>

            <div class="dock-body">
              <CandidateCardPool
                v-show="activeSideTab === 'pool'"
                :candidates="candidates"
                :stashed="stashedCards"
                :scheduled-place-ids="scheduledPlaceIds"
                :editable="Boolean(shownPlan) && !active"
                :loading="candidatesLoading"
                :highlighted-place-id="highlightedPlaceId"
                @add-candidate="placeId => addCandidate(placeId)"
                @restore-stashed="cardKey => restoreStashed(cardKey)"
                @drop-to-stash="stashCard"
                @focus-place="focusPlace"
              />

              <div v-if="activeSideTab === 'map'" class="map-tab">
                <label class="map-toggle">
                  <input v-model="showCandidates" type="checkbox" />
                  <span>在地图显示全部研究候选（含未采用地点）</span>
                </label>
                <TripPlacesMap
                  :places="mapPlaces"
                  :order="mapOrder"
                  :highlighted-place-id="highlightedPlaceId"
                  @select-place="focusPlace"
                />
                <details v-if="shownFacts.length" class="sources-box">
                  <summary>查看数据来源与有效期（{{ shownFacts.length }} 条）</summary>
                  <ul>
                    <li v-for="fact in shownFacts" :key="fact.id">
                      <a v-if="fact.source_url?.startsWith('https://')" :href="fact.source_url" target="_blank" rel="noopener noreferrer">{{ fact.field }} · {{ fact.entity_id }}</a>
                      <span v-else>{{ fact.field }}</span> · {{ fact.status }} · 有效至 {{ fact.expires_at ? new Date(fact.expires_at).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai' }) : '未知' }}
                    </li>
                  </ul>
                </details>
              </div>

              <div v-show="activeSideTab === 'progress'" class="progress-tab">
                <div v-if="run" class="progress-summary">
                  <p><strong>当前阶段</strong>：{{ stageLabel || '已完成' }}</p>
                  <p v-if="run.outcome?.summary">{{ run.outcome.summary }}</p>
                  <p v-if="run.failure" class="failure-meta">
                    {{ run.failure.code }} · {{ labels[run.failure.stage] || run.failure.stage }} · {{ run.failure.elapsed_seconds }} 秒
                  </p>
                  <p v-if="connectionNote" class="muted-note">{{ connectionNote }}</p>
                </div>

                <GapResolutionPanel
                  v-if="run?.gap_resolution"
                  :resolution="run.gap_resolution"
                  :summarize-routine="completedSuggestion"
                  :places="evidence.places"
                  :facts="evidence.facts"
                />

                <details v-if="run?.research" class="progress-details">
                  <summary>研究候选评估摘要</summary>
                  <p class="detail-p">{{ run.research.summary }}</p>
                  <template v-if="run.research.groups">
                    <p v-for="(places, role) in run.research.groups" :key="role" class="detail-p">
                      {{ candidateLabels[String(role)] || role }}：{{ candidateListText(places, run.research.group_statuses?.[String(role)] || run.research.candidate_selection?.coverage.find(c => c.category === role)?.status) }}
                    </p>
                  </template>
                </details>

                <details class="progress-details" :open="active">
                  <summary>执行记录（{{ businessEvents.length }} 条）</summary>
                  <ol class="event-list">
                    <li v-for="event in businessEvents" :key="event.id">{{ eventLabel(event) }}</li>
                  </ol>
                </details>

                <details v-if="technicalEvents.length" class="progress-details">
                  <summary>模型耗时与保存明细（{{ technicalEvents.length }} 条）</summary>
                  <ol class="event-list">
                    <li v-for="event in technicalEvents" :key="event.id">{{ eventLabel(event) }}</li>
                  </ol>
                </details>
              </div>
            </div>
          </aside>
        </div>

        <a-drawer
          v-model:open="showRequirementsDrawer"
          title="调整旅行需求、约束或发送文字修改"
          :width="720"
          placement="right"
        >
          <RequirementsForm
            :form="form"
            :has-trip="true"
            :active="active"
            :busy="busy"
            v-model:preferences="preferences"
            v-model:budget-amount="budgetAmount"
            v-model:budget-basis="budgetBasis"
            v-model:budget-includes="budgetIncludes"
            v-model:message-text="messageText"
            v-model:confirm-changes="confirmChanges"
            @create="create"
            @send="send"
            @cancel="cancel"
            @save-preferences="savePreferences"
            @add-constraint="addConstraint"
          />
        </a-drawer>
      </template>
    </div>
  </main>
</template>

<script setup lang="ts">
import TripPlacesMap from '@/components/TripPlacesMap.vue'
import RequirementsForm from '@/components/RequirementsForm.vue'
import GapResolutionPanel from '@/components/GapResolutionPanel.vue'
import VersionDiff from '@/components/VersionDiff.vue'
import ItineraryCardBoard from '@/components/ItineraryCardBoard.vue'
import CandidateCardPool from '@/components/CandidateCardPool.vue'
import ReplanActionBar from '@/components/ReplanActionBar.vue'
import { useTripWorkspace } from '@/composables/useTripWorkspace'
import { candidateListText } from '@/services/gapPresentation'

const verdicts: Record<string, string> = { PASS: '通过', FAIL: '未通过', UNKNOWN: '待确认' }

const {
  router, form, trip, run, history, businessEvents, technicalEvents, candidateLabels,
  busy, error, connectionNote, messageText, preferences, researchNote, viewDraft,
  evidence, candidates, candidatesLoading, budgetIncludes, completedSuggestion,
  showCandidates, budgetAmount, budgetBasis, confirmChanges, selectedVersion, comparison,
  active, showingDraft, shownPlan, highlightedPlaceId, activeSideTab,
  showRequirementsDrawer, customBaseArtifactId,
  mapOrder, mapPlaces, shownFacts, planCost, labels, modes, statusLabel, stageLabel,
  statusColor, pendingIntent,
  addConstraint, eventLabel, create, savePreferences, send, submitCardReplan, focusPlace,
  cancel, compare, restoreVersion, retryPending, chooseVersion,
  shownQuality, shownQualityNotes, shownValidations, runHasConflict, canSwitchToDraft, capabilities,
  stagedDays, stashedCards, activeDate, replanNote, excludeRemoved, scheduledPlaceIds, boardDiff,
  resetBoard, addCandidate, stashCard, restoreStashed, reorderDay, moveCard, toggleLock,
  swapAlternative, dropIntoDay,
} = useTripWorkspace()
</script>

<style scoped>
.workspace-shell {
  display: grid;
  gap: 20px;
}

/* State 1: New Trip Sky-Glass Hero */
.create-hero {
  max-width: 1000px;
  width: 100%;
  margin: 6px auto 0;
  overflow: hidden;
  padding: 0;
}

.hero-sky-banner {
  position: relative;
  padding: 32px 36px 28px;
  background:
    radial-gradient(circle at 12% 15%, rgba(255, 255, 255, 0.72), transparent 34%),
    radial-gradient(circle at 88% 22%, rgba(255, 255, 255, 0.28), transparent 26%),
    linear-gradient(135deg, #d7ebff 0%, #8fc4f6 52%, #4a9deb 100%);
  overflow: hidden;
}

.hero-cloud {
  position: absolute;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.34);
  filter: blur(18px);
  pointer-events: none;
}

.hero-cloud--one {
  width: 240px;
  height: 90px;
  right: -30px;
  top: -20px;
}

.hero-cloud--two {
  width: 180px;
  height: 70px;
  right: 180px;
  bottom: -24px;
}

.hero-kicker {
  display: inline-flex;
  align-items: center;
  padding: 5px 14px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.76);
  color: var(--brand-primary-deep);
  font-size: 11.5px;
  font-weight: 800;
  letter-spacing: 0.12em;
}

.hero-sky-banner h1 {
  margin: 14px 0 8px;
  font-size: 30px;
  font-weight: 800;
  color: #103258;
  letter-spacing: -0.025em;
}

.hero-sub {
  margin: 0;
  max-width: 640px;
  font-size: 15px;
  line-height: 1.7;
  color: rgba(16, 50, 88, 0.82);
}

.create-hero__body {
  padding: 26px 36px 32px;
  display: grid;
  gap: 16px;
}

.capability-note {
  margin: 0;
  font-size: 13px;
  color: var(--brand-muted);
}

.pending-box {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-radius: 14px;
  background: rgba(255, 250, 236, 0.92);
  border: 1px solid rgba(253, 224, 138, 0.75);
  font-size: 13.5px;
}

.trips-gallery {
  max-width: 1000px;
  width: 100%;
  margin: 8px auto 0;
  display: grid;
  gap: 14px;
}

.gallery-head h2 {
  margin: 0;
  font-size: 18px;
  font-weight: 800;
  display: flex;
  align-items: center;
  gap: 9px;
}

.gallery-head span {
  font-size: 12px;
  padding: 2px 9px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.82);
  color: var(--brand-primary-deep);
  box-shadow: 0 4px 12px rgba(56, 108, 170, 0.08);
}

.trip-cards-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(290px, 1fr));
  gap: 16px;
}

.trip-card {
  background: rgba(255, 255, 255, 0.86);
  border: 1px solid rgba(255, 255, 255, 0.92);
  border-radius: 22px;
  padding: 18px 20px;
  box-shadow: 0 14px 32px rgba(58, 108, 170, 0.1);
  backdrop-filter: blur(14px);
  display: grid;
  gap: 10px;
  transition: transform 0.18s ease, box-shadow 0.18s ease;
}

.trip-card:hover {
  transform: translateY(-2px);
  box-shadow: 0 18px 38px rgba(48, 98, 162, 0.14);
}

.trip-card__top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
}

.trip-card__top strong {
  font-size: 17px;
  color: var(--brand-text);
}

.trip-card__meta {
  margin: 0;
  font-size: 13.5px;
  color: var(--brand-muted);
}

.trip-card__actions {
  display: flex;
  gap: 8px;
  margin-top: 4px;
}

.card-link {
  font-size: 13px;
  font-weight: 700;
  padding: 6px 14px;
  border-radius: 999px;
  background: rgba(238, 246, 255, 0.9);
  color: var(--brand-text-secondary);
  transition: background 0.15s, color 0.15s;
}

.card-link:hover {
  background: rgba(220, 238, 255, 0.96);
  color: var(--brand-primary-deep);
}

.card-link--primary {
  background: linear-gradient(135deg, #3a95f2, #1e6fd0);
  color: #ffffff;
  box-shadow: 0 6px 16px rgba(34, 114, 211, 0.24);
}

.card-link--primary:hover {
  color: #ffffff;
  background: linear-gradient(135deg, #479ef6, #2478dd);
}

/* State 2: Active Studio Header */
.studio-header {
  padding: 22px 26px;
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 18px;
  flex-wrap: wrap;
}

.studio-header__info {
  display: grid;
  gap: 11px;
  min-width: 0;
  flex: 1;
}

.studio-title-row {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.studio-title-row h1 {
  margin: 0;
  font-size: 22px;
  font-weight: 800;
  line-height: 1.3;
  letter-spacing: -0.02em;
}

.meta-chips {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.studio-header__actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}

.status-stack {
  display: grid;
  gap: 10px;
}

.live-banner {
  display: flex;
  align-items: center;
  gap: 14px;
  padding: 14px 18px;
  border-radius: 20px;
  background: rgba(232, 244, 255, 0.88);
  border: 1px solid rgba(154, 200, 248, 0.72);
  box-shadow: 0 10px 26px rgba(45, 102, 174, 0.1);
  backdrop-filter: blur(14px);
}

.live-banner__text {
  flex: 1;
  display: flex;
  flex-direction: column;
  gap: 2px;
  font-size: 13.5px;
  color: var(--brand-text-secondary);
}

.live-banner__text strong {
  color: var(--brand-primary-deep);
}

.version-strip {
  padding: 14px 20px;
  display: grid;
  gap: 12px;
}

.version-strip__controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 13.5px;
}

.version-select {
  border: 1px solid rgba(186, 213, 241, 0.65);
  border-radius: 999px;
  padding: 5px 14px;
  background: rgba(255, 255, 255, 0.88);
  color: var(--brand-text);
  font-size: 13px;
  font-weight: 600;
}

.studio-grid {
  display: grid;
  grid-template-columns: minmax(0, 1fr) 400px;
  gap: 24px;
  align-items: start;
}

.studio-main {
  min-width: 0;
  display: grid;
  gap: 18px;
}

.diag-panel {
  padding: 18px 22px;
  display: grid;
  gap: 12px;
}

.diag-panel details {
  border-bottom: 1px solid var(--brand-line);
  padding-bottom: 12px;
}

.diag-panel details:last-child {
  border-bottom: none;
  padding-bottom: 0;
}

.diag-panel summary {
  cursor: pointer;
  font-size: 14px;
  font-weight: 700;
  color: var(--brand-text);
}

.diag-panel ul {
  margin: 8px 0 0;
  padding-left: 20px;
  font-size: 13.5px;
  color: var(--brand-text-secondary);
}

.val-block {
  margin-top: 8px;
}

.val-title {
  margin: 0;
  font-size: 13px;
  font-weight: 700;
}

.val-fail {
  color: var(--status-danger);
  font-weight: 700;
}

.empty-board {
  padding: 56px 28px;
  text-align: center;
  display: grid;
  place-items: center;
  gap: 12px;
}

.empty-board h2 {
  margin: 4px 0 0;
  font-size: 20px;
  font-weight: 800;
}

.empty-board p {
  margin: 0;
  max-width: 480px;
  font-size: 14.5px;
  color: var(--brand-muted);
}

.question-list {
  text-align: left;
  margin: 6px 0 0;
  padding-left: 20px;
  font-size: 14px;
}

/* Right Frosted Side Dock */
.side-dock {
  position: sticky;
  top: 84px;
  padding: 16px;
  display: grid;
  gap: 16px;
  max-height: calc(100vh - 104px);
  overflow-y: auto;
}

.dock-tabs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 4px;
  padding: 4px;
  border-radius: 999px;
  background: rgba(232, 242, 254, 0.82);
  border: 1px solid rgba(255, 255, 255, 0.85);
}

.dock-tab {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  gap: 5px;
  height: 34px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--brand-text-secondary);
  font-size: 13px;
  font-weight: 700;
  cursor: pointer;
  transition: background 0.16s, color 0.16s, box-shadow 0.16s;
}

.dock-tab--active {
  background: #ffffff;
  color: var(--brand-primary-deep);
  box-shadow: 0 5px 14px rgba(56, 108, 170, 0.12);
}

.dock-badge {
  font-size: 11px;
  padding: 0 7px;
  border-radius: 999px;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
}

.live-dot {
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--brand-primary);
}

.dock-body {
  min-width: 0;
}

.map-tab,
.progress-tab {
  display: grid;
  gap: 14px;
}

.map-toggle {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-size: 13px;
  color: var(--brand-text-secondary);
  cursor: pointer;
}

.map-toggle input {
  width: auto;
  margin: 0;
}

.sources-box,
.progress-details {
  padding: 12px 14px;
  border-radius: 16px;
  background: rgba(237, 245, 255, 0.7);
  border: 1px solid rgba(255, 255, 255, 0.84);
  font-size: 13px;
}

.sources-box summary,
.progress-details summary {
  cursor: pointer;
  font-weight: 700;
  color: var(--brand-text);
}

.sources-box ul,
.event-list {
  margin: 8px 0 0;
  padding-left: 18px;
  display: grid;
  gap: 5px;
  color: var(--brand-text-secondary);
  overflow-wrap: anywhere;
}

.progress-summary {
  padding: 13px 15px;
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.86);
  box-shadow: 0 6px 18px rgba(56, 108, 170, 0.07);
  font-size: 13.5px;
  display: grid;
  gap: 4px;
}

.progress-summary p {
  margin: 0;
}

.failure-meta {
  color: var(--status-danger);
  font-size: 12.5px;
}

.muted-note {
  color: var(--brand-muted);
  font-size: 12.5px;
}

.detail-p {
  margin: 6px 0 0;
  color: var(--brand-text-secondary);
}

@media (max-width: 1080px) {
  .studio-grid {
    grid-template-columns: 1fr;
  }

  .side-dock {
    position: static;
    max-height: none;
  }
}

@media (max-width: 640px) {
  .hero-sky-banner,
  .create-hero__body {
    padding: 22px 18px;
  }

  .studio-header {
    padding: 18px;
  }
}
</style>
