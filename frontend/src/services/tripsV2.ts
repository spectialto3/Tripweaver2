import { clearAuthSession, getAccessToken } from '@/utils/auth'

export interface Requirements {
  destination: string | null
  start_date: string | null
  end_date: string | null
  days?: number | null
  travelers: number | null
  rooms: number | null
  origin?: string | null
  timezone?: string
  budget: { amount: number; basis: string; currency?: string; includes?: string[] } | null
  hard_constraints: { id: string; kind: string; value: string }[]
  preferences: string[]
  transportation: string
  daily_start?: string
  daily_end?: string
  meals?: string[]
  overnight?: boolean | null
  activity_required?: boolean
  pace?: 'relaxed' | 'balanced' | 'intensive'
}
export interface Cost { id: string; category: string; lower: number; upper: number; quantity: number; basis: string; nights?: number; covers?: string[] }
export interface RouteLeg { id: string; from_activity_id: string; to_activity_id: string; duration_minutes: number; distance_meters: number; mode: string; evidence_ids?: string[]; costs?: Cost[] }
export interface Quality { score?: number | null; issues?: { rule?: string; message: string; severity?: string }[]; metrics?: Record<string, unknown>; suggestions?: string[] }
export interface Capabilities { web_search: boolean; official_fact_verification: boolean; auto_government_sources?: boolean }
export interface EvidenceGap {
  id: string; field: string; entity_id: string | null; date: string | null; category: string | null
  critical: boolean; message: string; resolved_by: string[]; origins?: string[]; route_edge?: string | null
}
export interface GapResolution { all_gaps: EvidenceGap[]; resolved: EvidenceGap[]; unresolved: EvidenceGap[]; irrelevant: EvidenceGap[] }
export interface PlanDiff {
  added: Activity[]; removed: Activity[]; changed: { before: Activity; after: Activity }[]
  routes?: { added?: RouteLeg[]; removed?: RouteLeg[]; changed?: { before: RouteLeg; after: RouteLeg }[] }
  requirements?: Record<string, { before: unknown; after: unknown }>
  costs?: { added?: Cost[]; removed?: Cost[]; changed?: { before: Cost; after: Cost }[] }
  missing_facts?: { before: string[]; after: string[] }
  [key: string]: unknown
}
export interface Activity {
  id: string; kind: string; place_id: string; title: string; start: string; end: string
  description: string; evidence_ids: string[]
  costs: Cost[]
  alternative_place_id?: string | null
  alternative_reason?: string | null
  alternative_name?: string | null
}
export interface VisitCondition {
  place_id: string; name: string; date: string; entry_kind: 'controlled_entry' | 'open_area' | 'unknown'
  items: { field: string; status: 'KNOWN' | 'UNKNOWN' | 'ACTION_REQUIRED'; message: string; source_urls: string[]; evidence_ids: string[] }[]
  verification_fields: string[]
}
export interface Plan {
  title: string; requirements: Requirements; report_ids: string[]; missing_facts: string[]
  days: { date: string; activities: Activity[]; routes: RouteLeg[] }[]
  visit_conditions?: VisitCondition[]
}
export interface PlanValidation {
  verdict: string
  checked_at?: string
  issues: { rule: string; verdict: string; message: string }[]
}
export interface PlanResultSummary {
  kind?: 'plan' | 'planning_attempt'
  preferred?: boolean
  artifact_id: string
  run_id: string
  created_at: string
  title: string
  run_status: string
  version: number | null
  verdict: string | null
  activity_count: number
}
export type PlanResult = PlanResultSummary & { validations: PlanValidation[] } & (
  | { kind?: 'plan'; plan: Plan }
  | { kind: 'planning_attempt'; plan: null; issues: { code: string; message: string }[]
      preview_days: { date: string; activities: Pick<Activity, 'title' | 'start' | 'end'>[] }[] }
)
export interface Run {
  id: string; status: string; stage: string; error: string | null
  outcome: { summary: string; questions: string[] } | null
  delivery_level?: 'SUGGESTED' | 'VERIFIED' | 'BLOCKED' | null
  quality?: Quality | null
  gap_resolution?: GapResolution | null
  failure?: { code: string; stage: string; elapsed_seconds: number; recoverable: boolean } | null
  research?: { artifact_id: string; summary: string; missing_facts: string[]; places: { id: string; name: string }[]; groups?: Record<string, { id: string; name: string }[]>; group_statuses?: Record<string, string>;
    candidate_selection?: { rationale: string; candidates: { place_id: string; reason: string }[]; coverage: { category: string; status: string; reason: string }[] } | null }
  draft?: Plan; validations?: PlanValidation[]
}
export interface Snapshot {
  id: string; requirements: Requirements; current_version: number; current_plan_id: string | null
  latest_run: Run | null; versions: { version: number; artifact_id: string }[]
}
export interface CandidateCard {
  place_id: string
  name: string
  address: string
  longitude: number
  latitude: number
  category: string
  role: 'activity' | 'meal' | 'hotel'
  tier: 'alternative' | 'selected' | 'discovered'
  entry_kind: 'controlled_entry' | 'open_area' | 'unknown'
  reason: string
  alternative_for: string[]
  in_current_plan: boolean
  fresh: boolean
}
export interface StagedCardItem {
  activity_id?: string | null
  place_id?: string | null
  custom_query?: string | null
  kind: 'activity' | 'meal' | 'hotel' | 'transport'
  title?: string | null
  locked?: boolean
}
export interface StagedDayBoard {
  date: string
  items: StagedCardItem[]
}
export interface CardBoardEdits {
  base_artifact_id?: string | null
  days: StagedDayBoard[]
  removed_place_ids: string[]
  exclude_removed?: boolean
}
export interface TaskEvent { id: number; type: string; payload: Record<string, unknown> }

const base = (import.meta.env.VITE_API_BASE_URL || 'http://localhost:8000').replace(/\/$/, '')
export async function request<T>(path: string, body?: unknown, method = body === undefined ? 'GET' : 'POST'): Promise<T> {
  const response = await fetch(`${base}/api/v2${path}`, {
    method, headers: { Authorization: `Bearer ${getAccessToken()}`, 'Content-Type': 'application/json' },
    body: body === undefined ? undefined : JSON.stringify(body),
  })
  if (response.status === 401) clearAuthSession()
  if (!response.ok) {
    const error = await response.json().catch(() => ({}))
    throw new Error(typeof error.detail === 'string' ? error.detail : `请求失败 (${response.status})`)
  }
  return response.json()
}

export async function subscribe(runId: string, after: number, signal: AbortSignal, receive: (event: TaskEvent) => void) {
  const response = await fetch(`${base}/api/v2/task-runs/${runId}/events?after=${after}`, {
    headers: { Authorization: `Bearer ${getAccessToken()}`, Accept: 'text/event-stream' }, signal,
  })
  if (!response.ok || !response.body) throw new Error(`进度连接失败 (${response.status})`)
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  try {
    while (true) {
      const { value, done } = await reader.read()
      if (done) break
      pending += decoder.decode(value, { stream: true }).replace(/\r\n/g, '\n')
      let boundary = pending.indexOf('\n\n')
      while (boundary >= 0) {
        const block = pending.slice(0, boundary)
        pending = pending.slice(boundary + 2)
        const data = block.split('\n').filter(line => line.startsWith('data:')).map(line => line.slice(5).trimStart()).join('\n')
        if (data) receive(JSON.parse(data))
        boundary = pending.indexOf('\n\n')
      }
    }
  } finally { reader.releaseLock() }
}
