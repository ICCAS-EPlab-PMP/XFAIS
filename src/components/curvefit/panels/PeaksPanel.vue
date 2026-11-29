<script setup lang="ts">
/**
 * 放峰页（自动拟合 工作台）：一键"放峰+拟合"（原版 auto placement 主流程），
 * 之后调整锚点/参数会自动重拟合（Adjust Fit 循环）；下方保留手动放置与
 * 数值编辑。
 */
import { computed, ref } from 'vue'
import AppIcon from '../AppIcon.vue'
import HelpTip from '../HelpTip.vue'
import ParamRow from '../ParamRow.vue'
import type { PeakFnId } from '@/lib/pwcore/shared/registry'
import { PEAK_FN_MAP } from '@/lib/pwcore/shared/registry'
import { FN_GROUPS, createPeak, removePeak, selectPeak, setParam, setParamLocked, setPeakEnabled, usePeaks } from '@/lib/curvefit/stores/peaks'
import { useUi } from '@/lib/curvefit/stores/ui'
import { pushCommand } from '@/lib/curvefit/stores/undo'
import { pushToast } from '@/lib/curvefit/stores/toast'
import { detectPeaks, evalPeakAt, estimateFwhm } from '@/lib/curvefit/core-bridge/engine'
import { estimateLocalWidth } from '@/lib/fitEngine'
import { startFit } from '@/lib/curvefit/stores/fit'
import { useSpectrum } from '@/lib/curvefit/stores/spectrum'
import { fmtSig, parseNum } from '@/lib/curvefit/utils/format'
import { guardContextFrom, repairPeakParams, widthKeysOfSpec } from '@/lib/curvefit/utils/paramGuard'
import { isOpenParamBurst, mergeParamEdit, settleParamEdit } from '@/lib/curvefit/utils/liveParamEdit'

const pk = usePeaks()
const ui = useUi()
const sp = useSpectrum()

// -- 自动拟合 one-click (place + fit, the reference application auto placement flow) ------------
const afMethod = ref<'residual' | 'deriv2'>('residual')
const afSens = ref(0.6)
const afMax = ref(12)
const afRunning = ref(false)

function run自动拟合(): void {
  const xv = sp.x.value
  const yv = sp.y.value
  if (!xv || !yv) {
    pushToast('warn', '没有数据：请先导入数据或加载示例')
    return
  }
  afRunning.value = true
  try {
    let found
    try {
      found = detectPeaks(xv, yv, {
        method: afMethod.value,
        sensitivity: afSens.value,
        maxPeaks: afMax.value,
        fn: pk.defaultFn.value,
        smoothWindow: 0,
      })
    } catch (err) {
      pushToast('error', `寻峰失败：${err instanceof Error ? err.message : String(err)}`)
      return
    }
    if (found.length === 0) {
      pushToast('warn', '未检出峰：试着提高灵敏度或更换方法')
      return
    }
    // Replacing placements mirrors the original: changing scan settings
    // discards custom placements and rebuilds the autoscan.
    const snap = pk.exportSnapshot()
    while (pk.list.value.length > 0) removePeak(pk.list.value[pk.list.value.length - 1].id)
    for (const d of found) {
      createPeak(pk.defaultFn.value, d.x0, d.y0, Math.max(d.width, 1e-12))
    }
    const after = pk.exportSnapshot()
    pushCommand({
      label: `自动拟合 放峰 (+${found.length})`,
      undo: () => pk.importSnapshot(snap),
      redo: () => pk.importSnapshot(after),
    })
    pushToast('success', `自动拟合：已放置 ${found.length} 个峰，开始拟合…`)
    void startFit({})
  } finally {
    afRunning.value = false
  }
}

// -- placement shape + width (2026-11-25) -------------------------------------

/**
 * One-click shapes. Voigt is the default (user request: 「一般放峰都默认
 * VOIGT峰型，用户可以点切换为高斯」); every other registry shape stays
 * reachable through the select next to the switch.
 * 一键切换峰形：默认 Voigt（用户要求），点「高斯」即切换；其余峰形在旁边的下拉里。
 */
