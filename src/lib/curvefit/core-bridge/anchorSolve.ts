/**
 * Anchor-drag inverse solve (X-FAIS interaction layer, 2026-11-25).
 *
 * WHY THIS EXISTS — the REPRODUCED failures of the ported solver
 * (`pwcore/core/geometry.ts · solveAnchorDrag`) on the shapes this app uses
 * most (Gaussian / Voigt):
 *
 *  1. 「锚点不跟随鼠标」: for a half-height anchor it asked for BOTH "this
 *     flank lands on the pointer" AND "the opposite flank stays put". A
 *     mirror-symmetric function cannot satisfy both — the least-squares
 *     compromise stops the dragged anchor part-way (≈60 % of the travel for
 *     the default weights) and drags the opposite anchor inward with it.
 *  2. 「翻转」: the two residuals are contradictory, so the Gauss–Newton step
 *     is free to slide along the null direction (one Voigt width to the floor
 *     while the other grows); once ANY width key dropped under the
 *     data-resolvable floor the drag source discarded the whole solve and
 *     snapped the peak back to its drag-start width.
 *  3. 「滞后感太强」: 10 LM iterations × (1 + k + 1) geometry measurements per
 *     pointer frame, each ~400 allocating evaluations.
 *
 * What this module does instead:
 *  - symmetric peak + half anchor  → scale the width keys by the exact
 *    half-width ratio (closed form: these families are homogeneous in their
 *    widths), confirm with ONE measurement, refine only if a width key is
 *    locked. The dragged anchor lands on the pointer; the opposite one
 *    mirrors — which is the only thing a symmetric peak can do.
 *  - asymmetric peak + half anchor → LM over its free shape keys, seeded by
 *    that same uniform scale (both residuals are satisfiable here).
 *  - quarter (FW25) anchor → with ≥ 2 free keys: hold the half crossing and
 *    move the quarter crossing (shape); with one free key it is a width
 *    handle and scales the whole peak.
 *  - never returns a non-finite value and never widens/narrows a key past
 *    its registry bounds; floor clamping is the caller's job.
 *
 * 锚点拖动反解（X-FAIS 交互层）。移植版反解对对称峰（高斯/Voigt）同时要求
 * 「本侧到位 + 对侧不动」，二者矛盾：锚点只走到一半、对侧跟着动，步长还会沿
 * 零空间漂移，宽度一旦低于数据下限又被整体弹回起点——即用户报告的「不跟手」
 * 与「翻转」。这里对对称峰直接按半宽比例缩放宽度参数（闭式解），一次测量确认；
 * 非对称峰与形状锚再用阻尼高斯–牛顿（以缩放解为初值）。
 */
import type { ParamValues } from '@/lib/pwcore/shared/types'
import { PEAK_FN_MAP, type PeakFnId } from '@/lib/pwcore/shared/registry'
import { measurePeakGeometry, type PeakGeometry } from './engine'

export type ShapeAnchorKind = 'leftHalf' | 'rightHalf' | 'quarter'

export interface AnchorSolveInput {
  fn: PeakFnId
  /** Parameters at drag start (never mutated). */
  startP: ParamValues
  /** Geometry measured at drag start. */
  startGeom: PeakGeometry
  kind: ShapeAnchorKind
  /** Target x under the pointer (data units). */
  targetX: number
  locked: Record<string, boolean>
  /**
   * Warm start for the iterative (LM) path: the previous frame's solution.
   * The solve is still measured against startP / startGeom (the held anchor
   * keeps its DRAG-START position); it only begins nearby — one pointer frame
   * is a small step, so a few iterations land exactly on the pointer.
   * 迭代求解（LM）的热启动初值：上一帧的解。解仍以拖动起点的几何为基准（被保持
   * 的锚点保持其在拖动起点的位置），只是从附近出发——一帧指针位移是很小的一步，
   * 少量迭代即可精确落到指针上。
   */
  seedP?: ParamValues
}

/** Peak functions that are mirror-symmetric about their center a1. */
const SYMMETRIC_FNS = new Set<PeakFnId>([
  'gauss', 'lorentz', 'pearson7', 'voigt', 'glorsum',
  'logistic', 'laplace', 'error', 'student', 'erfcpk',
])

/** a0 is an AREA for these: a width change would sink the peak unless a0 is rescaled. */
const AREA_PARAM_FNS = new Set<PeakFnId>(['emg', 'gmg', 'hvl', 'giddings', 'nlc'])

export function isSymmetricPeakFn(fn: PeakFnId): boolean {
  return SYMMETRIC_FNS.has(fn)
}

export function isAreaParamPeakFn(fn: PeakFnId): boolean {
  return AREA_PARAM_FNS.has(fn)
}

