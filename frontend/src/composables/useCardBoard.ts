import { computed, ref, watch, type ComputedRef, type Ref } from 'vue'
import {
  buildBoardFromPlan,
  buildCardReplanPayload,
  candidateToBoardCard,
  computeBoardDiff,
  type BoardDay,
  type StashedCard,
} from '@/services/cardBoard'
import type { CandidateCard, Plan } from '@/services/tripsV2'
import type { DropIntoDayPayload } from '@/components/ItineraryCardBoard.vue'

export function useCardBoard(
  shownPlan: ComputedRef<Plan | null | undefined>,
  shownArtifactId: ComputedRef<string | null>,
  candidates: Ref<CandidateCard[]>,
) {
  const stagedDays = ref<BoardDay[]>([])
  const stashedCards = ref<StashedCard[]>([])
  const activeDate = ref('')
  const replanNote = ref('')
  const excludeRemoved = ref(false)
  let seq = 0

  function resetBoard() {
    const plan = shownPlan.value
    if (!plan) {
      stagedDays.value = []
      stashedCards.value = []
      activeDate.value = ''
      return
    }
    stagedDays.value = buildBoardFromPlan(plan, candidates.value)
    stashedCards.value = []
    replanNote.value = ''
    excludeRemoved.value = false
    activeDate.value = stagedDays.value[0]?.date || ''
  }

  watch(
    () => [shownArtifactId.value, shownPlan.value?.title, shownPlan.value?.days.length],
    () => {
      resetBoard()
    },
    { immediate: true },
  )

  // Enrich addresses/entry_kind once candidates arrive without clobbering local edits.
  watch(candidates, list => {
    if (!list.length || !stagedDays.value.length) return
    const map = new Map(list.map(item => [item.place_id, item]))
    for (const day of stagedDays.value) {
      for (const card of day.cards) {
        const match = map.get(card.place_id)
        if (!match) continue
        if (!card.address) card.address = match.address
        if (card.entry_kind === 'unknown') card.entry_kind = match.entry_kind
        if (!card.reason) card.reason = match.reason
      }
    }
  })

  const scheduledPlaceIds = computed(
    () => new Set(stagedDays.value.flatMap(day => day.cards.map(card => card.place_id))),
  )

  const boardDiff = computed(() => {
    const plan = shownPlan.value
    if (!plan) {
      return {
        hasChanges: false,
        addedCount: 0,
        removedCount: 0,
        reorderedDates: [],
        lockedCount: 0,
        addedNames: [],
        removedNames: [],
        summaryParts: [],
      }
    }
    return computeBoardDiff(plan, stagedDays.value, stashedCards.value)
  })

  function findDay(date: string) {
    return stagedDays.value.find(day => day.date === date) || stagedDays.value[0]
  }

  function addCandidate(placeId: string, toDate?: string, toIndex?: number) {
    if (scheduledPlaceIds.value.has(placeId)) return
    const candidate = candidates.value.find(item => item.place_id === placeId)
    const day = findDay(toDate || activeDate.value)
    if (!candidate || !day) return
    // If the user previously stashed this same original place, restore it cleanly instead of duplicating.
    const stashedIdx = stashedCards.value.findIndex(item => item.card.place_id === placeId)
    if (stashedIdx >= 0) {
      const [restored] = stashedCards.value.splice(stashedIdx, 1)
      const insertAt = typeof toIndex === 'number' ? Math.max(0, Math.min(toIndex, day.cards.length)) : day.cards.length
      day.cards.splice(insertAt, 0, restored.card)
      activeDate.value = day.date
      return
    }
    const card = candidateToBoardCard(candidate, ++seq)
    const insertAt = typeof toIndex === 'number' ? Math.max(0, Math.min(toIndex, day.cards.length)) : day.cards.length
    day.cards.splice(insertAt, 0, card)
    activeDate.value = day.date
  }

  function stashCard(fromDate: string, cardKey: string) {
    const day = stagedDays.value.find(item => item.date === fromDate)
    if (!day) return
    const idx = day.cards.findIndex(card => card.key === cardKey)
    if (idx < 0) return
    const [removed] = day.cards.splice(idx, 1)
    if (!removed.isAdded) {
      stashedCards.value.unshift({ card: removed, fromDate, fromIndex: idx })
    }
  }

  function restoreStashed(cardKey: string, toDate?: string, toIndex?: number) {
    const idx = stashedCards.value.findIndex(item => item.card.key === cardKey)
    if (idx < 0) return
    const [item] = stashedCards.value.splice(idx, 1)
    const day = findDay(toDate || item.fromDate)
    if (!day) return
    const insertAt =
      typeof toIndex === 'number'
        ? Math.max(0, Math.min(toIndex, day.cards.length))
        : Math.max(0, Math.min(item.fromIndex, day.cards.length))
    day.cards.splice(insertAt, 0, item.card)
    activeDate.value = day.date
  }

  function reorderDay(date: string, oldIndex: number, newIndex: number) {
    const day = stagedDays.value.find(item => item.date === date)
    if (!day || oldIndex === newIndex) return
    if (oldIndex < 0 || oldIndex >= day.cards.length) return
    const [moved] = day.cards.splice(oldIndex, 1)
    const target = Math.max(0, Math.min(newIndex, day.cards.length))
    day.cards.splice(target, 0, moved)
  }

  function moveCard(date: string, cardKey: string, delta: -1 | 1) {
    const day = stagedDays.value.find(item => item.date === date)
    if (!day) return
    const idx = day.cards.findIndex(card => card.key === cardKey)
    if (idx < 0) return
    const next = idx + delta
    if (next < 0 || next >= day.cards.length) return
    reorderDay(date, idx, next)
  }

  function toggleLock(date: string, cardKey: string) {
    const day = stagedDays.value.find(item => item.date === date)
    const card = day?.cards.find(item => item.key === cardKey)
    if (card) card.locked = !card.locked
  }

  function swapAlternative(date: string, cardKey: string) {
    const day = stagedDays.value.find(item => item.date === date)
    if (!day) return
    const idx = day.cards.findIndex(card => card.key === cardKey)
    if (idx < 0) return
    const current = day.cards[idx]
    if (!current.alternative_place_id) return
    const altCandidate = candidates.value.find(c => c.place_id === current.alternative_place_id)
    const replacement = altCandidate
      ? candidateToBoardCard(altCandidate, ++seq)
      : {
          ...current,
          key: `added:${current.alternative_place_id}:${++seq}`,
          activity_id: null,
          place_id: current.alternative_place_id,
          title: current.alternative_name || '备选地点',
          description: current.alternative_reason || '已切换为备选地点，重规划后更新路线与时段。',
          start: null,
          end: null,
          costs: [],
          alternative_place_id: null,
          alternative_name: null,
          alternative_reason: null,
          isAdded: true,
          originDate: null,
          originIndex: null,
        }
    day.cards.splice(idx, 1, replacement)
    if (!current.isAdded) {
      stashedCards.value.unshift({ card: current, fromDate: date, fromIndex: idx })
    }
  }

  function dropIntoDay(payload: DropIntoDayPayload) {
    if (payload.source === 'candidate' && payload.placeId) {
      addCandidate(payload.placeId, payload.toDate, payload.toIndex)
      return
    }
    if (payload.source === 'stash' && payload.cardKey) {
      restoreStashed(payload.cardKey, payload.toDate, payload.toIndex)
      return
    }
    if (payload.source === 'day' && payload.fromDate && payload.cardKey) {
      const fromDay = stagedDays.value.find(d => d.date === payload.fromDate)
      const toDay = stagedDays.value.find(d => d.date === payload.toDate)
      if (!fromDay || !toDay) return
      const idx = fromDay.cards.findIndex(card => card.key === payload.cardKey)
      if (idx < 0) return
      const [moved] = fromDay.cards.splice(idx, 1)
      const insertAt = Math.max(0, Math.min(payload.toIndex, toDay.cards.length))
      toDay.cards.splice(insertAt, 0, moved)
      activeDate.value = toDay.date
    }
  }

  function buildReplanPayload() {
    if (!shownPlan.value) return null
    return buildCardReplanPayload(
      shownPlan.value,
      shownArtifactId.value,
      stagedDays.value,
      stashedCards.value,
      replanNote.value,
      excludeRemoved.value,
    )
  }

  return {
    stagedDays,
    stashedCards,
    activeDate,
    replanNote,
    excludeRemoved,
    scheduledPlaceIds,
    boardDiff,
    resetBoard,
    addCandidate,
    stashCard,
    restoreStashed,
    reorderDay,
    moveCard,
    toggleLock,
    swapAlternative,
    dropIntoDay,
    buildReplanPayload,
  }
}
