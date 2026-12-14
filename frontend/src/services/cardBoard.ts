import type {
  Activity,
  CandidateCard,
  CardBoardEdits,
  Cost,
  Plan,
  RouteLeg,
} from './tripsV2'

export interface BoardCard {
  key: string
  activity_id: string | null
  place_id: string
  kind: 'activity' | 'meal' | 'hotel' | 'transport'
  title: string
  description: string
  start: string | null
  end: string | null
  costs: Cost[]
  alternative_place_id: string | null
  alternative_name: string | null
  alternative_reason: string | null
  locked: boolean
  isAdded: boolean
  originDate: string | null
  originIndex: number | null
  address: string
  entry_kind: 'controlled_entry' | 'open_area' | 'unknown'
  reason: string
}

export interface BoardDay {
  date: string
  cards: BoardCard[]
  routes: RouteLeg[]
}

export interface StashedCard {
  card: BoardCard
  fromDate: string
  fromIndex: number
}

export interface BoardDiffSummary {
  hasChanges: boolean
  addedCount: number
  removedCount: number
  reorderedDates: string[]
  lockedCount: number
  addedNames: string[]
  removedNames: string[]
  summaryParts: string[]
}

const VALID_KINDS = new Set(['activity', 'meal', 'hotel', 'transport'])

function normalizeKind(kind: string): 'activity' | 'meal' | 'hotel' | 'transport' {
  return VALID_KINDS.has(kind) ? (kind as 'activity' | 'meal' | 'hotel' | 'transport') : 'activity'
}

export function activityToBoardCard(
  activity: Activity,
  date: string,
  index: number,
  candidateMap: Map<string, CandidateCard>,
): BoardCard {
  const candidate = candidateMap.get(activity.place_id)
  return {
    key: activity.id,
    activity_id: activity.id,
    place_id: activity.place_id,
    kind: normalizeKind(activity.kind),
    title: activity.title,
    description: activity.description || '',
    start: activity.start,
    end: activity.end,
    costs: activity.costs || [],
    alternative_place_id: activity.alternative_place_id ?? null,
    alternative_name: activity.alternative_name ?? null,
    alternative_reason: activity.alternative_reason ?? null,
    locked: false,
    isAdded: false,
    originDate: date,
    originIndex: index,
    address: candidate?.address || '',
    entry_kind: candidate?.entry_kind || 'unknown',
    reason: candidate?.reason || '',
  }
}

export function candidateToBoardCard(candidate: CandidateCard, seq: number): BoardCard {
  return {
    key: `added:${candidate.place_id}:${seq}`,
    activity_id: null,
    place_id: candidate.place_id,
    kind: candidate.role,
    title: candidate.name,
    description: candidate.reason || candidate.address || '从候选池加入行程，重规划后自动排程与核验路线。',
    start: null,
    end: null,
    costs: [],
    alternative_place_id: null,
    alternative_name: null,
    alternative_reason: null,
    locked: false,
    isAdded: true,
    originDate: null,
    originIndex: null,
    address: candidate.address || '',
    entry_kind: candidate.entry_kind || 'unknown',
    reason: candidate.reason || '',
  }
}

export function buildBoardFromPlan(plan: Plan, candidates: CandidateCard[] = []): BoardDay[] {
  const candidateMap = new Map(candidates.map(item => [item.place_id, item]))
  return plan.days.map(day => ({
    date: day.date,
    cards: day.activities.map((activity, index) => activityToBoardCard(activity, day.date, index, candidateMap)),
    routes: day.routes || [],
  }))
}

export function matchingRouteLeg(day: BoardDay, index: number): RouteLeg | null {
  const left = day.cards[index]
  const right = day.cards[index + 1]
  if (!left || !right || !left.activity_id || !right.activity_id) return null
  if (left.originDate !== day.date || right.originDate !== day.date) return null
  return day.routes.find(
    leg => leg.from_activity_id === left.activity_id && leg.to_activity_id === right.activity_id,
  ) || null
}

