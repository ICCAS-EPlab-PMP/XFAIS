<script setup lang="ts">
/**
 * 以当前为基准批量拟合 (2026-11-25 user request).
 *
 * 「批量拟合改为一个大tab在右侧，更名为以当前为基准批量拟合，明确多个模式：
 *   1. 以当前为基准，固定峰x位置，批量优化，提示用户该模式固定峰位置。需要有
 *      缩略图切片，用户点开后可直接看。
 *   2. 自由基准模式（想一个更好的名字），以当前拟合好基准，固定峰数量，自由拟合」
 *
 * Replaces the former modal BatchDialog. The step's side panel is wider than
 * the others (CurveFittingView · `.cfwb-side.is-wide`) to hold the thumbnail
 * grid. A click on a thumbnail puts that curve on the bench (its fit included)
 * and parks the reference session, so the user can hop through the results
 * and return — see stores/batch.ts (loadCurveIntoSession / returnToReference).
 */
import { computed, ref, watch } from 'vue'
import AppIcon from '../AppIcon.vue'
import HelpTip from '../HelpTip.vue'
import CurveThumb from '../CurveThumb.vue'
import { BASELINE_FN_MAP, PEAK_FN_MAP } from '@/lib/pwcore/shared/registry'
import { BATCH_MODES, useBatch, fmtNonNeg, type BatchMode } from '@/lib/curvefit/stores/batch'
import { useSpectrum } from '@/lib/curvefit/stores/spectrum'
import { usePeaks } from '@/lib/curvefit/stores/peaks'
import { useFit } from '@/lib/curvefit/stores/fit'
import { pushToast } from '@/lib/curvefit/stores/toast'
import { fmtSig } from '@/lib/curvefit/utils/format'
import {
  buildBatchCurvesCsv,
  buildBatchSummaryCsv,
  saveTextFile,
} from '@/lib/curvefit/utils/exporters'

const sp = useSpectrum()
const pk = usePeaks()
const fit = useFit()
const batch = useBatch()

const enabledPeaks = computed(() => pk.list.value.filter((p) => p.enabled))

/** Baseline usable at all: none / disabled baselines disable the mode switch
 * and show 无. / 基线不可用（none 或未启用）时模式控件禁用并显示「无」。 */
const baselineSelectable = computed(() => pk.baseline.enabled && pk.baseline.fn !== 'none')

/** Summary-row text for 基线 — wording follows the selected mode (B2). */
const baselineRowLabel = computed(() => {
  if (!baselineSelectable.value) return '无'
  const name = BASELINE_FN_MAP.get(pk.baseline.fn)?.name ?? pk.baseline.fn
  return batch.batchOpts.baselineMode === 'fixed'
    ? `${name}（与基准相同，不再拟合）`
    : `${name}（每条曲线重新精修）`
})

/** Distinct peak functions of the reference, in order of first use. */
const fnSummary = computed(() => {
  const names: string[] = []
  for (const p of enabledPeaks.value) {
    const n = PEAK_FN_MAP.get(p.fn)?.name ?? p.fn
    if (!names.includes(n)) names.push(n)
  }
  return names.join(' + ') || '—'
})

/** Reference data window: first..last included point of the current mask —
 * exactly what the batch runner replicates on every curve. */
const windowLabel = computed(() => {
  const xv = sp.x.value
  const mv = sp.mask.value
  if (!xv || !mv) return '—'
  let lo = Number.POSITIVE_INFINITY
  let hi = Number.NEGATIVE_INFINITY
  for (let i = 0; i < mv.length; i++) {
    if (mv[i] !== 1) continue
    if (xv[i]! < lo) lo = xv[i]!
    if (xv[i]! > hi) hi = xv[i]!
  }
  if (!Number.isFinite(lo) || !Number.isFinite(hi)) return '—'
  return `[${fmtSig(lo, 5)}, ${fmtSig(hi, 5)}]`
})

