<template>
  <article
    class="activity-card"
    :class="[
      `activity-card--${card.kind}`,
      {
        'activity-card--editable': editable,
        'activity-card--highlighted': highlighted,
        'activity-card--added': card.isAdded,
        'activity-card--locked': card.locked,
      },
    ]"
    :data-card-key="card.key"
    :data-place-id="card.place_id"
    @click="emit('focus-place', card.place_id)"
  >
    <!-- Left Time & Journey Step Column -->
    <div class="card-rail">
      <div class="rail-top">
        <span
          v-if="editable"
          class="drag-handle"
          title="拖拽排序或拖出移走"
          aria-label="拖拽手柄"
          @click.stop
        >
          <svg width="14" height="14" viewBox="0 0 16 16" fill="currentColor">
            <circle cx="5.5" cy="3.5" r="1.25"/><circle cx="10.5" cy="3.5" r="1.25"/>
            <circle cx="5.5" cy="8" r="1.25"/><circle cx="10.5" cy="8" r="1.25"/>
            <circle cx="5.5" cy="12.5" r="1.25"/><circle cx="10.5" cy="12.5" r="1.25"/>
          </svg>
        </span>
        <span v-if="orderBadge" class="step-dot" :class="`step-dot--${card.kind}`">{{ orderBadge }}</span>
      </div>

      <div v-if="startTime && endTime && !timeStale" class="time-stack">
        <strong class="time-start">{{ startTime }}</strong>
        <span class="time-end">{{ endTime }}</span>
      </div>
      <div v-else-if="editable" class="time-pending-pill">待排时</div>
    </div>

    <!-- Main Porcelain Content Column -->
    <div class="card-body">
      <header class="card-head">
        <div class="card-badges">
          <span class="kind-pill" :class="`kind-pill--${card.kind}`">
            <span class="kind-dot" aria-hidden="true" />
            {{ kindLabel }}
          </span>
          <span v-if="card.isAdded" class="state-chip state-chip--added">新拖入</span>
          <span v-if="card.locked" class="state-chip state-chip--locked">已锁定</span>
        </div>

        <div v-if="editable" class="card-actions" @click.stop>
          <button
            type="button"
            class="icon-btn"
            :class="{ 'icon-btn--active': card.locked }"
            :title="card.locked ? '取消锁定' : '锁定保留此卡片'"
            @click="emit('toggle-lock', card.key)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
              <rect x="5" y="11" width="14" height="10" rx="2.5" stroke="currentColor" stroke-width="1.9"/>
              <path d="M8 11V7a4 4 0 0 1 8 0v4" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/>
            </svg>
          </button>
          <button
            type="button"
            class="icon-btn"
            :disabled="!canMoveUp"
            title="上移一位"
            @click="emit('move', card.key, -1)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M12 19V5M6 11l6-6 6 6" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
          <button
            type="button"
            class="icon-btn"
            :disabled="!canMoveDown"
            title="下移一位"
            @click="emit('move', card.key, 1)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M12 5v14M6 13l6 6 6-6" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"/></svg>
          </button>
          <button
            type="button"
            class="icon-btn icon-btn--danger"
            title="移出行程到暂存区"
            @click="emit('stash', card.key)"
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none"><path d="M18 6L6 18M6 6l12 12" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"/></svg>
          </button>
        </div>
      </header>

      <h4 class="card-title">{{ card.title }}</h4>
      <p v-if="card.description" class="card-desc">{{ card.description }}</p>

      <div v-if="costLabel || conditionItems.length" class="card-meta-row">
        <span v-if="costLabel" class="meta-pill meta-pill--cost">费用 {{ costLabel }}</span>
        <span
          v-for="item in conditionItems"
          :key="item.field"
          class="meta-pill"
          :class="{
            'meta-pill--ok': item.status === 'KNOWN',
            'meta-pill--action': item.status === 'ACTION_REQUIRED',
            'meta-pill--unknown': item.status === 'UNKNOWN',
          }"
        >
          {{ item.status === 'UNKNOWN' ? '待查：' : '' }}{{ item.message }}
          <a
            v-for="url in item.source_urls"
            :key="url"
            :href="url"
            target="_blank"
            rel="noopener noreferrer"
            class="meta-source"
            @click.stop
          >来源</a>
        </span>
      </div>

      <div v-if="card.alternative_place_id" class="alt-banner" @click.stop>
        <span>
          <strong>备选建议</strong> · {{ card.alternative_name || '候选地点' }}
          <template v-if="card.alternative_reason">（{{ card.alternative_reason }}）</template>
        </span>
        <button
          v-if="editable"
          type="button"
          class="alt-swap-btn"
          @click="emit('swap-alternative', card.key)"
        >
          换用此备选
        </button>
      </div>
    </div>
  </article>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { BoardCard } from '@/services/cardBoard'
