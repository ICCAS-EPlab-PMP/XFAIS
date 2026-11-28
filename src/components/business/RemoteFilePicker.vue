<template>
  <div
    v-if="visible"
    class="rfp-backdrop"
    :data-testid="testIds.remotePickerBackdrop"
    @click.self="$emit('close')"
  >
    <div class="rfp-dialog">
      <header class="rfp-header">
        <h3>{{ t('remoteData.picker.title') }}</h3>
        <button class="rfp-close" type="button" @click="$emit('close')">×</button>
      </header>

      <!-- 用户要求的常显提示（仅远端页签）/ always-on notice (remote tab only) -->
      <p v-if="tab === 'remote'" class="rfp-notice" :data-testid="testIds.remotePickerNotice">
        ⚠ {{ t('remoteData.picker.notice') }}
      </p>

      <!-- 页签：远端目录 / 缓存池 / remote browse vs cache pool -->
      <div class="rfp-tabs" data-testid="remote-picker-tabs">
        <button
          type="button"
          class="rfp-tab"
          :class="{ 'rfp-tab--active': tab === 'remote' }"
          @click="switchTab('remote')"
        >
          {{ t('remoteData.picker.tabRemote') }}
        </button>
        <button
          type="button"
          class="rfp-tab"
          :class="{ 'rfp-tab--active': tab === 'cache' }"
          @click="switchTab('cache')"
        >
          {{ t('remoteData.picker.tabCache') }}
        </button>
      </div>

      <!-- 未配置远端服务器 / server not configured -->
      <div v-if="!hasProfile" class="rfp-empty">
        <p>{{ t('remoteData.picker.needSetup') }}</p>
        <router-link class="rfp-link" to="/settings">
          {{ t('remoteData.picker.goSettings') }}
        </router-link>
      </div>

      <!-- 缓存池页签：无损压缩暂存，免下载直接选用 / cache pool tab -->
      <template v-else-if="tab === 'cache'">
        <div
          ref="cacheListEl"
          class="rfp-list"
          :class="{ 'rfp-boxing': boxSel?.kind === 'cache' }"
          data-testid="remote-picker-cache-list"
          @pointerdown="onListPointerDown($event, 'cache')"
        >
          <div v-if="cacheLoading" class="rfp-empty">
            {{ t('remoteData.picker.cacheLoading') }}
          </div>
          <div v-else-if="cacheEntries.length === 0" class="rfp-empty">
            {{ t('remoteData.picker.cacheEmpty') }}
          </div>
          <label
            v-for="entry in cacheEntries"
            :key="entry.path"
            class="rfp-entry"
            :class="{ 'rfp-filtered': isCacheFiltered(entry) }"
            :data-key="entry.path"
          >
            <input
              v-if="!isCacheFiltered(entry)"
              type="checkbox"
              :checked="cacheSelected.includes(entry.path)"
              @change="toggleCache(entry)"
            />
            <span v-else class="rfp-radio-spacer" />
            <span class="rfp-name rfp-name--plain">📄 {{ entry.name }}</span>
            <span class="rfp-size">{{ humanSize(entry.size) }} · {{ cacheDate(entry.mtime) }}</span>
          </label>
        </div>
        <p class="rfp-cache-hint">{{ t('remoteData.picker.cacheHint', { ttl: cacheTtlMinutes }) }}</p>
        <div class="rfp-status">
          <span class="rfp-mini-actions">
            <button
              v-if="!singleFile"
              class="rfp-mini-btn"
              type="button"
              :disabled="cacheLoading || cacheEntries.length === 0"
              :data-testid="testIds.remotePickerSelectAll"
              @click="selectAllCache"
            >
              {{ t('remoteData.picker.selectAll') }}
            </button>
            <button
              class="rfp-mini-btn"
              type="button"
              :disabled="cacheSelected.length === 0"
              @click="cacheSelected = []"
            >
              {{ t('remoteData.picker.clearSelection') }}
            </button>
            <span v-if="singleFile" :data-testid="testIds.remotePickerSingleStatus">
              {{ t('remoteData.picker.singleFileHint') }}
            </span>
          </span>
          <span>{{ t('remoteData.picker.selectedFiles', { count: cacheSelected.length }) }}</span>
        </div>
        <footer class="rfp-footer">
          <button class="rfp-btn" type="button" @click="$emit('close')">
            {{ t('remoteData.picker.cancel') }}
          </button>
          <button
            class="rfp-btn rfp-btn-primary"
            type="button"
            :disabled="!canConfirmCache"
            :data-testid="testIds.remotePickerCacheConfirm"
            @click="confirmCache"
          >
            {{ t('remoteData.picker.confirm') }}
          </button>
        </footer>
      </template>

      <template v-else>
        <!-- 连接中/失败 / connecting or failed -->
        <div v-if="!session.connected()" class="rfp-connecting">
          <p v-if="connecting">{{ t('remoteData.connecting') }}</p>
          <template v-else-if="connectError">
            <p class="rfp-error">{{ connectError }}</p>
            <button class="rfp-btn" type="button" @click="retryConnect">
              {{ t('remoteData.picker.retry') }}
            </button>
          </template>
        </div>

        <!-- 浏览 / browse -->
        <template v-else>
          <div class="rfp-crumb">
            <input
              v-model="manualPath"
              class="rfp-input"
              type="text"
              :data-testid="testIds.remotePickerList + '-path'"
              @keyup.enter="openDir(manualPath)"
            />
            <button class="rfp-btn" type="button" :disabled="loading" @click="openDir(currentPath)">
              {{ t('remoteData.refresh') }}
            </button>
            <button class="rfp-btn" type="button" :disabled="currentPath === '/'" @click="goUp">
              {{ t('remoteData.goUp') }}
            </button>
            <!-- 跳回主目录/根目录 / jump back to the configured home or root -->
            <button
              class="rfp-btn"
              type="button"
              :disabled="loading"
              :title="t('remoteData.picker.goHomeHint')"
              :data-testid="testIds.remotePickerGoHome"
              @click="goHome"
            >
              ⌂ {{ t('remoteData.picker.goHome') }}
            </button>
            <button
              class="rfp-btn"
              type="button"
              :disabled="loading || currentPath === '/'"
              :data-testid="testIds.remotePickerGoRoot"
              @click="goRoot"
            >
              / {{ t('remoteData.picker.goRoot') }}
            </button>
          </div>
          <!-- 记忆目录失效回退提示 / remembered path fallback notice -->
          <p v-if="pathNotice" class="rfp-path-notice" :data-testid="testIds.remotePickerPathNotice">
            ⚠ {{ pathNotice }}
          </p>

          <div
            ref="remoteListEl"
            class="rfp-list"
            :class="{ 'rfp-boxing': boxSel?.kind === 'remote' }"
            :data-testid="testIds.remotePickerList"
            @pointerdown="onListPointerDown($event, 'remote')"
          >
            <div v-if="entries.length === 0 && !loading" class="rfp-empty">
              {{ t('remoteData.browserEmpty') }}
            </div>
            <label
              v-for="entry in entries"
              :key="entry.name"
              class="rfp-entry"
              :class="{ 'rfp-dir': entry.isDir, 'rfp-filtered': isFiltered(entry) }"
              :data-key="entryPath(entry)"
            >
              <input
                v-if="entryCheckboxVisible(entry)"
                :checked="isSelected(entry)"
                type="checkbox"
                @change="toggle(entry)"
              />
              <span v-else class="rfp-radio-spacer" />
              <button
                class="rfp-name"
                type="button"
                @click="onRowNameClick(entry)"
              >
                {{ entry.isDir ? '📁' : '📄' }} {{ entry.name }}
              </button>
              <span class="rfp-size">{{ entry.isDir ? '—' : humanSize(entry.size) }}</span>
            </label>
          </div>

          <div class="rfp-status">
            <span v-if="mode === 'files'" class="rfp-mini-actions">
              <button
                v-if="!singleFile"
                class="rfp-mini-btn"
                type="button"
                :disabled="loading || entries.length === 0"
                @click="selectAllRemote"
              >
                {{ t('remoteData.picker.selectAll') }}
              </button>
              <button
                class="rfp-mini-btn"
                type="button"
                :disabled="selected.length === 0"
                @click="selected = []"
              >
                {{ t('remoteData.picker.clearSelection') }}
              </button>
              <span :data-testid="testIds.remotePickerSingleStatus">
                {{ singleFile
                  ? t('remoteData.picker.singleFileSelected', { count: selected.length })
                  : t('remoteData.picker.selectedFiles', { count: selected.length }) }}
              </span>
            </span>
            <span v-else>
              {{ selected ? selected : t('remoteData.picker.noFolderSelected') }}
            </span>
            <span v-if="downloading" class="rfp-progress">
              {{ Math.round(progress * 100) }}% {{ progressMessage }}
            </span>
          </div>

          <footer class="rfp-footer">
            <button class="rfp-btn" type="button" :disabled="downloading" @click="$emit('close')">
              {{ t('remoteData.picker.cancel') }}
            </button>
            <button
              class="rfp-btn rfp-btn-primary"
              type="button"
              :disabled="!canConfirm || downloading"
              :data-testid="testIds.remotePickerConfirm"
              @click="confirm"
            >
              {{ downloading ? t('remoteData.downloadProgress') : t('remoteData.picker.confirm') }}
            </button>
          </footer>
        </template>
      </template>
    </div>
    <!-- 长按框选矩形（fixed，覆盖于弹窗之上）/ long-press box-selection rect -->
    <div v-if="boxSel" class="rfp-box-rect" :style="boxRectStyle" />
  </div>
