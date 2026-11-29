<script setup lang="ts">
import 'uplot/dist/uPlot.min.css'
/**
 * Central charts: main uPlot (data/fit/baseline/peaks) + residual uPlot with
 * shared x, plus the PlotController that owns rendering & interaction.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import EmptyState from './EmptyState.vue'
import AppIcon from './AppIcon.vue'
import HelpTip from './HelpTip.vue'
import { PlotController } from '@/lib/curvefit/chart/plotController'
import { useSpectrum } from '@/lib/curvefit/stores/spectrum'
import { useFit } from '@/lib/curvefit/stores/fit'
import { usePeaks } from '@/lib/curvefit/stores/peaks'
import { useBaselineWork } from '@/lib/curvefit/stores/baseline-work'
import { smoothPreview } from '@/lib/curvefit/stores/smooth-work'
import { useTheme } from '@/lib/curvefit/stores/theme'
import { useUi } from '@/lib/curvefit/stores/ui'
import { importFromPlatform, loadDemoSet } from '@/lib/curvefit/stores/session'

const sp = useSpectrum()
const fit = useFit()
const pk = usePeaks()
const blWork = useBaselineWork()
const theme = useTheme()
const ui = useUi()

const mainEl = ref<HTMLElement | null>(null)
const residEl = ref<HTMLElement | null>(null)
const legendEl = ref<HTMLElement | null>(null)
let ctrl: PlotController | null = null

const initController = (): void => {
  if (ctrl || !mainEl.value || !residEl.value) return
  ctrl = new PlotController(mainEl.value, residEl.value, legendEl.value)
  ctrl.attach()
  ui.chart.value = ctrl
  // A smoothing preview requested before the chart hosts existed.
  ctrl.setSmoothPreview(smoothPreview.value)
}

onMounted(() => initController())

// The chart hosts only exist once data arrives (v-if branch above), long after
// this component mounted — initialize the controller at that moment too.
watch(
  [mainEl, residEl, legendEl],
  () => initController(),
  { flush: 'post' },
)

onBeforeUnmount(() => {
  ctrl?.destroy()
  ctrl = null
  ui.chart.value = null
})

// --- store → controller wiring ---------------------------------------------

// A new data TABLE resets the view; everything else (peak added/removed,
// theme, display toggles) keeps the user's zoom — see PlotController.rebuild.
watch(
  [
    () => sp.dataVersion.value,
    () => pk.structureVersion.value,
    () => theme.mode.value,
    () => ui.subtractPreview.value,
    () => ui.showPoints.value,
  ],
  ([dv], [pv]) => ctrl?.rebuild(dv === pv),
)

// A new y column (import, smoothing, baseline subtraction/undo) invalidates
// the 自动拟合 Baseline point set: it belongs to the previous data table.
// / 新数据表作废旧的点集（索引语义）。
watch(() => sp.dataVersion.value, () => {
  blWork.clear()
})

// Live smoothing preview (数据 step): a series that appears only while it is
// on screen; the controller keeps the view range across that rebuild.
watch(
  () => smoothPreview.value,
  (arr) => ctrl?.setSmoothPreview(arr),
)

watch(
  [
    () => pk.curvesVersion.value,
    () => fit.curvesTick.value,
    () => blWork.version.value,
    // Mask flips change the DATA column (excluded points become null gaps),
    // so they must repaint the series, not just the overlay.
    // 掩膜变化会改变数据列（排除点变为 null 断口），必须重推数据而不只是重画叠加层。
    () => sp.maskVersion.value,
  ],
  () => {
    ctrl?.refreshChart(false)
  },
)

watch(
  [
    () => pk.selectedId.value,
    () => ui.step.value,
    () => ui.popover.value,
  ],
  () => ctrl?.drawOverlay(),
)

const hasData = computed(() => sp.ready.value)

/** Restore the view to the whole data range (button above the chart). */
function resetView(): void {
  ctrl?.resetView()
}

/**
 * Gesture vocabulary of the main chart — shown on the ? icon next to the
 * view-reset button. 图区手势说明：视窗复位按钮旁的 ? 图标。
 */
const GESTURE_HELP =
  '滚轮：只缩放横轴（y 轴不动）。右键 / 双击图区 / 「复位视窗」：恢复到整个数据区域（y 轴按数据定范围，拟合跑飞也不会压扁数据）。' +
  '数据 / 基线步：右拖排除段，左拖恢复；基线检测后单击选点。放峰步：左键单击放峰。' +
  '拟合 / 报告步：左键单击空白也可放峰，沿用此处的默认峰形与峰宽；Alt+单击数据点 = 排除（各步通用）。' +
  '锚点：单击主锚 = 峰调整；Alt+单击主锚 = 停用/启用；拖动锚点 = 峰位/幅值/峰宽/形状。'
</script>

