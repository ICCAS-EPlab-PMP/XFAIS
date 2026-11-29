/**
 * Merged undo for LIVE peak-parameter edits (2026-11-25 user request #5).
 *
 * A live edit applies on every keystroke / arrow step; without merging, each
 * keystroke would push an undo command and Ctrl+Z would step back one
 * CHARACTER at a time. One editing burst — same peak + same key, entries
 * < ~1.2 s apart — produces exactly ONE undo record, settled on commit
 * (Enter / blur), when a different burst opens, on idle timeout, and always
 * right before undo()/redo() (via the settler hook registered in undo.ts).
 * 实时调参的撤销合并：一次编辑爆发（同峰同键、间隔 ~1.2s 内的输入/步进）只产生
 * 一条撤销记录；回车/失焦、开启新爆发、空闲超时，以及撤销/重做前（经 undo.ts
 * 注册的结算钩子）都会结算。
 */
import { setParam, usePeaks } from '../stores/peaks'
import { pushCommand, registerEditSettler } from '../stores/undo'

interface ParamBurst {
  peakId: string
  key: string
  /** Value before the first change of this burst (the undo anchor). */
  before: number
  /** Latest applied value. */
  after: number
  timer: ReturnType<typeof setTimeout> | null
}

const IDLE_MS = 1200
let burst: ParamBurst | null = null

/** Push the open burst as a single undo record (no-op when nothing changed). */
export function settleParamEdit(): void {
  const b = burst
  if (!b) return
  burst = null
  if (b.timer !== null) clearTimeout(b.timer)
  if (b.before === b.after) return
  const { peakId, key, before, after } = b
  // Resolve the peak at execute time: it may have moved in the list (or been
  // re-ordered) between the edit and the undo.
  // 撤销/重做执行时再查峰：编辑与撤销之间列表可能已变化。
  const apply = (v: number): void => {
    const p = usePeaks().list.value.find((q) => q.id === peakId)
    if (p) setParam(p, key, v)
  }
  pushCommand({
    label: '峰参数',
    undo: () => apply(before),
    redo: () => apply(after),
  })
}

/** True when the open burst belongs to this peak + key. */
export function isOpenParamBurst(peakId: string, key: string): boolean {
  return burst !== null && burst.peakId === peakId && burst.key === key
}

/**
 * Fold one live value change into the open burst (or open a new one). `from`
 * is the value BEFORE this change — on the first entry of a burst it becomes
 * the undo anchor.
 */
export function mergeParamEdit(peakId: string, key: string, from: number, to: number): void {
  if (burst && (burst.peakId !== peakId || burst.key !== key)) settleParamEdit()
  if (!burst) burst = { peakId, key, before: from, after: to, timer: null }
  else burst.after = to
  if (burst.timer !== null) clearTimeout(burst.timer)
  burst.timer = setTimeout(settleParamEdit, IDLE_MS)
}

// Ctrl+Z / Ctrl+Y must settle the in-flight burst first, or the undo would
// reach PAST the edited value and the burst would pop up afterwards.
// Ctrl+Z / Ctrl+Y 前必须先结算未决爆发，否则撤销会越过编辑值、爆发记录随后才入栈。
registerEditSettler(settleParamEdit)
