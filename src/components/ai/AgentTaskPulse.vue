<script setup lang="ts">
/**
 * AgentTaskPulse.vue — Foreground-task pulse card (AI build only).
 *
 * When the user chooses 前台展示 for a task an external agent triggered, the
 * backend mirrors the task's own frames (progress / processed-image PNGs /
 * result) into the page; this card renders them live: progress bar, current
 * file, processed images and a quick preview of the result curve. Closing the
 * card only hides the view — the task keeps running either way.
 *
 * 前台任务浮窗（仅 AI 构建）：外部 agent 触发的任务被选择「前台展示」后，
 * 后端把任务自身的进度/处理图像/结果帧镜像到页面，此卡片实时呈现进度条、
 * 当前文件、处理后的图像与结果曲线预览。关闭卡片仅隐藏视图，不影响任务。
 */

import { computed } from 'vue'
import { navTitle } from '@/ai/context'
import { agentTaskPulse, dismissAgentTaskPulse } from '@/lib/agentLink'

const pulse = agentTaskPulse

/** Backend route ids are snake_case; nav catalog names are kebab-case. */
const ROUTE_ALIASES: Record<string, string> = {
  integrate1d: 'integrate-1d',
  integrate_1d: 'integrate-1d',
}

/** Friendly module name for the running task (falls back to the route id). */
const routeLabel = computed(() => {
  const raw = pulse.value?.route ?? ''
  if (!raw) return '处理中'
  return navTitle(ROUTE_ALIASES[raw] ?? raw.replace(/_/g, '-'))
})

const percent = computed(() => {
  const value = pulse.value?.progress ?? 0
  return Math.round(Math.max(0, Math.min(1, value)) * 100)
})

const statusText = computed(() => {
  const state = pulse.value
  if (!state) return ''
  if (state.status === 'running') return '运行中'
  if (state.status === 'done') return '已完成'
  return '失败'
})

/** Preview path for the result curve (viewBox 0 0 100 40, y inverted). */
const previewPath = computed(() => {
  const series = pulse.value?.series
  if (!series || series.x.length < 2) return ''
  const xs = series.x
  const ys = series.y
  let xMin = Infinity
  let xMax = -Infinity
  let yMin = Infinity
  let yMax = -Infinity
  for (let i = 0; i < xs.length; i += 1) {
    if (!Number.isFinite(xs[i]) || !Number.isFinite(ys[i])) continue
    xMin = Math.min(xMin, xs[i])
    xMax = Math.max(xMax, xs[i])
    yMin = Math.min(yMin, ys[i])
    yMax = Math.max(yMax, ys[i])
  }
  if (!Number.isFinite(xMin) || xMax - xMin <= 0) return ''
  const ySpan = yMax - yMin > 0 ? yMax - yMin : 1
  const points: string[] = []
  for (let i = 0; i < xs.length; i += 1) {
    if (!Number.isFinite(xs[i]) || !Number.isFinite(ys[i])) continue
    const px = ((xs[i] - xMin) / (xMax - xMin)) * 100
    const py = 38 - ((ys[i] - yMin) / ySpan) * 36
    points.push(`${px.toFixed(2)},${py.toFixed(2)}`)
  }
  return points.length >= 2 ? `M${points.join('L')}` : ''
})
</script>

