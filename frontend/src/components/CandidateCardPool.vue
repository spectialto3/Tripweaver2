<template>
  <div class="pool-wrap">
    <!-- Stash Drop Zone -->
    <section class="stash-section">
      <header class="section-head">
        <div>
          <h4>暂存移出区 <span class="count-pill">{{ stashed.length }}</span></h4>
          <p>把行程卡片拖到下方移出，可随时拖回或一键放回</p>
        </div>
      </header>
      <div
        ref="stashEl"
        class="stash-list"
        :class="{ 'stash-list--empty': !stashed.length }"
        data-source="stash"
      >
        <div
          v-for="item in stashed"
          :key="item.card.key"
          class="stash-card"
          :data-card-key="item.card.key"
          :data-place-id="item.card.place_id"
        >
          <span v-if="editable" class="drag-handle" title="拖回行程">⋮⋮</span>
          <div class="stash-info">
            <strong>{{ item.card.title }}</strong>
            <span>原属 {{ item.fromDate.slice(5) }}</span>
          </div>
          <button
            v-if="editable"
            type="button"
            class="mini-btn"
            @click="emit('restore-stashed', item.card.key)"
          >
            放回
          </button>
        </div>
      </div>
      <p v-if="!stashed.length" class="stash-placeholder">
        拖拽左侧行程卡片至此移出
      </p>
    </section>

    <!-- Verified Candidate Pool -->
    <section class="pool-section">
      <header class="section-head">
        <div>
          <h4>真实地点候选池 <span class="count-pill">{{ filteredCandidates.length }}</span></h4>
          <p>均来自本次高德实查，拖入后重规划可直接复用研究</p>
        </div>
      </header>

      <div class="pool-controls">
        <div class="role-tabs">
          <button
            v-for="tab in roleTabs"
            :key="tab.value"
            type="button"
            class="role-tab"
            :class="{ 'role-tab--active': activeRole === tab.value }"
            @click="activeRole = tab.value"
          >
            {{ tab.label }}
          </button>
        </div>
        <input
          v-model="keyword"
          type="search"
          class="pool-search"
          placeholder="搜索候选地点名称或地址…"
        />
        <label class="pool-toggle">
          <input v-model="hideScheduled" type="checkbox" />
          <span>隐藏已在当前卡片看板中的地点</span>
        </label>
      </div>

      <div v-if="loading" class="pool-empty"><a-spin size="small" /> 正在加载候选地点…</div>
      <div
        v-else
        ref="candidateEl"
        class="candidate-list"
        data-source="candidate"
      >
        <article
          v-for="candidate in filteredCandidates"
          :key="candidate.place_id"
          class="cand-card"
          :class="{
            'cand-card--in-plan': scheduledPlaceIds.has(candidate.place_id),
            'cand-card--highlighted': highlightedPlaceId === candidate.place_id,
          }"
          :data-place-id="candidate.place_id"
          @click="emit('focus-place', candidate.place_id)"
        >
          <div class="cand-top">
            <div class="cand-badges">
              <span v-if="editable" class="drag-handle" title="拖入左侧行程" @click.stop>⋮⋮</span>
              <span class="role-chip" :class="`role-chip--${candidate.role}`">{{ roleLabel(candidate.role) }}</span>
              <span class="tier-chip" :class="`tier-chip--${candidate.tier}`">{{ tierLabel(candidate.tier) }}</span>
              <span v-if="candidate.entry_kind === 'open_area'" class="entry-chip">开放空间</span>
              <span v-else-if="candidate.entry_kind === 'controlled_entry'" class="entry-chip entry-chip--ctrl">门票/预约</span>
            </div>
            <button
              v-if="editable"
              type="button"
              class="add-btn"
              :disabled="scheduledPlaceIds.has(candidate.place_id)"
              @click.stop="emit('add-candidate', candidate.place_id)"
            >
              {{ scheduledPlaceIds.has(candidate.place_id) ? '已在行程' : '+ 加入' }}
            </button>
          </div>
          <h5 class="cand-title">{{ candidate.name }}</h5>
          <p v-if="candidate.reason" class="cand-reason">{{ candidate.reason }}</p>
          <p v-else-if="candidate.address" class="cand-reason">{{ candidate.address }}</p>
        </article>
        <p v-if="!filteredCandidates.length" class="pool-empty">
          当前筛选下暂无更多候选地点。
        </p>
      </div>
    </section>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Sortable from 'sortablejs'
import type { CandidateCard } from '@/services/tripsV2'
import type { StashedCard } from '@/services/cardBoard'

const props = withDefaults(
  defineProps<{
    candidates: CandidateCard[]
    stashed: StashedCard[]
    scheduledPlaceIds: Set<string>
    editable?: boolean
    loading?: boolean
    highlightedPlaceId?: string
  }>(),
  {
    editable: true,
    loading: false,
    highlightedPlaceId: '',
  },
)