const QUICK_FNS: { id: PeakFnId; label: string }[] = [
  { id: 'voigt', label: 'Voigt' },
  { id: 'gauss', label: '高斯' },
]

function setQuickFn(id: PeakFnId): void {
  pk.defaultFn.value = id
}

const placeFwhmText = computed(() => {
  const v = pk.effectivePlaceFwhm()
  return typeof v === 'number' && Number.isFinite(v) ? fmtSig(v, 4) : '—'
})

function onPlaceFwhm(e: Event): void {
  const el = e.target as HTMLInputElement
  // text box with inputmode="numeric": parse the text (valueAsNumber is NaN here)
  const v = parseNum(el.value)
  pk.setPlaceFwhm(Number.isFinite(v) && v > 0 ? v : null)
  el.value = placeFwhmText.value
}

function resetPlaceFwhm(): void {
  pk.setPlaceFwhm(null)
  pushToast('info', '放峰峰宽已恢复为自动估计')
}

// -- peak list / editor --------------------------------------------------------

/**
 * The rows depend on curvesVersion on purpose: an anchor drag writes the
 * peak's raw parameter object for the whole gesture (no Vue re-render per
 * frame) and bumps curvesVersion once on release — this is what makes the
 * list pick the new values up.
 * rows 刻意依赖 curvesVersion：锚点拖动期间只写峰的原始参数对象（不逐帧触发
 * Vue），松手时 bump 一次——峰列表靠它读到新值。
 */
const rows = computed(() => {
  const version = pk.curvesVersion.value
  return pk.list.value.map((p, i) => {
    const meta = PEAK_FN_MAP.get(p.fn)
    const res = pk.resultById.value.get(p.id)
    const h = evalPeakAt(p.fn, p.p, p.p.a1)
    const fwhm = res ? res.fwhm : estimateFwhm(p.fn, p.p, h)
    return {
      p,
      // `version` is carried on the row (and rendered as a data attribute):
      // it is what makes this computed depend on curvesVersion.
      version,
      index: i + 1,
      fnLabel: meta?.name ?? p.fn,
      center: res ? res.center : p.p.a1,
      height: res ? res.height : h,
      fwhm,
    }
  })
})

function onDefaultFn(id: string): void {
  pk.defaultFn.value = id as PeakFnId
}

function onDelete(id: string): void {
  const snap = pk.exportSnapshot()
  removePeak(id)
  const after = pk.exportSnapshot()
  pushCommand({
    label: '删峰',
    undo: () => pk.importSnapshot(snap),
    redo: () => pk.importSnapshot(after),
  })
}

function onToggleEnabled(id: string): void {
  const peak = pk.list.value.find((p) => p.id === id)
  if (!peak) return
  const before = peak.enabled
  const idx = pk.list.value.findIndex((p) => p.id === id) + 1
  setPeakEnabled(id, !before)
  pushCommand({
    label: '峰 开/关',
    undo: () => setPeakEnabled(id, before),
    redo: () => setPeakEnabled(id, !before),
  })
  // 停用会让该峰从蓝色拟合包络上消失（峰仍在列表里）——明确告知，避免误解为
  // “峰丢了”。/ Disabling removes the component from the blue model envelope
  // while the peak stays in the list: say so instead of leaving a mystery.
  pushToast('info', before ? `已停用 P${idx}（不参与拟合）` : `已启用 P${idx}`)
}

function onLock(peakId: string, key: string, locked: boolean): void {
  const peak = pk.list.value.find((p) => p.id === peakId)
  setParamLocked(peak ?? null, key, locked)
}

/** Selected peak + registry metadata for the inline numeric editor. */
const selectedPeak = computed(() => {
  const id = pk.selectedId.value
  return id ? pk.list.value.find((p) => p.id === id) : undefined
})
const selectedMeta = computed(() => (selectedPeak.value ? PEAK_FN_MAP.get(selectedPeak.value.fn) : undefined))
const selectedIndex = computed(() => {
  const id = pk.selectedId.value
  const i = pk.list.value.findIndex((p) => p.id === id)
  return i >= 0 ? i + 1 : 0
})

