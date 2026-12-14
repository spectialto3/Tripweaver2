<template>
  <div class="card-board">
    <div v-if="days.length > 1" class="day-tabs" role="tablist">
      <button
        type="button"
        class="day-tab"
        :class="{ 'day-tab--active': selectedDate === 'ALL' }"
        @click="selectedDate = 'ALL'"
      >
        全部 {{ days.length }} 天
      </button>
      <button
        v-for="(day, index) in days"
        :key="day.date"
        type="button"
        class="day-tab"
        :class="{ 'day-tab--active': selectedDate === day.date }"
        @click="selectDay(day.date)"
      >
        DAY {{ String(index + 1).padStart(2, '0') }} · {{ day.date.slice(5) }}
        <span class="day-tab-count">{{ day.cards.length }}</span>
      </button>
    </div>

    <div class="board-days">
      <section
        v-for="(day, dayIndex) in visibleDays"
        :key="day.date"
        class="day-shell"
        :class="{ 'day-shell--active': activeDate === day.date }"
        @click="emit('update:activeDate', day.date)"
      >
        <header class="day-header">
          <div class="day-heading">
            <span class="day-badge">DAY {{ String(dayNumber(day.date, dayIndex)).padStart(2, '0') }}</span>
            <h3>{{ day.date }}</h3>
            <span class="day-count">{{ day.cards.length }} 个安排</span>
          </div>
          <span v-if="editable" class="drag-tip">按住左侧手柄可拖拽排序，或与右侧卡片池互拖</span>
        </header>

        <div
          :ref="el => registerList(day.date, el as HTMLElement | null)"
          class="card-list"
          :class="{ 'card-list--empty': !day.cards.length }"
          data-source="day"
          :data-day-date="day.date"
        >
          <div
            v-for="(card, index) in day.cards"
            :key="card.key"
            class="card-slot"
            :data-card-key="card.key"
            :data-place-id="card.place_id"
          >
            <ActivityCard
              :card="card"
              :timezone="timezone"
              :conditions="conditionsFor(card.place_id, day.date)"
              :editable="editable"
              :highlighted="highlightedPlaceId === card.place_id"
              :time-stale="isCardTimeStale(day, card, index)"
              :order-badge="String(index + 1).padStart(2, '0')"
              :can-move-up="index > 0"
              :can-move-down="index < day.cards.length - 1"
              @focus-place="emit('focus-place', $event)"
              @toggle-lock="emit('toggle-lock', day.date, $event)"
              @move="(key, delta) => emit('move-card', day.date, key, delta)"
              @stash="emit('stash-card', day.date, $event)"
              @swap-alternative="emit('swap-alternative', day.date, $event)"
            />
            <RouteConnector
              v-if="index < day.cards.length - 1"
              :leg="matchingRouteLeg(day, index)"
            />
          </div>
        </div>

        <p v-if="!day.cards.length" class="empty-day-hint">
          这一天还没有行程卡片，可以从右侧候选池拖入或点击「+ 加入」。
        </p>
      </section>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, ref, watch } from 'vue'
import Sortable from 'sortablejs'
import ActivityCard from '@/components/ActivityCard.vue'
import RouteConnector from '@/components/RouteConnector.vue'
import { matchingRouteLeg, type BoardCard, type BoardDay } from '@/services/cardBoard'
import type { VisitCondition } from '@/services/tripsV2'

export interface DropIntoDayPayload {
  source: 'day' | 'candidate' | 'stash'
  fromDate?: string
  cardKey?: string
  placeId?: string
  toDate: string
  toIndex: number
}

const props = withDefaults(
  defineProps<{
    days: BoardDay[]
    activeDate: string
    timezone?: string
    visitConditions?: VisitCondition[]
    editable?: boolean
    highlightedPlaceId?: string
  }>(),
  {
    timezone: 'Asia/Shanghai',
    visitConditions: () => [],
    editable: true,
    highlightedPlaceId: '',
  },
)

const emit = defineEmits<{
  'update:activeDate': [date: string]
  'focus-place': [placeId: string]
  'toggle-lock': [date: string, cardKey: string]
  'move-card': [date: string, cardKey: string, delta: -1 | 1]
  'stash-card': [date: string, cardKey: string]
  'swap-alternative': [date: string, cardKey: string]
  reorder: [date: string, oldIndex: number, newIndex: number]
  'drop-into-day': [payload: DropIntoDayPayload]
}>()

const selectedDate = ref<string>('ALL')
const listElements = new Map<string, HTMLElement>()
const sortables = new Map<string, Sortable>()

const visibleDays = computed(() =>
  selectedDate.value === 'ALL'
    ? props.days
    : props.days.filter(day => day.date === selectedDate.value),
)

function dayNumber(date: string, fallbackIndex: number) {
  const idx = props.days.findIndex(day => day.date === date)
  return (idx >= 0 ? idx : fallbackIndex) + 1
}

function selectDay(date: string) {
  selectedDate.value = date
  emit('update:activeDate', date)
}

function conditionsFor(placeId: string, date: string) {
  return (props.visitConditions || []).find(row => row.place_id === placeId && row.date === date)?.items || []
}

function isCardTimeStale(day: BoardDay, card: BoardCard, index: number) {
  if (card.isAdded || !card.start || !card.end) return true
  if (card.originDate !== day.date) return true
  return card.originIndex !== index
}

function restoreDomPosition(from: HTMLElement, item: HTMLElement, oldIndex: number | undefined) {
  const idx = typeof oldIndex === 'number' ? oldIndex : from.children.length
  const reference = from.children[idx] || null
  from.insertBefore(item, reference)
}

