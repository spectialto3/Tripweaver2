<template>
  <transition name="bar-rise">
    <div v-if="diff.hasChanges" class="replan-bar" role="region" aria-label="待重规划卡片变更">
      <div class="replan-bar__summary">
        <span class="replan-dot" aria-hidden="true" />
        <div class="replan-chips">
          <strong>卡片已调整</strong>
          <span v-for="part in diff.summaryParts" :key="part" class="change-chip">{{ part }}</span>
        </div>
        <label v-if="diff.removedCount > 0" class="exclude-check">
          <input v-model="excludeRemoved" type="checkbox" />
          <span>将移出地点永久排除</span>
        </label>
      </div>

      <div class="replan-bar__controls">
        <input
          v-model="note"
          class="replan-note"
          placeholder="可选补充要求（如：午餐安排在 12:30 左右，下午轻松些）"
          @keyup.enter="!disabled && emit('submit')"
        />
        <a-button :disabled="busy" @click="emit('reset')">撤销全部</a-button>
        <a-button type="primary" :loading="busy" :disabled="disabled" @click="emit('submit')">
          按当前卡片重规划
        </a-button>
      </div>
    </div>
  </transition>
</template>

<script setup lang="ts">
import type { BoardDiffSummary } from '@/services/cardBoard'

defineProps<{
  diff: BoardDiffSummary
  busy: boolean
  disabled: boolean
}>()

const note = defineModel<string>('note', { required: true })
const excludeRemoved = defineModel<boolean>('excludeRemoved', { required: true })

const emit = defineEmits<{
  reset: []
  submit: []
}>()
</script>

<style scoped>
.replan-bar {
  position: sticky;
  bottom: 18px;
  z-index: 35;
  margin-top: 18px;
  padding: 16px 20px;
  border-radius: 24px;
  background: rgba(255, 255, 255, 0.86);
  border: 1px solid rgba(154, 200, 248, 0.78);
  box-shadow: 0 20px 48px rgba(34, 96, 174, 0.2), inset 0 1px 0 rgba(255, 255, 255, 0.96);
  backdrop-filter: blur(24px) saturate(160%);
  -webkit-backdrop-filter: blur(24px) saturate(160%);
  display: grid;
  gap: 12px;
}

.replan-bar__summary {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}

.replan-dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  background: var(--brand-primary);
  box-shadow: 0 0 0 5px rgba(45, 134, 231, 0.16);
}

.replan-chips {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  flex: 1;
  font-size: 14px;
}

.change-chip {
  padding: 2px 11px;
  border-radius: 999px;
  background: rgba(45, 134, 231, 0.12);
  color: var(--brand-primary-deep);
  font-size: 12px;
  font-weight: 700;
}

.exclude-check {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-size: 12.5px;
  color: var(--brand-text-secondary);
  cursor: pointer;
}

.exclude-check input {
  width: auto;
  margin: 0;
}

.replan-bar__controls {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}

.replan-note {
  flex: 1;
  min-width: 220px;
  border: 1px solid rgba(186, 213, 241, 0.62);
  border-radius: 999px;
  padding: 9px 16px;
  font-size: 13.5px;
  background: rgba(240, 247, 255, 0.88);
  color: var(--brand-text);
  transition: background 0.16s, border-color 0.16s, box-shadow 0.16s;
}

.replan-note:focus {
  outline: none;
  background: #ffffff;
  border-color: rgba(45, 134, 231, 0.7);
  box-shadow: 0 0 0 4px rgba(45, 134, 231, 0.14);
}

.bar-rise-enter-active,
.bar-rise-leave-active {
  transition: opacity 0.22s ease, transform 0.22s ease;
}

.bar-rise-enter-from,
.bar-rise-leave-to {
  opacity: 0;
  transform: translateY(14px);
}
</style>
