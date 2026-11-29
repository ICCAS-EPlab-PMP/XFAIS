/**
 * Batch fitting store (v0.3.4, 2026-10-22 user request; reworked 2026-11-25):
 * fit the FIRST curve interactively (the 基准 / reference), then fit every
 * other imported curve from it — sequential fits in the fit worker, batch
 * report + CSV export. It is the 「以当前为基准批量拟合」 step.
 * 批量拟合：先交互拟合好第一条曲线（基准），再以它为准逐条拟合其余导入的
 * 曲线——顺序在拟合 Worker 中执行，汇总报告 + CSV 导出；即右侧「以当前为基准
 * 批量拟合」步骤。
 *
 * Two modes (the user's words, 2026-11-25):
 *  fixedCenter 「以当前为基准，固定峰x位置，批量优化」 — every peak center is
 *      LOCKED on the reference position (the panel states it: 该模式固定峰位置);
 *      height / width / shape and the baseline are refined. Advanced option:
 *      allow ±centerPct % drift (0 = strictly fixed).
 *  free        「同峰数 · 自由拟合」 — the reference fit is the starting point,
 *      the peak COUNT is fixed, everything else is free (no soft boxes).
 * Shared: height seeded from each curve's own data; the reference baseline
 * function + coefficient seeds, the reference data window (first..last
 * included point of its mask) and its maxIter/convDigits/robust/fitExtent.
 * Batch curves are fitted raw (no smoothing / baseline subtraction).
 * 两种模式：① 峰位固定·批量优化——峰中心锁定在基准位置（面板明确提示「该模式
 * 固定峰位置」），只优化峰高/峰宽/形状与基线；高级选项可允许 ±centerPct% 微调
 * （0 = 严格固定）。② 同峰数·自由拟合——以当前拟合结果为初值、峰数不变，其余
 * 全自由（关闭全部软约束）。两模式共用：峰高以各曲线自身数据为初猜；基线函数与
 * 系数种子、数据窗口、迭代/收敛/稳健/抽稀设置同基准曲线。批量曲线按原始数据拟合。
 */
import { computed, reactive, ref, shallowRef } from 'vue'
import type {
  BaselineSpec,
  FitOptions,
  FitOutcome,
  FitRequest,
  FitResult,
  ParamValues,
  ParsedData,
  PeakSpec,
} from '@/lib/pwcore/shared/types'
import { PEAK_FN_MAP } from '@/lib/pwcore/shared/registry'
import { runFitInWorker, type FitHandle } from '@/lib/fitEngine'
import { platform } from '../platform/platform'
import { parseData, evalBaseline } from '../core-bridge/engine'
import { parseIntegrationTable, parseXYBlocks, type ParsedCurve } from '../utils/csvImport'
import { useSpectrum } from './spectrum'
import { usePeaks, type ModelSnapshot } from './peaks'
import { useFit, applyExternalResult } from './fit'
import { adoptParsedData } from './session'
import { useUi, type StepId } from './ui'
import { pushToast } from './toast'
import { crysRoles, kbAssign } from '../utils/analysis'
import { nearestIdxByX } from '../utils/lod'
import { fmtSig } from '../utils/format'
import { peakValue } from '@/lib/pwcore/core/models'

// ---------------------------------------------------------------------------
// State / 状态
// ---------------------------------------------------------------------------

/** One queued curve (parsed at add time; raw file never re-read). /
 *  一条排队曲线（添加时即解析，不再重读文件）。 */
export interface BatchEntry {
  id: string
  name: string
  n: number
  x: Float64Array
  y: Float64Array
  w: Float64Array | null
  /** Parse-time mask from the file (PRN trailing '*'). / 文件解析期掩膜。 */
  mask: Uint8Array
}

/** Per-peak row of the batch report. / 批量报告的逐峰行。 */
export interface BatchPeakRow {
  index: number
  fnName: string
  center: number
  centerErr: number
  /** True when the run held this center fixed (mode fixedCenter, no drift). */
  centerFixed: boolean
  height: number
  heightErr: number
  fwhm: number
  area: number
}

