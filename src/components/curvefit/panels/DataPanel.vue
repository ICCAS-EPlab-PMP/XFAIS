<script setup lang="ts">
/** 数据页：导入入口、文件信息、点数、范围、权重、排除点管理、显示偏好、平滑。
 *  2026-10-23：粘贴框按用户要求移除（统一走「导入数据」多选导入）。
 *  2026-11-25：平滑从模态对话框移到本面板（数据信息下方），带图上实时预览。 */
import { computed } from 'vue'
import AppIcon from '../AppIcon.vue'
import HelpTip from '../HelpTip.vue'
import type { SmoothMethod } from '@/lib/pwcore/shared/types'
import { useSpectrum } from '@/lib/curvefit/stores/spectrum'
import { useUi } from '@/lib/curvefit/stores/ui'
import { useFit } from '@/lib/curvefit/stores/fit'
import { useBatch } from '@/lib/curvefit/stores/batch'
import { useSmooth } from '@/lib/curvefit/stores/smooth-work'
import { pushCommand } from '@/lib/curvefit/stores/undo'
import { pushToast } from '@/lib/curvefit/stores/toast'
import { fmtSig, parseNum } from '@/lib/curvefit/utils/format'

const sp = useSpectrum()
const ui = useUi()
const fit = useFit()
const batch = useBatch()
const smooth = useSmooth()

const xRange = computed(() => (sp.ready.value ? `${fmtSig(sp.meta.xMin, 6)} … ${fmtSig(sp.meta.xMax, 6)}` : '—'))
const yRange = computed(() => (sp.ready.value ? `${fmtSig(sp.meta.yMin, 6)} … ${fmtSig(sp.meta.yMax, 6)}` : '—'))

const queueCount = computed(() => batch.entries.value.length)

function restoreAll(): void {
  const m = sp.mask.value
  if (!m || sp.meta.excluded === 0) return
  const total = sp.meta.n
  const snap = m.slice()
  sp.restoreAllPoints()
  // Undo/redo rewrite the whole mask: applyMaskSnapshot recomputes
  // meta.excluded and bumps the mask/edit counters.
  // 撤销/重做整体回写掩膜：applyMaskSnapshot 会重算排除计数并刷新计数器。
  pushCommand({
    label: '恢复全部数据',
    undo: () => sp.applyMaskSnapshot(snap),
    redo: () => sp.restoreAllPoints(),
  })
  pushToast('success', `已恢复全部 ${total} 个点`)
}

// -- smoothing (stores/smooth-work.ts) --------------------------------------

const METHODS: { id: SmoothMethod; label: string }[] = [
  { id: 'sg', label: 'Savitzky-Golay' },
  { id: 'movavg', label: '移动平均' },
  { id: 'fftLowpass', label: 'FFT 低通' },
]

/** Largest window the table supports (odd). */
const maxWindow = computed(() => {
  const n = sp.meta.n
  return Math.max(3, n % 2 === 0 ? n - 1 : n)
})
/** The slider stops here; the number box still accepts up to the table size. */
const sliderMaxWindow = computed(() => Math.min(maxWindow.value, 201))

const oddWindow = computed(() =>
  Math.max(3, Math.min(maxWindow.value, Math.round(smooth.smoothWork.window) | 1)),
)
const maxPoly = computed(() => Math.max(2, Math.min(6, oddWindow.value - 2)))
const polyOrder = computed(() =>
  Math.max(2, Math.min(maxPoly.value, Math.round(smooth.smoothWork.polyOrder))),
)
const cutoff = computed(() => Math.min(1, Math.max(0.01, smooth.smoothWork.cutoff)))

function num(v: number, fallback: number): number {
  return Number.isFinite(v) ? v : fallback
}
// These boxes are `inputmode="numeric"` TEXT inputs: `valueAsNumber` is NaN
// on them (it only exists for type=number), so the text is parsed instead.
// 这些是 inputmode="numeric" 的文本框：valueAsNumber 在其上恒为 NaN（只有
// type=number 才有），因此改为解析文本。
function onWindow(e: Event): void {
  const el = e.target as HTMLInputElement
  const v = num(parseNum(el.value), oddWindow.value)
  smooth.smoothWork.window = Math.max(3, Math.min(maxWindow.value, Math.round(v) | 1))
  el.value = String(oddWindow.value)
}
function onPoly(e: Event): void {
  const el = e.target as HTMLInputElement
  const v = num(parseNum(el.value), polyOrder.value)
  smooth.smoothWork.polyOrder = Math.max(2, Math.min(maxPoly.value, Math.round(v)))
  el.value = String(polyOrder.value)
}
function onCutoff(e: Event): void {
  const el = e.target as HTMLInputElement
  const v = num(parseNum(el.value), cutoff.value)
  smooth.smoothWork.cutoff = Math.min(1, Math.max(0.01, v))
  el.value = String(cutoff.value)
}
</script>