interface FreeKeys {
  /** a2 plus every `autoWidth`-initialised key (secondary widths). */
  width: string[]
  /** Every other unlocked key beyond a0/a1 (pure shape). */
  shape: string[]
}

function freeKeysOf(fn: PeakFnId, p: ParamValues, locked: Record<string, boolean>): FreeKeys {
  const meta = PEAK_FN_MAP.get(fn)
  const out: FreeKeys = { width: [], shape: [] }
  if (!meta) return out
  for (const pm of meta.params) {
    const key = pm.key
    if (key === 'a0' || key === 'a1') continue
    if (locked[key] || typeof p[key] !== 'number' || !Number.isFinite(p[key])) continue
    if (key === 'a2' || pm.init === 'autoWidth') out.width.push(key)
    else out.shape.push(key)
  }
  return out
}

function boundsOf(fn: PeakFnId, key: string): { min: number | null; max: number | null } {
  const pm = PEAK_FN_MAP.get(fn)?.params.find((q) => q.key === key)
  return { min: pm?.min ?? null, max: pm?.max ?? null }
}

function clampKey(fn: PeakFnId, key: string, v: number): number {
  const { min, max } = boundsOf(fn, key)
  let out = v
  if (!Number.isFinite(out)) return 0
  if (min !== null && out < min) out = min
  if (max !== null && out > max) out = max
  return out
}

/** Sum of squares of a residual vector. */
function norm2(r: number[]): number {
  let s = 0
  for (let i = 0; i < r.length; i++) s += r[i]! * r[i]!
  return s
}

/** Gaussian elimination with partial pivoting; null when singular. */
function solveDense(A: number[][], b: number[]): number[] | null {
  const n = b.length
  const m = A.map((row, i) => [...row, b[i]!])
  for (let col = 0; col < n; col++) {
    let piv = col
    for (let r = col + 1; r < n; r++) if (Math.abs(m[r]![col]!) > Math.abs(m[piv]![col]!)) piv = r
    if (!(Math.abs(m[piv]![col]!) > 1e-300)) return null
    if (piv !== col) {
      const tmp = m[piv]!
      m[piv] = m[col]!
      m[col] = tmp
    }
    for (let r = col + 1; r < n; r++) {
      const f = m[r]![col]! / m[col]![col]!
      if (f === 0) continue
      for (let c = col; c <= n; c++) m[r]![c]! -= f * m[col]![c]!
    }
  }
  const x = new Array<number>(n).fill(0)
  for (let r = n - 1; r >= 0; r--) {
    let s = m[r]![n]!
    for (let c = r + 1; c < n; c++) s -= m[r]![c]! * x[c]!
    x[r] = s / m[r]![r]!
  }
  return x
}

/** Residual tolerance: Σ (normalized residual)² below this — the crossings
 *  within ~1e-12 × the width scale (the measurement's own noise floor). */
const RESID_TOL = 1e-24

/**
 * Tiny damped Gauss–Newton over a handful of parameters. Returns the BEST
 * iterate seen (never worse than the start). The Jacobian is recomputed only
 * after an accepted step; a rejected step retries with a larger lambda.
 */
function solveLM(
  fn: PeakFnId,
  x0: ParamValues,
  keys: string[],
  residual: (x: ParamValues) => number[],
  xScale: number,
  maxIter: number,
): ParamValues {
  const k = keys.length
  if (k === 0) return { ...x0 }
  const x: ParamValues = { ...x0 }
  let r0 = residual(x)
  let f = norm2(r0)
  let best: ParamValues = { ...x }
  let bestF = f
  let lambda = 1e-3
  for (let iter = 0; iter < maxIter && f > RESID_TOL; iter++) {
    const m = r0.length
    // Finite-difference Jacobian, J[j][i] = ∂r_i/∂x_j.
    const J: number[][] = []
    for (let j = 0; j < k; j++) {
      const key = keys[j]!
      const scale = Math.max(Math.abs(x[key] ?? 0), xScale * 1e-3, 1e-9)
      const h = 1e-4 * scale
      const backup = x[key] ?? 0
      x[key] = backup + h
      const rp = residual(x)
      x[key] = backup
      J.push(rp.map((v, i) => (v - r0[i]!) / h))
    }
    // Normal equations (JᵀJ + λ·diag) δ = −Jᵀr.
    const JtJ: number[][] = []
    const g: number[] = []
    for (let a = 0; a < k; a++) {
      const row: number[] = []
      let ga = 0
      for (let i = 0; i < m; i++) ga += J[a]![i]! * r0[i]!
      g.push(ga)
      for (let b = 0; b < k; b++) {
        let s = 0
        for (let i = 0; i < m; i++) s += J[a]![i]! * J[b]![i]!
        row.push(s)
      }
      JtJ.push(row)
    }
    let accepted = false
    for (let attempt = 0; attempt < 4 && !accepted; attempt++) {
      const A2 = JtJ.map((row, a) =>
        row.map((v, b) => (a === b ? v + lambda * (v > 0 ? v : 1) : v)),
      )
      const delta = solveDense(A2, g.map((v) => -v))
      if (!delta || !delta.every(Number.isFinite)) {
        lambda *= 10
        continue
      }
      const trial: ParamValues = { ...x }
      for (let a = 0; a < k; a++) trial[keys[a]!] = clampKey(fn, keys[a]!, (x[keys[a]!] ?? 0) + delta[a]!)
      const rt = residual(trial)
      const ft = norm2(rt)
      if (Number.isFinite(ft) && ft < f) {
        for (let a = 0; a < k; a++) x[keys[a]!] = trial[keys[a]!]!
        r0 = rt
        f = ft
        lambda = Math.max(lambda / 10, 1e-12)
        accepted = true
        if (f < bestF) {
          bestF = f
          best = { ...x }
        }
      } else {
        lambda *= 10
      }
    }
    if (!accepted) break
  }
  return best
}