/** Per-file outcome. / 单条曲线的批量结果。 */
export interface BatchFileResult {
  id: string
  name: string
  status: 'pending' | 'running' | 'done' | 'failed'
  error?: string
  /** Mode this curve was fitted with (last run). */
  mode?: BatchMode
  /** Baseline handling of the last run: 'fixed' = the reference's function +
   * coefficients, LOCKED (nothing fitted); 'refine' = seeded from the
   * reference, refined per curve. / 该曲线最近一次运行的基线处理：fixed =
   * 与基准相同（函数与系数锁定，不拟合）；refine = 以基准为种子逐条精修。 */
  baselineMode?: BatchBaselineMode
  r2?: number
  r2Adj?: number
  iterations?: number
  converged?: boolean
  timeMs?: number
  peaks?: BatchPeakRow[]
  baselineP?: ParamValues
  /** Fitted model snapshot (template peaks with fitted params + baseline) —
   * the basis for「点击曲线条查看该曲线」(2026-10-23). / 拟合模型快照（模板
   * 峰代入拟合参数 + 基线），供点击曲线条在工作台查看该曲线。 */
  model?: { peaks: PeakSpec[]; baseline: BaselineSpec }
  /** Full fit outcome (stats + per-peak PeakResult + curves) when keepCurves
   * is on — restores curves/stats on view without refitting. /
   *  完整拟合结果（keepCurves 时保留），查看时免重拟合恢复曲线与统计。 */
  outcome?: FitResult
  /** Curves kept for the optional data+fit export (only when keepCurves). /
   *  保留的曲线（仅 keepCurves 时），供可选的数据+拟合导出。 */
  curves?: {
    x: Float64Array
    y: Float64Array
    mask: Uint8Array
    yFit: Float64Array
    yBase: Float64Array
    residual: Float64Array
  }
}

const entries = ref<BatchEntry[]>([])
const results = ref<BatchFileResult[] | null>(null)
const running = ref(false)
const progress = reactive({ done: 0, total: 0, current: '' })

/**
 * B1 (2026-11-25 user request: 「批量拟合注意数值，不能出现负的吧」): format a
 * quantity that is ≥ 0 BY DEFINITION — peak height, area, FWHM, standard
 * errors. Tiny negative LM drift is clamped to 0 (also kills "-0"), and a
 * non-finite value renders as the dash (display) / empty cell (CSV). Peak
 * centers and R² can legitimately be negative and never go through here.
 * 按定义非负的量的展示/CSV 格式化：非有限值 → 「—」（CSV 留空），负值钳为 0；
 * 峰位与 R² 可为负，不走此函数。
 */
export function fmtNonNeg(v: number, sig: number, empty = '—'): string {
  if (!Number.isFinite(v)) return empty
  return fmtSig(v < 0 ? 0 : v, sig)
}

export type BatchMode = 'fixedCenter' | 'free'

/**
 * Baseline handling for the batch (2026-11-25 user request: 「基线要设置和
 * 参考基线一样」): 'fixed' keeps the reference's baseline function AND its
 * fitted coefficients verbatim — every baseline parameter is LOCKED so the
 * engine holds it out of the fit entirely. 'refine' is the previous
 * behaviour: the reference's function + seed coefficients, its own lock
 * flags, refined per curve.
 * 基线处理：fixed = 与基准相同（函数与系数沿用基准并全部锁定，不再拟合）；
 * refine = 按各曲线精修（函数与种子同基准、沿用基准自己的锁定标志）。
 */
export type BatchBaselineMode = 'fixed' | 'refine'

/**
 * The two batch modes, as presented in the 批量拟合 panel.
 * 「峰位固定」是用户点名的模式一（并在面板里明确提示「该模式固定峰位置」）；
 * 模式二的原话是「自由基准模式（想一个更好的名字）…固定峰数量，自由拟合」，
 * 这里叫「同峰数 · 自由拟合」。
 */
export const BATCH_MODES: {
  id: BatchMode
  name: string
  detail: string
}[] = [
  {
    id: 'fixedCenter',
    name: '峰位固定 · 批量优化',
    detail: '以当前为基准：每条曲线的峰 x 位置固定不动，只优化峰高、峰宽、形状与基线。',
  },
  {
    id: 'free',
    name: '同峰数 · 自由拟合',
    detail: '以当前拟合结果为初值、峰数量不变，峰位 / 峰高 / 峰宽 / 形状全部自由收敛。',
  },
]

/** Batch options (view preferences — deliberately not reset per run). /
 *  批量选项（视图偏好，不随运行重置）。 */
export const batchOpts = reactive({
  mode: 'fixedCenter' as BatchMode,
  /** Baseline handling: 'fixed' (default, 与基准相同) keeps the reference's
   *  baseline coefficients locked; 'refine' fits them per curve. /
   *  基线处理：'fixed'（默认，与基准相同，系数锁定不拟合）；'refine' 按各曲线精修。 */
  baselineMode: 'fixed' as BatchBaselineMode,
  /** Mode fixedCenter, advanced: soft drift box for peak centers, ±% of each
   *  center. 0 (default) = centers LOCKED. /
   *  模式一高级选项：峰位微调软约束（各峰 ±%）；0（默认）= 峰位锁定。 */
  centerPct: 0,
  /** Keep per-file curves in memory for the combined data+fit export. /
   *  保留每条曲线用于合并导出。 */
  keepCurves: true,
})

