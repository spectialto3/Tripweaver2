import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/services/cardBoard.ts', import.meta.url), 'utf8')
const javascript = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ESNext } }).outputText
const {
  buildBoardFromPlan,
  candidateToBoardCard,
  matchingRouteLeg,
  computeBoardDiff,
  buildCardReplanPayload,
} = await import(`data:text/javascript;base64,${Buffer.from(javascript).toString('base64')}`)

const samplePlan = {
  title: '杭州一日游',
  requirements: {
    destination: '杭州',
    start_date: '2026-12-12',
    end_date: '2026-12-12',
    travelers: 1,
    rooms: 1,
    budget: null,
    hard_constraints: [],
    preferences: ['自然'],
    transportation: 'transit',
  },
  report_ids: ['r1'],
  missing_facts: [],
  days: [
    {
      date: '2026-12-12',
      activities: [
        { id: 'a1', kind: 'activity', place_id: 'p1', title: '断桥残雪', start: '2026-12-12T08:00:00+08:00', end: '2026-12-12T09:00:00+08:00', description: '湖景', evidence_ids: [], costs: [] },
        { id: 'a2', kind: 'meal', place_id: 'p2', title: '食为鲜', start: '2026-12-12T12:00:00+08:00', end: '2026-12-12T13:00:00+08:00', description: '午餐', evidence_ids: [], costs: [] },
      ],
      routes: [
        { id: 'leg1', from_activity_id: 'a1', to_activity_id: 'a2', mode: 'walking', duration_minutes: 15, distance_meters: 1100 },
      ],
    },
  ],
}

const sampleCandidate = {
  place_id: 'p3',
  name: '雷峰塔',
  address: '西湖南线',
  longitude: 120.148,
  latitude: 30.231,
  category: '风景名胜',
  role: 'activity',
  tier: 'selected',
  entry_kind: 'controlled_entry',
  reason: '登高赏西湖全景',
  alternative_for: [],
  in_current_plan: false,
  fresh: true,
}

test('unchanged board keeps route legs and reports no changes', () => {
  const days = buildBoardFromPlan(samplePlan, [sampleCandidate])
  assert.equal(matchingRouteLeg(days[0], 0)?.id, 'leg1')
  const diff = computeBoardDiff(samplePlan, days, [])
  assert.equal(diff.hasChanges, false)
})

test('dragging a candidate in and stashing a card invalidates broken leg and builds structured card_edits', () => {
  const days = buildBoardFromPlan(samplePlan, [sampleCandidate])
  const removed = days[0].cards.shift()
  const stashed = [{ card: removed, fromDate: '2026-12-12', fromIndex: 0 }]
  days[0].cards.unshift(candidateToBoardCard(sampleCandidate, 1))

  assert.equal(matchingRouteLeg(days[0], 0), null)
  const diff = computeBoardDiff(samplePlan, days, stashed)
  assert.equal(diff.hasChanges, true)
  assert.equal(diff.addedCount, 1)
  assert.equal(diff.removedCount, 1)
  assert.deepEqual(diff.addedNames, ['雷峰塔'])
  assert.deepEqual(diff.removedNames, ['断桥残雪'])

  const payload = buildCardReplanPayload(samplePlan, 'art-1', days, stashed, '下午节奏慢一点', true)
  assert.match(payload.content, /雷峰塔/)
  assert.match(payload.content, /排除「断桥残雪」/)
  assert.match(payload.content, /下午节奏慢一点/)
  assert.equal(payload.card_edits.base_artifact_id, 'art-1')
  assert.deepEqual(payload.card_edits.removed_place_ids, ['p1'])
  assert.equal(payload.card_edits.exclude_removed, true)
  assert.deepEqual(payload.card_edits.days[0].items.map(i => i.place_id), ['p3', 'p2'])
})