<template>
  <Teleport to="body">
    <div v-if="pulse" class="agp-card" role="status" aria-live="polite">
      <div class="agp-head">
        <span class="agp-dot" :class="`agp-dot--${pulse.status}`" />
        <span class="agp-title">AI 任务 · {{ routeLabel }}</span>
        <span class="agp-state">{{ statusText }}</span>
        <button type="button" class="agp-close" title="收起（任务继续运行）" @click="dismissAgentTaskPulse()">
          ×
        </button>
      </div>

      <div class="agp-bar" :class="{ 'agp-bar--done': pulse.status !== 'running' }">
        <div class="agp-bar-fill" :style="{ width: `${percent}%` }" />
      </div>

      <div class="agp-line">
        <span class="agp-percent">{{ percent }}%</span>
        <span class="agp-message">{{ pulse.message }}</span>
      </div>

      <div v-if="pulse.images.length" class="agp-images">
        <img
          v-for="(src, index) in pulse.images"
          :key="index"
          :src="src"
          class="agp-image"
          alt="AI 任务处理图像"
        />
      </div>

      <div v-if="previewPath" class="agp-chart">
        <div class="agp-chart-label">{{ pulse.series?.label || '结果曲线' }}</div>
        <svg viewBox="0 0 100 40" preserveAspectRatio="none" class="agp-svg">
          <path :d="previewPath" fill="none" stroke="currentColor" stroke-width="0.7" vector-effect="non-scaling-stroke" />
        </svg>
      </div>

      <div v-if="pulse.summary" class="agp-summary">{{ pulse.summary }}</div>
    </div>
  </Teleport>
</template>

<style scoped>
/* Bottom-left: the AI fab and the agent glow already occupy the bottom-right.
 * 左下角：右下角已被 AI 悬浮球与 agent 边缘光占用。 */
.agp-card {
  position: fixed;
  left: 18px;
  bottom: 18px;
  width: 320px;
  max-height: 62vh;
  overflow-y: auto;
  background: var(--surface-1, #ffffff);
  color: var(--text-1, #0f172a);
  border: 1px solid rgba(37, 99, 235, 0.28);
  border-radius: 10px;
  box-shadow: 0 12px 34px rgba(15, 23, 42, 0.18);
  padding: 10px 12px 12px;
  z-index: 9400;
  font-size: 12.5px;
}

.agp-head {
  display: flex;
  align-items: center;
  gap: 7px;
  margin-bottom: 8px;
}

.agp-dot {
  width: 8px;
  height: 8px;
  border-radius: 50%;
  background: #2563eb;
  flex: none;
}

.agp-dot--done {
  background: #16a34a;
}

.agp-dot--error {
  background: #dc2626;
}

.agp-dot--running {
  animation: agp-blink 1.4s ease-in-out infinite;
}

@keyframes agp-blink {
  0%, 100% { opacity: 0.35; }
  50% { opacity: 1; }
}

.agp-title {
  font-weight: 600;
  font-size: 12.5px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
  flex: 1;
  min-width: 0;
}

.agp-state {
  color: var(--text-2, #475569);
  font-size: 11.5px;
  flex: none;
}

.agp-close {
  border: none;
  background: transparent;
  color: var(--text-2, #475569);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
  padding: 0 2px;
}

.agp-close:hover {
  color: var(--text-1, #0f172a);
}

.agp-bar {
  height: 5px;
  border-radius: 3px;
  background: rgba(37, 99, 235, 0.14);
  overflow: hidden;
}

.agp-bar-fill {
  height: 100%;
  background: #2563eb;
  transition: width 0.25s ease;
}

.agp-bar--done .agp-bar-fill {
  background: #16a34a;
}

.agp-line {
  display: flex;
  gap: 8px;
  margin-top: 6px;
  color: var(--text-2, #475569);
  align-items: baseline;
}

.agp-percent {
  font-variant-numeric: tabular-nums;
  flex: none;
}

.agp-message {
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.agp-images {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 6px;
  margin-top: 8px;
}

.agp-image {
  width: 100%;
  max-height: 132px;
  object-fit: contain;
  border: 1px solid rgba(15, 23, 42, 0.1);
  border-radius: 6px;
  background: #f8fafc;
}

.agp-chart {
  margin-top: 8px;
  color: #1d4ed8;
}

.agp-chart-label {
  font-size: 11px;
  color: var(--text-2, #475569);
  margin-bottom: 2px;
  white-space: nowrap;
  overflow: hidden;
  text-overflow: ellipsis;
}

.agp-svg {
  width: 100%;
  height: 90px;
  display: block;
}

.agp-summary {
  margin-top: 8px;
  padding-top: 7px;
  border-top: 1px dashed rgba(15, 23, 42, 0.12);
  color: var(--text-2, #475569);
  word-break: break-word;
}
</style>