// ---------------------------------------------------------------------------
// View a batch curve / return to the reference (2026-11-25)
// ---------------------------------------------------------------------------

/**
 * The reference session, parked while a batch curve is on the bench.
 * Clicking a thumbnail used to REPLACE the session with that curve — the
 * reference's own data, fit and curves were gone for good (it is not part of
 * the queue). Now they are snapshotted and restored by returnToReference.
 * 基准会话快照：点击缩略图查看批量曲线时暂存。此前查看会直接替换会话——基准曲线
 * 自身的数据、拟合与曲线就此丢失（它不在队列里）；现在可原样返回。
 */
interface RefSession {
  parsed: ParsedData
  source: string
  model: ModelSnapshot
  result: FitResult | null
  step: StepId
  editTick: number
}

const refSession = shallowRef<RefSession | null>(null)
/** Batch curve currently on the bench; null = the reference curve is shown. /
 *  工作台当前显示的批量曲线；null = 显示的是基准曲线。 */
const viewingId = ref<string | null>(null)
/** Title of the parked reference (the bench shows a batch curve meanwhile). */
export const refTitle = computed(() => refSession.value?.parsed.title ?? null)

let cancelRequested = false
let entrySeq = 0

// ---------------------------------------------------------------------------
// File → curves (2026-10-23: X-FAIS integration imports) / 文件 → 曲线
// ---------------------------------------------------------------------------

/** Curves extracted from ONE opened file + the file-level weights/mask that
 * apply to every curve from it. / 单个文件解析出的曲线及文件级权重/掩膜。 */
interface FileCurves {
  curves: ParsedCurve[]
  w: Float64Array | null
  mask: Uint8Array | null
}

/**
 * X-FAIS 积分结果导入（2026-10-23 用户要求）：优先按积分导出表解析——
 * TXT/CSV 的每条强度列各成一条曲线、.xy 每空行分段一条；不匹配时回落到
 * 通用 parseData（保留其权重列与掩膜）。
 */
function curvesFromFile(name: string, text: string): FileCurves {
  if (/\.xy$/i.test(name)) {
    const xy = parseXYBlocks(text, name)
    if (xy) return { curves: xy, w: null, mask: null }
  }
  const table = parseIntegrationTable(text, name)
  if (table) return { curves: table, w: null, mask: null }
  const parsed = parseData(text, name)
  if (parsed.x.length < 2) throw new Error('有效数据点不足')
  return {
    curves: [{ name, x: parsed.x, y: parsed.y }],
    w: parsed.w,
    mask: parsed.mask ?? null,
  }
}

function queueCurve(c: ParsedCurve, w: Float64Array | null, mask: Uint8Array | null): void {
  entries.value.push({
    id: newEntryId(),
    name: c.name,
    n: c.x.length,
    x: c.x,
    y: c.y,
    w,
    mask: mask ?? new Uint8Array(c.x.length).fill(1),
  })
}
/**
 * Own handle for the CURRENT batch fit. The batch runs its own worker via
 * runFitInWorker instead of platform.fit on purpose: platform.fit keeps ONE
 * module-level "current" handle, so an interactive fit started while a batch
 * is running would otherwise make cancelBatch() abort the WRONG run.
 * 批量拟合自持当前 worker 句柄：不走 platform.fit（它只保留一个全局当前
 * 句柄，批量期间用户若启动交互拟合，取消会打错目标）。
 */
let currentBatchFit: FitHandle | null = null

function newEntryId(): string {
  entrySeq += 1
  return `be${Date.now().toString(36)}${entrySeq.toString(36)}`
}

// ---------------------------------------------------------------------------
// Queue management / 队列管理
// ---------------------------------------------------------------------------

/**
 * Add curve files through the platform multi-file picker. Requires a working
 * curve to exist first (the template is the CURRENT session) — the user's
 * flow is "fit one curve first, then batch the rest". Integration exports
 * (TXT/CSV multi-column, XY multi-block) expand to one curve per column /
 * block (2026-10-23). / 通过平台多选文件对话框添加批量曲线。要求当前已有
 * 工作曲线；积分导出表按列/按段展开为多条曲线。
 */
export async function addBatchFiles(): Promise<number> {
  const sp = useSpectrum()
  if (!sp.ready.value) {
    pushToast('warn', '请先用「导入数据」载入并拟合第一条曲线，再添加批量文件')
    return 0
  }
  const files = await platform.openDataFiles()
  if (!files || files.length === 0) return 0
  let added = 0
  let failed = 0
  for (const f of files) {
    try {
      const text = typeof f.data === 'string' ? f.data : new TextDecoder().decode(f.data)
      const fc = curvesFromFile(f.name, text)
      for (const c of fc.curves) queueCurve(c, fc.w, fc.mask)
      added += fc.curves.length
    } catch {
      failed++
    }
  }
  if (added > 0) {
    results.value = null
    pushToast('success', `已添加 ${added} 条批量曲线${failed > 0 ? `（${failed} 个文件解析失败）` : ''}`)
  } else {
    pushToast('error', `批量文件解析失败（${failed} 个）`)
  }
  return added
}

