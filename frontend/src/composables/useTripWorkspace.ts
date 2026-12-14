import { computed, onUnmounted, reactive, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request, subscribe, type CandidateCard, type Capabilities, type CardBoardEdits, type PlanDiff, type Plan, type PlanResult, type Requirements, type Run, type Snapshot, type TaskEvent } from '@/services/tripsV2'
import { budgetWithAmount, createIntentStore } from '@/services/workspaceIntent'
import { hasCurrentPlanConflict, listedCostLabel } from '@/services/planPresentation'
import { useCardBoard } from '@/composables/useCardBoard'
import { useAuthState } from '@/utils/auth'

export function useTripWorkspace() {
const route = useRoute(), router = useRouter()
const emptyForm = (): Requirements => ({ destination: '', start_date: null, end_date: null, travelers: 1, rooms: 1, transportation: 'transit', budget: null, preferences: [], hard_constraints: [], daily_start: '09:00', daily_end: '18:00', meals: ['lunch'], overnight: null, activity_required: true, pace: 'balanced' })
const form = reactive<Requirements>(emptyForm())
const intent = createIntentStore(sessionStorage, `tripweaver:pending:${useAuthState().user?.id || ''}`, () => crypto.randomUUID())
const pendingIntent = ref(intent.pending())
const capabilities = ref<Capabilities | null>(null)
const trip = ref<Snapshot | null>(null), run = ref<Run | null>(null), published = ref<Plan | null>(null)
const events = ref<TaskEvent[]>([]), history = ref<{ trip_id: string; requirements: Requirements; current_version: number }[]>([])
const technicalEvents = computed(() => events.value.filter(e => e.type === 'execution_span' || e.type === 'research_ready' && e.payload.partial))
const businessEvents = computed(() => events.value.filter(e => e.type !== 'execution_span' && !(e.type === 'research_ready' && e.payload.partial)))
const mealLabels: Record<string, string> = { breakfast: '早餐', lunch: '午餐', dinner: '晚餐' }
const budgetLabels: Record<string, string> = { activity: '景点', meal: '餐饮', hotel: '住宿', transport: '交通' }
const candidateLabels: Record<string, string> = { activity: '游览候选', meal: '餐饮候选', hotel: '住宿候选' }
const coverageLabels: Record<string, string> = { SUFFICIENT: '已足够', NEEDS_MORE: '仍需补充', NOT_NEEDED: '本次不需要' }
const busy = ref(false), error = ref(''), connectionNote = ref(''), messageText = ref(''), preferences = ref('')
const researchNote = ref('')
const viewDraft = ref(true)
const evidence = ref<{ facts: { id: string; entity_id: string; field: string; status: string; source_url: string | null; expires_at: string | null }[]; places: { id: string; name: string; longitude: number; latitude: number }[] }>({ facts: [], places: [] })
const candidates = ref<CandidateCard[]>([])
const candidatesLoading = ref(false)
const customBasePlan = ref<Plan | null>(null)
const customBaseArtifactId = ref<string | null>(null)
const highlightedPlaceId = ref('')
const activeSideTab = ref<'pool' | 'map' | 'progress'>('pool')
const showRequirementsDrawer = ref(false)
const budgetIncludes = ref<string[]>(['activity', 'meal', 'hotel', 'transport'])
const showCandidates = ref(false)
const budgetAmount = ref<number | ''>(''), budgetBasis = ref('total'), confirmChanges = ref(false), selectedVersion = ref(0)
const comparison = ref<PlanDiff | null>(null)
const active = computed(() => ['CREATED', 'RUNNING'].includes(run.value?.status || ''))
const completedSuggestion = computed(() => run.value?.status === 'COMPLETED' && run.value.delivery_level === 'SUGGESTED')
const canSwitchToDraft = computed(() => Boolean(published.value && run.value?.draft))
const showingDraft = computed(() => Boolean(customBasePlan.value) || ((!published.value || viewDraft.value) && Boolean(run.value?.draft)))
const shownPlan = computed(() => customBasePlan.value || (showingDraft.value ? run.value?.draft : published.value))
const shownArtifactId = computed(() => {
  if (customBaseArtifactId.value) return customBaseArtifactId.value
  if (showingDraft.value) return (run.value as (Run & { artifact_id?: string | null }) | null)?.artifact_id || null
  return trip.value?.versions.find(v => v.version === selectedVersion.value)?.artifact_id || trip.value?.current_plan_id || null
})
const board = useCardBoard(shownPlan, shownArtifactId, candidates)
const showingRunPlan = computed(() => showingDraft.value ||
  (run.value?.status === 'COMPLETED' && !completedSuggestion.value && selectedVersion.value === trip.value?.current_version))
const shownQuality = computed(() => showingRunPlan.value ? run.value?.quality : null)
const shownValidations = computed(() => showingRunPlan.value ? run.value?.validations : null)
const runHasConflict = computed(() => hasCurrentPlanConflict(run.value?.validations))
const shownQualityNotes = computed(() => [...new Set([
  ...(shownQuality.value?.issues || []).map(issue => issue.message),
  ...(shownQuality.value?.suggestions || []),
])])
const selectedPlaceIds = computed(() => {
  if (board.stagedDays.value.length) return board.scheduledPlaceIds.value
  return new Set(shownPlan.value?.days.flatMap(day => day.activities.map(a => a.place_id)) || run.value?.research?.places.map(p => p.id) || [])
})
const mapOrder = computed(() => {
  if (board.stagedDays.value.length) {
    return board.stagedDays.value.flatMap((day, index) => day.cards.map((card, i) => ({ place_id: card.place_id, label: `D${index + 1}·${i + 1}` })))
  }
  return shownPlan.value?.days.flatMap((day, index) => day.activities.map((a, i) => ({ place_id: a.place_id, label: `D${index + 1}·${i + 1}` }))) || []
})
const mapPlaces = computed(() => {
  if (showCandidates.value) return evidence.value.places
  const ids = new Set(selectedPlaceIds.value)
  if (highlightedPlaceId.value) ids.add(highlightedPlaceId.value)
  return evidence.value.places.filter(p => ids.has(p.id))
})
const shownFacts = computed(() => {
  const plan = shownPlan.value
  const activities = new Map(plan?.days.flatMap(d => d.activities.map(a => [a.id, a] as const)) || [])
  const routeEntities = new Set(plan?.days.flatMap(d => d.routes.map(r => `${activities.get(r.from_activity_id)?.place_id}:${activities.get(r.to_activity_id)?.place_id}:${r.mode}`)) || [])
  const citations = new Set(plan?.days.flatMap(d => [...d.activities.flatMap(a => a.evidence_ids), ...d.routes.flatMap(r => r.evidence_ids || [])]) || [])
  return evidence.value.facts.filter(f => selectedPlaceIds.value.has(f.entity_id) || routeEntities.has(f.entity_id) || citations.has(f.id))
})
const planCost = computed(() => listedCostLabel(shownPlan.value?.days.flatMap(day => [
  ...day.activities.flatMap(activity => activity.costs),
  ...day.routes.flatMap(route => route.costs || []),
]) || []))
const labels: Record<string, string> = { CREATED: '排队中', RUNNING: '执行中', WAITING_USER: '等待补充', COMPLETED: '已完成', PARTIAL: '部分完成', FAILED: '执行失败', CANCELLED: '已取消', REQUIREMENTS: '确认需求', RESEARCH: '研究真实资料', PLANNING: '编排行程', VALIDATION: '校验行程', REVISION: '修订方案', PUBLISH: '发布版本' }
const modes: Record<string, string> = { transit: '公共交通', driving: '驾车', walking: '步行' }
const statusLabel = computed(() => {
  if (run.value?.delivery_level === 'BLOCKED') return runHasConflict.value ? '方案存在冲突 · 需要修正' : '关键条件待确认'
  if (completedSuggestion.value) return '建议行程已就绪'
  if (run.value?.delivery_level === 'VERIFIED') return '已完成验证'
  if (run.value?.delivery_level === 'SUGGESTED' && run.value.draft) return '建议方案已生成 · 仍有待核实项'
  return labels[run.value?.status || ''] || '尚未开始'
})
const stageLabel = computed(() => labels[run.value?.stage || ''] || '')
const statusColor = computed(() => run.value?.status === 'COMPLETED' ? 'green' : active.value ? 'blue' : 'orange')
let controller: AbortController | null = null
let generation = 0
const time = (value: string) => new Date(value).toLocaleTimeString('zh-CN', { timeZone: 'Asia/Shanghai', hour: '2-digit', minute: '2-digit' })
const addConstraint = () => form.hard_constraints.push({ id: crypto.randomUUID(), kind: 'keep', value: '' })
function eventLabel(event: TaskEvent) {
  if (event.type === 'manager_review') return `Manager 审查：${String(event.payload.summary || '')}`
  if (event.type === 'model_output_error') return '模型输出字段校验未通过，已记录脱敏诊断'
  if (event.type === 'stage') return labels[String(event.payload.stage)] || String(event.payload.stage)
  if (event.type === 'tool_observation') {
    const operations: Record<string, string> = { search_poi: '搜索地点', detail: '地点详情', weather: '天气', route: '路线', verify_public_fact: '官方事实核验', select_candidates: 'Research候选评估' }
    const status = String(event.payload.status || 'UNKNOWN')
    return `${operations[String(event.payload.operation)] || '外部资料'}${event.payload.query ? `「${String(event.payload.query)}」` : ''}：${({ OK: '工具返回成功', UNKNOWN: '尚未核实', ERROR: '调用失败' } as Record<string, string>)[status] || status}${event.payload.provider_code ? `（${String(event.payload.provider_code)}）` : ''}${event.payload.error ? `：${String(event.payload.error)}` : ''}`
  }
  if (event.type === 'research_ready' && event.payload.partial) return String(event.payload.summary || '阶段研究资料已保存，尚未完成核实')
  if (event.type === 'tool_diagnostic') return ({ REPORT_NOT_FOUND: '研究报告引用无效，已返回可用报告供恢复', REPORT_INVALID: '研究报告格式无效，已返回其他可用报告' } as Record<string, string>)[String(event.payload.code)] || '工具诊断已记录'
  if (event.type === 'stage_budget') return ({ SEARCH_BUDGET_EXHAUSTED: '地点查询预算耗尽，停止扩搜并评估现有候选', RESEARCH_ASSESSMENT: '收集阶段结束，正在评估候选与资料缺口', RESEARCH_CLOSED: '研究阶段已结束，停止重复委派', RESEARCH_TIMEOUT: '研究时间预算耗尽，已保存阶段资料' } as Record<string, string>)[String(event.payload.code)] || '执行资源预算已更新'
  if (event.type === 'execution_span') return `${String(event.payload.agent)} · ${event.payload.kind === 'model' ? '模型请求' : String(event.payload.name)} · ${{ STARTED: '开始', COMPLETED: '结束', INCOMPLETE: '输出不完整，已结束', STOPPED: '已停止', TIMEOUT: '超时', CANCELLED: '中止', ERROR: '异常' }[String(event.payload.state)] || String(event.payload.state)}${typeof event.payload.elapsed_ms === 'number' ? ` · ${(event.payload.elapsed_ms / 1000).toFixed(1)} 秒` : ''}`
  if (event.type === 'finished') return `本次执行结束：${labels[String(event.payload.status)] || String(event.payload.status)}`
  return ({ created: '任务已保存', running: '开始执行', research_ready: '研究报告已保存', plan_ready: '行程草案已保存', validation: '完成一次独立校验', published: '方案通过验证并发布', finished: '本次执行结束', tool_observation: '已采集外部资料', usage: '执行用量已记录' } as Record<string, string>)[event.type] || event.type
}
function requirements(): Requirements {
  const result = JSON.parse(JSON.stringify(form)) as Requirements
  result.destination = result.destination?.trim() || null
  result.preferences = preferences.value.split(/[,，]/).map(s => s.trim()).filter(Boolean)
  result.budget = budgetWithAmount(form.budget, budgetAmount.value, budgetBasis.value, budgetIncludes.value)
  if (budgetAmount.value && !budgetIncludes.value.length) throw new Error('请至少选择一项预算包含范围')
  result.hard_constraints = result.hard_constraints.filter(c => c.value.trim())
  delete result.days // server normalizes from the edited dates
  return result
}
async function action(fn: () => Promise<void>) { if (busy.value) return; const token = generation; busy.value = true; error.value = ''; try { await fn() } catch (e) { if (token === generation) error.value = e instanceof Error ? e.message : String(e) } finally { busy.value = false; pendingIntent.value = intent.pending() } }
async function create() { await action(async () => { const token = generation; const result = await intent.execute<{ trip_id: string }>('/trips', { requirements: requirements(), message: messageText.value || '请根据需求规划旅行。' }, request); if (token === generation) await router.push(`/trips/${result.trip_id}`) }) }
async function savePreferences() { await action(async () => { await request('/preferences', preferences.value.split(/[,，]/).map(s => s.trim()).filter(Boolean), 'PUT') }) }
async function sendContent(content: string, includeRequirements = true, cardEdits?: CardBoardEdits) {
  if (!trip.value) return
  await action(async () => {
    const id = trip.value!.id, token = generation
    const body: Record<string, unknown> = { content }
    if (includeRequirements) {
      body.requirements = requirements()
      body.confirm_constraint_changes = confirmChanges.value
    }
    if (cardEdits) body.card_edits = cardEdits
    await intent.execute(`/trips/${id}/messages`, body, request)
    if (token !== generation || trip.value?.id !== id) return
    messageText.value = ''; confirmChanges.value = false
    customBasePlan.value = null; customBaseArtifactId.value = null
    showRequirementsDrawer.value = false
    activeSideTab.value = 'progress'
    if (route.query.base) {
      const nextQuery = { ...route.query }
      delete nextQuery.base
      await router.replace({ query: nextQuery })
    }
    await openTrip(id)
  })
}
async function send() { await sendContent(messageText.value || '请根据更新后的需求继续规划。') }
async function submitCardReplan() {
  const payload = board.buildReplanPayload()
  if (!payload) return
  await sendContent(payload.content, false, payload.card_edits)
}
function focusPlace(placeId: string) {
  highlightedPlaceId.value = placeId
}
async function cancel() { if (run.value) await action(async () => { await request(`/task-runs/${run.value!.id}/cancel`, {}); await refresh() }) }
async function loadVersion() {
  const id = trip.value?.id, number = selectedVersion.value, token = generation
  if (!id || !number) return
  const version = await request<{ payload: Plan }>(`/trips/${id}/plans/${number}`)
  if (token === generation && trip.value?.id === id && selectedVersion.value === number) published.value = version.payload
}
async function chooseVersion() { viewDraft.value = false; await action(loadVersion) }
async function compare() { await action(async () => {
  const id = trip.value!.id, version = selectedVersion.value, token = generation
  const result = await request<PlanDiff>(`/trips/${id}/diff?from=${version - 1}&to=${version}`)
  if (token === generation && trip.value?.id === id && selectedVersion.value === version) comparison.value = result
}) }
async function retryPending() { const pending = intent.pending(); if (!pending) return; await action(async () => {
  const token = generation
  const result = await intent.execute<{ trip_id: string }>(pending.path, pending.body, request)
  if (token !== generation) return
  await router.push(`/trips/${result.trip_id}`); if (trip.value?.id === result.trip_id) await openTrip(result.trip_id)
}) }
async function restoreVersion() { const v = trip.value?.versions.find(v => v.version === selectedVersion.value); if (v) await sendContent(`请恢复为版本 ${v.version}（方案 ID ${v.artifact_id}）的安排，以当前正式版本为基础生成新版本并重新验证，保留当前已确认的硬约束。`, false) }
async function refresh() {
  if (!trip.value) return
  const id = trip.value.id, token = generation
  candidatesLoading.value = true
  try {
    const snapshot = await request<Snapshot>(`/trips/${id}`)
    const [latest, sources, pool] = await Promise.all([
      snapshot.latest_run ? request<Run>(`/task-runs/${snapshot.latest_run.id}`) : Promise.resolve(null),
      request<typeof evidence.value>(`/trips/${id}/evidence`),
      request<{ candidates: CandidateCard[] }>(`/trips/${id}/candidates`).catch(() => ({ candidates: [] })),
    ])
    if (token !== generation || trip.value?.id !== id) return
    trip.value = snapshot; run.value = latest; evidence.value = sources; candidates.value = pool.candidates
    if (snapshot.current_version && selectedVersion.value !== snapshot.current_version) { selectedVersion.value = snapshot.current_version; await loadVersion() }
  } finally {
    if (token === generation) candidatesLoading.value = false
  }
}
async function listen(token: number) {
  let cursor = 0, failures = 0
  let first = true
  while (token === generation && run.value && (first || active.value)) {
    first = false
    controller = new AbortController()
    try {
      await subscribe(run.value.id, cursor, controller.signal, event => {
        if (token !== generation) return
        cursor = event.id; events.value.push(event)
        if (run.value && event.type === 'stage') run.value.stage = String(event.payload.stage)
        if (run.value && event.type === 'running') run.value.status = 'RUNNING'
        if (event.type === 'research_ready' && event.payload.partial) researchNote.value = String(event.payload.summary || '')
      })
      if (token !== generation) return
      connectionNote.value = ''; failures = 0
    } catch { if (token !== generation) return; connectionNote.value = '进度连接暂时中断，正在恢复；任务会继续保存。'; failures++ }
    if (token !== generation) return
    try { await refresh() } catch { failures++ }
    if (active.value) await new Promise(resolve => setTimeout(resolve, Math.min(10000, 1000 * 2 ** Math.min(failures, 3))))
  }
}
async function openTrip(id?: string) {
  const token = ++generation
  controller?.abort(); events.value = []; researchNote.value = ''; comparison.value = null; published.value = null; run.value = null; trip.value = null; selectedVersion.value = 0; viewDraft.value = true; evidence.value = { facts: [], places: [] }; candidates.value = []; customBasePlan.value = null; customBaseArtifactId.value = null; highlightedPlaceId.value = ''
  try {
    const [trips, available] = await Promise.all([request<typeof history.value>('/trips'), request<Capabilities>('/capabilities').catch(() => null)])
    if (token !== generation) return
    history.value = trips; capabilities.value = available
    if (!id) {
      const saved = await request<string[]>('/preferences')
      if (token !== generation) return
      preferences.value = saved.join('，')
      return
    }
    const snapshot = await request<Snapshot>(`/trips/${id}`)
    if (token !== generation) return
    trip.value = snapshot
    Object.assign(form, emptyForm(), trip.value.requirements)
    preferences.value = form.preferences.join('，'); budgetAmount.value = form.budget?.amount || ''; budgetBasis.value = form.budget?.basis || 'total'; budgetIncludes.value = [...(form.budget?.includes || ['activity', 'meal', 'hotel', 'transport'])]
    await refresh()
    if (token !== generation) return
    const requestedBase = typeof route.query.base === 'string' ? route.query.base : ''
    if (requestedBase) {
      try {
        const saved = await request<PlanResult>(`/trips/${id}/drafts/${requestedBase}`)
        if (token === generation && saved.kind !== 'planning_attempt' && saved.plan) {
          customBasePlan.value = saved.plan
          customBaseArtifactId.value = saved.artifact_id
        }
      } catch {
        // Fallback to default active plan if requested base draft is unavailable.
      }
    }
    const requestedVersion = Number(route.query.version)
    if (!requestedBase && trip.value?.versions.some(v => v.version === requestedVersion)) { selectedVersion.value = requestedVersion; viewDraft.value = false; await loadVersion() }
    activeSideTab.value = active.value ? 'progress' : 'pool'
    void listen(token)
  } catch (e) { if (token === generation) error.value = e instanceof Error ? e.message : String(e) }
}
watch(active, isRunning => { if (isRunning) activeSideTab.value = 'progress' })
watch(() => route.params.tripId, id => { if (!id) { Object.assign(form, emptyForm()); budgetIncludes.value = ['activity', 'meal', 'hotel', 'transport']; preferences.value = ''; budgetAmount.value = ''; messageText.value = '' } void openTrip(id ? String(id) : undefined) }, { immediate: true })
onUnmounted(() => { generation++; controller?.abort() })
return { router, form, trip, run, published, history, businessEvents, technicalEvents, mealLabels, budgetLabels, candidateLabels,
coverageLabels, busy, error, connectionNote, messageText, preferences, researchNote, viewDraft, evidence, candidates, candidatesLoading, budgetIncludes, completedSuggestion,
showCandidates, budgetAmount, budgetBasis, confirmChanges, selectedVersion, comparison, active, showingDraft, shownPlan, shownArtifactId,
highlightedPlaceId, activeSideTab, showRequirementsDrawer, customBaseArtifactId,
mapOrder, mapPlaces, shownFacts, planCost, labels, modes, statusLabel, stageLabel, statusColor, pendingIntent,
time, addConstraint, eventLabel, create, savePreferences, send, submitCardReplan, focusPlace, cancel, loadVersion, compare, restoreVersion, retryPending, chooseVersion, shownQuality, shownQualityNotes, shownValidations, runHasConflict, canSwitchToDraft, capabilities,
...board }
}
