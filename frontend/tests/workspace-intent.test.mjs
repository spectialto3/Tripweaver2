import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/services/workspaceIntent.ts', import.meta.url), 'utf8')
const javascript = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
const { createIntentStore, budgetWithAmount } = await import(`data:text/javascript;base64,${Buffer.from(javascript).toString('base64')}`)
function memoryStorage() {
  const data = new Map()
  return { getItem: key => data.get(key) ?? null, setItem: (key, value) => data.set(key, value), removeItem: key => data.delete(key) }
}

test('server committed but response lost: reload and retry reuse original request', async () => {
  const storage = memoryStorage(), serverRecords = new Map(), identifiers = []
  let calls = 0
  const send = async (path, body) => {
    calls++; identifiers.push(body.request_id)
    if (!serverRecords.has(body.request_id)) serverRecords.set(body.request_id, { trip_id: 'one-trip' })
    if (calls === 1) throw new Error('response lost')
    return serverRecords.get(body.request_id)
  }
  const body = { requirements: { destination: '杭州', budget: null }, message: '只安排午餐' }
  const first = createIntentStore(storage, 'user-a', () => 'original-id')
  await assert.rejects(first.execute('/trips', body, send))
  const reloaded = createIntentStore(storage, 'user-a', () => 'new-id')
  assert.equal(reloaded.pending().request_id, 'original-id')
  assert.deepEqual(await reloaded.execute('/trips', body, send), { trip_id: 'one-trip' })
  assert.deepEqual(identifiers, ['original-id', 'original-id'])
  assert.equal(serverRecords.size, 1)
  assert.equal(reloaded.pending(), null)
})

test('changed user intent receives a new identity and accounts do not share pending requests', async () => {
  const storage = memoryStorage(); let n = 0
  const first = createIntentStore(storage, 'user-a', () => `id-${++n}`)
  await assert.rejects(first.execute('/trips', { message: '杭州' }, async () => { throw new Error('offline') }))
  assert.equal(createIntentStore(storage, 'user-b', () => 'b').pending(), null)
  let actual
  await first.execute('/trips', { message: '苏州' }, async (_path, body) => { actual = body.request_id; return {} })
  assert.equal(actual, 'id-2')
})

test('editing amount preserves explicit budget categories and currency without mutating source', () => {
  const original = { amount: 100, basis: 'total', currency: 'CNY', includes: ['transport'] }
  const changed = budgetWithAmount(original, 200, 'per_person', original.includes)
  assert.deepEqual(changed, { amount: 200, basis: 'per_person', currency: 'CNY', includes: ['transport'] })
  changed.includes.push('meal')
  assert.deepEqual(original.includes, ['transport'])
  assert.equal(original.amount, 100)
  assert.equal(budgetWithAmount(original, '', 'total', original.includes), null)
})

test('late response cannot remove a newer pending operation', async () => {
  const storage = memoryStorage(); let n = 0, resolveOld
  const store = createIntentStore(storage, 'user-a', () => `id-${++n}`)
  const old = store.execute('/trips', { message: 'old' }, () => new Promise(resolve => { resolveOld = resolve }))
  await assert.rejects(store.execute('/trips', { message: 'new' }, async () => { throw new Error('offline') }))
  resolveOld({ trip_id: 'old-trip' }); await old
  assert.equal(store.pending().request_id, 'id-2')
})