export function computeBoardDiff(
  plan: Plan,
  days: BoardDay[],
  stashed: StashedCard[],
): BoardDiffSummary {
  const baseByDate = new Map(
    plan.days.map(day => [day.date, day.activities.map(a => `${a.id}:${a.place_id}`)]),
  )
  const basePlaceIds = new Set(plan.days.flatMap(day => day.activities.map(a => a.place_id)))
  const currentPlaceIds = new Set(days.flatMap(day => day.cards.map(c => c.place_id)))

  const addedCards = days.flatMap(day => day.cards.filter(card => card.isAdded))
  const removedCards = stashed.filter(
    item => !item.card.isAdded && !currentPlaceIds.has(item.card.place_id),
  )
  const lockedCount = days.reduce((sum, day) => sum + day.cards.filter(c => c.locked).length, 0)

  const reorderedDates: string[] = []
  for (const day of days) {
    const original = baseByDate.get(day.date) || []
    const current = day.cards.map(card => `${card.activity_id || 'new'}:${card.place_id}`)
    const changed =
      original.length !== current.length || original.some((token, idx) => token !== current[idx])
    if (changed) reorderedDates.push(day.date)
  }

  const addedNames = [...new Set(addedCards.map(c => c.title))]
  const removedNames = [...new Set(
    removedCards
      .filter(item => basePlaceIds.has(item.card.place_id))
      .map(item => item.card.title),
  )]

  const summaryParts: string[] = []
  if (addedNames.length) summaryParts.push(`拖入 ${addedNames.length} 个`)
  if (removedNames.length) summaryParts.push(`移出 ${removedNames.length} 个`)
  if (reorderedDates.length && !addedNames.length && !removedNames.length) {
    summaryParts.push(`调整 ${reorderedDates.length} 天顺序`)
  }
  if (lockedCount) summaryParts.push(`锁定 ${lockedCount} 项`)

  const hasChanges =
    addedCards.length > 0 ||
    removedNames.length > 0 ||
    reorderedDates.length > 0 ||
    lockedCount > 0

  return {
    hasChanges,
    addedCount: addedNames.length,
    removedCount: removedNames.length,
    reorderedDates,
    lockedCount,
    addedNames,
    removedNames,
    summaryParts,
  }
}

export function buildCardReplanPayload(
  plan: Plan,
  baseArtifactId: string | null,
  days: BoardDay[],
  stashed: StashedCard[],
  userNote = '',
  excludeRemoved = false,
): { content: string; card_edits: CardBoardEdits } {
  const diff = computeBoardDiff(plan, days, stashed)
  const currentPlaceIds = new Set(days.flatMap(day => day.cards.map(c => c.place_id)))
  const removedIds = [...new Set(
    stashed
      .filter(item => !item.card.isAdded && !currentPlaceIds.has(item.card.place_id))
      .map(item => item.card.place_id),
  )]

  const card_edits: CardBoardEdits = {
    base_artifact_id: baseArtifactId,
    days: days.map(day => ({
      date: day.date,
      items: day.cards.map(card => ({
        activity_id: card.activity_id,
        place_id: card.place_id,
        kind: card.kind,
        title: card.title,
        locked: card.locked,
      })),
    })),
    removed_place_ids: removedIds,
    exclude_removed: excludeRemoved,
  }

  const parts: string[] = ['请根据我在卡片看板中调整后的行程重新规划路线与时段：']
  if (diff.addedNames.length) parts.push(`加入「${diff.addedNames.join('、')}」`)
  if (diff.removedNames.length) {
    parts.push(`${excludeRemoved ? '排除' : '移出'}「${diff.removedNames.join('、')}」`)
  }
  if (diff.reorderedDates.length) {
    parts.push(`按调整后的顺序重排 ${diff.reorderedDates.join('、')}`)
  }
  const trimmedNote = userNote.trim()
  if (trimmedNote) parts.push(`补充要求：${trimmedNote}`)

  return {
    content: parts.join('；'),
    card_edits,
  }
}