/**
 * Multiplicative 1-D refinement: scale `keys` of `base` by s until the
 * measured distance `measure(out)` equals `want` (`baseDist` is that distance
 * at s = 1, already known by the caller). Exact after one measurement
 * whenever the distance is homogeneous in those keys (true for every
 * symmetric family here); otherwise a damped fixed-point iteration. On
 * failure the keys keep the best scale seen — at worst unchanged.
 */
function scaleToDistance(
  fn: PeakFnId,
  base: ParamValues,
  keys: string[],
  s0: number,
  want: number,
  baseDist: number,
  measure: (g: PeakGeometry) => number,
  out: ParamValues,
): void {
  let s = s0
  let bestS = 1
  let bestErr = Math.abs(baseDist - want)
  for (let iter = 0; iter < 6; iter++) {
    if (!Number.isFinite(s) || !(s > 0)) break
    for (const k of keys) out[k] = clampKey(fn, k, (base[k] ?? 0) * s)
    const got = measure(measurePeakGeometry(fn, out))
    if (!Number.isFinite(got) || !(got > 0)) break
    const err = Math.abs(got - want)
    if (err < bestErr) {
      bestErr = err
      bestS = s
    }
    if (err <= 1e-9 * Math.max(want, got)) return
    // damped update: a single step never moves the scale by more than ×4
    s *= Math.min(4, Math.max(0.25, want / got))
  }
  for (const k of keys) out[k] = clampKey(fn, k, (base[k] ?? 0) * bestS)
}

/**
 * Solve peak parameters so the dragged half / quarter anchor lands on
 * targetX. Returns a NEW parameter object; `startP` is never mutated and
 * a0/a1 are never touched.
 */