function destroySortables() {
  for (const instance of sortables.values()) {
    instance.destroy()
  }
  sortables.clear()
}

function bindSortables() {
  destroySortables()
  if (!props.editable) return
  for (const [date, el] of listElements.entries()) {
    const instance = Sortable.create(el, {
      group: { name: 'trip-cards', pull: true, put: ['trip-cards', 'candidate-pool', 'stash-pool'] },
      animation: 200,
      handle: '.drag-handle',
      draggable: '.card-slot',
      ghostClass: 'sortable-ghost',
      chosenClass: 'sortable-chosen',
      dragClass: 'sortable-drag',
      onUpdate(evt) {
        const oldIdx = evt.oldIndex
        const newIdx = evt.newIndex
        restoreDomPosition(evt.from, evt.item, oldIdx)
        if (typeof oldIdx === 'number' && typeof newIdx === 'number' && oldIdx !== newIdx) {
          emit('reorder', date, oldIdx, newIdx)
        }
      },
      onAdd(evt) {
        const source = (evt.from.dataset.source || 'day') as 'day' | 'candidate' | 'stash'
        const cardKey = evt.item.dataset.cardKey
        const placeId = evt.item.dataset.placeId
        const fromDate = evt.from.dataset.dayDate
        const toIndex = typeof evt.newIndex === 'number' ? evt.newIndex : 0
        if (source === 'candidate') {
          evt.item.remove()
        } else {
          restoreDomPosition(evt.from, evt.item, evt.oldIndex)
        }
        emit('drop-into-day', { source, fromDate, cardKey, placeId, toDate: date, toIndex })
      },
    })
    sortables.set(date, instance)
  }
}

function registerList(date: string, el: HTMLElement | null) {
  if (el) {
    listElements.set(date, el)
  } else {
    listElements.delete(date)
  }
}

watch(
  () => [props.editable, visibleDays.value.map(d => d.date).join(',')],
  async () => {
    await nextTick()
    bindSortables()
  },
  { immediate: true },
)

watch(
  () => props.days.map(d => d.date).join(','),
  () => {
    if (selectedDate.value !== 'ALL' && !props.days.some(d => d.date === selectedDate.value)) {
      selectedDate.value = 'ALL'
    }
  },
)

onBeforeUnmount(destroySortables)
</script>

<style scoped>
.card-board {
  display: grid;
  gap: 18px;
}

.day-tabs {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}

.day-tab {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  padding: 7px 15px;
  border-radius: 999px;
  border: 1px solid rgba(255, 255, 255, 0.82);
  background: rgba(255, 255, 255, 0.72);
  box-shadow: 0 6px 16px rgba(58, 108, 170, 0.08);
  color: var(--brand-text-secondary);
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  backdrop-filter: blur(12px);
  transition: background 0.18s, color 0.18s, box-shadow 0.18s;
}

.day-tab:hover {
  background: #ffffff;
  color: var(--brand-text);
}

.day-tab--active {
  background: linear-gradient(135deg, #3a95f2, #1e6fd0);
  border-color: transparent;
  color: #ffffff;
  box-shadow: 0 10px 22px rgba(34, 114, 211, 0.28);
}

.day-tab-count {
  font-size: 11px;
  padding: 0 7px;
  border-radius: 999px;
  background: rgba(21, 49, 79, 0.08);
}

.day-tab--active .day-tab-count {
  background: rgba(255, 255, 255, 0.24);
}

.board-days {
  display: grid;
  gap: 22px;
}

/* Frosted glass Day Vessel so pure white porcelain cards float gracefully inside */
.day-shell {
  padding: 20px 22px 24px;
  border-radius: 26px;
  background: rgba(255, 255, 255, 0.58);
  border: 1px solid rgba(255, 255, 255, 0.8);
  box-shadow: 0 18px 46px rgba(58, 108, 170, 0.1), inset 0 1px 0 rgba(255, 255, 255, 0.88);
  backdrop-filter: blur(20px) saturate(140%);
  -webkit-backdrop-filter: blur(20px) saturate(140%);
  transition: border-color 0.18s ease;
}

.day-shell--active {
  border-color: rgba(154, 200, 246, 0.72);
}

.day-header {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  margin-bottom: 16px;
  padding-bottom: 13px;
  border-bottom: 1px solid rgba(186, 214, 242, 0.48);
}

.day-heading {
  display: flex;
  align-items: center;
  gap: 11px;
}

.day-badge {
  padding: 4px 12px;
  border-radius: 999px;
  background: linear-gradient(135deg, #439cf5, #2277d8);
  color: #ffffff;
  font-size: 11.5px;
  font-weight: 800;
  letter-spacing: 0.08em;
  box-shadow: 0 6px 14px rgba(34, 119, 216, 0.24);
}

.day-heading h3 {
  margin: 0;
  font-size: 17px;
  font-weight: 800;
  font-variant-numeric: tabular-nums;
}

.day-count {
  padding: 2px 10px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.78);
  color: var(--brand-muted);
  font-size: 12px;
  font-weight: 600;
}

.drag-tip {
  font-size: 12.5px;
  color: var(--brand-muted);
}

.card-list {
  min-height: 48px;
}

.card-list--empty {
  min-height: 92px;
  border: 1.5px dashed rgba(124, 179, 238, 0.7);
  border-radius: 20px;
  background: rgba(240, 248, 255, 0.72);
}

.empty-day-hint {
  margin: 12px 0 0;
  font-size: 13.5px;
  color: var(--brand-muted);
  text-align: center;
}

@media (max-width: 640px) {
  .day-shell {
    padding: 15px 14px 18px;
    border-radius: 22px;
  }
}
</style>
