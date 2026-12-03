import type { EvidenceGap, GapResolution, Requirements } from './tripsV2'

const routineLabels = { opening_hours: '营业时间', reservation: '预约规则', cost: '费用' }

function isRoutineGap(gap: EvidenceGap) {
  return gap.field === 'opening_hours' || gap.field === 'reservation' || (gap.field === 'cost' && !gap.critical)
}

export function gapGroups(resolution: GapResolution, summarizeRoutine = false) {
  const critical: EvidenceGap[] = []
  const reference: EvidenceGap[] = []
  const routine: EvidenceGap[] = []
  for (const gap of resolution.unresolved || []) {
    if (summarizeRoutine && isRoutineGap(gap)) routine.push(gap)
    else if (gap.critical) critical.push(gap)
    else reference.push(gap)
  }
  return {
    resolved: resolution.resolved || [],
    critical,
    routine,
    reference,
    irrelevant: resolution.irrelevant || [],
  }
}

export function routineGapReminder(gaps: EvidenceGap[]) {
  const fields = new Set(gaps.map(gap => gap.field))
  const labels = Object.entries(routineLabels).filter(([field]) => fields.has(field)).map(([, label]) => label)
  return labels.length ? `出发前可确认${labels.join('、')}。` : ''
}

export function candidateListText(places: { name: string }[], status?: string) {
  if (status === 'NOT_NEEDED') return '不需要'
  return places.map(place => place.name).join('、') || (status === 'ENOUGH' || status === 'SUFFICIENT' ? '无已选候选' : '待补充')
}

/** A warning preserves the submitted requirement; the backend asks for confirmation. */
export function hasPastSameDayStart(form: Requirements, now = new Date()) {
  if (!form.start_date || !form.daily_start) return false
  const parts = new Intl.DateTimeFormat('en-CA', { timeZone: form.timezone || 'Asia/Shanghai',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit', hourCycle: 'h23' }).formatToParts(now)
  const value = (name: string) => parts.find(part => part.type === name)?.value || ''
  const date = `${value('year')}-${value('month')}-${value('day')}`
  const time = `${value('hour')}:${value('minute')}:${value('second')}`
  const start = form.daily_start.length === 5 ? `${form.daily_start}:00` : form.daily_start
  return form.start_date === date && start < time
}