const emit = defineEmits<{
  'add-candidate': [placeId: string]
  'restore-stashed': [cardKey: string]
  'drop-to-stash': [fromDate: string, cardKey: string]
  'focus-place': [placeId: string]
}>()

const activeRole = ref<'all' | 'activity' | 'meal' | 'hotel'>('all')
const keyword = ref('')
const hideScheduled = ref(true)
const stashEl = ref<HTMLElement | null>(null)
const candidateEl = ref<HTMLElement | null>(null)
let stashSortable: Sortable | null = null
let candidateSortable: Sortable | null = null

const roleTabs = [
  { value: 'all' as const, label: '全部' },
  { value: 'activity' as const, label: '游览' },
  { value: 'meal' as const, label: '餐饮' },
  { value: 'hotel' as const, label: '住宿' },
]

const filteredCandidates = computed(() => {
  const q = keyword.value.trim().toLowerCase()
  return props.candidates.filter(item => {
    if (activeRole.value !== 'all' && item.role !== activeRole.value) return false
    if (hideScheduled.value && props.scheduledPlaceIds.has(item.place_id)) return false
    if (q && !`${item.name} ${item.address} ${item.reason}`.toLowerCase().includes(q)) return false
    return true
  })
})

const roleLabel = (role: string) => ({ activity: '游览', meal: '餐饮', hotel: '住宿' }[role] || role)
const tierLabel = (tier: string) => ({ alternative: '推荐备选', selected: '精选候选', discovered: '已探索' }[tier] || '')

function restoreDom(from: HTMLElement, item: HTMLElement, oldIndex: number | undefined) {
  const idx = typeof oldIndex === 'number' ? oldIndex : from.children.length
  from.insertBefore(item, from.children[idx] || null)
}

function destroy() {
  stashSortable?.destroy()
  candidateSortable?.destroy()
  stashSortable = null
  candidateSortable = null
}

function bind() {
  destroy()
  if (!props.editable) return
  if (stashEl.value) {
    stashSortable = Sortable.create(stashEl.value, {
      group: { name: 'stash-pool', put: ['trip-cards'], pull: true },
      animation: 180,
      sort: false,
      handle: '.drag-handle',
      draggable: '.stash-card',
      ghostClass: 'sortable-ghost',
      onAdd(evt) {
        const cardKey = evt.item.dataset.cardKey || ''
        const fromDate = evt.from.dataset.dayDate || ''
        restoreDom(evt.from, evt.item, evt.oldIndex)
        if (fromDate && cardKey) emit('drop-to-stash', fromDate, cardKey)
      },
    })
  }
  if (candidateEl.value) {
    candidateSortable = Sortable.create(candidateEl.value, {
      group: { name: 'candidate-pool', pull: 'clone', put: false },
      animation: 180,
      sort: false,
      handle: '.drag-handle',
      draggable: '.cand-card',
      ghostClass: 'sortable-ghost',
    })
  }
}

watch(
  () => [props.editable, props.loading, filteredCandidates.value.length],
  async () => {
    await nextTick()
    bind()
  },
  { immediate: true },
)

onBeforeUnmount(destroy)
</script>

<style scoped>
.pool-wrap {
  display: grid;
  gap: 18px;
}

.pool-section {
  display: grid;
  gap: 12px;
}

.section-head h4 {
  margin: 0;
  font-size: 14.5px;
  font-weight: 800;
  display: flex;
  align-items: center;
  gap: 7px;
}

.section-head p {
  margin: 3px 0 0;
  font-size: 12px;
  color: var(--brand-muted);
}

.count-pill {
  font-size: 11px;
  padding: 1px 8px;
  border-radius: 999px;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
}

.stash-section {
  padding: 14px;
  border-radius: 18px;
  background: rgba(235, 245, 255, 0.68);
  border: 1px solid rgba(255, 255, 255, 0.85);
  display: grid;
  gap: 10px;
}

.stash-list {
  display: grid;
  gap: 8px;
  min-height: 46px;
}

.stash-list--empty {
  min-height: 54px;
  border: 1.5px dashed rgba(121, 177, 238, 0.68);
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.74);
}

.stash-placeholder {
  margin: 0;
  font-size: 12px;
  color: var(--brand-muted);
  text-align: center;
}

.stash-card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 9px 12px;
  border-radius: 14px;
  background: rgba(255, 255, 255, 0.94);
  box-shadow: 0 6px 16px rgba(56, 108, 170, 0.08);
}

.stash-info {
  flex: 1;
  min-width: 0;
}