export function removeEntry(id: string): void {
  // Removing the curve that is on the bench: put the reference back first.
  if (viewingId.value === id) returnToReference()
  const i = entries.value.findIndex((e) => e.id === id)
  if (i >= 0) entries.value.splice(i, 1)
  // The result row of a removed curve must not linger in the strip/report.
  // 被删曲线的结果行不能残留在曲线条/报告里。
  if (results.value) results.value = results.value.filter((r) => r.id !== id)
}

export function clearBatchQueue(): void {
  if (viewingId.value !== null) returnToReference()
  entries.value = []
  results.value = null
}

// ---------------------------------------------------------------------------
// Multi-file import & curve switching (2026-10-23 user request) /
// 多选导入与曲线切换（2026-10-23 用户要求）
// ---------------------------------------------------------------------------

/**
 * Multi-select import — the ONE import entry point now (the paste box is
 * gone). Picking a single file behaves exactly like the old import; picking
 * several ENTERS BATCH MODE: the first curve becomes the working (reference)
 * curve when none is loaded, every curve joins the bottom curve strip.
 * X-FAIS integration exports expand here (2026-10-23): a multi-column
 * TXT/CSV table yields ONE CURVE PER INTENSITY COLUMN, a multi-block .xy
 * yields one curve per block — the natural batch input.
 * 多选导入（唯一导入入口）。选 1 个 = 原单文件导入；选多个 = 进入批量模式。
 * 积分导出在此展开：多列 TXT/CSV 每条强度列一条曲线、多段 .xy 每段一条。
 */
export async function importMultiple(): Promise<number> {
  const sp = useSpectrum()
  const files = await platform.openDataFiles()
  if (!files || files.length === 0) return 0
  const ok: FileCurves[] = []
  let failed = 0
  for (const f of files) {
    try {
      const text = typeof f.data === 'string' ? f.data : new TextDecoder().decode(f.data)
      ok.push(curvesFromFile(f.name, text))
    } catch {
      failed++
    }
  }
  const total = ok.reduce((a, fc) => a + fc.curves.length, 0)
  if (total === 0) {
    pushToast('error', `导入失败：${failed} 个文件均无法解析`)
    return 0
  }
  results.value = null
  // 无数据时第一条成为工作（参考）曲线；其余全部入队。 /
  // First curve becomes the working (reference) curve when none is loaded.
  if (!sp.ready.value) {
    const first = ok[0]?.curves.shift()
    if (first) {
      adoptParsedData(
        {
          title: first.name,
          x: first.x,
          y: first.y,
          w: null,
          mask: new Uint8Array(first.x.length).fill(1),
        },
        first.name,
      )
      pushToast('success', `已载入 ${first.name}（${first.x.length} 点）`)
    }
  }
  let queued = 0
  for (const fc of ok) {
    for (const c of fc.curves) {
      queueCurve(c, fc.w, fc.mask)
      queued++
    }
  }
  if (queued > 0) {
    pushToast(
      'success',
      `批量模式：已加入 ${queued} 条曲线${failed > 0 ? `（${failed} 个文件解析失败）` : ''}。底部曲线条可点击切换参考曲线；` +
        '右侧「批量拟合」步骤以当前曲线为基准运行',
    )
  } else if (failed > 0) {
    pushToast('warn', `已载入 1 条曲线；其余 ${failed} 个文件解析失败`)
  }
  return queued
}

/**
 * Switch the workbench to ONE batch curve (2026-10-23: 「下方数据处理由用户
 * 来选择以哪一条来参考」「批量拟合后也可以点击某一条来观看效果」; 2026-11-25:
 * thumbnails in the 批量拟合 panel). Loads the curve's data (with its
 * effective batch mask), restores its fitted model and — when curves were
 * kept — its curves/stats without refitting. Polymer analysis assignments
 * are preserved across the switch (peak ids are the reference's).
 * The reference session is parked first (see RefSession) so the bench can
 * go back to it. Started from the 批量拟合 step, the step is kept so the
 * thumbnail grid stays available for hopping between curves.
 * 切换工作台到某条批量曲线：载入数据（含批量有效掩膜）、恢复拟合模型；保留曲线
 * 时连曲线与统计一并恢复（免重拟合）。聚合物分析指派跨曲线保留（峰 id 即基准
 * 峰 id）。基准会话先暂存（见 RefSession）以便返回；若是从「批量拟合」步骤发起，
 * 则停留在该步骤，缩略图网格保持可用，便于在曲线间切换查看。
 */