/** Editor rows — re-read on curvesVersion for the same reason as `rows`. */
const selectedParams = computed(() => {
  const version = pk.curvesVersion.value
  const p = selectedPeak.value
  const meta = selectedMeta.value
  if (!p || !meta) return []
  return meta.params.map((pm) => ({ pm, value: p.p[pm.key] ?? 0, locked: !!p.locked[pm.key], version }))
})

/**
 * Parameter edit entry (2026-11-25, live editing). `live` = applied while
 * typing / arrow-stepping: silent width guard, value folded into a merged
 * undo burst (utils/liveParamEdit.ts). Commit (Enter / blur) settles the
 * burst and toasts only when the effective FWHM was really corrected.
 * 参数编辑入口（实时编辑）。live=输入/步进即应用：宽度守卫静默生效，值并入
 * 合并撤销爆发；回车/失焦结算爆发，且只有有效 FWHM 确实被修正才提示。
 */
function onParam(key: string, v: number, live = false): void {
  const p = selectedPeak.value
  if (!p) return
  if (!Number.isFinite(v)) return
  // Same effective-FWHM guard as the chart anchors (paramGuard.ts): a Voigt's
  // legal near-zero secondary key (γ = 1e-12, pure-Gaussian limit) survives;
  // only a peak whose EFFECTIVE FWHM the data cannot resolve gets fixed.
  // 与图上锚点相同的有效 FWHM 守卫（paramGuard.ts）：Voigt 合法的近零次级键
  // （γ=1e-12，纯高斯极限）原样保留；只有有效峰宽超出数据可分辨范围才修正。
  let next = v
  let fwhmFixed = false
  const xs = sp.x.value
  const ys = sp.y.value
  const ctx = xs && ys ? guardContextFrom(xs, ys) : null
  if (ctx && widthKeysOfSpec(p).includes(key)) {
    const seed = xs && ys ? estimateLocalWidth(xs, ys, p.p['a1'] ?? ctx.xMid) : null
    const probe = { ...p, p: { ...p.p, [key]: next } }
    const fixes = repairPeakParams(probe, ctx, Number.isFinite(seed as number) ? (seed as number) : null)
    next = probe.p[key]
    fwhmFixed = fixes.some((f) => f.via === 'fwhm')
    // Live edits stay silent; the final commit toasts only when the effective
    // FWHM was actually corrected — a floor-only clamp (0 → 1e-12 pure-limit
    // shape) is legal and quiet. / 实时编辑静默；最终提交只有有效 FWHM 确实被
    // 修正才提示——仅钳到注册表下限（0→1e-12 纯极限形状）合法且不提示。
    if (!live && fwhmFixed) {
      pushToast('warn', `宽度 ${fmtSig(v, 4)} 超出数据可分辨范围，已修正为 ${fmtSig(next, 4)}`)
    }
  }
  const before = p.p[key]
  setParam(p, key, next)
  if (live) {
    mergeParamEdit(p.id, key, before, next)
  } else if (isOpenParamBurst(p.id, key)) {
    // Final commit of a live burst: fold the last value in, settle to ONE undo.
    // 实时爆发的最终提交：并入最后一个值，结算为一条撤销记录。
    mergeParamEdit(p.id, key, before, next)
    settleParamEdit()
  } else if (next !== before) {
    pushCommand({
      label: '峰参数',
      undo: () => setParam(p, key, before),
      redo: () => setParam(p, key, next),
    })
  }
}
/** Enter / blur on a param row: settle the live-edit burst into one undo. */
function onParamCommit(): void {
  settleParamEdit()
}
</script>