.stash-info strong {
  display: block;
  font-size: 13.5px;
  color: var(--brand-text);
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.stash-info span {
  font-size: 11.5px;
  color: var(--brand-muted);
}

.mini-btn {
  border: none;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
}

.mini-btn:hover {
  background: var(--brand-primary);
  color: #ffffff;
}

.pool-controls {
  display: grid;
  gap: 9px;
}

.role-tabs {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}

.role-tab {
  border: 1px solid rgba(255, 255, 255, 0.85);
  background: rgba(255, 255, 255, 0.72);
  color: var(--brand-text-secondary);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.role-tab:hover {
  background: #ffffff;
}

.role-tab--active {
  background: var(--brand-primary);
  border-color: transparent;
  color: #ffffff;
  box-shadow: 0 5px 12px rgba(34, 114, 211, 0.24);
}

.pool-search {
  width: 100%;
  border: 1px solid rgba(186, 213, 241, 0.55);
  border-radius: 999px;
  padding: 8px 14px;
  font-size: 13px;
  background: rgba(242, 248, 255, 0.88);
  color: var(--brand-text);
  transition: background 0.16s, border-color 0.16s, box-shadow 0.16s;
}

.pool-search:focus {
  outline: none;
  background: #ffffff;
  border-color: rgba(45, 134, 231, 0.65);
  box-shadow: 0 0 0 3px rgba(45, 134, 231, 0.13);
}

.pool-toggle {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  color: var(--brand-muted);
  cursor: pointer;
}

.pool-toggle input {
  width: auto;
  margin: 0;
}

.candidate-list {
  display: grid;
  gap: 10px;
  max-height: 520px;
  overflow-y: auto;
  padding: 2px 3px 6px;
}

.cand-card {
  padding: 12px 14px;
  border-radius: 16px;
  background: rgba(255, 255, 255, 0.92);
  border: 1px solid rgba(255, 255, 255, 0.96);
  box-shadow: 0 8px 20px rgba(56, 106, 168, 0.08);
  transition: transform 0.16s ease, box-shadow 0.16s ease, border-color 0.16s ease;
  cursor: pointer;
}

.cand-card:hover {
  transform: translateY(-1px);
  box-shadow: 0 12px 26px rgba(50, 102, 168, 0.13);
  border-color: rgba(154, 200, 246, 0.7);
}

.cand-card--highlighted {
  border-color: var(--brand-primary);
  box-shadow: 0 0 0 3px rgba(45, 134, 231, 0.16);
}

.cand-card--in-plan {
  opacity: 0.68;
  background: rgba(244, 249, 255, 0.85);
}

.cand-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
  margin-bottom: 6px;
}

.cand-badges {
  display: flex;
  align-items: center;
  gap: 5px;
  flex-wrap: wrap;
}

.drag-handle {
  color: var(--brand-muted);
  font-size: 13px;
  letter-spacing: -1px;
  cursor: grab;
  padding: 0 3px;
  user-select: none;
}

.role-chip,
.tier-chip,
.entry-chip {
  font-size: 11px;
  font-weight: 700;
  padding: 2px 8px;
  border-radius: 999px;
}

.role-chip--activity { background: var(--cat-activity-bg); color: var(--cat-activity); }
.role-chip--meal { background: var(--cat-meal-bg); color: var(--cat-meal); }
.role-chip--hotel { background: var(--cat-hotel-bg); color: var(--cat-hotel); }

.tier-chip--alternative { background: var(--status-warn-bg); color: var(--status-warn); }
.tier-chip--selected { background: rgba(45, 134, 231, 0.12); color: var(--brand-primary-deep); }
.tier-chip--discovered { background: rgba(104, 131, 160, 0.11); color: var(--brand-muted); }

.entry-chip {
  background: var(--status-ok-bg);
  color: var(--status-ok);
}

.entry-chip--ctrl {
  background: var(--status-warn-bg);
  color: var(--status-warn);
}

.add-btn {
  border: none;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
  border-radius: 999px;
  padding: 4px 11px;
  font-size: 12px;
  font-weight: 700;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.15s, color 0.15s;
}

.add-btn:hover:not(:disabled) {
  background: linear-gradient(135deg, #3a95f2, #1e6fd0);
  color: #ffffff;
}

.add-btn:disabled {
  background: rgba(226, 236, 247, 0.72);
  color: var(--brand-muted);
  cursor: default;
}

.cand-title {
  margin: 0;
  font-size: 14px;
  font-weight: 700;
  color: var(--brand-text);
}

.cand-reason {
  margin: 4px 0 0;
  font-size: 12.5px;
  line-height: 1.55;
  color: var(--brand-muted);
  display: -webkit-box;
  -webkit-line-clamp: 2;
  -webkit-box-orient: vertical;
  overflow: hidden;
}

.pool-empty {
  padding: 20px 10px;
  text-align: center;
  font-size: 13px;
  color: var(--brand-muted);
}
</style>