export function loadCurveIntoSession(id: string): void {
  if (running.value) {
    pushToast('info', '批量拟合进行中：请先等待或取消，再切换曲线')
    return
  }
  const entry = entries.value.find((e) => e.id === id)
  if (!entry) return
  if (viewingId.value === id) return
  const ui = useUi()
  if (viewingId.value === null) {
    const sp = useSpectrum()
    const pk = usePeaks()
    const fit = useFit()
    const x = sp.x.value
    const y = sp.y.value
    if (!x || !y) {
      pushToast('warn', '没有基准曲线：请先导入并拟合第一条曲线')
      return
    }
    const m = sp.mask.value
    refSession.value = {
      parsed: {
        title: sp.meta.title,
        x,
        y,
        w: sp.w.value,
        mask: m ? m.slice() : new Uint8Array(x.length).fill(1),
      },
      source: sp.meta.source,
      model: pk.exportSnapshot(),
      result: fit.lastResult.value,
      step: ui.step.value,
      editTick: pk.editTick.value,
    }
  }
  const keepStep = ui.step.value === 'batch'
  const res = results.value?.find((r) => r.id === id)
  const effMask = res?.curves ? res.curves.mask : entry.mask
  // adoptParsedData performs a full session reset INCLUDING the analysis
  // assignments — snapshot and restore them so Kβ/结晶度 tags survive the
  // curve switch (they reference template peak ids, which stay valid).
  // adoptParsedData 会整体重置会话（含分析指派）——快照并在切换后恢复，
  // 让 Kβ/结晶度标注跨曲线存活（它们引用模板峰 id，始终有效）。
  const savedRoles = { ...crysRoles }
  const savedKb = { ...kbAssign }
  adoptParsedData(
    { title: entry.name, x: entry.x, y: entry.y, w: entry.w, mask: effMask },
    entry.name,
  )
  for (const k of Object.keys(savedRoles)) crysRoles[k] = savedRoles[k]
  Object.assign(kbAssign, savedKb)

  const pk = usePeaks()
  if (res?.model) {
    pk.importSnapshot({ peaks: res.model.peaks, baseline: res.model.baseline, selectedId: null })
    if (res.outcome) applyExternalResult(res.outcome)
    if (!keepStep) ui.step.value = res.outcome ? 'report' : 'peaks'
  }
  // adoptParsedData routes to the 基线 step; from the 批量拟合 step stay
  // there so the thumbnail grid remains available for hopping between curves.
  if (keepStep) ui.step.value = 'batch'
  viewingId.value = id
  pushToast(
    'success',
    `正在查看 ${entry.name}${res?.status === 'done' ? '（含批量拟合结果）' : ''} · 返回基准后此曲线上的修改不保留`,
  )
}

/**
 * Put the reference curve back on the bench, exactly as it was parked.
 * Edits made on the viewed batch curve are NOT kept (the toast on view says
 * so); its batch result is untouched.
 */
export function returnToReference(): void {
  const s = refSession.value
  viewingId.value = null
  refSession.value = null
  if (!s) return
  const savedRoles = { ...crysRoles }
  const savedKb = { ...kbAssign }
  adoptParsedData(s.parsed, s.source)
  for (const k of Object.keys(savedRoles)) crysRoles[k] = savedRoles[k]
  Object.assign(kbAssign, savedKb)
  usePeaks().importSnapshot(s.model)
  if (s.result) useFit().applyExternalResult(s.result)
  useUi().step.value = s.step
  pushToast('success', `已返回基准曲线 ${s.parsed.title}`)
}

// ---------------------------------------------------------------------------
// Template capture & request build / 模板捕获与请求构建
// ---------------------------------------------------------------------------

interface BatchTemplate {
  peaks: PeakSpec[]
  baseline: BaselineSpec
  options: FitOptions
  winLo: number
  winHi: number
}

/** Plain copy of the (reactive) fit options — Vue proxies cannot be
 * structuredClone'd / posted to a worker; copy field by field like fit.ts. /
 * 拟合选项的普通副本——Vue 代理不可 structuredClone/不可 postMessage。 */
function plainOptions(o: FitOptions): FitOptions {
  return {
    maxIter: o.maxIter,
    convDigits: o.convDigits,
    robust: o.robust,
    fitExtent: o.fitExtent,
    xMin: o.xMin,
    xMax: o.xMax,
    // B1: field-by-field copy must not drop the non-negative-amplitude flag.
    // 逐字段拷贝不得丢掉峰高非负标志。
    nonNegativeAmplitude: o.nonNegativeAmplitude === true,
    constraints: {
      a0: { enabled: o.constraints.a0.enabled, pct: o.constraints.a0.pct },
      a1: { enabled: o.constraints.a1.enabled, pct: o.constraints.a1.pct },
      a2: { enabled: o.constraints.a2.enabled, pct: o.constraints.a2.pct },
      a3: { enabled: o.constraints.a3.enabled, pct: o.constraints.a3.pct },
      a4: { enabled: o.constraints.a4.enabled, pct: o.constraints.a4.pct },
    },
  }
}

