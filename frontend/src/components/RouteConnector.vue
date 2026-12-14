<template>
  <div class="route-connector" :class="{ 'route-connector--pending': !leg }">
    <span class="connector-line" aria-hidden="true" />
    <div v-if="leg" class="connector-pill">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path d="M12 5v14M7 14l5 5 5-5" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
      <span>{{ modeLabel }}</span>
      <span class="dot">·</span>
      <strong>{{ Math.ceil(leg.duration_minutes) }} 分钟</strong>
      <span class="dot">·</span>
      <span>{{ (leg.distance_meters / 1000).toFixed(1) }} 公里</span>
    </div>
    <div v-else class="connector-pill connector-pill--pending">
      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden="true">
        <path d="M4 12a8 8 0 0 1 13.7-5.6M20 12a8 8 0 0 1-13.7 5.6" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
      </svg>
      <span>顺序或地点已变动 · 重规划后重新实查路线</span>
    </div>
  </div>
</template>

<script setup lang="ts">
import { computed } from 'vue'
import type { RouteLeg } from '@/services/tripsV2'

const props = defineProps<{ leg: RouteLeg | null }>()
const modes: Record<string, string> = { transit: '公共交通', driving: '驾车', walking: '步行' }
const modeLabel = computed(() => (props.leg ? modes[props.leg.mode] || props.leg.mode : ''))
</script>

<style scoped>
.route-connector {
  position: relative;
  display: flex;
  align-items: center;
  padding: 7px 0 7px 38px;
}

.connector-line {
  position: absolute;
  left: 22px;
  top: 0;
  bottom: 0;
  width: 2px;
  background: linear-gradient(180deg, rgba(131, 184, 240, 0.35), rgba(45, 134, 231, 0.55), rgba(131, 184, 240, 0.35));
}

.route-connector--pending .connector-line {
  background: repeating-linear-gradient(
    to bottom,
    rgba(245, 158, 11, 0.72) 0,
    rgba(245, 158, 11, 0.72) 4px,
    transparent 4px,
    transparent 8px
  );
}

.connector-pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 13px;
  border-radius: 999px;
  background: rgba(255, 255, 255, 0.78);
  border: 1px solid rgba(190, 219, 248, 0.78);
  box-shadow: 0 4px 12px rgba(56, 108, 172, 0.07);
  color: var(--brand-primary-deep);
  font-size: 12.5px;
  font-variant-numeric: tabular-nums;
  backdrop-filter: blur(10px);
}

.connector-pill strong {
  font-weight: 700;
}

.dot {
  opacity: 0.45;
}

.connector-pill--pending {
  background: rgba(255, 250, 238, 0.92);
  border: 1px dashed rgba(245, 158, 11, 0.7);
  color: var(--status-warn);
}
</style>
