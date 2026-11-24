<template><div><div v-if="key && places.length" ref="container" class="trip-map"></div><p v-else>地图暂不可用，地点与来源信息仍可在下方查看。</p><p v-if="error">{{ error }}</p></div></template>
<script setup lang="ts">
import { onMounted, onUnmounted, ref, watch } from 'vue'
import AMapLoader from '@amap/amap-jsapi-loader'
const props = defineProps<{ places: { id: string; name: string; longitude: number; latitude: number }[]; order?: { place_id: string; label: string }[] }>()
const key = import.meta.env.VITE_AMAP_API_KEY || ''
const container = ref<HTMLDivElement | null>(null), error = ref('')
let map: any = null
let destroyed = false
let renderVersion = 0
async function render() {
  const token = ++renderVersion
  if (!key || !container.value || !props.places.length) { map?.destroy(); map = null; return }
  error.value = ''
  try {
    const security = import.meta.env.VITE_AMAP_SECURITY_JS_CODE
    if (security) (window as any)._AMapSecurityConfig = { securityJsCode: security }
    const AMap = await AMapLoader.load({ key, version: '2.0' })
    if (destroyed || token !== renderVersion || !container.value) return
    map?.destroy()
    map = new AMap.Map(container.value, { zoom: 12, center: [props.places[0].longitude, props.places[0].latitude] })
    const markers = props.places.map(place => {
      const label = document.createElement('div'); label.textContent = `${props.order?.filter(p => p.place_id === place.id).map(p => p.label).join(' / ') || ''} ${place.name}`.trim()
      label.style.cssText = 'background:white;padding:5px 8px;border:1px solid #acc8ba;border-radius:6px;white-space:nowrap'
      return new AMap.Marker({ position: [place.longitude, place.latitude], content: label })
    })
    map.add(markers); map.setFitView(markers)
  } catch { if (!destroyed && token === renderVersion) error.value = '地图加载失败，请检查地图配置。' }
}
onMounted(render)
watch(() => [props.places, props.order], render, { deep: true, flush: 'post' })
onUnmounted(() => { destroyed = true; renderVersion++; map?.destroy() })
</script>
<style scoped>.trip-map{height:340px;border-radius:16px;overflow:hidden}</style>