</template>

<script setup lang="ts">
/**
 * RemoteFilePicker.vue — 「从远端服务器选择数据」通用弹窗
 *
 * 浏览 SFTP 远端目录 → 勾选文件/目录 → 下载到本机临时文件夹
 * （系统 temp 的 xfais-remote-cache/，同尺寸跳过）→ 把本地路径交回
 * 调用方视图的既有处理流程。常显提示：不建议大规模处理。
 * mode='files'：默认多选；multiple=false 为严格单文件模式（只能选恰好 1 个
 *   文件，目录不可勾选），返回下载后的本地文件绝对路径列表；
 * mode='folder'：仅目录单选，返回下载后的本地目录路径。
 * 每次打开按服务器 id 记住/恢复上次浏览目录（localStorage）；路径失效依次
 * 回退到设置主目录 / 根目录并提示，提供跳回主目录/根目录按钮。
 *
 * mode='files': multi-select by default; multiple=false is a strict single-file
 *   mode (exactly one file, folders never selectable); mode='folder': a single
 *   directory. Remembers/restores the last browsed directory per server id in
 *   localStorage; falls back to the configured home, then root, with a notice
 *   when the remembered path is invalid.
 */
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { testIds } from '@/lib/testIds'
import { primaryServer } from '@/lib/remoteSftpProfile'
import { useSettings } from '@/lib/settings'
import { useTransport } from '@/lib/transport'
import {
  submitRemoteDataTask,
  useRemoteSftpSession,
  type CachePoolEntry,
  type RemoteEntry
} from '@/lib/remoteSftpSession'

