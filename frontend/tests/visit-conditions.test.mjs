import { test } from 'node:test'
import assert from 'node:assert/strict'
import { readFile } from 'node:fs/promises'
import ts from 'typescript'

const source = await readFile(new URL('../src/services/visitConditions.ts', import.meta.url), 'utf8')
const javascript = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext } }).outputText
const { visitStatusText } = await import(`data:text/javascript;base64,${Buffer.from(javascript).toString('base64')}`)

test('known reservation requiring user action is not presented as an unknown rule', () => {
  const text = visitStatusText({ visit_conditions: [{ items: [
    { field: 'reservation', status: 'KNOWN' }, { field: 'booking_confirmed', status: 'ACTION_REQUIRED' },
  ] }] })
  assert.match(text, /1 处需完成预约/)
  assert.doesNotMatch(text, /尚未查清/)
})

test('multiple missing fields count as one affected place', () => {
  const text = visitStatusText({ visit_conditions: [{ items: [
    { field: 'reservation', status: 'UNKNOWN' }, { field: 'opening_hours', status: 'UNKNOWN' },
  ] }] })
  assert.match(text, /1 处游览点/)
  assert.doesNotMatch(text, /需完成预约/)
})

test('free entry and open areas do not claim verified bookings', () => {
  const text = visitStatusText({ visit_conditions: [{ entry_kind: 'open_area', items: [] },
    { items: [{ field: 'cost', status: 'KNOWN' }] }] })
  assert.doesNotMatch(text, /需完成预约|已预约|全部通过|尚未查清/)
})