<template>
  <section class="plot-area">
    <template v-if="hasData">
      <div class="chart-block main">
        <div class="chart-label">
          <span class="lbl">数据 / 拟合</span>
          <!-- Always-visible view reset (2026-11-25 user request): a failed
               fit could wreck the y axis with no way back. / 常驻的视窗复位
               按钮：此前错误拟合把 y 轴拉坏后无法恢复。 -->
          <button
            class="btn sm reset-btn"
            type="button"
            title="恢复视窗到数据区域（图内右键 / 双击同效）"
            data-ai-id="curvefit:reset-view"
            @click="resetView"
          >
            <AppIcon name="restore2" :size="12" />复位视窗
          </button>
          <HelpTip :size="15" :text="GESTURE_HELP" />
          <div ref="legendEl" class="pf-legend" />
        </div>
        <div ref="mainEl" class="chart-host" />
      </div>
      <div class="chart-block resid">
        <div class="chart-label"><span class="lbl">残差 Residual</span></div>
        <div ref="residEl" class="chart-host" />
      </div>
    </template>
    <EmptyState v-else @import="importFromPlatform" @demo="loadDemoSet('chrom')" />
  </section>
</template>

<style scoped>
.plot-area {
  flex: 1;
  min-width: 0;
  min-height: 0;
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px 10px 6px;
}
.chart-block {
  position: relative;
  display: flex;
  flex-direction: column;
  background: var(--bg-1);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  overflow: hidden;
  min-height: 0;
  transition: background-color var(--speed) ease, border-color var(--speed) ease;
}
.chart-block.main {
  flex: 72 1 0;
}
.chart-block.resid {
  flex: 28 1 0;
}
.chart-label {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 0 12px;
  font-size: var(--fs-small);
  font-weight: 600;
  letter-spacing: 0.04em;
  color: var(--text-2);
  user-select: none;
  /* FIXED height, on purpose (2026-11-25). The row hosts the uPlot legend,
     which grows with the number of peak series. It used to be `min-height`
     only: from the 5th peak on the legend wrapped to a second line (a third
     from the 11th) and every wrap took 14–19 px away from the plot — the
     chart jumped each time, and a chart rebuilt in that moment was laid out
     with the previous height and only resized a frame later. Measured:
     plot 439 → 425 → 406 px. That is the 「放峰多后锚点位置偏离」 report.
     标题行高度固定：图例随峰数增长，以前只有 min-height——第 5 个峰起图例折到
     第二行（第 11 个起第三行），每折一行图表区就矮 14–19 px，整图跳动，且此刻
     重建的图表先按旧高度布局、下一帧才被改尺寸（实测 439 → 425 → 406 px），
     即用户报告的「放峰多后锚点位置偏离」。 */
  height: 30px;
  min-height: 30px;
  overflow: hidden;
}
.chart-label .lbl {
  flex: none;
}
.reset-btn {
  flex: none;
}
/* The label row sits at the top of the workbench shell (overflow hidden):
   open the bubble DOWNWARD and right-aligned so it is never clipped. */
.chart-label :deep(.help-pop) {
  left: auto;
  right: 0;
  top: calc(100% + 7px);
  bottom: auto;
  width: 300px;
  max-width: 300px;
  transform: translateY(2px);
  z-index: 80;
}
.chart-label :deep(.help:hover .help-pop),
.chart-label :deep(.help:focus-visible .help-pop) {
  transform: translateY(0);
}
.chart-host {
  flex: 1;
  min-height: 0;
  position: relative;
}

/* uPlot legend re-parented into the header row (never steals plot height):
   ONE line that scrolls sideways — it must never wrap and grow the row. */
.pf-legend {
  margin-left: auto;
  flex: 0 1 auto;
  min-width: 0;
  height: 19px;
  white-space: nowrap;
  overflow-x: auto;
  overflow-y: hidden;
  /* no scrollbar: it would add 10 px to the row the moment the legend overflows */
  scrollbar-width: none;
}
.pf-legend::-webkit-scrollbar {
  display: none;
}
.pf-legend :deep(.u-legend) {
  display: block;
  font-size: var(--fs-small);
  line-height: 16px;
  margin: 0;
  padding: 0;
}
/* the table is the flex row — the <tr>s are its items, so nothing can wrap */
.pf-legend :deep(.u-legend table) {
  display: flex;
  flex-wrap: nowrap;
  width: max-content;
}
.pf-legend :deep(.u-legend tr) {
  display: block;
  flex: none;
}
.pf-legend :deep(.u-legend tr.u-series:first-child) {
  display: none; /* the x "series" row */
}
.pf-legend :deep(.u-legend th) {
  display: inline-flex;
  align-items: center;
  height: 16px;
  padding: 1px 8px 1px 0;
  font-weight: 400;
  color: var(--text-2);
  white-space: nowrap;
  cursor: pointer;
}
.pf-legend :deep(.u-legend th:hover) {
  color: var(--text-1);
}
.pf-legend :deep(.u-legend .u-marker) {
  width: 12px;
  height: 2px;
  margin-right: 5px;
  border-radius: 1px;
}
.pf-legend :deep(.u-legend td) {
  display: none; /* live values off (legend.live = false) */
}
.pf-legend :deep(.u-legend tr.u-off th) {
  color: var(--text-3);
  text-decoration: line-through;
}
</style>