const props = withDefaults(defineProps<{
  visible: boolean
  mode?: 'files' | 'folder'
  /** 仅允许这些扩展名的文件（不含点，如 ['poni']）；空 = 不过滤。 */
  extensions?: string[]
  /** files 模式是否允许多选；false = 严格单文件模式（目录不可勾选、点选替换）。
   *  Whether 'files' mode is multi-select; false = strict single-file mode. */
  multiple?: boolean
}>(), {
  visible: false,
  mode: 'files',
  extensions: () => [],
  multiple: true
})

const emit = defineEmits<{
  close: []
  /** files 模式：本地文件绝对路径列表；folder 模式：目录路径。 */
  picked: [payload: { files: string[]; folder: string | null }]
}>()

const { t } = useI18n()
const session = useRemoteSftpSession()
const transport = useTransport()
const settingsState = useSettings()

const hasProfile = computed(() => {
  const primary = primaryServer()
  return Boolean(primary?.host && primary?.username)
})
const connecting = ref(false)
const connectError = ref('')
const loading = ref(false)
const currentPath = ref('/')
const manualPath = ref('/')
const entries = ref<RemoteEntry[]>([])
const selected = ref<string[]>([])
const downloading = ref(false)
const progress = ref(0)
const progressMessage = ref('')
/** 路径回退提示 / notice shown when the remembered path had to fall back */
const pathNotice = ref('')

/** 严格单文件模式 / strict single-file mode (files + multiple=false) */
const singleFile = computed(() => props.mode === 'files' && !props.multiple)
/** 主服务器 id，用作「上次目录」记忆的键 / primary server id = memory key */
const serverKey = computed(() => primaryServer()?.id ?? '')

const canConfirm = computed(() => {
  if (props.mode === 'folder') return selected.value.length === 1
  if (singleFile.value) return selected.value.length === 1
  return selected.value.length > 0
})
const canConfirmCache = computed(() =>
  singleFile.value ? cacheSelected.value.length === 1 : cacheSelected.value.length > 0
)

// ── 按服务器记忆上次打开的目录 / per-server remembered last directory ──────
// localStorage 单一 JSON：{ [serverId]: path }，跨应用重启保留。
const REMEMBER_KEY = 'xfaos.remotePicker.lastDir.v1'

function readRemembered(): Record<string, string> {
  try {
    const raw = localStorage.getItem(REMEMBER_KEY)
    if (!raw) return {}
    const parsed = JSON.parse(raw) as Record<string, unknown>
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return {}
    const out: Record<string, string> = {}
    for (const [id, value] of Object.entries(parsed)) {
      if (typeof value === 'string' && value.startsWith('/')) out[id] = value
    }
    return out
  } catch {
    return {}
  }
}

/** 写入某服务器的上次目录；id 由调用方固定，避免切换主服务器时串写。
 *  Write the last directory for a server; the caller pins the id so a primary
 *  switch cannot cross-contaminate another server's memory. */
function writeRemembered(path: string, id: string = serverKey.value): void {
  if (!id) return
  try {
    const all = readRemembered()
    all[id] = path
    localStorage.setItem(REMEMBER_KEY, JSON.stringify(all))
  } catch {
    /* 存储异常时仅保留内存态 / best-effort on blocked/full storage */
  }
}

function rememberedPath(id: string = serverKey.value): string {
  return readRemembered()[id] ?? ''
}

// ── 缓存池页签（无损压缩暂存；免下载直接选用）───────────────────────────
const tab = ref<'remote' | 'cache'>('remote')
const cacheEntries = ref<CachePoolEntry[]>([])
const cacheLoading = ref(false)
const cacheSelected = ref<string[]>([])
const cacheTtlMinutes = computed(() => settingsState.remoteSync?.cache?.ttlMinutes ?? 1440)
const cacheDir = computed(() => settingsState.remoteSync?.cache?.dir ?? '')
const cacheCompress = computed(() => settingsState.remoteSync?.cache?.compress !== false)

