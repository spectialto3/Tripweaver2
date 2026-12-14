<template>
  <div class="map-wrap">
    <div v-if="key && places.length" ref="container" class="trip-map" />
    <p v-else class="map-empty">地图暂不可用，地点与来源信息仍可在列表查看。</p>
    <p v-if="error" class="map-error">{{ error }}</p>
  </div>
</template>

<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import AMapLoader from '@amap/amap-jsapi-loader'

const props = defineProps<{
  places: { id: string; name: string; longitude: number; latitude: number }[]
  order?: { place_id: string; label: string }[]
  highlightedPlaceId?: string
}>()

const emit = defineEmits<{ 'select-place': [placeId: string] }>()

const key = import.meta.env.VITE_AMAP_API_KEY || ''
const container = ref<HTMLDivElement | null>(null)
const error = ref('')
let map: any = null
let destroyed = false
let renderVersion = 0

async function render() {
  const token = ++renderVersion
  if (!key || !container.value || !props.places.length) {
    map?.destroy()
    map = null
    return
  }
  error.value = ''
  try {
    const security = import.meta.env.VITE_AMAP_SECURITY_JS_CODE
    if (security) (window as any)._AMapSecurityConfig = { securityJsCode: security }
    const AMap = await AMapLoader.load({ key, version: '2.0' })
    if (destroyed || token !== renderVersion || !container.value) return
    map?.destroy()
    map = new AMap.Map(container.value, {
      zoom: 12,
      center: [props.places[0].longitude, props.places[0].latitude],
    })
    const markers = props.places.map(place => {
      const isHighlighted = props.highlightedPlaceId === place.id
      const orderText = props.order?.filter(p => p.place_id === place.id).map(p => p.label).join(' / ') || ''
      const label = document.createElement('div')
      label.textContent = `${orderText} ${place.name}`.trim()
      label.style.cssText = isHighlighted
        ? 'background:#2272d3;color:#ffffff;padding:5px 10px;border:2px solid #ffffff;border-radius:999px;font-size:12px;font-weight:700;white-space:nowrap;box-shadow:0 6px 16px rgba(34,114,211,0.38);cursor:pointer;'
        : 'background:#ffffff;color:#10243e;padding:4px 9px;border:1px solid #b6d0ec;border-radius:999px;font-size:12px;font-weight:600;white-space:nowrap;box-shadow:0 3px 10px rgba(16,36,62,0.12);cursor:pointer;'
      const marker = new AMap.Marker({
        position: [place.longitude, place.latitude],
        content: label,
        zIndex: isHighlighted ? 140 : 100,
      })
      marker.on('click', () => emit('select-place', place.id))
      return marker
    })
    map.add(markers)
    if (props.highlightedPlaceId) {
      const target = props.places.find(p => p.id === props.highlightedPlaceId)
      if (target) {
        map.setCenter([target.longitude, target.latitude])
        return
      }
    }
    map.setFitView(markers)
  } catch {
    if (!destroyed && token === renderVersion) error.value = '地图加载失败，请检查地图配置。'
  }
}

onMounted(render)
watch(() => [props.places, props.order, props.highlightedPlaceId], render, { deep: true, flush: 'post' })
onUnmounted(() => {
  destroyed = true
  renderVersion++
  map?.destroy()
})
</script>

<style scoped>
.map-wrap {
  display: grid;
  gap: 8px;
}

.trip-map {
  height: 400px;
  border-radius: 12px;
  overflow: hidden;
  border: 1px solid var(--brand-border);
}

.map-empty,
.map-error {
  margin: 0;
  padding: 18px 12px;
  border-radius: 10px;
  background: var(--brand-surface-soft);
  color: var(--brand-muted);
  font-size: 13px;
  text-align: center;
}

.map-error {
  color: var(--status-danger);
  background: var(--status-danger-bg);
}
</style>