import type { VisitCondition } from '@/services/tripsV2'
import { listedCostLabel } from '@/services/planPresentation'

const props = withDefaults(
  defineProps<{
    card: BoardCard
    timezone?: string
    conditions?: VisitCondition['items']
    editable?: boolean
    highlighted?: boolean
    timeStale?: boolean
    orderBadge?: string
    canMoveUp?: boolean
    canMoveDown?: boolean
  }>(),
  {
    timezone: 'Asia/Shanghai',
    conditions: () => [],
    editable: false,
    highlighted: false,
    timeStale: false,
    orderBadge: '',
    canMoveUp: false,
    canMoveDown: false,
  },
)

const emit = defineEmits<{
  'focus-place': [placeId: string]
  'toggle-lock': [cardKey: string]
  move: [cardKey: string, delta: -1 | 1]
  stash: [cardKey: string]
  'swap-alternative': [cardKey: string]
}>()

const kindLabels: Record<string, string> = {
  activity: '游览体验',
  meal: '餐饮美食',
  hotel: '住宿休憩',
  transport: '交通接驳',
}
const kindLabel = computed(() => kindLabels[props.card.kind] || '行程安排')
const costLabel = computed(() => listedCostLabel(props.card.costs || []))
const conditionItems = computed(() => props.conditions || [])

const formatTime = (value: string) =>
  new Date(value).toLocaleTimeString('zh-CN', {
    timeZone: props.timezone || 'Asia/Shanghai',
    hour: '2-digit',
    minute: '2-digit',
    hour12: false,
  })

const startTime = computed(() => (props.card.start ? formatTime(props.card.start) : ''))
const endTime = computed(() => (props.card.end ? formatTime(props.card.end) : ''))
</script>

<style scoped>
.activity-card {
  position: relative;
  display: grid;
  grid-template-columns: 92px minmax(0, 1fr);
  gap: 16px;
  padding: 18px 20px;
  border-radius: 20px;
  background: var(--brand-card);
  border: 1px solid rgba(255, 255, 255, 0.96);
  box-shadow: var(--brand-shadow-card);
  transition: transform 0.2s ease, box-shadow 0.2s ease, border-color 0.2s ease, background 0.2s ease;
  cursor: pointer;
}

.activity-card:hover {
  transform: translateY(-2px);
  box-shadow: 0 16px 36px rgba(48, 98, 162, 0.13);
  border-color: rgba(167, 206, 246, 0.72);
}

.activity-card--highlighted {
  border-color: rgba(45, 134, 231, 0.72);
  box-shadow: 0 0 0 4px rgba(45, 134, 231, 0.14), 0 16px 36px rgba(45, 102, 174, 0.15);
}

.activity-card--added {
  background: linear-gradient(135deg, rgba(242, 249, 255, 0.98) 0%, #ffffff 55%);
  border-color: rgba(128, 184, 244, 0.72);
}

.activity-card--locked {
  border-color: rgba(122, 180, 242, 0.65);
}

/* Left Time Rail */
.card-rail {
  display: flex;
  flex-direction: column;
  align-items: flex-start;
  gap: 10px;
  padding-right: 12px;
  border-right: 1px solid rgba(203, 224, 246, 0.55);
}

.rail-top {
  display: flex;
  align-items: center;
  gap: 6px;
}

.drag-handle {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 26px;
  height: 26px;
  margin-left: -4px;
  border-radius: 999px;
  color: var(--brand-muted);
  cursor: grab;
  transition: background 0.15s, color 0.15s;
}

.drag-handle:hover {
  background: rgba(226, 240, 255, 0.9);
  color: var(--brand-primary-deep);
}

.drag-handle:active {
  cursor: grabbing;
}

.step-dot {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  min-width: 26px;
  height: 22px;
  padding: 0 6px;
  border-radius: 999px;
  font-size: 11px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
  background: var(--cat-activity-bg);
  color: var(--cat-activity);
}

.step-dot--meal {
  background: var(--cat-meal-bg);
  color: var(--cat-meal);
}

.step-dot--hotel {
  background: var(--cat-hotel-bg);
  color: var(--cat-hotel);
}

.step-dot--transport {
  background: var(--cat-transport-bg);
  color: var(--cat-transport);
}

.time-stack {
  display: flex;
  flex-direction: column;
  line-height: 1.25;
  font-variant-numeric: tabular-nums;
}

.time-start {
  font-size: 17px;
  font-weight: 800;
  color: var(--brand-text);
  letter-spacing: -0.02em;
}

.time-end {
  margin-top: 3px;
  font-size: 12.5px;
  font-weight: 500;
  color: var(--brand-muted);
}

.time-pending-pill {
  padding: 3px 9px;
  border-radius: 999px;
  background: var(--status-warn-bg);
  color: var(--status-warn);
  font-size: 11.5px;
  font-weight: 700;
}

/* Right Content Body */
.card-body {
  min-width: 0;
  display: grid;
  gap: 8px;
}

.card-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.card-badges {
  display: flex;
  align-items: center;
  gap: 7px;
  flex-wrap: wrap;
}

.kind-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12px;
  font-weight: 700;
  padding: 3px 10px;
  border-radius: 999px;
  background: var(--cat-activity-bg);
  color: var(--cat-activity);
}