function switchTab(next: 'remote' | 'cache'): void {
  tab.value = next
  if (next === 'cache') {
    void loadCachePool()
    return
  }
  // 回到远端页签：若主服务器在缓存页期间已切换（files/folder 模式同样适用），
  // 或连接尚未建立，则重新定位并校验路径。
  // Back to remote: relocate/validate if the primary changed while on the
  // cache tab (applies to both modes), or if the session was never established.
  if (props.visible && hasProfile.value && (relocatePending || !session.connected())) {
    relocatePending = false
    void ensureServer()
  }
}

async function loadCachePool(): Promise<void> {
  cacheLoading.value = true
  try {
    const result = await submitRemoteDataTask(transport, {
      action: 'cache_pool_list',
      cacheDir: cacheDir.value,
      cacheTtlMinutes: cacheTtlMinutes.value
    })
    cacheEntries.value =
      result.status === 'ok' && Array.isArray(result.entries)
        ? (result.entries as CachePoolEntry[])
        : []
    cacheSelected.value = []
  } finally {
    cacheLoading.value = false
  }
}

function isCacheFiltered(entry: CachePoolEntry): boolean {
  if (props.extensions.length === 0) return false
  const lower = entry.name.toLowerCase()
  return !props.extensions.some(ext => lower.endsWith(`.${ext.toLowerCase()}`))
}

function toggleCache(entry: CachePoolEntry): void {
  if (boxJustApplied) return // 长按框选刚结束，吞掉随行的 click/change
  if (isCacheFiltered(entry)) return
  // 严格单文件：点选即替换，永远最多 1 项 / strict single-file: replace
  if (singleFile.value) {
    cacheSelected.value = cacheSelected.value[0] === entry.path ? [] : [entry.path]
    return
  }
  const idx = cacheSelected.value.indexOf(entry.path)
  if (idx >= 0) cacheSelected.value.splice(idx, 1)
  else cacheSelected.value.push(entry.path)
}