<template>
  <div class="panel">
    <div class="panel-title">
      <AppIcon name="peak" :size="13" />放峰 · 自动拟合
      <!-- 2026-10-23 用户要求：放峰/锚点的操作说明改为标题行的 ? 图标。 -->
      <span class="pt-help">
        <HelpTip
          :size="17"
          text="手动：图上左键单击任意位置放峰（数据峰正上方也可以）；所有新峰使用同一峰形与同一 FWHM。拟合 / 报告步：左键单击空白也可放峰，沿用此处的默认峰形与峰宽，放峰后自动补一轮拟合；Alt+单击数据点 = 排除。每个峰 3–4 个锚点：主锚（峰位/幅值）、左右半高锚（宽度；高斯/Voigt 等对称峰两侧同步，不对称峰左右独立）、25% 形状锚（4 参数峰）。单击主锚 = 选中并打开峰调整（不改变拟合）；Alt+单击主锚 = 停用/启用该峰（Ctrl+Z 可撤销）；图内右键 / 双击 = 复位视窗。"
        />
      </span>
    </div>
    <div class="content">
      <div class="autofit-card">
        <div class="sec-label">新放峰的峰形</div>
        <div class="shape-row">
          <div class="seg grow" data-ai-id="curvefit:quick-shape">
            <button
              v-for="q in QUICK_FNS"
              :key="q.id"
              type="button"
              :class="{ on: pk.defaultFn.value === q.id }"
              :title="q.id === 'voigt' ? 'Voigt（默认）：高斯与洛伦兹卷积' : '高斯'"
              @click="setQuickFn(q.id)"
            >{{ q.label }}</button>
          </div>
          <select
            class="select select-more"
            :value="pk.defaultFn.value"
            title="更多峰形"
            aria-label="更多峰形"
            @change="onDefaultFn(($event.target as HTMLSelectElement).value)"
          >
            <optgroup v-for="g in FN_GROUPS" :key="g.family" :label="g.label">
              <option v-for="f in g.fns" :key="f.id" :value="f.id">{{ f.name }} — {{ f.label }}</option>
            </optgroup>
          </select>
        </div>
        <!-- 2026-11-25 用户要求：统一使用固定较窄半峰宽，解决同一区域越放越宽。 -->
        <label class="inline">
          <span class="k">放峰峰宽 FWHM</span>
          <input
            class="field num grow"
            :value="placeFwhmText"
            inputmode="decimal"
            title="图上单击放峰时统一使用的半峰宽（x 单位）"
            aria-label="放峰峰宽 FWHM"
            data-ai-id="curvefit:place-fwhm"
            @change="onPlaceFwhm"
          />
          <button
            class="btn sm"
            type="button"
            title="恢复自动估计：取数据中显著峰半高宽的中位数 × 0.6（较窄）"
            :disabled="pk.placeFwhmUser.value === null"
            @click="resetPlaceFwhm"
          >自动</button>
        </label>
        <p class="hint">
          所有手动放置的峰统一使用该 FWHM（{{ pk.placeFwhmUser.value === null ? '自动估计，较窄' : '已手动固定' }}），不再按点击处的数据估计，避免同一区域越放越宽；需要更宽的峰交给拟合或拖动半高锚。
        </p>

        <div class="sec-label">一键 自动拟合（放峰 + 拟合）</div>
        <div class="af-row">
          <label class="inline grow">
            <span class="k">方法</span>
            <select class="select" v-model="afMethod">
              <option value="residual">残差法 (I)</option>
              <option value="deriv2">二阶导数法 (II)</option>
            </select>
          </label>
          <label class="inline num-field">
            <span class="k">上限</span>
            <input class="field num" v-model.number="afMax" inputmode="numeric" />
          </label>
        </div>
        <label class="inline">
          <span class="k">灵敏度</span>
          <input type="range" class="range grow" min="0.05" max="0.95" step="0.05" v-model.number="afSens" />
          <span class="num val">{{ afSens.toFixed(2) }}</span>
        </label>
        <button class="btn primary grow autofit-btn" :disabled="!sp.ready.value || afRunning" @click="run自动拟合">
          <AppIcon name="play" :size="14" />自动拟合 拟合
        </button>
        <p class="hint">放置后立即可在图上拖锚点微调 —— 拟合会自动跟随每次调整（Adjust Fit）。</p>
      </div>

      <div class="sec-label">峰列表（{{ pk.list.value.length }}）</div>
      <div v-if="rows.length === 0" class="hint none">尚未放峰 —— 切到图上点击即可创建第一个峰。</div>
      <div class="cards">
        <div
          v-for="r in rows"
          :key="r.p.id"
          class="card"
          :data-version="r.version"
          :class="{ sel: pk.selectedId.value === r.p.id, off: !r.p.enabled }"
          @click="selectPeak(r.p.id)"
        >
          <span class="dot" :style="{ background: r.p.color }" />
          <div class="meta">
            <div class="line1">
              <span class="fn">{{ r.fnLabel }}</span>
              <span class="idx">#{{ r.index }}</span>
            </div>
            <div class="nums num">
              c {{ fmtSig(r.center, 5) }} · h {{ fmtSig(r.height, 4) }} · FWHM {{ fmtSig(r.fwhm, 4) }}
            </div>
          </div>
          <button
            class="tool"
            :title="r.p.enabled ? '停用（不参与拟合）' : '启用'"
            @click.stop="onToggleEnabled(r.p.id)"
          >
            <AppIcon :name="r.p.enabled ? 'eye' : 'eyeoff'" :size="14" />
          </button>
          <button class="tool danger" title="删除" @click.stop="onDelete(r.p.id)">
            <AppIcon name="trash" :size="14" />
          </button>
        </div>
      </div>
      <!-- 2026-10-23 用户要求：选峰/锁定的说明改为区块标题行的 ? 图标。 -->
      <div v-if="selectedPeak && selectedMeta" class="sec-label sec-head">
        参数 · #{{ selectedIndex }} {{ selectedMeta.name }}
        <HelpTip :size="14" text="单击峰卡片选中后，可直接在下方编辑参数；锁定项不进入拟合参数向量。" />
      </div>
      <div v-if="selectedPeak && selectedMeta" class="param-editor">
        <ParamRow
          v-for="row in selectedParams"
          :key="row.pm.key"
          :label="row.pm.label"
          :param-key="row.pm.key"
          :model-value="row.value"
          :locked="row.locked"
          :min="row.pm.min"
          :max="row.pm.max"
          compact
          live
          @update:model-value="(v) => onParam(row.pm.key, v)"
          @update:live="(v) => onParam(row.pm.key, v, true)"
          @edit-commit="onParamCommit"
          @update:locked="(v) => onLock(selectedPeak!.id, row.pm.key, v)"
        />
      </div>
      <!-- 2026-11-25 实时调参提示。 -->
      <p v-if="selectedPeak && selectedMeta" class="hint live-hint">输入即生效；↑/↓ 微调 1%（Shift ×10，Alt ÷10）</p>

      <div v-if="pk.list.value.some((p) => Object.keys(p.locked).length > 0)" class="locks">
        <div v-for="p in pk.list.value.filter((q) => Object.keys(q.locked).length > 0)" :key="p.id" class="lockrow">
          <span class="dot sm" :style="{ background: p.color }" />
          <span class="mono">
            {{ Object.keys(p.locked).join(', ') }}
          </span>
          <button
            v-for="k in Object.keys(p.locked)"
            :key="k"
            class="chip"
            :title="'解锁 ' + k"
            @click="onLock(p.id, k, false)"
          >
            <AppIcon name="unlock" :size="11" />{{ k }}
          </button>
        </div>
      </div>
    </div>
  </div>
