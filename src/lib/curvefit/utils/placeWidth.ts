/**
 * Placement width (2026-11-25 user request).
 *
 * 「在同一区域现在放峰有越放越宽的问题，需要解决，建议统一使用固定较窄半峰宽」
 *
 * Manually placed peaks all start from ONE FWHM (x units), converted into the
 * chosen function's own width parameters. See `paramsForPlacedPeak` and
 * `estimateNarrowFwhm`; the value itself lives in stores/peaks.ts
 * (`placeFwhmUser` / `placeFwhmAuto`, edited in the 放峰 panel).
 */
import type { ParamValues } from '@/lib/pwcore/shared/types'
import { PEAK_FN_MAP, type PeakFnId } from '@/lib/pwcore/shared/registry'
import { measurePeakGeometry } from '../core-bridge/engine'
import { isAreaParamPeakFn } from '../core-bridge/anchorSolve'

/** Registry keys that scale the peak width (a2 + every `autoWidth` key). */
export function placementWidthKeys(fn: PeakFnId): string[] {
  const meta = PEAK_FN_MAP.get(fn)
  if (!meta) return []
  return meta.params
    .filter((pm) => pm.key !== 'a0' && pm.key !== 'a1' && (pm.key === 'a2' || pm.init === 'autoWidth'))
    .map((pm) => pm.key)
}

/**
 * Initial parameters of a peak of `fn` whose model FWHM is `fwhm` (x units),
 * centred at cx with height cy.
 *
 * The conversion is done by MEASURING the function at unit widths and
 * scaling: robust for every registry shape, including two-width functions
 * (Voigt: σ and the Lorentz HWHM both scale, so the Gaussian/Lorentzian
 * mix keeps its default) and FWHM-parameterised ones (PEARSON7 / GLORSUM,
 * where a2 already IS the FWHM).
 * 通过在单位宽度下实测峰形再缩放来完成换算，对注册表里的每种峰形都成立：
 * 双宽度峰（Voigt 的 σ 与洛伦兹半宽同比例缩放，高斯/洛伦兹混合比保持默认）、
 * 以 FWHM 为参数的峰（PEARSON7 / GLORSUM 的 a2 本身就是 FWHM）。
 */
export function paramsForPlacedPeak(fn: PeakFnId, cx: number, cy: number, fwhm: number | null): ParamValues {
  const meta = PEAK_FN_MAP.get(fn)
  if (!meta) return {}
  const p: ParamValues = {}
  for (const pm of meta.params) {
    if (pm.init === 'clickX') p[pm.key] = cx
    else if (pm.init === 'clickY') p[pm.key] = cy
    else if (typeof pm.init === 'number') p[pm.key] = pm.init
    else p[pm.key] = 1
    if (pm.min !== null && p[pm.key] < pm.min) p[pm.key] = pm.min
    if (pm.max !== null && p[pm.key] > pm.max) p[pm.key] = pm.max
  }
  const widthKeys = placementWidthKeys(fn)
  if (widthKeys.length > 0 && typeof fwhm === 'number' && Number.isFinite(fwhm) && fwhm > 0) {
    const g = measurePeakGeometry(fn, p)
    const unit =
      g.leftHalfX !== null && g.rightHalfX !== null ? g.rightHalfX - g.leftHalfX : Number.NaN
    if (Number.isFinite(unit) && unit > 0) {
      const s = fwhm / unit
      for (const k of widthKeys) {
        const pm = meta.params.find((q) => q.key === k)
        p[k] = pm && pm.min !== null && s < pm.min ? pm.min : s
      }
    }
  }
  // Area-parameterized functions (EMG / GMG / HVL / …): a0 is an area, so the
  // placed peak must pass through the clicked height — rescale a0 to it.
  if (isAreaParamPeakFn(fn) && Number.isFinite(cy)) {
    const g = measurePeakGeometry(fn, p)
    if (Number.isFinite(g.height) && Math.abs(g.height) > 1e-300) {
      const a0 = ((p['a0'] ?? 0) * cy) / g.height
      if (Number.isFinite(a0)) p['a0'] = a0
    }
  }
  return p
}

/**
 * Centred rolling extreme over an odd window of `2·half + 1` samples
 * (monotone deque, O(n)). Non-finite samples are skipped; the first `half`
 * and last `half` windows are clipped to the available samples.
 */
function rollingExtreme(a: ArrayLike<number>, half: number, wantMin: boolean): Float64Array {
  const n = a.length
  const out = new Float64Array(n)
  const idx: number[] = []
  let last = 0
  const better = (i: number, j: number): boolean =>
    wantMin ? a[i]! < a[j]! : a[i]! > a[j]!
  for (let i = 0; i < n + half; i++) {
    if (i < n && Number.isFinite(a[i]!)) {
      while (idx.length > 0 && !better(idx[idx.length - 1]!, i)) idx.pop()
      idx.push(i)
    }
    const c = i - half
    if (c < 0) continue
    while (idx.length > 0 && idx[0]! < c - half) idx.shift()
    // An empty deque means the window holds no finite sample: keep the last
    // finite extreme rather than inventing one.
    if (idx.length > 0) last = a[idx[0]!]!
    out[c] = last
  }
  return out
}