function captureTemplate(): BatchTemplate | null {
  const sp = useSpectrum()
  const pk = usePeaks()
  const fit = useFit()
  const xv = sp.x.value
  const mv = sp.mask.value
  if (!xv || !mv) return null
  const enabled = pk.list.value.filter((p) => p.enabled)
  if (enabled.length === 0) return null

  // Data window = first..last INCLUDED point of the template mask (the user's
  // 「数据范围设置同第一条」: excluded bands in the data step are honoured).
  // 数据窗口 = 模板掩膜的首末包含点（「数据范围同第一条」，尊重数据步的排除）。
  let lo = Number.POSITIVE_INFINITY
  let hi = Number.NEGATIVE_INFINITY
  for (let i = 0; i < mv.length; i++) {
    if (mv[i] !== 1) continue
    if (xv[i] < lo) lo = xv[i]
    if (xv[i] > hi) hi = xv[i]
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) {
    lo = sp.meta.xMin
    hi = sp.meta.xMax
  }

  return {
    peaks: enabled.map((p) => ({ ...p, p: { ...p.p }, locked: { ...p.locked } })),
    baseline: {
      fn: pk.baseline.fn,
      p: { ...pk.baseline.p },
      locked: { ...pk.baseline.locked },
      enabled: pk.baseline.enabled && pk.baseline.fn !== 'none',
    },
    options: plainOptions(fit.options),
    winLo: lo,
    winHi: hi,
  }
}

function baselineAt(tpl: BatchTemplate, x: number): number {
  if (!tpl.baseline.enabled) return 0
  const v = evalBaseline(tpl.baseline.fn, tpl.baseline.p, [x])
  return v[0] ?? 0
}

/**
 * Rescale ONE template peak's amplitude so its height seeds from the entry's
 * own data (y at the nearest x to the center, minus the template baseline) —
 * the user's 「y 为后续初猜，但不设置重要影响」. Unreliable seeds (wrong
 * sign / vanishing magnitude) keep the template amplitude.
 * 以该曲线自身数据重标峰幅初猜（中心最近点数据值 − 模板基线）；种子不可靠
 * （异号/量级消失）时沿用模板幅值。
 */
function seedPeakForEntry(tp: PeakSpec, entry: BatchEntry, tpl: BatchTemplate): PeakSpec {
  const p: ParamValues = { ...tp.p }
  const meta = PEAK_FN_MAP.get(tp.fn)
  const center = tp.p.a1 ?? 0
  const packed = (meta?.params ?? []).map((pm) => tp.p[pm.key] ?? 0)
  const hT = peakValue(tp.fn, packed, center)
  if (Number.isFinite(hT) && Math.abs(hT) > 1e-300) {
    const j = nearestIdxByX(entry.x, center)
    const hSeed = entry.y[j] - baselineAt(tpl, center)
    if (
      Number.isFinite(hSeed) &&
      hT * hSeed > 0 &&
      Math.abs(hSeed) > 1e-300 &&
      Math.abs(hSeed / hT) > 1e-6
    ) {
      const a0 = tp.p.a0 * (hSeed / hT)
      if (Number.isFinite(a0)) p.a0 = a0
    }
  }
  return { ...tp, p, locked: { ...tp.locked } }
}