</template>

<style scoped>

.autofit-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 10px;
  margin: 2px 0 10px;
  background: var(--bg-2);
  border: 1px solid var(--border);
  border-radius: var(--radius);
}
.af-row {
  display: flex;
  gap: 8px;
  align-items: center;
}
.af-row .grow, .inline.grow {
  flex: 1;
  min-width: 0;
}
.num-field .field {
  width: 56px;
  text-align: right;
}
.range {
  flex: 1;
  min-width: 0;
  accent-color: var(--accent);
}
.val {
  min-width: 34px;
  text-align: right;
}
.autofit-btn {
  justify-content: center;
}
/* Shape switch + "more shapes" select (2026-11-25). / 峰形一键切换 + 更多峰形。 */
.shape-row {
  display: flex;
  align-items: center;
  gap: 6px;
  margin: 4px 0 8px;
}
.shape-row .grow {
  flex: 1;
  min-width: 0;
}
.shape-row .seg {
  display: flex;
  width: auto;
  height: 26px;
}
.shape-row .seg button {
  flex: 1;
  height: 24px;
}
.select-more {
  width: 128px;
  flex: none;
  font-size: var(--fs-small);
}
.inline .field.grow {
  flex: 1;
  min-width: 0;
  text-align: left;
}
.content {
  padding: 2px 12px 12px;
}
.inline {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 4px 0 8px;
}
.inline .k {
  flex: none;
  font-size: var(--fs-small);
  color: var(--text-2);
}
.param-editor {
  display: flex;
  flex-direction: column;
  gap: 1px;
  padding: 6px 8px;
  margin: 2px 0 4px;
  background: var(--bg-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
}
/* 实时调参提示行（2026-11-25）。 */
.live-hint {
  margin: -2px 0 6px;
  font-size: var(--fs-small);
  color: var(--text-3);
}
.inline .select {
  flex: 1;
  min-width: 0;
}
/* 2026-10-23 用户要求：区块标题行右侧放 ? 图标。 */
.sec-head {
  display: flex;
  align-items: center;
  gap: 6px;
  position: relative;
}
.pt-help {
  display: inline-flex;
  align-items: center;
}
.panel-title .pt-help,
.sec-head .pt-help {
  margin-left: auto;
}
/* 侧栏仅 330px 且 overflow:auto，默认居中/向上的气泡会被裁剪——
   标题行气泡贴右向下展开，区块气泡贴右向上展开。 */
.panel-title :deep(.help-pop) {
  left: auto;
  right: 0;
  top: calc(100% + 6px);
  bottom: auto;
  width: 252px;
  max-width: 252px;
  transform: translateY(2px) !important;
  text-transform: none;
  letter-spacing: normal;
}
.sec-head :deep(.help-pop) {
  left: auto;
  right: 0;
  width: 240px;
  max-width: 240px;
  transform: translateY(2px) !important;
}
.none {
  padding: 6px 0;
}
.cards {
  display: flex;
  flex-direction: column;
  gap: 6px;
}
.card {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 7px 9px;
  background: var(--bg-2);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  cursor: pointer;
  transition: border-color var(--speed-fast) ease, background-color var(--speed-fast) ease;
}
.card:hover {
  background: var(--bg-3);
}
.card.sel {
  border-color: var(--accent);
  background: var(--accent-soft);
}
.card.off {
  opacity: 0.55;
}
.dot {
  width: 9px;
  height: 9px;
  border-radius: 50%;
  flex: none;
  box-shadow: 0 0 0 2px var(--bg-1);
}
.dot.sm {
  width: 7px;
  height: 7px;
}
.meta {
  flex: 1;
  min-width: 0;
}
.line1 {
  display: flex;
  align-items: baseline;
  gap: 6px;
}
.fn {
  font-weight: 600;
  font-size: 12px;
}
.idx {
  font-size: var(--fs-small);
  color: var(--text-3);
}
.nums {
  font-size: var(--fs-small);
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tool {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 24px;
  height: 24px;
  border: none;
  border-radius: var(--radius-sm);
  background: transparent;
  color: var(--text-3);
  cursor: pointer;
  transition: background-color var(--speed-fast) ease, color var(--speed-fast) ease;
}
.tool:hover {
  background: var(--bg-1);
  color: var(--text-1);
}
.tool.danger:hover {
  color: var(--danger);
}
.locks {
  margin-top: 8px;
  border-top: 1px dashed var(--border);
  padding-top: 8px;
  display: flex;
  flex-direction: column;
  gap: 5px;
}
.lockrow {
  display: flex;
  align-items: center;
  gap: 6px;
  font-size: var(--fs-small);
  color: var(--text-2);
}
.mono {
  font-family: var(--mono);
}
.chip {
  display: inline-flex;
  align-items: center;
  gap: 3px;
  height: 18px;
  padding: 0 6px;
  border: 1px solid var(--warning);
  border-radius: 9px;
  background: var(--warning-soft);
  color: var(--warning);
  font-size: 10px;
  cursor: pointer;
}
</style>
