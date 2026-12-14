import { computed, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { request, type PlanResult, type PlanResultSummary, type Snapshot } from '@/services/tripsV2'
import { selectResult } from '@/services/planResults'

export function useTripResults() {
  const route = useRoute()
  const router = useRouter()
  const trip = ref<Snapshot | null>(null)
  const results = ref<PlanResultSummary[]>([])
  const selectedId = ref('')
  const detail = ref<PlanResult | null>(null)
  const followLatest = ref(true)
  const loading = ref(false)
  const refreshing = ref(false)
  const detailLoading = ref(false)
  const error = ref('')
  const detailError = ref('')
  const active = computed(() => ['CREATED', 'RUNNING'].includes(trip.value?.latest_run?.status || ''))
  const current = computed(() => detail.value?.artifact_id === selectedId.value ? detail.value : null)
  let generation = 0
  let detailRequest = 0
  let loadedSignature = ''

  function summarySignature(summary: PlanResultSummary | undefined) {
    if (!summary) return ''
    return JSON.stringify([summary.artifact_id, summary.verdict, summary.version, summary.run_status, summary.preferred])
  }

  async function loadDetail(expectedSignature = '') {
    if (!selectedId.value) { detail.value = null; loadedSignature = ''; return }
    const token = generation, sequence = ++detailRequest
    const tripId = String(route.params.tripId), artifactId = selectedId.value
    detailLoading.value = true
    detailError.value = ''
    try {
      const saved = await request<PlanResult>(`/trips/${tripId}/drafts/${artifactId}`)
      if (token === generation && sequence === detailRequest && artifactId === selectedId.value) {
        detail.value = saved
        loadedSignature = expectedSignature || summarySignature(results.value.find(item => item.artifact_id === artifactId))
      }
    } catch (cause) {
      if (token === generation && sequence === detailRequest) detailError.value = cause instanceof Error ? cause.message : String(cause)
    } finally {
      if (token === generation && sequence === detailRequest) detailLoading.value = false
    }
  }

  async function refresh(fromPoll = false) {
    if (refreshing.value) return
    const token = generation, tripId = String(route.params.tripId)
    refreshing.value = true
    error.value = ''
    try {
      // Read the run first, then its saved drafts. A terminal run must not stop
      // polling with a list read just before its last draft was committed.
      const snapshot = await request<Snapshot>(`/trips/${tripId}`)
      if (token !== generation) return
      const saved = await request<PlanResultSummary[]>(`/trips/${tripId}/drafts`)
      if (token !== generation) return
      trip.value = snapshot
      results.value = saved
      const nextId = selectResult(saved, selectedId.value, followLatest.value)
      const nextSignature = summarySignature(saved.find(item => item.artifact_id === nextId))
      const unchanged = fromPoll && nextId === selectedId.value && detail.value?.artifact_id === nextId && nextSignature === loadedSignature
      selectedId.value = nextId
      if (!unchanged) await loadDetail(nextSignature)
    } catch (cause) {
      if (token === generation) error.value = cause instanceof Error ? cause.message : String(cause)
    } finally {
      if (token === generation) { refreshing.value = false; loading.value = false }
    }
  }

  async function chooseResult(artifactId: string) {
    followLatest.value = false
    selectedId.value = artifactId
    await router.replace({ query: { ...route.query, artifact: artifactId } })
    await loadDetail()
  }

  async function showLatest() {
    followLatest.value = true
    const query = { ...route.query }
    delete query.artifact
    await router.replace({ query })
    await refresh()
  }

  watch(() => route.params.tripId, () => {
    generation++
    detailRequest++
    loadedSignature = ''
    trip.value = null
    results.value = []
    detail.value = null
    selectedId.value = typeof route.query.artifact === 'string' ? route.query.artifact : ''
    followLatest.value = !selectedId.value
    refreshing.value = false
    detailLoading.value = false
    loading.value = true
    void refresh()
  }, { immediate: true })

  watch(() => route.query.artifact, artifactId => {
    const nextId = typeof artifactId === 'string' ? artifactId : ''
    followLatest.value = !nextId
    const next = selectResult(results.value, nextId, followLatest.value)
    if (next !== selectedId.value) { selectedId.value = next; void loadDetail() }
  })

  // Read saved state while the agent runs; no planning request is created here.
  const timer = setInterval(() => { if (active.value && !detailLoading.value) void refresh(true) }, 5000)
  onUnmounted(() => { generation++; detailRequest++; clearInterval(timer) })
  return { trip, results, selectedId, current, followLatest, loading, refreshing, detailLoading, error, detailError, active, refresh, chooseResult, showLatest }
}
