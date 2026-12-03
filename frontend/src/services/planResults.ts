import type { PlanResultSummary } from './tripsV2'

/** Status describes verification; it never decides whether a saved plan is visible. */
export function resultStatus(result: Pick<PlanResultSummary, 'verdict' | 'version' | 'kind'>) {
  if (result.kind === 'planning_attempt') return { label: '草案需修正', color: 'red' }
  if (result.verdict === 'FAIL') return { label: '校验未通过', color: 'red' }
  if (result.verdict === 'UNKNOWN') return { label: '有待确认项', color: 'orange' }
  if (result.verdict === 'PASS') return { label: '校验通过', color: 'green' }
  if (result.version !== null) return { label: '已发布版本', color: 'green' }
  return { label: '尚未校验', color: 'blue' }
}

/** Follow new drafts until the reader explicitly opens a particular draft. */
export function selectResult(results: PlanResultSummary[], selectedId: string, followLatest: boolean): string {
  if (!followLatest && results.some(result => result.artifact_id === selectedId)) return selectedId
  const latest = results[0]
  if (!latest) return ''
  const preferred = results.find(result => result.run_id === latest.run_id && result.preferred)
  return preferred?.artifact_id || latest.artifact_id
}