const hasModel = computed(() => sp.ready.value && enabledPeaks.value.length > 0)
const canRun = computed(
  () =>
    hasModel.value &&
    batch.entries.value.length > 0 &&
    !batch.running.value &&
    fit.status.value !== 'running',
)

const resultById = computed(
  () => new Map((batch.results.value ?? []).map((r) => [r.id, r] as const)),
)
const doneCount = computed(() => batch.results.value?.filter((r) => r.status === 'done').length ?? 0)
const failCount = computed(() => batch.results.value?.filter((r) => r.status === 'failed').length ?? 0)
const hasResults = computed(() => (batch.results.value?.length ?? 0) > 0)
const hasCurves = computed(() => batch.results.value?.some((r) => r.curves) ?? false)

const viewingName = computed(
  () => batch.entries.value.find((e) => e.id === batch.viewingId.value)?.name ?? '',
)

const mode = computed<BatchMode>(() => batch.batchOpts.mode)
const currentMode = computed(() => BATCH_MODES.find((m) => m.id === mode.value) ?? BATCH_MODES[0]!)
function setMode(id: BatchMode): void {
  batch.batchOpts.mode = id
}

const exporting = ref(false)

async function onExportSummary(): Promise<void> {
  const csv = buildBatchSummaryCsv()
  if (!csv) {
    pushToast('warn', '尚无批量结果可导出')
    return
  }
  exporting.value = true
  try {
    await saveTextFile('pw_batch_summary.csv', csv)
    pushToast('success', '批量汇总 CSV 已导出')
  } finally {
    exporting.value = false
  }
}

async function onExportCurves(): Promise<void> {
  const csv = buildBatchCurvesCsv()
  if (!csv) {
    pushToast('warn', '没有可导出的曲线（未保留曲线数据或尚无成功结果）')
    return
  }
  exporting.value = true
  try {
    await saveTextFile('pw_batch_curves.csv', csv)
    pushToast('success', '批量曲线 CSV 已导出')
  } finally {
    exporting.value = false
  }
}

type Status = 'queued' | 'running' | 'done' | 'failed'

function statusOf(id: string): Status {
  return (resultById.value.get(id)?.status ?? 'queued') as Status
}
function statusText(s: Status): string {
  if (s === 'done') return '完成'
  if (s === 'failed') return '失败'
  if (s === 'running') return '拟合中'
  return '待拟合'
}
function r2Of(id: string): number | undefined {
  return resultById.value.get(id)?.r2
}
function errorOf(id: string): string | undefined {
  return resultById.value.get(id)?.error
}

/** Result rows of the last run (expanded per-peak tables). */
const openRows = ref(new Set<string>())
function toggleRow(id: string): void {
  const next = new Set(openRows.value)
  if (next.has(id)) next.delete(id)
  else next.add(id)
  openRows.value = next
}
function modeLabel(m: BatchMode | undefined): string {
  if (m === 'free') return '自由'
  if (m === 'fixedCenter') return '峰位固定'
  return ''
}

// ---------------------------------------------------------------------------
// Thumbnail pagination (B4, 2026-11-25 user request: 「缩略图显示最大 2 行，
// 每行 3 个，否则翻页」): fixed 3 × 2 grid, 6 per page, with a pager bar.
// 缩略图固定 3 列 × 2 行分页：新增文件跳到最后一页、移除后页码钳制、批量
// 运行时跟随正在拟合的曲线；查看中的曲线不在本页时横幅出现「定位」。
// ---------------------------------------------------------------------------