function buildEntryRequest(
  entry: BatchEntry,
  tpl: BatchTemplate,
  jobId: string,
): { req: FitRequest; included: number } | { error: string } {
  const mask = new Uint8Array(entry.x.length)
  let included = 0
  for (let i = 0; i < entry.x.length; i++) {
    const ok =
      entry.mask[i] === 1 &&
      entry.x[i] >= tpl.winLo &&
      entry.x[i] <= tpl.winHi &&
      !(entry.w && !Number.isFinite(entry.w[i]))
    mask[i] = ok ? 1 : 0
    if (ok) included++
  }
  if (included < 5) {
    return {
      error: `窗口内有效点仅 ${included} 个（数据范围与模板窗口不重叠？）`,
    }
  }
  const opts = tpl.options
  const mode = batchOpts.mode
  // Mode fixedCenter: every center is LOCKED on the reference position (the
  // engine holds locked parameters out of the parameter vector entirely).
  // The advanced ±centerPct % option turns the lock into a soft drift box.
  const lockCenters = mode === 'fixedCenter' && !(batchOpts.centerPct > 0)
  // B2 (2026-11-25 user request: 「基线要设置和参考基线一样」): 'fixed' keeps
  // the reference's baseline VERBATIM — every baseline parameter key is
  // locked, so the engine holds them out of the fit and outcome.baselineP
  // comes back exactly as captured. 'refine' = the previous behaviour (the
  // reference's own lock flags, refined per curve). tpl.baseline.p already
  // holds the reference's POST-FIT coefficients (the peaks store syncs them).
  // fixed 模式：基线函数与系数逐字沿用基准，全部参数键加锁——引擎把它们挡在
  // 参数向量外，返回的 baselineP 即捕获值；refine 模式：沿用基准自己的锁定
  // 标志、按各曲线精修（原行为）。tpl.baseline.p 已是基准拟合后的系数。
  const lockBaseline = batchOpts.baselineMode === 'fixed' && tpl.baseline.enabled
  const blLocked = { ...tpl.baseline.locked }
  if (lockBaseline) {
    for (const key of Object.keys(tpl.baseline.p)) blLocked[key] = true
  }
  const free = (pct: number): { enabled: boolean; pct: number } => ({ enabled: false, pct })
  const req: FitRequest = {
    jobId,
    x: entry.x,
    y: entry.y,
    w: entry.w ?? undefined,
    mask,
    peaks: tpl.peaks.map((tp) => {
      const qp = seedPeakForEntry(tp, entry, tpl)
      if (lockCenters) qp.locked = { ...qp.locked, a1: true }
      return qp
    }),
    baseline: {
      fn: tpl.baseline.fn,
      p: { ...tpl.baseline.p },
      locked: blLocked,
      enabled: tpl.baseline.enabled,
    },
    options: {
      maxIter: opts.maxIter,
      convDigits: opts.convDigits,
      robust: opts.robust,
      fitExtent: opts.fitExtent,
      xMin: opts.xMin,
      xMax: opts.xMax,
      // B1 (2026-11-25 user request): batch peaks must never fold over into
      // negative heights — a peak absent (or a weak inverted dip) in some
      // curve gets a hard a0 ≥ 0 bound instead of a negative amplitude.
      // 批量峰高不得出现负值：缺失峰/弱倒峰用 a0 ≥ 0 硬下界兜底。
      nonNegativeAmplitude: true,
      constraints: {
        // 幅值始终自由（峰高用各曲线自身数据做初猜）。
        a0: free(100),
        // 模式一：峰位锁定（或高级选项下的 ±centerPct% 软约束）；
        // 模式二：峰位、峰宽、形状全部自由（关闭全部软约束）。
        a1:
          mode === 'fixedCenter'
            ? { enabled: batchOpts.centerPct > 0, pct: Math.max(0, batchOpts.centerPct) }
            : free(100),
        a2: mode === 'fixedCenter' ? { ...opts.constraints.a2 } : free(100),
        a3: mode === 'fixedCenter' ? { ...opts.constraints.a3 } : free(100),
        a4: mode === 'fixedCenter' ? { ...opts.constraints.a4 } : free(100),
      },
    },
    stream: false,
  }
  return { req, included }
}

// ---------------------------------------------------------------------------
// Runner / 运行器
// ---------------------------------------------------------------------------