/** Upper bound on the samples the maxima scan works on (work is O(n) anyway). */
const WIDTH_SCAN_SAMPLES = 8000

/**
 * Data-derived default for the placement FWHM: a NARROW value relative to
 * the real features — 0.6 × the median half-height width of the prominent
 * maxima. The background is removed by a morphological opening (rolling
 * minimum, then rolling maximum, 5 % of the range) and the noise calmed by
 * bucket means (≤ 8000 buckets) plus a short moving average. Clamped to
 * [6 samples, span/20]; with no usable maximum, span/100.
 * 放峰峰宽的数据驱动默认值：相对真实特征「较窄」——取显著极大处半高宽的中位数 ×
 * 0.6。背景用形态学开运算（先滚动最小再滚动最大，窗长 5% 跨度）去除，噪声用
 * 分桶均值（≤ 8000 桶）加短窗平均平抑。夹在 [6 个采样点, 跨度/20]；找不到可用
 * 极大时取 跨度/100。
 */
export function estimateNarrowFwhm(x: ArrayLike<number>, y: ArrayLike<number>): number {
  const n = Math.min(x.length, y.length)
  if (n < 5 || !Number.isFinite(x[0]) || !Number.isFinite(x[n - 1]!)) return 1
  const span = Math.abs(x[n - 1]! - x[0]) || 1
  const step = span / (n - 1)
  const floor = Math.min(6 * step, span / 20)
  const top = span / 20
  const none = Math.min(Math.max(span / 100, floor), top)

  const half = Math.max(1, Math.floor(n * 0.025))
  const opened = rollingExtreme(rollingExtreme(y, half, true), half, false)

  // Detrended signal reduced to bucket means (bounds the work AND calms noise).
  const b = Math.max(1, Math.ceil(n / WIDTH_SCAN_SAMPLES))
  const m = Math.ceil(n / b)
  let s = new Float64Array(m)
  const sx = new Float64Array(m)
  for (let k = 0; k < m; k++) {
    const i0 = k * b
    const i1 = Math.min(n, i0 + b)
    let acc = 0
    let cnt = 0
    for (let i = i0; i < i1; i++) {
      if (!Number.isFinite(y[i]!)) continue
      acc += y[i]! - opened[i]!
      cnt++
    }
    s[k] = cnt > 0 ? acc / cnt : 0
    sx[k] = x[Math.min(n - 1, i0 + ((i1 - i0) >> 1))]!
  }
  // Short moving average (≈ 0.5 % of the range) so noise spikes are no maxima.
  const r = Math.max(1, Math.round(m / 400))
  if (r > 1) {
    const sm = new Float64Array(m)
    let acc = 0
    let cnt = 0
    let lo = 0
    for (let i = 0; i < m; i++) {
      acc += s[i]!
      cnt++
      while (i - lo > r) {
        acc -= s[lo]!
        cnt--
        lo++
      }
      const hi = Math.min(m - 1, i + r)
      let ahead = 0
      let aheadCnt = 0
      for (let j = i + 1; j <= hi; j++) {
        ahead += s[j]!
        aheadCnt++
      }
      sm[i] = (acc + ahead) / (cnt + aheadCnt)
    }
    s = sm
  }
  let dmax = Number.NEGATIVE_INFINITY
  for (let k = 0; k < m; k++) if (s[k]! > dmax) dmax = s[k]!
  if (!(dmax > 0) || !Number.isFinite(dmax)) return none

  const lim = Math.max(1, Math.floor(m / 5))
  const widths: number[] = []
  for (let i = 1; i < m - 1; i++) {
    const v = s[i]!
    if (!(v > s[i - 1]! && v >= s[i + 1]! && v >= 0.25 * dmax)) continue
    const halfLevel = v / 2
    let l = i
    while (l > Math.max(0, i - lim) && s[l - 1]! > halfLevel) l--
    let rr = i
    while (rr < Math.min(m - 1, i + lim) && s[rr + 1]! > halfLevel) rr++
    if (l === i && rr === i) continue
    const w = Math.max(Math.abs(sx[rr]! - sx[l]!), b * step)
    if (Number.isFinite(w) && w > 0) widths.push(w)
  }
  if (widths.length === 0) return none
  widths.sort((a, c) => a - c)
  const median = widths[widths.length >> 1]!
  return Math.min(Math.max(median * 0.6, floor), top)
}