const PER_PAGE = 6
const page = ref(0)
const pageCount = computed(() => Math.max(1, Math.ceil(batch.entries.value.length / PER_PAGE)))
const pageEntries = computed(() => {
  const start = page.value * PER_PAGE
  return batch.entries.value.slice(start, start + PER_PAGE)
})
// Additions land on the LAST page (that is where the new items are);
// removals only clamp — the user's place in the list is kept otherwise.
// 新增 → 跳到最后一页；移除 → 仅钳制页码。
watch(
  () => batch.entries.value.length,
  (n, old) => {
    if (n > (old ?? 0)) page.value = Math.ceil(n / PER_PAGE) - 1
    else if (page.value >= pageCount.value) page.value = pageCount.value - 1
  },
)
/** Index of the entry currently being fitted (only meaningful mid-run). */
const runningIdx = computed(() => {
  if (!batch.running.value) return -1
  return batch.entries.value.findIndex((e) => resultById.value.get(e.id)?.status === 'running')
})
// Follow the running curve's page while the batch is running.
watch(runningIdx, (i) => {
  if (i >= 0) page.value = Math.floor(i / PER_PAGE)
})
const viewingIdx = computed(() =>
  batch.entries.value.findIndex((e) => e.id === batch.viewingId.value),
)
const viewingOnPage = computed(
  () => viewingIdx.value >= 0 && Math.floor(viewingIdx.value / PER_PAGE) !== page.value,
)
function gotoEntryPage(idx: number): void {
  page.value = Math.floor(idx / PER_PAGE)
}
</script>