<template>
  <div class="panel">
    <div class="panel-title">
      <AppIcon name="data" :size="13" />数据
      <HelpTip
        :size="17"
        text="流程：导入数据（可多选，多条进入批量模式）→ 基线 → 放峰 → 拟合 → 报告。可直接导入 X-FAIS 积分结果：CSV/TXT 多曲线表会按强度列自动拆成多条曲线（首条作参考、其余进批量队列），.xy 按空行分段成多条。多条曲线时：底部曲线条点击切换参考曲线；右侧「批量拟合」步骤以当前曲线为基准逐条拟合，点缩略图即可查看每条的拟合效果。"
      />
    </div>
    <div class="content">
      <!-- 2026-10-23：粘贴录入移除，统一走多选导入。 -->
      <button class="btn primary import-btn" @click="batch.importMultiple()">
        <AppIcon name="import" :size="13" />导入数据（可多选）
      </button>
      <p v-if="queueCount > 0" class="batch-hint">
        批量模式：队列 {{ queueCount }} 条 — 底部曲线条点击切换；「批量拟合」步骤运行
      </p>

      <div class="kv"><span class="k">名称</span><span class="v" :title="sp.meta.title">{{ sp.meta.title || '—' }}</span></div>
      <div class="kv"><span class="k">来源</span><span class="v">{{ sp.meta.source || '—' }}</span></div>
      <div class="kv"><span class="k">点数</span><span class="v num">{{ sp.meta.n }}</span></div>
      <div class="kv"><span class="k">X 范围</span><span class="v num">{{ xRange }}</span></div>
      <div class="kv"><span class="k">Y 范围</span><span class="v num">{{ yRange }}</span></div>
      <div class="kv"><span class="k">权重列 W</span><span class="v">{{ sp.meta.hasW ? '有' : '无' }}</span></div>
      <div class="kv">
        <span class="k">排除点</span>
        <span class="v num" :class="{ warn: sp.meta.excluded > 0 }">{{ sp.meta.excluded }}</span>
      </div>

      <!-- 排除点从曲线中隐去（各步骤均断开），× 标记只在「数据」步显示；
           本卡片是唯一的恢复入口（用户 2026-10-20 要求）。 -->
      <div v-if="sp.meta.excluded > 0" class="excl-notice">
        <div class="excl-text">
          已排除 {{ sp.meta.excluded }} 点：右拖继续排除 · 左拖恢复 · 或一键恢复全部
        </div>
        <p class="excl-sub">排除点在各步骤的曲线上都不显示；要恢复只能回到「数据」步操作。</p>
        <button class="btn primary sm" @click="restoreAll">
          <AppIcon name="restore2" :size="13" />恢复全部数据
        </button>
      </div>

      <!-- 平滑（2026-11-25 用户要求：移入数据步、设参数时直观看到效果）。
           图上实时预览（玫红线），应用后才替换数据列。 -->
      <div class="sec-label sec-head">
        平滑
        <HelpTip
          :size="14"
          text="点选方法并调整参数：图上立即显示平滑后的曲线（玫红线），原始数据保持不动，可直接比较效果（配合滚轮放大细看）。「应用平滑」才替换数据列（Ctrl+Z 可撤销，已有拟合结果随之失效）；「取消预览」放弃。批量曲线不做平滑，按原始数据拟合。"
        />
      </div>
      <div class="smooth-card" :class="{ 'is-previewing': smooth.smoothWork.active }" data-ai-id="curvefit:smooth">
        <div class="seg seg-full">
          <button
            v-for="m in METHODS"
            :key="m.id"
            type="button"
            :class="{ on: smooth.smoothWork.method === m.id }"
            @click="smooth.openSmooth(m.id)"
          >{{ m.label }}</button>
        </div>

        <template v-if="smooth.smoothWork.method === 'sg' || smooth.smoothWork.method === 'movavg'">
          <label class="sw-row">
            <span class="k">窗口点数</span>
            <input
              class="slider grow"
              type="range"
              :min="3"
              :max="sliderMaxWindow"
              :step="2"
              :value="oddWindow"
              aria-label="平滑窗口点数"
              @input="onWindow"
            />
            <input class="field num sw-num" :value="oddWindow" inputmode="numeric" aria-label="平滑窗口点数" @change="onWindow" />
          </label>
        </template>
        <label v-if="smooth.smoothWork.method === 'sg'" class="sw-row">
          <span class="k">多项式阶数</span>
          <input
            class="slider grow"
            type="range"
            :min="2"
            :max="maxPoly"
            :step="1"
            :value="polyOrder"
            aria-label="多项式阶数"
            @input="onPoly"
          />
          <input class="field num sw-num" :value="polyOrder" inputmode="numeric" aria-label="多项式阶数" @change="onPoly" />
        </label>
        <label v-if="smooth.smoothWork.method === 'fftLowpass'" class="sw-row">
          <span class="k">截止频率</span>
          <input
            class="slider grow"
            type="range"
            :min="0.01"
            :max="1"
            :step="0.01"
            :value="cutoff"
            aria-label="FFT 低通截止频率（Nyquist 比例）"
            @input="onCutoff"
          />
          <input class="field num sw-num" :value="cutoff" inputmode="decimal" aria-label="FFT 低通截止频率" @change="onCutoff" />
        </label>

        <p class="hint sw-hint">
          <template v-if="smooth.smoothWork.active">
            正在预览：图上玫红线为平滑结果（原始数据不变）。
          </template>
          <template v-else>点选方法或拖动参数即开始预览。</template>
          「应用平滑」后才替换数据列，可撤销。
        </p>
        <div class="sw-btns">
          <button class="btn" type="button" :disabled="!smooth.smoothWork.active" @click="smooth.cancelSmooth()">
            取消预览
          </button>
          <button class="btn primary" type="button" :disabled="!sp.ready.value" data-ai-id="curvefit:smooth-apply" @click="smooth.applySmooth()">
            <AppIcon name="check" :size="12" />应用平滑
          </button>
        </div>
      </div>

      <div class="sec-label">显示</div>
      <label class="checkbox">
        <input v-model="ui.showPoints.value" type="checkbox" />
        <span class="box"><AppIcon name="check" :size="10" /></span>
        显示数据点标记（小数据集）
      </label>

      <div class="sec-label">拟合窗口</div>
      <div class="kv">
        <span class="k">fitExtent</span>
        <span class="v">每 {{ fit.options.fitExtent }} 点取 1 参与拟合</span>
      </div>
      <p class="hint body">排除点不参与拟合，并从曲线上隐去；fitExtent 只影响拟合输入。</p>
    </div>
  </div>
