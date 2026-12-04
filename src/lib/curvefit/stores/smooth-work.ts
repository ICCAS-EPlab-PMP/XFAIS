/**
 * Smoothing with a LIVE preview (2026-11-25 user request).
 *
 * 「平滑需要考虑进入数据的下方，希望用户设定参数时候可以直观看到平滑效果」
 *
 * Smoothing used to live in a modal dialog whose only feedback was a text
 * line ("window = 11, poly = 3"); the effect became visible after 「应用」
 * had already replaced the data column. Now the controls sit in the 数据
 * step panel (below the data info) and every parameter change draws the
 * smoothed curve over the raw data on the chart. Nothing is written to the
 * data column until 「应用平滑」 — which stays undoable.
 * 平滑原先是模态对话框，唯一的反馈是一行文字（"window = 11, poly = 3"），效果要
 * 到「应用」替换数据列之后才看得到。现在控件位于「数据」步面板（数据信息下方），
 * 每次改参数都在图上把平滑后的曲线叠在原始数据上；点「应用平滑」之前绝不改动
 * 数据列（应用后仍可撤销）。
 */
import { reactive, shallowRef, watch } from 'vue'
import type { SmoothMethod, SmoothOptions } from '@/lib/pwcore/shared/types'
import { smoothData } from '../core-bridge/engine'
import { useSpectrum } from './spectrum'
import { useUi } from './ui'
import { pushCommand } from './undo'
import { pushToast } from './toast'
import { revokeCurves } from './fit'
import { clearResults } from './peaks'

export const SMOOTH_LABELS: Record<SmoothMethod, string> = {
  sg: 'Savitzky-Golay',
  movavg: '移动平均',
  fftLowpass: 'FFT 低通',
}

/** Parameters + whether a preview is on screen (module level: view preference). */
export const smoothWork = reactive({
  method: 'sg' as SmoothMethod,
  window: 11,
  polyOrder: 3,
  cutoff: 0.2,
  active: false,
})

/**
 * Smoothed copy of the current y column (raw-index aligned); null = no
 * preview. The chart subscribes to it (PlotArea → PlotController).
 */
export const smoothPreview = shallowRef<Float64Array | null>(null)

/** Effective options — the same clamps the former dialog applied. */
export function smoothOptions(): SmoothOptions {
  return {
    method: smoothWork.method,
    window: Math.max(3, Math.round(smoothWork.window) | 1),
    polyOrder: Math.min(6, Math.max(2, Math.round(smoothWork.polyOrder))),
    cutoff: Math.min(1, Math.max(0.01, smoothWork.cutoff)),
  }
}

function runSmooth(): Float64Array | null {
  const yv = useSpectrum().y.value
  if (!yv) return null
  let ny: Float64Array
  try {
    ny = smoothData(yv, smoothOptions())
  } catch {
    return null
  }
  return ny.length === yv.length ? ny : null
}

function computePreview(): void {
  smoothPreview.value = smoothWork.active ? runSmooth() : null
}

let timer: number | null = null
function schedulePreview(): void {
  if (timer !== null) window.clearTimeout(timer)
  timer = window.setTimeout(() => {
    timer = null
    computePreview()
  }, 30)
}

// Touching any PARAMETER switches the preview on: the whole point is to see
// the effect while setting it. `active` is watched separately — folding it
// into the same source would make cancelSmooth() (active → false) re-arm
// the preview one tick later.
watch(
  () => [smoothWork.method, smoothWork.window, smoothWork.polyOrder, smoothWork.cutoff],
  () => {
    if (!smoothWork.active && useSpectrum().ready.value) smoothWork.active = true
    else schedulePreview()
  },
)
watch(
  () => smoothWork.active,
  () => schedulePreview(),
)

/** Start previewing (optionally with a given method) on the 数据 step. */
export function openSmooth(method?: SmoothMethod): void {
  if (!useSpectrum().ready.value) {
    pushToast('warn', '没有数据：请先导入数据')
    return
  }
  if (method) smoothWork.method = method
  smoothWork.active = true
  useUi().step.value = 'data'
  computePreview()
}

/** Drop the preview; the data column is untouched. */
export function cancelSmooth(): void {
  smoothWork.active = false
  if (timer !== null) {
    window.clearTimeout(timer)
    timer = null
  }
  smoothPreview.value = null
}

/**
 * Replace the data column with the smoothed curve (undoable). Fit results
 * belong to the previous column and are revoked, as before.
 */
export function applySmooth(): void {
  const sp = useSpectrum()
  const yv = sp.y.value
  if (!yv) {
    pushToast('warn', '没有数据')
    return
  }
  // Compute from the CURRENT parameters: the preview may still be debounced.
  const ny = runSmooth()
  if (!ny) {
    pushToast('error', `平滑失败：${SMOOTH_LABELS[smoothWork.method]}未返回有效结果`)
    return
  }
  const label = SMOOTH_LABELS[smoothWork.method]
  const old = sp.replaceY(ny)
  revokeCurves()
  clearResults()
  if (old) {
    pushCommand({
      label: `${label} 平滑`,
      undo: () => {
        sp.restoreY(old)
        revokeCurves()
        clearResults()
      },
      redo: () => {
        sp.restoreY(ny)
        revokeCurves()
        clearResults()
      },
    })
  }
  pushToast('success', `${label} 平滑已应用（Ctrl+Z 可撤销）`)
  cancelSmooth()
}

export function useSmooth() {
  return { smoothWork, smoothPreview, smoothOptions, openSmooth, cancelSmooth, applySmooth }
}