<template>
  <div class="panel batch-panel">
    <div class="panel-title">
      <AppIcon name="wave" :size="13" />以当前为基准批量拟合
      <span class="pt-help">
        <HelpTip
          :size="17"
          text="先把第一条曲线（基准）放峰并拟合好，再添加其余曲线：每条都以基准的峰模型为起点拟合。模式一「峰位固定 · 批量优化」：峰的 x 位置保持与基准一致、不移动，只优化峰高/峰宽/形状与基线。模式二「同峰数 · 自由拟合」：峰数不变，峰位/峰高/峰宽/形状全部自由。点缩略图可在图上查看该曲线及其拟合；「返回基准曲线」回到基准（查看期间的临时修改不保留）。"
        />
      </span>
    </div>
    <div class="content">
      <!-- Viewing banner: the bench shows a batch curve, the reference is parked.
           「定位」 jumps the pager to the viewed curve's page (B4). -->
      <div v-if="batch.viewingId.value !== null" class="viewing" data-ai-id="curvefit:batch-viewing">
        <AppIcon name="eye" :size="14" />
        <span class="viewing-text">
          正在查看：<b>{{ viewingName }}</b>
          <span class="viewing-sub">返回基准后，在这条曲线上的临时修改不保留</span>
        </span>
        <button v-if="viewingOnPage" class="btn sm" type="button" title="跳到该曲线所在的缩略图页" @click="gotoEntryPage(viewingIdx)">
          <AppIcon name="target" :size="12" />定位
        </button>
        <button class="btn sm" type="button" @click="batch.returnToReference()">
          <AppIcon name="undo" :size="12" />返回基准曲线
        </button>
      </div>

      <!-- Reference summary -->
      <div class="tcard">
        <div class="trow"><span class="k">基准曲线</span><span class="v" :title="sp.meta.title">{{ sp.ready.value ? sp.meta.title : '（未载入数据）' }}</span></div>
        <div class="trow"><span class="k">启用峰</span><span class="v">{{ enabledPeaks.length }} 个 · {{ fnSummary }}</span></div>
        <div class="trow"><span class="k">基线</span><span class="v">{{ baselineRowLabel }}</span></div>
        <div class="trow"><span class="k">数据窗口</span><span class="v">{{ windowLabel }}（同基准）</span></div>
      </div>
      <p v-if="!hasModel" class="warn-hint">
        请先在基准曲线上放峰并拟合：峰位、峰形、基线与数据窗口都以当前会话为基准。
      </p>

      <!-- Modes -->
      <div class="sec-label">拟合模式</div>
      <div class="modes" role="radiogroup" aria-label="批量拟合模式" data-ai-id="curvefit:batch-mode">
        <button
          v-for="m in BATCH_MODES"
          :key="m.id"
          type="button"
          role="radio"
          class="mode"
          :class="{ on: mode === m.id }"
          :aria-checked="mode === m.id"
          :data-mode="m.id"
          @click="setMode(m.id)"
        >
          <span class="mode-head">
            <span class="radio" />
            <span class="mode-name">{{ m.name }}</span>
            <span class="mode-no">{{ m.id === 'fixedCenter' ? '模式一' : '模式二' }}</span>
          </span>
          <span class="mode-detail">{{ m.detail }}</span>
        </button>
      </div>
      <!-- The user asked for this to be stated explicitly for mode 1. -->
      <p v-if="mode === 'fixedCenter'" class="notice" data-ai-id="curvefit:batch-mode-notice">
        <AppIcon name="lock" :size="13" />
        <span><b>该模式固定峰位置</b>：每条曲线的峰中心与基准一致，拟合过程中<b>不会移动峰位</b>；需要峰位随曲线变化时请用「同峰数 · 自由拟合」。</span>
      </p>
      <p v-else class="notice free">
        <AppIcon name="unlock" :size="13" />
        <span>峰数量固定为基准的 {{ enabledPeaks.length || '—' }} 个，其余参数全部自由；峰位可能移动或互换，适合峰位随样品变化的曲线系列。</span>
      </p>

      <details v-if="mode === 'fixedCenter'" class="advanced">
        <summary>高级：允许峰位小范围微调</summary>
        <label class="inline">
          <span class="k">峰位允许微调 ±</span>
          <input
            v-model.number="batch.batchOpts.centerPct"
            class="field num"
            type="number"
            min="0"
            max="100"
            step="0.5"
          />
          <span class="k">%</span>
        </label>
        <p class="hint">0 = 严格固定（默认）。大于 0 时峰位可在基准位置附近小范围软约束移动。</p>
      </details>

      <!-- B2 baseline handling: 'fixed' keeps the reference's function AND
           coefficients locked (default); 'refine' fits them per curve. -->
      <div class="sec-label">基线</div>
      <div
        v-if="baselineSelectable"
        class="bl-seg"
        role="radiogroup"
        aria-label="基线处理"
        data-ai-id="curvefit:batch-baseline"
      >
        <button
          type="button"
          role="radio"
          class="seg"
          :class="{ on: batch.batchOpts.baselineMode === 'fixed' }"
          :aria-checked="batch.batchOpts.baselineMode === 'fixed'"
          data-mode="fixed"
          @click="batch.batchOpts.baselineMode = 'fixed'"
        >
          与基准相同
        </button>
        <button
          type="button"
          role="radio"
          class="seg"
          :class="{ on: batch.batchOpts.baselineMode === 'refine' }"
          :aria-checked="batch.batchOpts.baselineMode === 'refine'"
          data-mode="refine"
          @click="batch.batchOpts.baselineMode = 'refine'"
        >
          按各曲线精修
        </button>
      </div>
      <div v-else class="bl-seg off" data-ai-id="curvefit:batch-baseline-none">无</div>
      <p class="hint bl-hint">
        与基准相同 = 沿用基准曲线的基线函数与系数、不再拟合；批量曲线按原始数据拟合，若基准曲线在数据步扣过底，请改选「按各曲线精修」。
      </p>

      <!-- Queue + thumbnails -->
      <div class="sec-label sec-head">
        批量曲线（{{ batch.entries.value.length }}）
        <span class="head-btns">
          <button class="btn sm" type="button" :disabled="batch.running.value" @click="batch.addBatchFiles()">
            <AppIcon name="plus" :size="12" />添加文件…
          </button>
          <button
            class="btn sm"
            type="button"
            :disabled="batch.running.value || batch.entries.value.length === 0"
            @click="batch.clearBatchQueue()"
          >清空</button>
        </span>
      </div>
      <p v-if="batch.entries.value.length === 0" class="hint empty">
        队列为空：点「添加文件…」选择其余曲线（可多选；PRN / CSV / TXT / TSV / DAT / SCN，X-FAIS 积分结果会按列拆成多条）。
      </p>
      <div v-else class="thumbs" data-ai-id="curvefit:batch-thumbs">
        <div
          v-for="e in pageEntries"
          :key="e.id"
          class="thumb-card"
          :class="[`is-${statusOf(e.id)}`, { 'is-viewing': batch.viewingId.value === e.id }]"
        >
          <button
            type="button"
            class="thumb-btn"
            :disabled="batch.running.value"
            :title="errorOf(e.id) ?? `在图上查看 ${e.name}（${e.n} 点）`"
            @click="batch.loadCurveIntoSession(e.id)"
          >
            <!-- B3: raw line = complete original curve (file mask only);
                 the batch fit window is the fit line's own mask. -->
            <CurveThumb
              :x="e.x"
              :y="e.y"
              :fit="resultById.get(e.id)?.curves?.yFit ?? null"
              :mask="e.mask"
              :fit-mask="resultById.get(e.id)?.curves?.mask ?? null"
            />
            <span class="tc-name" :title="e.name">{{ e.name }}</span>
            <span class="tc-meta">
              <span class="tc-status">{{ statusText(statusOf(e.id)) }}</span>
              <span v-if="r2Of(e.id) !== undefined" class="tc-r2">R² {{ fmtSig(r2Of(e.id)!, 4) }}</span>
              <span v-else class="tc-n">{{ e.n }} 点</span>
            </span>
          </button>
          <button
            class="tc-del"
            type="button"
            title="从队列移除"
            aria-label="从队列移除"
            :disabled="batch.running.value"
            @click="batch.removeEntry(e.id)"
          >
            <AppIcon name="close" :size="10" />
          </button>
        </div>
      </div>
      <!-- B4 pager: 3 × 2 grid pages, ends disabled. -->
      <div v-if="batch.entries.value.length > 0" class="pager" data-ai-id="curvefit:batch-pager">
        <button class="btn sm" type="button" :disabled="page === 0" @click="page--">‹ 上一页</button>
        <span class="pager-label">第 {{ page + 1 }} / {{ pageCount }} 页</span>
        <button class="btn sm" type="button" :disabled="page >= pageCount - 1" @click="page++">下一页 ›</button>
      </div>

      <!-- Progress -->
      <div v-if="batch.running.value || batch.progress.done > 0" class="prog">
        <div class="pbar">
          <div class="pfill" :style="{ width: `${batch.progress.total ? (100 * batch.progress.done) / batch.progress.total : 0}%` }" />
        </div>
        <p class="hint num">
          {{ batch.progress.done }} / {{ batch.progress.total }}
          <span v-if="batch.running.value && batch.progress.current"> · 正在拟合 {{ batch.progress.current }}</span>
          <span v-else-if="batch.results.value"> · 成功 {{ doneCount }} · 失败 {{ failCount }}</span>
        </p>
      </div>

      <!-- Actions -->
      <div class="actions">
        <button class="btn primary" type="button" :disabled="!canRun" data-ai-id="curvefit:batch-run" @click="batch.runBatch()">
          <span v-if="batch.running.value" class="spinner" />
          <AppIcon v-else name="play" :size="13" />开始批量拟合
        </button>
        <button
          class="btn"
          type="button"
          :disabled="!batch.running.value"
          title="取消：当前曲线拟合结束后停止"
          @click="batch.cancelBatch()"
        >
          取消
        </button>
        <button class="btn" type="button" :disabled="exporting || !hasResults" @click="onExportSummary">
          <AppIcon name="export" :size="12" />导出汇总 CSV
        </button>
        <button class="btn" type="button" :disabled="exporting || !hasCurves" @click="onExportCurves">
          <AppIcon name="export" :size="12" />导出曲线 CSV
        </button>
      </div>

      <!-- Results -->
      <template v-if="batch.results.value && batch.results.value.length">
        <div class="sec-label">结果（点击行展开逐峰参数）</div>
        <div class="rscroll">
          <table class="table rtable">
            <thead>
              <tr>
                <th>曲线</th>
                <th>模式</th>
                <th class="r">R²</th>
                <th class="r">迭代</th>
                <th class="r">峰数</th>
              </tr>
            </thead>
            <tbody v-for="r in batch.results.value" :key="r.id" :class="`st-${r.status}`">
              <tr class="frow" :class="{ open: openRows.has(r.id) }" @click="toggleRow(r.id)">
                <td class="rname" :title="r.error ?? r.name">
                  <span class="chev">{{ openRows.has(r.id) ? '▾' : '▸' }}</span>
                  <span :class="{ 'is-viewing-name': batch.viewingId.value === r.id }">{{ r.name }}</span>
                  <span v-if="r.error" class="rerr">{{ r.error }}</span>
                </td>
                <td>{{ modeLabel(r.mode) }}</td>
                <td class="r num">{{ r.status === 'done' && r.r2 !== undefined ? fmtSig(r.r2, 5) : r.status === 'pending' ? '待拟合' : statusText(r.status) }}</td>
                <td class="r num">{{ r.iterations ?? '—' }}</td>
                <td class="r num">{{ r.peaks?.length ?? '—' }}</td>
              </tr>
              <template v-if="openRows.has(r.id) && r.peaks && r.peaks.length">
                <tr class="phead">
                  <td>#</td>
                  <td>峰形</td>
                  <td class="r">中心 ± err</td>
                  <td class="r">峰高 ± err</td>
                  <td class="r">FWHM</td>
                  <td class="r">面积</td>
                </tr>
                <tr v-for="p in r.peaks" :key="p.index" class="prow">
                  <td>{{ p.index }}</td>
                  <td>{{ p.fnName }}</td>
                  <!-- B1: height/area/FWHM/stderr are ≥ 0 by definition —
                       fmtNonNeg kills "-0"/NaN/Inf; center stays signed. -->
                  <td class="r num">{{ fmtSig(p.center, 6) }} <span class="fixed">{{ p.centerFixed ? '固定' : `± ${fmtNonNeg(p.centerErr, 3)}` }}</span></td>
                  <td class="r num">{{ fmtNonNeg(p.height, 5) }} ± {{ fmtNonNeg(p.heightErr, 3) }}</td>
                  <td class="r num">{{ fmtNonNeg(p.fwhm, 5) }}</td>
                  <td class="r num">{{ fmtNonNeg(p.area, 6) }}</td>
                </tr>
              </template>
            </tbody>
          </table>
        </div>
        <p class="hint">{{ currentMode.name }}：{{ currentMode.detail }} 批量曲线不做平滑 / 扣底等数据步预处理，按原始数据拟合。</p>
      </template>
    </div>
  </div>