</template>

<style scoped>
.content {
  padding: 2px 12px 12px;
}
.warn {
  color: var(--warning);
}
/* Exclusion/fitExtent semantics is body copy, not a caption: --text-2. */
.hint.body {
  color: var(--text-2);
}
/* Section title row with its ? icon on the right (2026-10-23 convention). */
.sec-head {
  display: flex;
  align-items: center;
  gap: 6px;
  position: relative;
  margin-top: 12px;
}
.sec-head :deep(.help-pop) {
  left: auto;
  right: 0;
  top: auto;
  bottom: calc(100% + 7px);
  width: 252px;
  max-width: 252px;
}
.panel-title :deep(.help-pop) {
  left: auto;
  right: 0;
  top: calc(100% + 6px);
  bottom: auto;
  width: 252px;
  max-width: 252px;
  transform: translateY(2px) !important;
}
.row-btns {
  display: flex;
  justify-content: flex-end;
  margin-top: 8px;
}
/* Import entry + batch-mode hint (2026-10-23: paste intake removed). /
 * 导入入口 + 批量模式提示。 */
.import-btn {
  width: 100%;
  justify-content: center;
}
.batch-hint {
  margin: 0 0 6px;
  padding: 6px 8px;
  border: 1px solid var(--accent-line);
  border-radius: var(--radius);
  background: var(--accent-soft);
  font-size: var(--fs-small);
  color: var(--text-1);
  line-height: 1.5;
}
/* Exclusion gate notice: warning-tinted card with the one-click restore. /
   排除点门禁提示：警示色卡片 + 一键恢复按钮。 */
.excl-notice {
  margin: 8px 0;
  padding: 9px 10px;
  border: 1px solid var(--warning);
  border-radius: var(--radius);
  background: var(--warning-soft);
}
.excl-text {
  font-size: var(--fs-body);
  font-weight: 600;
  color: var(--text-1);
  line-height: 1.45;
}
.excl-sub {
  margin: 4px 0 8px;
  font-size: var(--fs-small);
  color: var(--text-2);
  line-height: 1.4;
}
.excl-notice .btn {
  width: 100%;
  justify-content: center;
}
.checkbox {
  margin: 2px 0;
}
/* Smoothing card (2026-11-25): inline, below the data info. / 平滑卡片。 */
.smooth-card {
  display: flex;
  flex-direction: column;
  gap: 8px;
  padding: 9px 10px;
  margin-top: 2px;
  border: 1px solid var(--border);
  border-radius: var(--radius);
  background: var(--bg-2);
}
.smooth-card.is-previewing {
  border-color: var(--chart-smooth, #db2777);
}
.seg-full {
  display: flex;
  width: 100%;
}
.seg-full button {
  flex: 1;
  padding: 0 4px;
}
.sw-row {
  display: flex;
  align-items: center;
  gap: 8px;
}
.sw-row .k {
  flex: none;
  width: 64px;
  font-size: var(--fs-small);
  color: var(--text-2);
}
.sw-row .grow {
  flex: 1;
  min-width: 0;
}
.sw-num {
  width: 52px;
  flex: none;
  text-align: right;
}
.sw-hint {
  margin: 0;
}
.sw-btns {
  display: flex;
  gap: 8px;
}
.sw-btns .btn {
  flex: 1;
  justify-content: center;
}
</style>
