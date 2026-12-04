<template>
  <fieldset :data-testid="testIds.geometryForm" class="geometry-form">
    <legend class="gf-legend">{{ t('business.geometry.title') }}</legend>

    <!-- Mode toggle / 模式切换 -->
    <div class="gf-mode-toggle">
      <button
        type="button"
        :class="['gf-mode-btn', { active: mode === 'poni' }]"
        :data-testid="testIds.geometryModePoni"
        @click="mode = 'poni'"
      >
        {{ t('business.geometry.poniMode') }}
      </button>
      <button
        type="button"
        :class="['gf-mode-btn', { active: mode === 'manual' }]"
        :data-testid="testIds.geometryModeManual"
        @click="switchToManual"
      >
        {{ t('business.geometry.manualMode') }}
      </button>
    </div>

    <!-- PONI file mode / PONI 文件模式 -->
    <div v-if="mode === 'poni'" class="gf-poni-section">
      <FileDialogButton
        mode="openFile"
        :label="t('business.geometry.poniFile')"
        :filters="[{ name: 'PONI', extensions: ['poni'] }]"
        :model-value="poniPath"
        :data-testid="testIds.geometryPoniInput"
        @update:model-value="onPoniPathChange"
      />
      <ServerPickerButton
        v-if="!transport.isDesktop()"
        mode="files"
        :extensions="['poni']"
        @picked="paths => paths[0] && onPoniPathChange(paths[0])"
      />
      <RemotePickerButton
        mode="files"
        :multiple="false"
        :extensions="['poni']"
        @picked="paths => paths[0] && onPoniPathChange(paths[0])"
      />
      <!-- Geometry summary of the selected PONI: makes the active calibration
           (distance / wavelength / pixel / beam center) visible so a SAXS PONI
           can't silently masquerade as WAXS.
           所选 PONI 的几何摘要：显示实际生效的标定参数（距离/波长/像素/光束中心），
           避免 SAXS 标定被误当作 WAXS 使用。 -->
      <div v-if="poniSummary" class="gf-poni-summary" :data-testid="testIds.geometryPoniSummary">
        <div v-if="poniSummary.detector" class="gf-poni-summary-row gf-poni-summary-row--head">
          <span>{{ poniSummary.detector }}</span>
        </div>
        <div class="gf-poni-summary-row">
          <span>d</span><span>{{ poniSummary.distanceMm.toFixed(1) }} mm</span>
        </div>
        <div class="gf-poni-summary-row">
          <span>λ</span><span>{{ poniSummary.wavelengthA.toFixed(4) }} Å</span>
        </div>
        <div class="gf-poni-summary-row">
          <span>px</span><span>{{ poniSummary.pixelUm.toFixed(1) }} µm</span>
        </div>
        <div v-if="Number.isFinite(poniSummary.centerX) && Number.isFinite(poniSummary.centerY)" class="gf-poni-summary-row">
          <span>center</span><span>({{ poniSummary.centerX.toFixed(0) }}, {{ poniSummary.centerY.toFixed(0) }}) px</span>
        </div>
      </div>
      <div v-else-if="poniPath && poniSummaryLoading" class="gf-poni-summary gf-poni-summary--muted">…</div>
    </div>

    <!-- Manual params mode / 手动参数模式 -->
    <div v-else class="gf-manual-section">
      <div class="gf-grid">
        <label class="gf-field">
          <span class="gf-field-label">{{ t('business.geometry.pixelSize') }}</span>
          <NumberField
            class="gf-input"
            step="1"
            min="0.1"
            :model-value="modelValue.pixel1"
            :data-testid="testIds.geometryPixel1"
            @update:model-value="onFieldInput('pixel1', $event)"
          />
        </label>
        <label class="gf-field">
          <span class="gf-field-label">{{ t('business.geometry.distance') }}</span>
          <NumberField
            class="gf-input"
            step="1"
            min="0.1"
            :model-value="modelValue.distance"
            :data-testid="testIds.geometryDistance"
            @update:model-value="onFieldInput('distance', $event)"
          />
        </label>
        <label class="gf-field">
          <span class="gf-field-label">{{ t('business.geometry.wavelength') }}</span>
          <NumberField
            class="gf-input"
            step="0.0001"
            min="0.001"
            :model-value="modelValue.wavelength"
            :data-testid="testIds.geometryWavelength"
            @update:model-value="onFieldInput('wavelength', $event)"
          />
        </label>
        <label class="gf-field">
          <span class="gf-field-label">{{ t('business.geometry.centerX') }}</span>
          <NumberField
            class="gf-input"
            step="1"
            min="0"
            :model-value="modelValue.centerX"
            :data-testid="testIds.geometryCenterX"
            @update:model-value="onFieldInput('centerX', $event)"
          />
        </label>
        <label class="gf-field">
          <span class="gf-field-label">{{ t('business.geometry.centerY') }}</span>
          <NumberField
            class="gf-input"
            step="1"
            min="0"
            :model-value="modelValue.centerY"
            :data-testid="testIds.geometryCenterY"
            @update:model-value="onFieldInput('centerY', $event)"
          />
        </label>
      </div>
    </div>
  </fieldset>
