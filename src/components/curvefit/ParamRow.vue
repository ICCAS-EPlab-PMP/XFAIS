<script setup lang="ts">
/**
 * One parameter row: label + numeric editor + lock toggle.
 * Commit-on-change with registry bounds clamping; invalid input highlighted.
 *
 * `live` (2026-11-25, peak workbench): the value applies while typing / on
 * arrow-key steps — anchors and curves update immediately without Enter.
 * The text is never rewritten under a typing user; the parent's applied
 * (possibly width-guard-repaired) value is recognised as the echo of our own
 * emit via `pendingEcho`, so external changes (undo/redo/fit) still snap the
 * field back even while focused.
 * `live` 模式：输入/方向键即应用（锚点与曲线即时更新）；绝不回写正在编辑的
 * 文本——父层应用值（可能经有效峰宽守卫修正）通过 pendingEcho 识别为自身
 * 回声；外部改动（撤销/拟合）即使聚焦中也回写文本。
 */
import { computed, nextTick, ref, watch } from 'vue'
import AppIcon from './AppIcon.vue'
import { clampBound, fmtSig, parseNum } from '@/lib/curvefit/utils/format'

const props = withDefaults(
  defineProps<{
    label: string
    paramKey: string
    modelValue: number
    locked?: boolean
    min?: number | null
    max?: number | null
    lockable?: boolean
    compact?: boolean
    /** Live editing: apply while typing, arrow-key stepping. */
    live?: boolean
  }>(),
  { locked: false, min: null, max: null, lockable: true, compact: false, live: false },
)

const emit = defineEmits<{
  'update:modelValue': [v: number]
  /** Live change while focused (commit not yet settled). */
  'update:live': [v: number]
  'update:locked': [v: boolean]
  /** Enter / blur: the editing burst ends here (parent settles undo merge). */
  'editCommit': []
}>()

const editing = ref(String(fmtSig(props.modelValue, 8)))
const invalid = ref(false)
const focused = ref(false)
/** Value this field last pushed (live or commit). */
const lastApplied = ref(props.modelValue)
/** Set by our own emit; consumed by the next modelValue tick so the
 *  guard-repaired echo never rewrites the text. */
let pendingEcho: number | null = null

watch(
  () => props.modelValue,
  (v) => {
    if (pendingEcho !== null) {
      // Our own emit echoed back (possibly width-guard-repaired): never touch
      // the text the user is typing.
      pendingEcho = null
    } else if (!focused.value || v !== lastApplied.value) {
      editing.value = String(fmtSig(v, 8))
    }
    invalid.value = false
  },
)

const display = computed(() => fmtSig(props.modelValue, 6))

/** Parse the field text (inputmode fields keep valueAsNumber NaN). */
function parsed(): number {
  return parseNum(editing.value)
}

/** Apply one value immediately in live mode; records the echo marker. */
function applyLive(v: number): void {
  if (!Number.isFinite(v)) return
  const clamped = clampBound(v, props.min, props.max)
  lastApplied.value = clamped
  pendingEcho = clamped
  emit('update:live', clamped)
}

function onInput(): void {
  if (!props.live || !focused.value) return
  const v = parsed()
  invalid.value = !Number.isFinite(v)
  if (!Number.isFinite(v) || v === props.modelValue) return
  applyLive(v)
}

/**
 * Arrow keys step ±1 % of |value| (Shift ×10, Alt ÷10); 0 steps by 0.01.
 * preventDefault + keep focus + apply immediately.
 * 方向键步进：±1%（Shift ×10，Alt ÷10）；值为 0 时按 0.01 步进，立即生效。
 */
function onKeydown(e: KeyboardEvent): void {
  if (!props.live) return
  if (e.key !== 'ArrowUp' && e.key !== 'ArrowDown') return
  e.preventDefault()
  const cur = parsed()
  const base = Number.isFinite(cur) ? cur : props.modelValue
  const pct = e.shiftKey ? 0.1 : e.altKey ? 0.001 : 0.01
  const stepAbs = Math.abs(base) > 0 ? Math.abs(base) * pct : 0.01
  const next = base + (e.key === 'ArrowUp' ? stepAbs : -stepAbs)
  const clamped = clampBound(next, props.min, props.max)
  editing.value = String(fmtSig(clamped, 8))
  invalid.value = false
  applyLive(clamped)
}

function commit(): void {
  focused.value = false
  const v = parseNum(editing.value)
  if (!Number.isFinite(v)) {
    invalid.value = true
    editing.value = String(fmtSig(props.modelValue, 8))
    emit('editCommit')
    return
  }
  const clamped = clampBound(v, props.min, props.max)
  if (clamped !== props.modelValue) {
    lastApplied.value = clamped
    pendingEcho = clamped
    emit('update:modelValue', clamped)
  }
  emit('editCommit')
  // The parent may have repaired the value (effective-FWHM guard): resync the
  // (now blurred) text to what is really stored.
  // 父层可能已按有效峰宽守卫修正：失焦后把文本回同步为真正存储的值。
  void nextTick(() => {
    if (!focused.value) editing.value = String(fmtSig(props.modelValue, 8))
  })
}
</script>

<template>
  <div class="prow" :class="{ compact: props.compact }">
    <label class="lbl" :title="props.paramKey">{{ props.label }}</label>
    <input
      v-model="editing"
      class="field num"
      :class="{ invalid }"
      inputmode="decimal"
      spellcheck="false"
      @focus="focused = true"
      @input="onInput"
      @keydown="onKeydown"
      @keydown.enter="($event.target as HTMLInputElement).blur()"
      @blur="commit"
    />
    <button
      v-if="props.lockable"
      class="lock"
      :class="{ on: props.locked }"
      :title="props.locked ? '已锁定（拟合中保持不变）' : '未锁定'"
      @click="emit('update:locked', !props.locked)"
    >
      <AppIcon :name="props.locked ? 'lock' : 'unlock'" :size="13" />
    </button>
    <span v-else class="ghost-slot" />
  </div>
</template>

<style scoped>
.prow {
  display: grid;
  grid-template-columns: minmax(72px, 1fr) 110px 26px;
  align-items: center;
  gap: 8px;
  padding: 3px 0;
}
.prow.compact {
  grid-template-columns: minmax(56px, 1fr) 92px 22px;
}
.lbl {
  font-size: var(--fs-small);
  color: var(--text-2);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.lock {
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
.lock:hover {
  background: var(--bg-3);
  color: var(--text-1);
}
.lock.on {
  color: var(--warning);
}
.ghost-slot {
  width: 22px;
}
</style>