test('reference unknowns stay separate from critical gaps and resolved evidence', async () => {
  const gapSource = await readFile(new URL('../src/services/gapPresentation.ts', import.meta.url), 'utf8')
  const output = ts.transpileModule(gapSource, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  const { gapGroups } = await import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
  const resolved = { id: 'resolved', critical: true, field: 'opening_hours', resolved_by: ['fact-1'] }
  const hard = { id: 'hard', critical: true, field: 'cost', resolved_by: [] }
  const reference = { id: 'weather', critical: false, field: 'weather', resolved_by: [] }
  const resolution = { all_gaps: [resolved, hard, reference], resolved: [resolved], unresolved: [hard, reference], irrelevant: [] }
  const groups = gapGroups(resolution)
  assert.deepEqual(groups.resolved.map(g => g.id), ['resolved'])
  assert.deepEqual(groups.critical.map(g => g.id), ['hard'])
  assert.deepEqual(groups.reference.map(g => g.id), ['weather'])
  assert.equal(resolution.unresolved.length, 2)
  assert.deepEqual(groups.resolved[0].resolved_by, ['fact-1'])
})

test('suggested itinerary summarizes routine gaps by field and keeps other needs separate', async () => {
  const gapSource = await readFile(new URL('../src/services/gapPresentation.ts', import.meta.url), 'utf8')
  const output = ts.transpileModule(gapSource, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  const { gapGroups, routineGapReminder } = await import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
  const gaps = [
    { id: 'hours-1', field: 'opening_hours', critical: true },
    { id: 'hours-2', field: 'opening_hours', critical: true },
    { id: 'reservation', field: 'reservation', critical: true },
    { id: 'price', field: 'cost', critical: false },
    { id: 'budget', field: 'cost', critical: true },
    { id: 'channel', field: 'reservation_channel', critical: true },
  ]
  const resolution = { all_gaps: gaps, resolved: [], unresolved: gaps, irrelevant: [] }
  const suggested = gapGroups(resolution, true)
  assert.equal(suggested.routine.length, 4)
  assert.equal(routineGapReminder(suggested.routine), '出发前可确认营业时间、预约规则、费用。')
  assert.deepEqual(suggested.critical.map(g => g.id), ['budget', 'channel'])
  const blocked = gapGroups(resolution)
  assert.equal(routineGapReminder(blocked.routine), '')
  assert.equal(blocked.critical.length, 5)
})

test('unneeded categories display not needed and same-day time is only flagged', async () => {
  const gapSource = await readFile(new URL('../src/services/gapPresentation.ts', import.meta.url), 'utf8')
  const output = ts.transpileModule(gapSource, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  const { candidateListText, hasPastSameDayStart } = await import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
  assert.equal(candidateListText([], 'NOT_NEEDED'), '不需要')
  assert.equal(candidateListText([{ name: '候选酒店' }], 'NOT_NEEDED'), '不需要')
  assert.equal(candidateListText([], 'NEEDS_MORE'), '待补充')
  assert.equal(candidateListText([{ name: '西湖' }], 'ENOUGH'), '西湖')
  const form = { start_date: '2026-11-17', daily_start: '09:00', timezone: 'Asia/Shanghai' }
  assert.equal(hasPastSameDayStart(form, new Date('2026-11-17T02:38:00Z')), true)
  assert.equal(hasPastSameDayStart(form, new Date('2026-11-17T01:00:00Z')), false)
  assert.equal(hasPastSameDayStart(form, new Date('2026-11-16T02:38:00Z')), false)
  assert.equal(form.daily_start, '09:00')
})

test('missing prices and unverified plans do not look like zero-cost plans and confirmed conflicts', async () => {
  const presentation = await readFile(new URL('../src/services/planPresentation.ts', import.meta.url), 'utf8')
  const output = ts.transpileModule(presentation, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  const { listedCostLabel, hasCurrentPlanConflict } = await import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
  assert.equal(listedCostLabel([]), null)
  assert.equal(listedCostLabel([{ lower: 0, upper: 0, quantity: 1 }]), '0 元')
  assert.equal(listedCostLabel([{ lower: 12.5, upper: 16.25, quantity: 2 }]), '25–32.5 元')
  assert.equal(hasCurrentPlanConflict([{ verdict: 'FAIL' }, { verdict: 'UNKNOWN' }]), false)
  assert.equal(hasCurrentPlanConflict([{ verdict: 'UNKNOWN' }, { verdict: 'FAIL' }]), true)
})

test('saved results remain visible regardless of verdict and retain an explicitly selected draft', async () => {
  const source = await readFile(new URL('../src/services/planResults.ts', import.meta.url), 'utf8')
  const output = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText
  const { resultStatus, selectResult } = await import(`data:text/javascript;base64,${Buffer.from(output).toString('base64')}`)
  const drafts = [
    { artifact_id: 'new-failed', verdict: 'FAIL', version: null },
    { artifact_id: 'old-unknown', verdict: 'UNKNOWN', version: null },
    { artifact_id: 'old-published', verdict: 'PASS', version: 1 },
  ]
  assert.equal(selectResult(drafts, '', true), 'new-failed')
  assert.equal(selectResult(drafts, 'old-unknown', false), 'old-unknown')
  assert.equal(selectResult(drafts, 'old-published', false), 'old-published')
  assert.equal(selectResult(drafts, 'old-published', true), 'new-failed')
  assert.equal(selectResult(drafts, 'deleted', false), 'new-failed')
  assert.equal(selectResult([], 'deleted', false), '')
  const rework = { ...drafts[0], kind: 'planning_attempt', run_id: 'same' }
  const best = { ...drafts[1], preferred: true, run_id: 'same' }
  assert.equal(selectResult([rework, best], '', true), best.artifact_id)
  assert.equal(selectResult([rework, best], rework.artifact_id, false), rework.artifact_id)
  assert.equal(selectResult([{ ...rework, run_id: 'next' }, best], '', true), rework.artifact_id)
  assert.equal(resultStatus(rework).label, '草案需修正')
  assert.equal(resultStatus(drafts[0]).label, '校验未通过')
  assert.equal(resultStatus(drafts[1]).label, '有待确认项')
  assert.equal(resultStatus({ verdict: null, version: null }).label, '尚未校验')
})