</template>

<script setup lang="ts">
/**
 * GeometryForm.vue — 几何参数表单，支持 PONI 文件或手动输入双模式
 * Geometry parameter form with PONI file or manual entry dual mode
 */
import { ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { testIds } from '@/lib/testIds'
import { useTransport } from '@/lib/transport'
import ServerPickerButton from '@/components/business/ServerPickerButton.vue'
import RemotePickerButton from '@/components/business/RemotePickerButton.vue'
import FileDialogButton from './FileDialogButton.vue'
import NumberField from '@/components/common/NumberField.vue'

/** Geometry parameters shape / 几何参数结构 */
export interface GeometryParams {
  /** PONI file path (poni mode) / PONI 文件路径 */
  poniPath?: string | null
  /** Pixel size in µm / 像素尺寸（µm） */
  pixel1: number
  pixel2: number
  /** Sample-detector distance in mm / 样品-探测器距离（mm） */
  distance: number
  /** Wavelength in Å / 波长（Å） */
  wavelength: number
  /** Beam centre X in pixels / 光束中心 X（像素） */
  centerX: number
  /** Beam centre Y in pixels / 光束中心 Y（像素） */
  centerY: number
}

type GeometryMode = 'poni' | 'manual'

const props = withDefaults(defineProps<{
  /** Geometry params (v-model) / 几何参数 */
  modelValue?: GeometryParams
}>(), {
  modelValue: () => ({
    pixel1: 172,
    pixel2: 172,
    distance: 200,
    wavelength: 1.5418,
    centerX: 512,
    centerY: 512,
  }),
})

const emit = defineEmits<{
  'update:modelValue': [value: GeometryParams]
}>()

const { t } = useI18n()
const transport = useTransport()

const mode = ref<GeometryMode>(props.modelValue.poniPath ? 'poni' : 'manual')
const poniPath = ref<string | null>(props.modelValue.poniPath ?? null)

// ── PONI geometry summary / PONI 几何摘要 ──────────────────────────────────
// Parsed from the selected PONI so the user sees which calibration is
// actually in effect (a 2.5 m SAXS PONI vs a 0.17 m WAXS one).
// 从所选 PONI 解析并展示实际生效的标定参数，避免拿 SAXS 标定当 WAXS 用。

interface PoniSummary {
  distanceMm: number
  wavelengthA: number
  pixelUm: number
  centerX: number
  centerY: number
  detector: string | null
}

const poniSummary = ref<PoniSummary | null>(null)
const poniSummaryLoading = ref(false)

function applyPoniSummary(path: string): void {
  poniSummary.value = null
  poniSummaryLoading.value = true
  transport.submitTask('poni_importer', { action: 'parse', file_path: path }).then((response) => {
    const offResult = transport.onTaskResult(response.taskId, (payload) => {
      const data = payload.data as {
        poni_data?: {
          distance?: number
          wavelength?: number
          pixel_size?: number
          poni1?: number
          poni2?: number
          detector_name?: string
        }
      } | null
      const d = data?.poni_data
      if (typeof d?.distance === 'number' && typeof d.wavelength === 'number') {
        const px = typeof d.pixel_size === 'number' && d.pixel_size > 0 ? d.pixel_size : null
        poniSummary.value = {
          distanceMm: d.distance * 1000,
          wavelengthA: d.wavelength * 1e10,
          pixelUm: (px ?? 0) * 1e6,
          centerX: px && typeof d.poni2 === 'number' ? d.poni2 / px : NaN,
          centerY: px && typeof d.poni1 === 'number' ? d.poni1 / px : NaN,
          detector: typeof d.detector_name === 'string' && d.detector_name ? d.detector_name : null,
        }
      }
      poniSummaryLoading.value = false
      offResult()
      offError()
    })
    const offError = transport.onTaskError(response.taskId, () => {
      poniSummaryLoading.value = false
      offResult()
      offError()
    })
  }).catch(() => {
    poniSummaryLoading.value = false
  })
}

watch(poniPath, (path) => {
  if (path) applyPoniSummary(path)
  else poniSummary.value = null
})

// Parse once on mount when the form starts in PONI mode / 表单以 PONI 模式初始挂载时解析一次
if (poniPath.value) applyPoniSummary(poniPath.value)

watch(() => props.modelValue.poniPath, (val) => {
  poniPath.value = val ?? null
  if (val) mode.value = 'poni'
})

function onPoniPathChange(path: string | null): void {
  poniPath.value = path
  emit('update:modelValue', { ...props.modelValue, poniPath: path })
}

function switchToManual(): void {
  mode.value = 'manual'
  // Clear poniPath so downstream consumers use manual params instead of PONI.
  // Without this, a stale poniPath causes every downstream layer to silently
  // ignore all manual edits ("ghost PONI" bug).
  // 清除 poniPath，使下游使用手动参数而非 PONI。
  // 否则残留的 poniPath 会导致所有手动编辑被静默忽略（"幽灵 PONI" bug）。
  if (props.modelValue.poniPath) {
    poniPath.value = null
    emit('update:modelValue', { ...props.modelValue, poniPath: null })
  }
}

function onFieldInput(field: keyof GeometryParams, value: number | null): void {
  if (value == null || !Number.isFinite(value)) return
  const updated = { ...props.modelValue, [field]: value }
  // Keep pixel1 and pixel2 in sync / 保持 pixel1/pixel2 同步
  if (field === 'pixel1') updated.pixel2 = value
  emit('update:modelValue', updated)
}
</script>

<style scoped>
.geometry-form {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  padding: 16px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}

.gf-legend {
  font-size: 0.9375rem;
  font-weight: 600;
  color: var(--text-primary);
  padding: 0 6px;
}

.gf-mode-toggle {
  display: inline-flex;
  gap: 0;
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  overflow: hidden;
  width: fit-content;
}

.gf-mode-btn {
  padding: 7px 18px;
  border: none;
  background: var(--bg-surface);
  color: var(--text-secondary);
  font-size: 0.8125rem;
  font-weight: 500;
  cursor: pointer;
  transition: background var(--transition-fast), color var(--transition-fast);
}

.gf-mode-btn.active {
  background: var(--primary-bg);
  color: var(--primary);
  font-weight: 600;
}

.gf-mode-btn:not(:last-child) {
  border-right: 1px solid var(--border);
}

.gf-poni-section,
.gf-manual-section {
  display: flex;
  flex-direction: column;
  gap: 12px;
}

/* Long PONI paths must never stretch the host sidebar: let the section shrink
   so the summary rows below can ellipsize. / 长 PONI 路径不得撑宽宿主侧栏：
   允许本节收缩，使下方摘要行可以省略显示。 */
.gf-poni-section {
  min-width: 0;
}

/* PONI geometry summary / PONI 几何摘要 */
.gf-poni-summary {
  border: 1px solid var(--border);
  border-radius: var(--radius-md);
  background: var(--bg-surface-alt);
  padding: 8px 12px;
  display: flex;
  flex-direction: column;
  gap: 2px;
  /* Long-path overflow guard: never exceed the parent width.
     长路径防溢出：不得超过父容器宽度。 */
  max-width: 100%;
}

.gf-poni-summary--muted {
  color: var(--text-muted);
  font-size: 0.75rem;
}

.gf-poni-summary-row {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-family: var(--font-mono);
  font-size: 0.75rem;
  color: var(--text-secondary);
  /* Long-path overflow guard / 长路径防溢出 */
  min-width: 0;
}

.gf-poni-summary-row--head {
  color: var(--text-primary);
  font-weight: 600;
  padding-bottom: 2px;
}

.gf-poni-summary-row span:first-child {
  color: var(--text-muted);
}

/* Value column (incl. the head row's detector name): ellipsize instead of
   stretching the card. / 数值列（含 head 行的探测器名）：过长时省略显示而非
   撑破卡片。 */
.gf-poni-summary-row span:last-child {
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  min-width: 0;
}

.gf-grid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
  gap: 12px;
}

.gf-field {
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.gf-field-label {
  font-size: 0.8125rem;
  color: var(--text-secondary);
  font-weight: 500;
}

.gf-input {
  padding: 8px 10px;
  border-radius: var(--radius-md);
  border: 1px solid var(--border);
  background: var(--bg-surface);
  color: var(--text-primary);
  font-family: var(--font-mono);
  font-size: 0.8125rem;
  transition: border-color var(--transition-fast);
}

.gf-input:focus {
  outline: none;
  border-color: var(--border-focus);
  box-shadow: 0 0 0 2px rgba(59, 130, 246, 0.15);
}
</style>