export async function runBatch(): Promise<void> {
  const sp = useSpectrum()
  const pk = usePeaks()
  const fit = useFit()
  if (running.value) return
  if (!sp.ready.value) {
    pushToast('warn', '没有数据：请先载入并拟合第一条曲线')
    return
  }
  if (pk.list.value.filter((p) => p.enabled).length === 0) {
    pushToast('warn', '当前没有峰模型：请先在第一条曲线上放峰并拟合')
    return
  }
  if (entries.value.length === 0) {
    pushToast('warn', '批量队列为空：请先添加批量曲线文件')
    return
  }
  if (fit.status.value === 'running') {
    pushToast('info', '交互拟合正在进行：请等它结束再开始批量拟合')
    return
  }
  // While a batch curve is on the bench the session is NOT the reference —
  // put the reference back, or it would be captured as its own template.
  if (viewingId.value !== null) returnToReference()
  const tpl = captureTemplate()
  if (!tpl) {
    pushToast('error', '基准捕获失败')
    return
  }
  const mode = batchOpts.mode
  const tplById = new Map(tpl.peaks.map((p) => [p.id, p]))

  running.value = true
  cancelRequested = false
  progress.done = 0
  progress.total = entries.value.length
  progress.current = ''
  results.value = entries.value.map((e) => ({ id: e.id, name: e.name, status: 'pending' }))

  let okCount = 0
  let failCount = 0
  for (let i = 0; i < entries.value.length; i++) {
    if (cancelRequested) break
    const entry = entries.value[i]
    const res = results.value![i]!
    progress.current = entry.name
    res.status = 'running'
    const built = buildEntryRequest(entry, tpl, `batch-${i}-${Date.now().toString(36)}`)
    if ('error' in built) {
      res.status = 'failed'
      res.error = built.error
      failCount++
      progress.done++
      continue
    }
    let outcome: FitOutcome
    const handle = runFitInWorker(built.req)
    currentBatchFit = handle
    try {
      outcome = await handle.done
    } catch (err) {
      outcome = {
        jobId: built.req.jobId,
        ok: false,
        error: err instanceof Error ? err.message : String(err),
      }
    } finally {
      if (currentBatchFit === handle) currentBatchFit = null
    }
    if (!outcome.ok) {
      if (outcome.error === 'aborted') {
        res.status = 'pending'
        res.error = '已取消'
        break
      }
      res.status = 'failed'
      res.error = outcome.error
      failCount++
    } else {
      res.status = 'done'
      res.mode = mode
      res.baselineMode = batchOpts.baselineMode
      okCount++
      res.r2 = outcome.stats.r2
      res.r2Adj = outcome.stats.r2Adj
      res.iterations = outcome.stats.iterations
      res.converged = outcome.stats.converged
      res.timeMs = outcome.stats.timeMs
      res.baselineP = { ...outcome.baselineP }
      res.peaks = outcome.peaks.map((r, k) => ({
        index: k + 1,
        fnName: PEAK_FN_MAP.get(r.fn)?.name ?? r.fn,
        center: r.center,
        centerErr: r.pErr.a1 ?? 0,
        centerFixed: built.req.peaks[k]?.locked['a1'] === true,
        height: r.height,
        heightErr: r.pErr.a0 ?? 0,
        fwhm: r.fwhm,
        area: r.area,
      }))
      if (batchOpts.keepCurves) {
        res.curves = {
          x: entry.x,
          y: entry.y,
          mask: built.req.mask,
          yFit: outcome.yFit,
          yBase: outcome.yBase,
          residual: outcome.residual,
        }
        res.outcome = outcome
      }
      // Model snapshot for「点击查看」：template peak specs with the FITTED
      // params merged in (peak ids stay = template ids, so polymer-analysis
      // assignments keep working across curves). Locks are the REFERENCE's
      // own — the center lock a batch mode imposed belongs to that run, not
      // to the model the user sees and may refit interactively. Same for the
      // baseline: a baselineMode 'fixed' run locks every b-key, and those
      // locks must not leak into the viewed/refittable model either.
      // 供点击查看的模型快照：模板峰代入拟合参数（id 保持模板 id，聚合物分析指派
      // 跨曲线有效）。锁定状态取基准自身的——批量模式施加的峰位锁定属于那次运行，
      // 不属于用户看到并可能交互重拟合的模型；基线同理：fixed 模式批量加的全
      // b 键锁定同样不得带进快照。
      const fitted = new Map(outcome.peaks.map((r) => [r.id, r]))
      res.model = {
        peaks: built.req.peaks.map((qp) => {
          const r = fitted.get(qp.id)
          return {
            ...qp,
            p: r ? { ...qp.p, ...r.p } : { ...qp.p },
            locked: { ...(tplById.get(qp.id)?.locked ?? {}) },
          }
        }),
        baseline: {
          ...built.req.baseline,
          p: { ...built.req.baseline.p, ...outcome.baselineP },
          locked: { ...tpl.baseline.locked },
        },
      }
    }
    progress.done++
  }

  running.value = false
  progress.current = ''
  if (cancelRequested) {
    pushToast('info', `批量拟合已取消：完成 ${okCount} 条，失败 ${failCount} 条`)
  } else {
    pushToast(
      okCount > 0 ? 'success' : 'error',
      `批量拟合完成：成功 ${okCount} 条${failCount > 0 ? `，失败 ${failCount} 条` : ''}`,
    )
  }
}

/** Cancel after the current file's fit settles (aborts the in-flight fit). */
export function cancelBatch(): void {
  if (!running.value) return
  cancelRequested = true
  try {
    currentBatchFit?.abort()
  } catch {
    /* the in-flight promise settles itself; the loop stops on the flag */
  }
}

export function resetBatchState(): void {
  cancelBatch()
  if (viewingId.value !== null) returnToReference()
  entries.value = []
  results.value = null
  running.value = false
  progress.done = 0
  progress.total = 0
  progress.current = ''
}

export function useBatch() {
  return {
    entries, results, running, progress, batchOpts,
    viewingId, refTitle,
    addBatchFiles, removeEntry, clearBatchQueue,
    importMultiple, loadCurveIntoSession, returnToReference,
    runBatch, cancelBatch,
  }
}
