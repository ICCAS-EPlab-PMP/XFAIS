<script setup lang="ts">
/**
 * Tiny SVG sparkline of one batch curve (2026-11-25 user request: 「需要有
 * 缩略图切片，用户点开后可直接看」). Grey = data, blue = fitted curve when
 * the batch has one. Min-max scaled; decimated to ≤ ~360 points.
 * B3 (2026-11-25 user request: 「缩略图显示原始曲线」): the raw line always
 * draws the COMPLETE original curve and honours only the file-level `mask`;
 * the batch fit window is a separate `fitMask` that applies to the FIT line
 * alone — the old single-mask wiring clipped the raw curve to the fit window.
 */
import { computed } from 'vue'

const props = defineProps<{
  x: Float64Array
  y: Float64Array
  /** Fitted curve over the same x; null/undefined while the curve is un-fitted. */
  fit?: Float64Array | null
  /** File-level mask for the RAW line (1 = keep; gaps break the line). */
  mask?: Uint8Array | null
  /** Fit-window mask — used by the FIT line only (batch fitting window). */
  fitMask?: Uint8Array | null
}>()

const W = 224
const H = 104
const PAD = 6

const paths = computed(() => {
  const x = props.x
  const y = props.y
  const n = Math.min(x.length, y.length)
  if (n < 2) return null
  const fit = props.fit && props.fit.length >= n ? props.fit : null
  const mask = props.mask && props.mask.length >= n ? props.mask : null
  // B3: the fit line follows the fit window; the raw line never does.
  // 拟合线用拟合窗口掩膜；原始线只用文件级掩膜（始终完整）。
  const fmask = props.fitMask && props.fitMask.length >= n ? props.fitMask : mask

  let lo = Number.POSITIVE_INFINITY
  let hi = Number.NEGATIVE_INFINITY
  // Scale from the RAW data only: including the fit curve in the range would
  // re-scale (and move) the raw path the moment a fit arrives — the raw
  // sparkline must stay pixel-identical across a fit; the fit line is simply
  // clipped by the svg viewport when it pokes past the data range.
  // 缩放只按原始数据：把拟合曲线计入量程会让原始线在拟合到达瞬间整体变形；
  // 拟合线超出数据量程的部分由 svg 视口裁掉即可。
  for (let i = 0; i < n; i++) {
    if (mask && mask[i] === 0) continue
    const v = y[i]!
    if (Number.isFinite(v)) {
      if (v < lo) lo = v
      if (v > hi) hi = v
    }
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return null
  if (hi - lo < Math.abs(hi) * 1e-12) {
    lo -= 1
    hi += 1
  }
  const pad = (hi - lo) * 0.06
  lo -= pad
  hi += pad
  let x0 = x[0]!
  let x1 = x[n - 1]!
  if (x1 < x0) {
    const t = x0
    x0 = x1
    x1 = t
  }
  if (!(x1 > x0)) return null
  const kx = (W - 2 * PAD) / (x1 - x0)
  const ky = (H - 2 * PAD) / (hi - lo)
  const stride = Math.max(1, Math.floor(n / 360))

  const line = (vals: ArrayLike<number>, m: Uint8Array | null): string => {
    let d = ''
    let pen = false
    for (let i = 0; i < n; i += stride) {
      if (m && m[i] === 0) {
        pen = false
        continue
      }
      const v = vals[i]!
      if (!Number.isFinite(v)) {
        pen = false
        continue
      }
      const px = PAD + (x[i]! - x0) * kx
      const py = H - PAD - (v - lo) * ky
      d += (pen ? 'L' : 'M') + px.toFixed(1) + ' ' + py.toFixed(1)
      pen = true
    }
    return d
  }

  return { data: line(y, mask), fit: fit ? line(fit, fmask) : '' }
})
</script>

<template>
  <svg
    class="curve-thumb"
    :viewBox="`0 0 ${W} ${H}`"
    preserveAspectRatio="none"
    aria-hidden="true"
  >
    <rect class="frame" :x="0.5" :y="0.5" :width="W - 1" :height="H - 1" rx="3" />
    <path v-if="paths" class="raw" :d="paths.data" />
    <path v-if="paths && paths.fit" class="fit" :d="paths.fit" />
    <text v-else-if="!paths" class="none" :x="W / 2" :y="H / 2">无数据</text>
  </svg>
</template>

<style scoped>
.curve-thumb {
  display: block;
  width: 100%;
  height: auto;
}
.frame {
  fill: var(--bg-1);
  stroke: var(--border);
}
.raw {
  fill: none;
  stroke: var(--chart-data, #475569);
  stroke-width: 1.1;
  stroke-linejoin: round;
  vector-effect: non-scaling-stroke;
}
.fit {
  fill: none;
  stroke: var(--chart-fit, #1e40af);
  stroke-width: 1.5;
  stroke-linejoin: round;
  vector-effect: non-scaling-stroke;
}
.none {
  fill: var(--text-3);
  font-size: 11px;
  text-anchor: middle;
}
</style>