export function solveAnchorDragFast(input: AnchorSolveInput): ParamValues {
  const { fn, startP, startGeom, kind, targetX, locked, seedP } = input
  const out: ParamValues = { ...startP }
  if (!Number.isFinite(targetX)) return out
  const free = freeKeysOf(fn, startP, locked)
  const allFree = [...free.width, ...free.shape]
  if (allFree.length === 0) return out
  // The LM seed must carry finite values for every free key; otherwise fall
  // back to the drag-start parameters.
  const warm = seedP && allFree.every((k) => typeof seedP[k] === 'number' && Number.isFinite(seedP[k])) ? seedP : startP
  const c = startGeom.centerX
  const xScale = Math.max(
    Math.abs(startGeom.rightHalfX !== null ? startGeom.rightHalfX - c : 0),
    Math.abs(startGeom.leftHalfX !== null ? c - startGeom.leftHalfX : 0),
    Math.abs(c) * 1e-9,
    1e-9,
  )

  if (kind === 'quarter') {
    const q0 = startGeom.quarterX
    const half0 = startGeom.rightHalfX
    if (q0 === null || half0 === null) return out
    // The quarter crossing ALWAYS lies beyond the half crossing; a target
    // inside it is unreachable, so stop just outside it.
    const target = Math.max(targetX, half0 + (q0 - half0) * 1e-3)
    if (allFree.length === 1) {
      // One free key: the FW25 anchor is a width handle — the whole peak scales.
      const d0 = q0 - c
      if (!(d0 > 0)) return out
      scaleToDistance(
        fn, startP, allFree, Math.max((target - c) / d0, 1e-9), target - c, d0,
        (g) => (g.quarterX === null ? Number.NaN : g.quarterX - c), out,
      )
      return out
    }
    // The half crossing is the HELD anchor and outranks the dragged one:
    // when the target is unreachable (every shape has a bounded
    // quarter/half distance ratio) the half anchor must still stay put and
    // the FW25 anchor simply stops at the closest attainable shape.
    // 半高锚是「被保持」的锚点，权重高于被拖的锚：目标不可达时（每种峰形的
    // 四分之一/半高距离比都有上下界）半高锚保持不动，FW25 锚停在可达的极限形状。
    const residual = (x: ParamValues): number[] => {
      const g = measurePeakGeometry(fn, x)
      const r1 = g.quarterX === null ? 5 : (g.quarterX - target) / xScale
      const r2 = g.rightHalfX === null ? 5 : (g.rightHalfX - half0) / xScale
      return [r1 * 0.5, r2]
    }
    const out2 = solveLM(fn, warm, allFree, residual, xScale, 10)
    if (free.width.length > 0 && isSymmetricPeakFn(fn)) {
      // Land the HELD anchor exactly: for a reachable target this confirms
      // LM (no-op); for an unreachable one LM had to trade the half crossing
      // away, and rescaling the widths puts it back so the FW25 anchor rests
      // at the closest attainable shape instead of a compromise.
      const halfNow = measurePeakGeometry(fn, out2).rightHalfX
      const hNow = halfNow === null ? Number.NaN : halfNow - c
      if (Number.isFinite(hNow) && hNow > 0 && Math.abs(hNow - (half0 - c)) > 1e-9 * xScale) {
        scaleToDistance(fn, out2, free.width, (half0 - c) / hNow, half0 - c, hNow, (g) => (g.rightHalfX === null ? Number.NaN : g.rightHalfX - c), out2)
      }
    }
    return out2
  }

  // ---- half-height anchors ------------------------------------------------
  const sign = kind === 'leftHalf' ? -1 : 1
  const startCross = kind === 'leftHalf' ? startGeom.leftHalfX : startGeom.rightHalfX
  const hStart = startCross === null ? Number.NaN : sign * (startCross - c)
  if (!(hStart > 0)) return out
  let h = sign * (targetX - c)
  // A target on the wrong side of the center has no solution. The caller
  // clamps before calling; this is the belt-and-braces floor.
  if (!(h > 0)) h = hStart * 1e-6

  const distanceOf = (g: PeakGeometry): number => {
    const cross = kind === 'leftHalf' ? g.leftHalfX : g.rightHalfX
    return cross === null ? Number.NaN : sign * (cross - c)
  }

  if (isSymmetricPeakFn(fn)) {
    // Width keys only: scaling them moves both flanks symmetrically and
    // exactly. Shape keys are deliberately left alone (changing them here
    // is what made the solve drift).
    if (free.width.length > 0) {
      scaleToDistance(fn, startP, free.width, h / hStart, h, hStart, distanceOf, out)
    } else {
      // Only a shape key is free (width locked): it may or may not move the
      // flank — scaleToDistance keeps the best iterate, i.e. no change if it
      // cannot.
      scaleToDistance(fn, startP, free.shape, h / hStart, h, hStart, distanceOf, out)
    }
    return out
  }

  if (allFree.length === 1) {
    // Asymmetric model with ONE free key: this flank is the only residual.
    scaleToDistance(fn, startP, allFree, h / hStart, h, hStart, distanceOf, out)
    return out
  }

  // Asymmetric model with ≥ 2 free keys: move this flank, hold the other.
  // Seeded by the uniform scale so LM starts near the solution (the warm
  // start is not used here: the dragged flank must reach its target exactly,
  // which the scale already provides).
  const otherX = kind === 'rightHalf' ? startGeom.leftHalfX : startGeom.rightHalfX
  const seed: ParamValues = { ...startP }
  if (free.width.length > 0) {
    scaleToDistance(fn, startP, free.width, h / hStart, h, hStart, distanceOf, seed)
  }
  if (otherX === null) {
    scaleToDistance(fn, startP, allFree, h / hStart, h, hStart, distanceOf, out)
    return out
  }
  const residual = (x: ParamValues): number[] => {
    const g = measurePeakGeometry(fn, x)
    const mine = distanceOf(g)
    const other = kind === 'rightHalf' ? g.leftHalfX : g.rightHalfX
    const r1 = Number.isFinite(mine) ? (mine - h) / xScale : 5
    const r2 = other === null ? 5 : (other - otherX) / xScale
    return [r1, r2 * 0.8]
  }
  return solveLM(fn, seed, allFree, residual, xScale, 10)
}