.kind-dot {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: currentColor;
}

.kind-pill--meal { background: var(--cat-meal-bg); color: var(--cat-meal); }
.kind-pill--hotel { background: var(--cat-hotel-bg); color: var(--cat-hotel); }
.kind-pill--transport { background: var(--cat-transport-bg); color: var(--cat-transport); }

.state-chip {
  font-size: 11.5px;
  font-weight: 700;
  padding: 2px 9px;
  border-radius: 999px;
}

.state-chip--added {
  background: linear-gradient(135deg, rgba(61, 152, 245, 0.16), rgba(34, 114, 211, 0.1));
  color: var(--brand-primary-deep);
}

.state-chip--locked {
  background: rgba(34, 114, 211, 0.12);
  color: var(--brand-primary-deep);
}

.card-actions {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px;
  border-radius: 999px;
  background: rgba(238, 246, 255, 0.72);
  opacity: 0.78;
  transition: opacity 0.16s ease, background 0.16s ease;
}

.activity-card:hover .card-actions,
.activity-card--highlighted .card-actions {
  opacity: 1;
  background: rgba(232, 243, 255, 0.95);
}

.icon-btn {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 28px;
  height: 28px;
  border: none;
  border-radius: 999px;
  background: transparent;
  color: var(--brand-text-secondary);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.icon-btn:hover:not(:disabled) {
  background: #ffffff;
  color: var(--brand-primary-deep);
  box-shadow: 0 2px 6px rgba(45, 102, 174, 0.12);
}

.icon-btn:disabled {
  opacity: 0.3;
  cursor: not-allowed;
}

.icon-btn--active {
  background: var(--brand-primary);
  color: #ffffff;
}

.icon-btn--active:hover:not(:disabled) {
  background: var(--brand-primary-deep);
  color: #ffffff;
}

.icon-btn--danger:hover:not(:disabled) {
  background: rgba(255, 240, 240, 0.96);
  color: var(--status-danger);
}

.card-title {
  margin: 0;
  font-size: 16.5px;
  font-weight: 700;
  line-height: 1.4;
  color: var(--brand-text);
  letter-spacing: -0.01em;
}

.card-desc {
  margin: 0;
  font-size: 14px;
  line-height: 1.65;
  color: var(--brand-text-secondary);
  white-space: pre-line;
  overflow-wrap: anywhere;
}

.card-meta-row {
  display: flex;
  flex-wrap: wrap;
  gap: 7px;
  margin-top: 2px;
}

.meta-pill {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 12px;
  line-height: 1.45;
  padding: 4px 11px;
  border-radius: 999px;
  background: rgba(238, 246, 255, 0.8);
  color: var(--brand-text-secondary);
}

.meta-pill--cost {
  background: rgba(45, 134, 231, 0.1);
  color: var(--brand-primary-deep);
  font-weight: 700;
}

.meta-pill--ok {
  background: var(--status-ok-bg);
  color: var(--status-ok);
}

.meta-pill--action {
  background: var(--status-warn-bg);
  color: var(--status-warn);
}

.meta-pill--unknown {
  background: rgba(236, 243, 251, 0.85);
  color: var(--brand-muted);
}

.meta-source {
  font-weight: 700;
  text-decoration: underline;
}

.alt-banner {
  margin-top: 2px;
  padding: 9px 13px;
  border-radius: 14px;
  background: rgba(237, 246, 255, 0.72);
  border: 1px dashed rgba(133, 184, 240, 0.65);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  font-size: 12.5px;
  color: var(--brand-text-secondary);
}

.alt-swap-btn {
  border: none;
  background: #ffffff;
  color: var(--brand-primary-deep);
  border-radius: 999px;
  padding: 4px 12px;
  font-size: 12px;
  font-weight: 700;
  box-shadow: 0 3px 10px rgba(45, 102, 174, 0.1);
  cursor: pointer;
  transition: background 0.15s, color 0.15s;
}

.alt-swap-btn:hover {
  background: var(--brand-primary);
  color: #ffffff;
}

@media (max-width: 640px) {
  .activity-card {
    grid-template-columns: 1fr;
    gap: 10px;
    padding: 15px 16px;
  }

  .card-rail {
    flex-direction: row;
    align-items: center;
    justify-content: space-between;
    padding-right: 0;
    padding-bottom: 8px;
    border-right: none;
    border-bottom: 1px solid rgba(203, 224, 246, 0.55);
  }

  .time-stack {
    flex-direction: row;
    align-items: baseline;
    gap: 6px;
  }
}
</style>