function cacheDate(mtime: number): string {
  const d = new Date(mtime * 1000)
  return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`
}

function confirmCache(): void {
  if (!canConfirmCache.value) return
  // 严格单文件兜底：剔除被过滤/失效的缓存项，要求恰好 1 个文件才交给调用方。
  // Strict single-file guard: drop filtered/stale entries, require exactly 1.
  const files = singleFile.value
    ? cacheSelected.value
        .filter(p => {
          const cur = cacheEntries.value.find(e => e.path === p)
          return !cur || !isCacheFiltered(cur)
        })
        .slice(0, 1)
    : [...cacheSelected.value]
  if (singleFile.value && files.length !== 1) {
    cacheSelected.value = files
    return
  }
  emit('picked', { files, folder: null })
  emit('close')
}

/** 扩展名过滤（客户端显示层）：被过滤的文件置灰且不可勾选。 */
function isFiltered(entry: RemoteEntry): boolean {
  if (entry.isDir || props.extensions.length === 0) return false
  const lower = entry.name.toLowerCase()
  return !props.extensions.some(ext => lower.endsWith(`.${ext.toLowerCase()}`))
}

/** 该行是否显示勾选框：
 *  folder 模式 = 仅目录；严格单文件 = 仅未被过滤的文件（目录一律不可勾选）；
 *  files 多选 = 未被过滤的文件/目录均可。
 *  Whether a row shows a checkbox: folder → dirs only; strict single →
 *  files only (folders never selectable); files multi → any non-filtered row. */
function entryCheckboxVisible(entry: RemoteEntry): boolean {
  if (isFiltered(entry)) return false
  if (props.mode === 'folder') return entry.isDir
  if (singleFile.value) return !entry.isDir
  return true
}

// 打开/关闭弹窗：按服务器 id 恢复上次目录；切换服务器或连接后一律先校验
// 路径再进入，失效依次回退「记忆目录 → 设置主目录 → 根目录」并提示。
// On open, restore the remembered directory for the current server; every
// connect/server switch validates the path before entering, falling back to
// the configured home then '/' with a notice when the path is invalid.
let ensureGen = 0
let relocatePending = false

watch(
  () => props.visible,
  async open => {
    if (!open) {
      selected.value = []
      connectError.value = ''
      cacheSelected.value = []
      pathNotice.value = ''
      return
    }
    if (tab.value === 'cache') {
      void loadCachePool()
      return
    }
    if (!hasProfile.value) return
    relocatePending = false
    await ensureServer()
  }
)

// 切换主服务器时（弹窗打开期间）重新定位并校验：files / folder 模式都适用；
// 若此时停在缓存池页签，则标记待重定位，回到远端页签时补做。
// React to a primary change while the dialog is open (both files and folder
// modes). If the cache tab is active, defer the relocation until we return.
watch(serverKey, () => {
  if (!props.visible || !hasProfile.value) return
  if (tab.value === 'remote') void ensureServer()
  else relocatePending = true
})

function retryConnect(): void {
  void ensureServer()
}

async function ensureServer(): Promise<void> {
  const gen = ++ensureGen
  // 已连接到旧服务器 → 断开重连（各处理页「远端选择」固定用主服务器）
  // Connected to a stale server → reconnect (pickers always use the primary).
  if (
    session.connected()
    && serverKey.value
    && session.activeServerId.value !== serverKey.value
  ) {
    await session.disconnect()
    if (gen !== ensureGen) return // 期间又切换了主服务器 / superseded
    selected.value = []
  }
  if (!session.connected()) {
    connecting.value = true
    try {
      await ensureConnected(gen)
    } finally {
      if (gen === ensureGen) connecting.value = false
    }
    return
  }
  await enterRememberedDir(gen)
}

async function ensureConnected(gen: number): Promise<void> {
  connectError.value = ''
  pathNotice.value = ''
  const err = await session.connect()
  if (gen !== ensureGen) return // 过期结果不落地 / discard a stale result
  if (err) {
    const mismatch = err.includes('不匹配') || err.toLowerCase().includes('mismatch')
    connectError.value = mismatch ? t('remoteData.fingerprintChanged') : err
    return
  }
  await enterRememberedDir(gen)
}

/** 进入记忆目录：逐个候选先 list 校验；失效依次回退「设置主目录 → 根目录」，
 *  两种回退都提示；只有 list 成功才写记忆，连接/列举全失败不写任何路径。
 *  Enter the remembered directory after validating each candidate; on failure
 *  fall back to the configured home, then root, with a notice in both cases.
 *  Memory is written only after a successful list; a total failure writes none. */
async function enterRememberedDir(gen: number): Promise<void> {
  if (!session.connected()) return
  const id = serverKey.value // 固定本次所属服务器 / pin the server for this run
  selected.value = []
  loading.value = true
  try {
    const remembered = rememberedPath(id)
    const home = primaryServer()?.remoteDir || '/'
    // 候选顺序：记忆目录 → 设置主目录 → 根目录（去重、跳过空值）
    // Candidate order: remembered → configured home → root (dedup, skip empty).
    const candidates: string[] = []
    for (const p of [remembered, home, '/']) {
      if (p && !candidates.includes(p)) candidates.push(p)
    }
    let lastMessage = ''
    for (const candidate of candidates) {
      const result = await session.list(candidate)
      if (gen !== ensureGen) return // 结果已过期 / superseded by a newer run
      if (result.ok) {
        connectError.value = ''
        applyDirResult(result.path ?? candidate, result.entries, id)
        // 未落在首选（记忆目录/主目录）时提示已回退
        // Notice whenever we did not land on the first candidate.
        pathNotice.value = candidate === candidates[0]
          ? ''
          : t('remoteData.picker.dirFallback', { path: candidate })
        return
      }
      lastMessage = result.message ?? ''
    }
    // 连接/列举彻底失败：不写记忆、不假装回退成功；提示给出完整说法并
    // 带上最后一条错误（常显 pathNotice，已连接时 connectError 不可见）。
    // Total failure: no memory write and no fake success; show the full
    // statement plus the last error through the always-visible pathNotice.
    connectError.value = lastMessage || 'list failed'
    currentPath.value = '/'
    manualPath.value = '/'
    entries.value = []
    pathNotice.value = t('remoteData.picker.dirAllFailed', {
      error: lastMessage,
    })
  } finally {
    if (gen === ensureGen) loading.value = false
  }
}

/** 落地一次成功的 list 结果（含写入记忆）。 / Commit a successful list result. */
function applyDirResult(path: string, list: RemoteEntry[], id: string = serverKey.value): void {
  currentPath.value = path
  manualPath.value = path
  entries.value = list
  writeRemembered(path, id)
}

async function openDir(path: string): Promise<void> {
  if (!session.connected()) return
  const id = serverKey.value
  const gen = ensureGen
  loading.value = true
  try {
    const result = await session.list(path)
    if (gen !== ensureGen) return // 主服务器已切换，丢弃过期结果
    if (!result.ok) {
      // 已连接时 connectError 只在未连接块渲染、不可见：改走常显的
      // pathNotice 通道显示后端错误；列表与当前目录保持不变，路径框回退。
      // While connected, connectError is hidden; surface the backend error
      // through the always-visible pathNotice, keep the list/current dir, and
      // roll the path input back to the actual current directory.
      pathNotice.value = t('remoteData.picker.dirOpenFailed', {
        error: result.message ?? 'list failed',
      })
      manualPath.value = currentPath.value
      return
    }
    connectError.value = ''
    pathNotice.value = ''
    applyDirResult(result.path ?? path, result.entries, id)
  } finally {
    if (gen === ensureGen) loading.value = false
  }
}

function goUp(): void {
  if (currentPath.value === '/') return
  void openDir(currentPath.value.replace(/\/[^/]+$/, '') || '/')
}

/** 主目录 = 设置中配置的 remoteDir；根目录 = '/'。两者都走校验后的 openDir。
 *  Home = configured remoteDir; root = '/'. Both go through validated openDir. */
function goHome(): void {
  void openDir(primaryServer()?.remoteDir || '/')
}

function goRoot(): void {
  void openDir('/')
}

function entryPath(entry: RemoteEntry): string {
  const base = currentPath.value === '/' ? '' : currentPath.value
  return `${base}/${entry.name}`
}

function isSelected(entry: RemoteEntry): boolean {
  return selected.value.includes(entryPath(entry))
}

function toggle(entry: RemoteEntry): void {
  if (boxJustApplied) return // 长按框选刚结束，吞掉随行的 click/change
  const path = entryPath(entry)
  if (props.mode === 'folder') {
    // 目录单选 / folder mode: single selection, directories only
    selected.value = entry.isDir ? [path] : []
    return
  }
  if (singleFile.value) {
    // 严格单文件：目录永不入选，点另一个文件是替换而非累加
    // Strict single-file: never a folder, clicking another file replaces.
    if (entry.isDir || isFiltered(entry)) return
    selected.value = selected.value[0] === path ? [] : [path]
    return
  }
  const idx = selected.value.indexOf(path)
  if (idx >= 0) {
    selected.value.splice(idx, 1)
  } else {
    selected.value.push(path)
  }
}

// ── 长按框选 / long-press box selection ──────────────────────────────────────
// 按住 400ms 进入框选：拖矩形，松手时与矩形相交且可勾选的行被批量
// 勾选/取消——起始行为已勾选时为「去除」模式（第二次包含 = 去除）。
// Press-and-hold 400ms enters box selection; rows intersecting the rect on
// release are bulk-toggled. When the row under the press start was already
// selected the operation is removal (second containment = deselect).

const remoteListEl = ref<HTMLElement | null>(null)
const cacheListEl = ref<HTMLElement | null>(null)
const boxSel = ref<null | {
  x0: number
  y0: number
  x1: number
  y1: number
  kind: 'remote' | 'cache'
  mode: 'add' | 'remove'
}>(null)
let longPressTimer: number | null = null
let longPressStart: { x: number; y: number; kind: 'remote' | 'cache' } | null = null
let boxJustApplied = false

const boxRectStyle = computed(() => {
  const b = boxSel.value
  if (!b) return {}
  return {
    left: Math.min(b.x0, b.x1) + 'px',
    top: Math.min(b.y0, b.y1) + 'px',
    width: Math.abs(b.x1 - b.x0) + 'px',
    height: Math.abs(b.y1 - b.y0) + 'px',
  }
})

function rowStateAt(kind: 'remote' | 'cache', x: number, y: number): { key: string; checked: boolean } | null {
  const el = document.elementFromPoint(x, y)
  const row = el?.closest('.rfp-entry') as HTMLElement | null
  if (!row) return null
  const key = row.getAttribute('data-key')
  if (!key) return null
  const cb = row.querySelector('input[type="checkbox"]') as HTMLInputElement | null
  return { key, checked: cb?.checked ?? false }
}

function onListPointerDown(e: PointerEvent, kind: 'remote' | 'cache'): void {
  if (e.button !== 0) return
  if ((e.target as HTMLElement).tagName === 'INPUT') return // checkbox 自己的点击
  const startX = e.clientX
  const startY = e.clientY
  longPressStart = { x: startX, y: startY, kind }
  longPressTimer = window.setTimeout(() => {
    longPressTimer = null
    if (!longPressStart) return
    const hit = rowStateAt(kind, startX, startY)
    longPressStart = null
    if (!hit) return
    // 起始行已勾选 → 本次框选为「去除」/ already-selected start = removal
    boxSel.value = {
      x0: startX,
      y0: startY,
      x1: startX,
      y1: startY,
      kind,
      mode: hit.checked ? 'remove' : 'add',
    }
    boxJustApplied = true
  }, 400)
}

function onWindowPointerMove(e: PointerEvent): void {
  if (boxSel.value) {
    boxSel.value = { ...boxSel.value, x1: e.clientX, y1: e.clientY }
    return
  }
  if (longPressStart && longPressTimer !== null) {
    const dx = e.clientX - longPressStart.x
    const dy = e.clientY - longPressStart.y
    if (dx * dx + dy * dy > 36) {
      // 移动超阈值 → 是滚动/拖拽，不是长按，取消待定计时器
      window.clearTimeout(longPressTimer)
      longPressTimer = null
      longPressStart = null
    }
  }
}

function onWindowPointerUp(): void {
  if (longPressTimer !== null) {
    window.clearTimeout(longPressTimer)
    longPressTimer = null
  }
  longPressStart = null
  if (boxSel.value) {
    finalizeBoxSelect(boxSel.value)
    boxSel.value = null
    window.setTimeout(() => {
      boxJustApplied = false
    }, 60)
  }
}

function finalizeBoxSelect(sel: NonNullable<typeof boxSel.value>): void {
  const el = sel.kind === 'remote' ? remoteListEl.value : cacheListEl.value
  if (!el) return
  const lx = Math.min(sel.x0, sel.x1)
  const rx = Math.max(sel.x0, sel.x1)
  const ly = Math.min(sel.y0, sel.y1)
  const ry = Math.max(sel.y0, sel.y1)
  const keys: string[] = []
  for (const row of Array.from(el.querySelectorAll<HTMLElement>('.rfp-entry'))) {
    if (!row.querySelector('input[type="checkbox"]')) continue // 过滤行/无勾选行
    const r = row.getBoundingClientRect()
    const ix = Math.max(0, Math.min(rx, r.right) - Math.max(lx, r.left))
    const iy = Math.max(0, Math.min(ry, r.bottom) - Math.max(ly, r.top))
    const key = row.getAttribute('data-key')
    if (ix > 0 && iy > 0 && key) keys.push(key)
  }
  const target = sel.kind === 'remote' ? selected : cacheSelected
  const strict = singleFile.value
  // 严格单文件白名单：只认当前列表里真实存在、未被过滤的文件/缓存行；
  // 目录路径（即便被框选等路径污染）绝不进入选择状态。
  // Strict single-file whitelist: only real, non-filtered file rows / cache
  // rows; directory paths never enter the selection, even if polluted.
  const allowed = new Set<string>()
  if (strict && sel.kind === 'remote') {
    for (const e of entries.value) {
      if (!e.isDir && !isFiltered(e)) allowed.add(entryPath(e))
    }
  } else if (strict) {
    for (const e of cacheEntries.value) {
      if (!isCacheFiltered(e)) allowed.add(e.path)
    }
  }
  for (const k of keys) {
    if (strict) {
      if (!allowed.has(k)) continue
      // 严格单文件模式下框选也只保留恰好 1 个文件
      // In strict single-file mode box-selection also keeps exactly one file.
      if (sel.mode === 'add') target.value = [k]
      else target.value = []
      break
    }
    const idx = target.value.indexOf(k)
    if (sel.mode === 'add' && idx < 0) target.value.push(k)
    if (sel.mode === 'remove' && idx >= 0) target.value.splice(idx, 1)
  }
}

function onRowNameClick(entry: RemoteEntry): void {
  if (boxJustApplied) return // 框选刚结束，吞掉随行的 click（防误开目录）
  if (entry.isDir) void openDir(entryPath(entry))
}

function selectAllRemote(): void {
  // 严格单文件模式下「全选」按钮已在模板隐藏；此处兜底也只取第一个文件。
  // Select-all is hidden in strict single-file mode; guard still keeps 1 file.
  if (singleFile.value) {
    const first = entries.value.find(e => !e.isDir && !isFiltered(e))
    selected.value = first ? [entryPath(first)] : []
    return
  }
  for (const entry of entries.value) {
    if (entry.isDir && props.mode !== 'files') continue
    if (isFiltered(entry)) continue
    const path = entryPath(entry)
    if (!selected.value.includes(path)) selected.value.push(path)
  }
}

function selectAllCache(): void {
  if (singleFile.value) {
    const first = cacheEntries.value.find(e => !isCacheFiltered(e))
    cacheSelected.value = first ? [first.path] : []
    return
  }
  for (const entry of cacheEntries.value) {
    if (isCacheFiltered(entry)) continue
    if (!cacheSelected.value.includes(entry.path)) cacheSelected.value.push(entry.path)
  }
}

onMounted(() => {
  window.addEventListener('pointermove', onWindowPointerMove)
  window.addEventListener('pointerup', onWindowPointerUp)
})

onBeforeUnmount(() => {
  window.removeEventListener('pointermove', onWindowPointerMove)
  window.removeEventListener('pointerup', onWindowPointerUp)
  if (longPressTimer !== null) window.clearTimeout(longPressTimer)
})

function humanSize(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  if (n < 1024 * 1024 * 1024) return `${(n / 1024 / 1024).toFixed(1)} MB`
  return `${(n / 1024 / 1024 / 1024).toFixed(2)} GB`
}

async function confirm(): Promise<void> {
  if (!canConfirm.value || downloading.value) return
  // 严格单文件：confirm 再兜底一次——剔除当前列表中的目录项/被过滤文件，
  // 目录路径（即便选择状态被框选污染）一律不下载，且必须恰好 1 个文件。
  // Strict single-file: final guard — drop directory / filtered rows of the
  // current listing; never download a directory, require exactly one file.
  let paths: string[]
  if (singleFile.value) {
    paths = selected.value
      .filter(p => {
        const cur = entries.value.find(e => entryPath(e) === p)
        // 不在当前列表中的旧选择（UI 只可能加入文件）仍允许 / stale pick
        // from another directory is kept (UI can only have added a file).
        if (!cur) return true
        return !cur.isDir && !isFiltered(cur)
      })
      .slice(0, 1)
    if (paths.length !== 1) {
      selected.value = paths
      return
    }
  } else {
    paths = selected.value
  }
  downloading.value = true
  progress.value = 0
  progressMessage.value = ''
  try {
    const outcome = await session.download(paths, currentPath.value, {
      useTemp: true,
      // 无损压缩缓存池（v0.5.0）：下载入池 + 就地压缩 + TTL 惰性回收；
      // 池内命中直接取用（设置 → 远程数据同步 → 缓存池可关）。
      cachePool: true,
      cacheDir: cacheDir.value,
      cacheCompress: cacheCompress.value,
      cacheTtlMinutes: cacheTtlMinutes.value,
      serverKey: primaryServer()?.id ?? '',
      onProgress: (p, m) => {
        progress.value = p
        progressMessage.value = m
      }
    })
    if (outcome.status === 'error') {
      connectError.value = outcome.message ?? 'download failed'
      return
    }
    if (props.mode === 'folder') {
      emit('picked', { files: [], folder: outcome.outputDir })
    } else {
      emit('picked', { files: outcome.downloaded, folder: null })
    }
    emit('close')
  } finally {
    downloading.value = false
  }
}
</script>

<style scoped>
.rfp-backdrop {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.45);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 1000;
}

.rfp-dialog {
  width: min(680px, 92vw);
  max-height: 84vh;
  display: flex;
  flex-direction: column;
  background: var(--color-surface, #fff);
  border-radius: 10px;
  padding: 16px;
}

.rfp-header {
  display: flex;
  justify-content: space-between;
  align-items: center;
  margin-bottom: 8px;
}

.rfp-header h3 {
  margin: 0;
  font-size: 16px;
}

.rfp-close {
  border: none;
  background: transparent;
  font-size: 20px;
  cursor: pointer;
}

.rfp-notice {
  font-size: 12.5px;
  padding: 8px 10px;
  border-radius: 6px;
  background: rgba(234, 179, 8, 0.12);
  margin: 0 0 10px;
}

/* 记忆目录失效回退提示 / remembered-directory fallback notice */
.rfp-path-notice {
  font-size: 12px;
  padding: 6px 10px;
  border-radius: 6px;
  background: rgba(234, 179, 8, 0.12);
  color: #b45309;
  margin: -2px 0 8px;
}

.rfp-empty {
  padding: 20px;
  text-align: center;
  font-size: 13px;
  opacity: 0.85;
}

.rfp-link {
  display: inline-block;
  margin-top: 8px;
  color: var(--color-primary, #1e40af);
}

.rfp-crumb {
  display: flex;
  gap: 6px;
  margin-bottom: 8px;
  /* 新增主目录/根目录按钮后允许换行 / wrap after the home/root buttons */
  flex-wrap: wrap;
}

.rfp-input {
  flex: 1;
  padding: 6px 8px;
  border: 1px solid var(--color-border, #d0d7de);
  border-radius: 6px;
  font-size: 13px;
}

.rfp-list {
  border: 1px solid var(--color-border, #d0d7de);
  border-radius: 6px;
  min-height: 180px;
  max-height: 340px;
  overflow: auto;
  flex: 1;
}

.rfp-entry {
  display: flex;
  align-items: center;
  gap: 8px;
  padding: 4px 10px;
  font-size: 13px;
}

.rfp-entry:hover {
  background: rgba(30, 64, 175, 0.06);
}

.rfp-filtered {
  opacity: 0.45;
}

.rfp-entry.rfp-filtered .rfp-name {
  cursor: default;
}

.rfp-tabs {
  display: flex;
  gap: 6px;
  margin-bottom: 10px;
}

.rfp-tab {
  flex: 1;
  padding: 6px 0;
  border: 1px solid var(--color-border, #d0d7de);
  border-radius: 6px;
  background: var(--color-surface, #fff);
  font-size: 13px;
  cursor: pointer;
}

.rfp-tab--active {
  border-color: var(--color-primary, #1e40af);
  color: var(--color-primary, #1e40af);
  font-weight: 600;
}

.rfp-cache-hint {
  font-size: 12px;
  opacity: 0.7;
  margin: 6px 0 0;
}

.rfp-name--plain {
  cursor: default;
}

/* 长按框选：批量勾选矩形 + 拖拽期间禁用文本选择 */
.rfp-box-rect {
  position: fixed;
  border: 1px solid var(--color-primary, #1e40af);
  background: rgba(30, 64, 175, 0.12);
  pointer-events: none;
  z-index: 1100;
}

.rfp-boxing,
.rfp-boxing * {
  user-select: none;
}

/* 全选/清空小按钮 */
.rfp-mini-actions {
  display: inline-flex;
  gap: 6px;
  align-items: center;
}

.rfp-mini-btn {
  padding: 2px 8px;
  border: 1px solid var(--color-border, #d0d7de);
  border-radius: 4px;
  background: var(--color-surface, #fff);
  font-size: 12px;
  cursor: pointer;
}

.rfp-mini-btn:disabled {
  opacity: 0.45;
  cursor: not-allowed;
}

.rfp-radio-spacer {
  width: 13px;
}

.rfp-name {
  flex: 1;
  text-align: left;
  border: none;
  background: transparent;
  cursor: pointer;
  padding: 2px 0;
  font-size: 13px;
  color: inherit;
}

.rfp-dir .rfp-name {
  font-weight: 600;
}

.rfp-size {
  opacity: 0.6;
  font-size: 12px;
  white-space: nowrap;
}

.rfp-status {
  display: flex;
  justify-content: space-between;
  gap: 8px;
  font-size: 12.5px;
  margin: 8px 0;
  flex-wrap: wrap;
}

.rfp-progress {
  opacity: 0.75;
}

.rfp-error {
  color: #b91c1c;
  font-size: 13px;
}

.rfp-footer {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
}

.rfp-btn {
  padding: 6px 14px;
  border: 1px solid var(--color-border, #d0d7de);
  border-radius: 6px;
  background: var(--color-surface, #fff);
  font-size: 13px;
  cursor: pointer;
}

.rfp-btn:disabled {
  opacity: 0.5;
  cursor: not-allowed;
}

.rfp-btn-primary {
  background: var(--color-primary, #1e40af);
  border-color: var(--color-primary, #1e40af);
  color: #fff;
}

.rfp-connecting {
  padding: 20px;
  text-align: center;
  font-size: 13px;
}
</style>