</template>

<style scoped>
.content {
  padding: 2px 12px 12px;
}
.pt-help {
  display: inline-flex;
  align-items: center;
  margin-left: auto;
}
.panel-title :deep(.help-pop) {
  left: auto;
  right: 0;
  top: calc(100% + 6px);
  bottom: auto;
  width: 300px;
  max-width: 300px;
  transform: translateY(2px) !important;
}
.sec-head {
  display: flex;
  align-items: center;
  gap: 8px;
  position: relative;
}
.head-btns {
  margin-left: auto;
  display: inline-flex;
  gap: 6px;
}
/* Viewing banner / 查看模式横幅 */
.viewing {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 2px 0 8px;
  padding: 7px 9px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius-sm);
  background: var(--accent-soft);
  color: var(--accent);
  font-size: var(--fs-body);
}
.viewing-text {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  color: var(--text-1);
}
.viewing-sub {
  font-size: var(--fs-small);
  color: var(--text-2);
}
/* Reference summary */
.tcard {
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  padding: 8px 10px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--bg-2);
  font-size: var(--fs-small);
}
.trow {
  display: flex;
  gap: 10px;
  min-width: 0;
}
.trow .k {
  flex: none;
  width: 62px;
  color: var(--text-2);
}
.trow .v {
  min-width: 0;
  color: var(--text-1);
  word-break: break-all;
}
.warn-hint {
  margin: 8px 0 0;
  padding: 7px 9px;
  font-size: var(--fs-small);
  border: 1px solid var(--warning);
  border-radius: var(--radius-sm);
  background: var(--warning-soft);
  color: var(--text-1);
}
/* Mode cards */
.modes {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 8px;
}
.mode {
  display: flex;
  flex-direction: column;
  gap: 5px;
  padding: 9px 10px;
  text-align: left;
  font: inherit;
  color: var(--text-1);
  background: var(--bg-1);
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  cursor: pointer;
  transition: border-color var(--speed-fast) ease, background-color var(--speed-fast) ease;
}
.mode:hover:not(.on) {
  border-color: var(--text-3);
}
.mode.on {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.mode-head {
  display: flex;
  align-items: center;
  gap: 7px;
}
.radio {
  width: 12px;
  height: 12px;
  flex: none;
  border-radius: 50%;
  border: 1.5px solid var(--border-strong);
  background: var(--bg-1);
}
.mode.on .radio {
  border-color: var(--accent);
  background: radial-gradient(circle, var(--accent) 0 45%, var(--bg-1) 50%);
}
.mode-name {
  font-weight: 600;
  font-size: var(--fs-body);
}
.mode-no {
  margin-left: auto;
  font-size: 10px;
  font-weight: 600;
  color: var(--text-2);
  border: 1px solid var(--border-strong);
  border-radius: 8px;
  padding: 0 6px;
  line-height: 15px;
}
.mode.on .mode-no {
  color: var(--accent);
  border-color: var(--accent-line);
}
.mode-detail {
  font-size: var(--fs-small);
  line-height: 1.5;
  color: var(--text-2);
}
.notice {
  display: flex;
  align-items: flex-start;
  gap: 7px;
  margin: 8px 0 0;
  padding: 7px 9px;
  font-size: var(--fs-small);
  line-height: 1.5;
  border: 1px solid var(--warning);
  border-radius: var(--radius-sm);
  background: var(--warning-soft);
  color: var(--text-1);
}
.notice.free {
  border-color: var(--accent-line);
  background: var(--accent-soft);
}
.notice :deep(.icon) {
  flex: none;
  margin-top: 2px;
  color: var(--warning);
}
.notice.free :deep(.icon) {
  color: var(--accent);
}
.advanced {
  margin-top: 6px;
  font-size: var(--fs-small);
}
.advanced summary {
  cursor: pointer;
  color: var(--text-2);
  user-select: none;
}
.advanced summary:hover {
  color: var(--text-1);
}
.advanced .inline {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 6px 0 4px;
}
.advanced .inline .k {
  color: var(--text-2);
}
.advanced .inline .field {
  width: 64px;
}
/* Baseline mode segmented control (B2) */
.bl-seg {
  display: inline-flex;
  border: 1px solid var(--border-strong);
  border-radius: var(--radius);
  overflow: hidden;
  align-self: flex-start;
}
.bl-seg.off {
  color: var(--text-2);
  border-style: dashed;
  padding: 5px 12px;
  font-size: var(--fs-small);
  cursor: default;
}
.seg {
  border: none;
  background: var(--bg-1);
  color: var(--text-2);
  font: inherit;
  font-size: var(--fs-small);
  padding: 6px 14px;
  cursor: pointer;
  transition: background-color var(--speed-fast) ease, color var(--speed-fast) ease;
}
.seg + .seg {
  border-left: 1px solid var(--border-strong);
}
.seg:hover:not(.on) {
  color: var(--text-1);
  background: var(--bg-2);
}
.seg.on {
  /* WCAG fix (2026-11-25 audit): --accent on --accent-soft measured 3.21:1
   * — below the 4.5:1 minimum for small text — and the on/off tint gap was
   * ΔE76 ≈ 20. Darker label + deeper tint: ≈5.4:1 / ΔE ≈ 35. */
  background: rgba(59, 130, 246, 0.16);
  color: #1d4ed8;
  font-weight: 600;
}
.bl-hint {
  margin: 4px 0 0;
}
/* Thumbnails: fixed 3 × 2 pages (B4) */
.empty {
  margin: 0;
}
.thumbs {
  display: grid;
  grid-template-columns: repeat(3, 1fr);
  gap: 8px;
}
.thumb-card {
  position: relative;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--bg-1);
  overflow: hidden;
  transition: border-color var(--speed-fast) ease;
}
.thumb-card:hover {
  border-color: var(--text-3);
}
.thumb-card.is-viewing {
  border-color: var(--accent);
  box-shadow: 0 0 0 2px var(--accent-soft);
}
.thumb-card.is-failed {
  border-color: color-mix(in srgb, var(--danger) 55%, var(--border));
}
.thumb-btn {
  display: flex;
  flex-direction: column;
  width: 100%;
  padding: 5px 5px 6px;
  border: none;
  background: transparent;
  font: inherit;
  text-align: left;
  cursor: pointer;
  color: var(--text-1);
}
.thumb-btn:disabled {
  cursor: default;
}
.tc-name {
  margin-top: 4px;
  font-size: var(--fs-small);
  font-weight: 600;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-meta {
  display: flex;
  gap: 8px;
  font-size: 10px;
  color: var(--text-2);
}
.tc-status {
  font-weight: 600;
}
.is-done .tc-status {
  color: var(--success);
}
.is-running .tc-status {
  color: var(--accent);
}
.is-failed .tc-status {
  color: var(--danger);
}
.tc-r2 {
  font-variant-numeric: tabular-nums;
}
.tc-del {
  position: absolute;
  top: 3px;
  right: 3px;
  width: 17px;
  height: 17px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  border: 1px solid var(--border);
  border-radius: 4px;
  background: var(--bg-1);
  color: var(--text-2);
  cursor: pointer;
  opacity: 0;
  transition: opacity var(--speed-fast) ease;
}
.thumb-card:hover .tc-del,
.tc-del:focus-visible {
  opacity: 1;
}
.tc-del:hover:not(:disabled) {
  color: var(--danger);
  border-color: var(--danger);
}
/* Pager (B4) */
.pager {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 8px;
}
.pager-label {
  font-size: var(--fs-small);
  color: var(--text-2);
  font-variant-numeric: tabular-nums;
}
/* Progress */
.prog {
  display: flex;
  flex-direction: column;
  gap: 4px;
  margin-top: 10px;
}
.pbar {
  height: 8px;
  border-radius: 4px;
  background: var(--bg-2);
  border: 1px solid var(--border);
  overflow: hidden;
}
.pfill {
  height: 100%;
  background: var(--accent);
  transition: width 0.2s ease;
}
/* Actions */
.actions {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
  margin-top: 10px;
}
/* Results table */
.rscroll {
  max-height: 320px;
  overflow: auto;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}
.rtable {
  font-size: var(--fs-small);
}
.rtable th {
  position: sticky;
  top: 0;
}
.rtable tbody.st-failed .frow td {
  color: var(--danger);
}
.frow {
  cursor: pointer;
}
.chev {
  display: inline-block;
  width: 12px;
  color: var(--text-3);
}
.rname {
  max-width: 210px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.is-viewing-name {
  color: var(--accent);
  font-weight: 600;
}
.rerr {
  display: block;
  color: var(--danger);
  font-size: 10px;
}
.phead td {
  background: var(--bg-2);
  color: var(--text-2);
  font-weight: 600;
  font-size: 10px;
}
.prow td {
  font-size: var(--fs-small);
}
.fixed {
  color: var(--warning);
  font-weight: 600;
}
</style>
