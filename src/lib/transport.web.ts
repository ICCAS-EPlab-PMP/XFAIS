/**
 * transport.web.ts — Web browser transport implementing ITransport.
 *
 * Uses native WebSocket for task communication and fetch for HTTP endpoints.
 * File dialogs use hidden <input type="file"> elements and browser download APIs.
 */

import { version as APP_VERSION } from '../../package.json'
import type {
  ITransport,
  PythonStatus,
  AppMeta,
  TaskBinaryPayload,
} from './transport'
import type {
  DialogOpenFileOptions,
  DialogOpenFileResult,
  DialogSaveFileOptions,
  TaskSubmitResponse,
  TaskProgressPayload,
  TaskResultPayload,
  TaskErrorPayload,
  PyfaiCheckResult,
} from '../types/ipc'
import { normalizeTaskParams, adaptTaskResult } from './task-adapter'
import { runLimited, uploadStore } from './upload'

// ── Command → Route mapping ───────────────────────────────────────────────────

const COMMAND_ROUTE_MAP: Record<string, string> = {
  integrate1d: '/api/integrate1d',
  integrate_azimuth: '/api/integrate_azimuth',
  integrate_cake: '/api/integrate_cake',
  integrate_fiber: '/api/integrate_fiber',
  viewer_config: '/api/viewer_config',
  load_preview: '/api/viewer_config',
  mask_maker: '/api/viewer_config',
  h5convert: '/api/h5convert',
  h5convert_scan: '/api/h5convert_scan',
  h5_extract: '/api/h5_extract',
  h5_list_files: '/api/h5_list_files',
  png_generate: '/api/png_generate',
  export_integration: '/api/export_integration',
  calibrant_generate: '/api/calibrant_generate',
  cell_calibrant_generate: '/api/cell_calibrant_generate',
  manual_calibrant_generate: '/api/manual_calibrant_generate',
  list_space_groups: '/api/list_space_groups',
  bg_subtract: '/api/bg_subtract',
  // v0.3.5: direct-beam transmission measurement / 直通光透过率测量
  transmission: '/api/transmission',
  image_math: '/api/image_math',
  poni_importer: '/api/poni_importer',
  image_stitch: '/api/image_stitch',
  orientation_analysis: '/api/orientation_analysis',
  lamellar_analysis: '/api/lamellar_analysis',
  curve_fitting: '/api/curve_fitting',
  // v0.3.0: built-in calibration wizard + AI context / 内置校正向导 + AI 上下文
  calibration: '/api/calibration',
  ai_context: '/api/ai_context',
  // SFTP 远程数据下载（桌面版专用；web 模式后端将拒绝）/ SFTP remote-data download
  remoteData: '/api/remote_data',
  // v0.5.0 数据无损压缩（TIFF Deflate / HDF5 Bitshuffle+LZ4）/ Lossless compression
  compress: '/api/compress',
  // v0.5.0 服务器开放目录浏览/下载暂存（web 专用；桌面用本地对话框）
  // Admin-opened server folders browse & download staging (web-only)
  serverFs: '/api/server_fs'

}

// ── Internal types ────────────────────────────────────────────────────────────

interface PendingTask {
  command: string
}

type ProgressCallback = (payload: TaskProgressPayload) => void
type ResultCallback = (payload: TaskResultPayload) => void
type ErrorCallback = (payload: TaskErrorPayload) => void
type BinaryCallback = (payload: TaskBinaryPayload) => void

function generateUUID(): string {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return crypto.randomUUID()
  }
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, (c) => {
    const r = (Math.random() * 16) | 0
    return (c === 'x' ? r : (r & 0x3) | 0x8).toString(16)
  })
}

// ── WebTransport ──────────────────────────────────────────────────────────────

export class WebTransport implements ITransport {
  private ws!: WebSocket
  private sessionId: string = ''
  private wsReady: Promise<void>
  private resolveReady!: () => void
  private _sessionAcquired!: Promise<void>
  private _resolveSession!: () => void

  private activeTasks: Map<string, PendingTask> = new Map()

  // Reconnect bookkeeping (2026-10-21). / 重连簿记（2026-10-21）。
  private _reconnectAttempts = 0
  private _keepaliveTimer: number | undefined
  private _intentionalClose = false

  // Per-task event handler sets
  private progressHandlers: Map<string, Set<ProgressCallback>> = new Map()
  private resultHandlers: Map<string, Set<ResultCallback>> = new Map()
  private errorHandlerStore: Map<string, Set<ErrorCallback>> = new Map()
  private binaryHandlers: Map<string, Set<BinaryCallback>> = new Map()

  constructor() {
    this._sessionAcquired = new Promise<void>((resolve) => {
      this._resolveSession = resolve
    })
    this.wsReady = this._init()
  }

  // -- WebSocket URL discovery --------------------------------------------------

  /**
   * The Python backend now serves HTTP and WebSocket on the same port.
   * WebSocket is available at the `/ws` path via HTTP upgrade.
   *
   * Strategy:
   * - Always connect to `ws[s]://<host>/ws` on the same origin.
   */
  private async _discoverWsUrl(): Promise<string> {
    const wsProtocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
    return `${wsProtocol}//${location.host}/ws`
  }

  private async _init(): Promise<void> {
    const wsUrl = await this._discoverWsUrl()
    await this._connect(wsUrl)
  }

  /**
   * Open one WebSocket and resolve once the session is acquired (or the 10 s
   * watchdog fires). FIX (2026-10-21): the watchdog is now CLEARED when
   * session_info arrives — previously it always fired 10 s after a perfectly
   * good 20 ms handshake, logging a misleading "timed out — proceeding
   * without session" warning. FIX 2: an app-level keepalive ping (25 s)
   * prevents idle reverse proxies (nginx default read timeout 60 s) from
   * killing the socket — the exact failure shape where HTTP uploads still
   * work but every WS task (image previews) silently dies. FIX 3: unexpected
   * closes now reconnect with backoff and the app layer is notified via
   * window events (`xfais:ws-closed` / `xfais:ws-reconnected`); the server
   * destroys the old session's uploads on disconnect, so a fresh session
   * means previously uploaded paths may need re-uploading.
   * 打开一条 WebSocket，会话建立（或 10 秒看门狗超时）后 resolve。修复
   * （2026-10-21）：①看门狗在 session_info 到达时清除——此前即使 20 ms 握手
   * 成功，10 秒后仍会打出误导性的“连接超时”警告；②25 秒应用层心跳防止
   * 反向代理（nginx 默认 60 秒读超时）掐断空闲连接——正是“HTTP 上传仍成功、
   * 而 WS 任务（图像预览）悄悄全挂”的故障形态；③意外断开改为退避重连，
   * 并通过 window 事件（xfais:ws-closed / xfais:ws-reconnected）通知应用层；
   * 服务器断开时会销毁旧会话的上传文件，新会话意味着旧路径可能需要重传。
   */
  private _connect(wsUrl: string): Promise<void> {
    return new Promise<void>((resolve) => {
      const ws = new WebSocket(wsUrl)
      this.ws = ws
      this.ws.binaryType = 'arraybuffer'
      ws.addEventListener('message', this.handleMessage)

      let settled = false
      const timeout = window.setTimeout(() => {
        if (settled) return
        settled = true
        console.warn(`WebSocket connection to ${wsUrl} timed out — proceeding without session`)
        this._startKeepalive()
        resolve()
      }, 10_000)

      // session_info → ready. Clears the watchdog FIRST (bug fix ①).
      // session_info → 就绪。先清看门狗（修复 ①）。
      this.resolveReady = () => {
        if (settled) return
        settled = true
        window.clearTimeout(timeout)
        this._reconnectAttempts = 0
        this._startKeepalive()
        resolve()
      }

      ws.addEventListener('error', () => {
        console.warn(`WebSocket connection to ${wsUrl} failed`)
        if (!settled) {
          settled = true
          window.clearTimeout(timeout)
          resolve()
        }
      })
      ws.addEventListener('close', () => this._onClosed(wsUrl))
    })
  }

  /** App-level keepalive: the server silently ignores unknown message types.
   *  应用层心跳：服务器对未知消息类型静默忽略。 */
  private _startKeepalive(): void {
    this._stopKeepalive()
    this._keepaliveTimer = window.setInterval(() => {
      if (this.ws.readyState === WebSocket.OPEN) {
        try {
          this.ws.send(JSON.stringify({ type: 'ping' }))
        } catch {
          // The close handler owns recovery. / 恢复由 close 处理负责。
        }
      }
    }, 25_000)
  }

  private _stopKeepalive(): void {
    if (this._keepaliveTimer !== undefined) {
      window.clearInterval(this._keepaliveTimer)
      this._keepaliveTimer = undefined
    }
  }

  /** Unexpected close → notify the app layer, then reconnect with backoff.
   *  意外断开 → 通知应用层，随后按退避重连。 */
  private _onClosed(wsUrl: string): void {
    this._stopKeepalive()
    if (this._intentionalClose) return
    this._notifyApp('xfais:ws-closed')
    const attempt = ++this._reconnectAttempts
    const delay = Math.min(1000 * 2 ** Math.min(attempt - 1, 4), 15_000)
    console.warn(`[ws] connection lost — reconnect attempt ${attempt} in ${delay} ms`)
    window.setTimeout(() => {
      if (this._intentionalClose) return
      void this._connect(wsUrl).then(() => {
        if (this.sessionId) this._notifyApp('xfais:ws-reconnected')
      })
    }, delay)
  }

  private _notifyApp(name: string): void {
    try {
      window.dispatchEvent(new CustomEvent(name))
    } catch {
      // Non-DOM environments (tests). / 非 DOM 环境（测试）。
    }
  }

  // ── WebSocket message handling ──────────────────────────────────────────────

  private handleMessage = (event: MessageEvent): void => {
    // Binary frame: 4-byte header length (BE uint32) + JSON header + PNG data
    if (event.data instanceof ArrayBuffer) {
      this.handleBinaryFrame(event.data as ArrayBuffer)
      return
    }

    if (event.data instanceof Blob) {
      event.data.arrayBuffer().then((ab) => {
        this.handleBinaryFrame(ab)
      })
      return
    }

    // Text (JSON) messages
    try {
      const raw = typeof event.data === 'string' ? event.data : String(event.data)
      const msg = JSON.parse(raw) as Record<string, unknown>

      // First message after connection is session_info
      if (msg.type === 'session_info') {
        this.sessionId = typeof msg.session_id === 'string' ? msg.session_id : ''
        this.resolveReady()
        this._resolveSession()
        return
      }

      this.dispatchJsonMessage(msg)
    } catch {
      // Ignore malformed messages
    }
  }

  private dispatchJsonMessage(msg: Record<string, unknown>): void {
    const type = msg.type as string
    const taskId = typeof msg.task_id === 'string' ? msg.task_id : ''

    switch (type) {
      case 'task_accepted':
        return
      case 'task_progress': {
        if (!this.activeTasks.has(taskId)) return
        const payload: TaskProgressPayload = {
          taskId,
          progress: typeof msg.progress === 'number' ? msg.progress : 0,
          message: typeof msg.message === 'string' ? msg.message : undefined,
        }
        this.emitProgress(taskId, payload)
        return
      }
      case 'task_complete': {
        if (!this.activeTasks.has(taskId)) return
        const pending = this.activeTasks.get(taskId)
        if (!pending) return

        const result = typeof msg.result === 'object' && msg.result !== null
          ? msg.result as Record<string, unknown>
          : {}
        const adapted = adaptTaskResult(pending.command, result)

        if (adapted.kind === 'error') {
          this.emitError(taskId, {
            taskId,
            error: adapted.error,
            code: adapted.code ?? 'TASK_FAILED',
          })
        } else {
          this.emitResult(taskId, {
            taskId,
            data: adapted.data,
          })
        }
        this.activeTasks.delete(taskId)
        return
      }
      case 'task_error': {
        if (!this.activeTasks.has(taskId)) return
        this.emitError(taskId, {
          taskId,
          error: typeof msg.error === 'string' ? msg.error : 'Unknown error',
          code: typeof msg.code === 'string' ? msg.code : 'INTERNAL_ERROR',
        })
        this.activeTasks.delete(taskId)
        return
      }
      case 'task_cancelled': {
        if (!this.activeTasks.has(taskId)) return
        this.emitError(taskId, {
          taskId,
          error: 'Task cancelled',
          code: 'TASK_CANCELLED',
        })
        this.activeTasks.delete(taskId)
        return
      }
    }
  }

  private handleBinaryFrame(buffer: ArrayBuffer): void {
    const view = new DataView(buffer)
    if (buffer.byteLength < 4) return

    const headerLen = view.getUint32(0, false) // big-endian
    if (buffer.byteLength < 4 + headerLen) return

    const headerBytes = new Uint8Array(buffer, 4, headerLen)
    const headerStr = new TextDecoder().decode(headerBytes)
    let header: Record<string, unknown>
    try {
      header = JSON.parse(headerStr)
    } catch {
      return
    }

    const taskId = typeof header.task_id === 'string' ? header.task_id : ''
    if (!taskId || !this.activeTasks.has(taskId)) return

    const pending = this.activeTasks.get(taskId)
    if (!pending) return

    const pngBytes = new Uint8Array(buffer, 4 + headerLen)

    // Adapt the binary result similar to electron/main.ts handleBinaryFrame
    const adapted = adaptTaskResult(pending.command, {
      status: header.status ?? 'ok',
      imageData: header.imageData ?? null,
      fullImageB64: '__binary_blob__',
      metadata: header.metadata,
      stats: header.stats,
      contrast: header.contrast,
      thumbnails: header.thumbnails,
      nextStart: header.nextStart,
      chunkSize: header.chunkSize,
      previewB64: '__binary_blob__',
      origHeight: header.origHeight ?? header.height,
      origWidth: header.origWidth ?? header.width,
    })

    if (adapted.kind === 'error') {
      this.emitError(taskId, {
        taskId,
        error: adapted.error,
        code: adapted.code ?? 'TASK_FAILED',
      })
      return
    }

    // Emit binary data payload
    this.emitBinary(taskId, {
      taskId,
      mime: typeof header.mime === 'string' ? header.mime : 'image/png',
      frame: typeof header.frame === 'number' ? header.frame : 0,
      width: typeof header.width === 'number' ? header.width : 0,
      height: typeof header.height === 'number' ? header.height : 0,
      data: pngBytes.buffer.slice(pngBytes.byteOffset, pngBytes.byteOffset + pngBytes.byteLength),
    })

    // Emit adapted result
    this.emitResult(taskId, {
      taskId,
      data: adapted.data,
    })

    this.activeTasks.delete(taskId)
  }

  // ── Handler emission helpers ────────────────────────────────────────────────

  private emitProgress(taskId: string, payload: TaskProgressPayload): void {
    const handlers = this.progressHandlers.get(taskId)
    if (handlers) {
      for (const cb of handlers) cb(payload)
    }
  }

  private emitResult(taskId: string, payload: TaskResultPayload): void {
    const handlers = this.resultHandlers.get(taskId)
    if (handlers) {
      for (const cb of handlers) cb(payload)
    }
  }

  private emitError(taskId: string, payload: TaskErrorPayload): void {
    const handlers = this.errorHandlerStore.get(taskId)
    if (handlers) {
      for (const cb of handlers) cb(payload)
    }
  }

  private emitBinary(taskId: string, payload: TaskBinaryPayload): void {
    const handlers = this.binaryHandlers.get(taskId)
    if (handlers) {
      for (const cb of handlers) cb(payload)
    }
  }

  // ── Task operations ─────────────────────────────────────────────────────────

  async submitTask(command: string, params: Record<string, unknown>): Promise<TaskSubmitResponse> {
    // Wait for WebSocket to be ready (session_info received)
    await this.wsReady

    const route = COMMAND_ROUTE_MAP[command]
    if (!route) {
      throw new Error(`Unsupported task command: ${command}`)
    }

    // A dead socket must fail LOUDLY here: sending into a closed/closing
    // WebSocket either throws opaquely or drops silently — both leave the UI
    // looking stuck (e.g. an uploaded image that never previews).
    // 断开的连接必须在此明确报错：向已关闭/正在关闭的 socket 发送要么抛出
    // 难懂的错、要么无声丢弃——界面都会像卡死（如上传的图像永远不预览）。
    if (this.ws.readyState !== WebSocket.OPEN) {
      throw new Error(
        '与服务器的连接已断开，正在自动重连——请稍候重试；若图像不再显示请重新上传 / ' +
        'Server connection lost; auto-reconnecting — retry shortly, and re-upload if images stop displaying',
      )
    }

    const taskId = generateUUID()
    const normalized = normalizeTaskParams(command, params)

    this.activeTasks.set(taskId, { command })

    const message = {
      type: 'task_submit' as const,
      task_id: taskId,
      route,
      payload: normalized,
    }
    this.ws.send(JSON.stringify(message))

    return { taskId }
  }

  async cancelTask(taskId: string): Promise<void> {
    await this.wsReady
    this.ws.send(JSON.stringify({
      type: 'task_cancel',
      task_id: taskId,
    }))
  }

  onTaskProgress(taskId: string, callback: (payload: TaskProgressPayload) => void): () => void {
    let set = this.progressHandlers.get(taskId)
    if (!set) {
      set = new Set()
      this.progressHandlers.set(taskId, set)
    }
    set.add(callback)
    return () => {
      set!.delete(callback)
      if (set!.size === 0) this.progressHandlers.delete(taskId)
    }
  }

  onTaskResult(taskId: string, callback: (payload: TaskResultPayload) => void): () => void {
    let set = this.resultHandlers.get(taskId)
    if (!set) {
      set = new Set()
      this.resultHandlers.set(taskId, set)
    }
    set.add(callback)
    return () => {
      set!.delete(callback)
      if (set!.size === 0) this.resultHandlers.delete(taskId)
    }
  }

  onTaskError(taskId: string, callback: (payload: TaskErrorPayload) => void): () => void {
    let set = this.errorHandlerStore.get(taskId)
    if (!set) {
      set = new Set()
      this.errorHandlerStore.set(taskId, set)
    }
    set.add(callback)
    return () => {
      set!.delete(callback)
      if (set!.size === 0) this.errorHandlerStore.delete(taskId)
    }
  }

  onTaskBinaryData(taskId: string, callback: (payload: TaskBinaryPayload) => void): () => void {
    let set = this.binaryHandlers.get(taskId)
    if (!set) {
      set = new Set()
      this.binaryHandlers.set(taskId, set)
    }
    set.add(callback)
    return () => {
      set!.delete(callback)
      if (set!.size === 0) this.binaryHandlers.delete(taskId)
    }
  }

  // ── File dialogs ────────────────────────────────────────────────────────────

  async selectFiles(options?: DialogOpenFileOptions): Promise<DialogOpenFileResult> {
    return new Promise<DialogOpenFileResult>((resolve, reject) => {
      const input = document.createElement('input')
      input.type = 'file'
      input.style.display = 'none'
      input.multiple = options?.multiSelections ?? false

      if (options?.filters && options.filters.length > 0) {
        const extensions = options.filters
          .flatMap((f) => f.extensions)
          .filter((e) => e !== '*')
        if (extensions.length > 0) {
          input.accept = extensions.map((e) => `.${e}`).join(',')
        }
      }

      document.body.appendChild(input)

      let settled = false
      const cleanup = () => {
        if (settled) return
        settled = true
        window.removeEventListener('focus', onFocus)
        input.value = ''
        if (input.parentNode) {
          document.body.removeChild(input)
        }
      }

      const onFocus = () => {
        setTimeout(() => {
          if (settled) return
          if (!input.files || input.files.length === 0) {
            cleanup()
            resolve(null)
          }
        }, 300)
      }
      window.addEventListener('focus', onFocus)

      input.addEventListener('change', () => {
        const files = input.files
        if (!files || files.length === 0) {
          cleanup()
          resolve(null)
          return
        }

        const captured = Array.from(files)
        cleanup()

        setTimeout(async () => {
          try {
            // Concurrent (bounded) uploads keep multi-file selection fast in
            // web mode; results keep the selection order. Same-name files are
            // chained serially to avoid racing the server's conflict-suffix
            // naming (exists() check → write).
            const lastByName = new Map<string, Promise<unknown>>()
            const paths = await runLimited(
              captured.map((f) => () => {
                const prev = lastByName.get(f.name) ?? Promise.resolve()
                const task = prev.then(() => this.uploadFile(f))
                lastByName.set(f.name, task)
                return task
              }),
              3,
            )
            const valid = paths.filter((p) => p !== '')
            if (valid.length !== captured.length) {
              throw new Error(`Upload returned empty path for some files`)
            }
            resolve(valid.length === 1 ? valid[0] : valid)
          } catch (error) {
            reject(error instanceof Error ? error : new Error(String(error)))
          }
        }, 0)
      })

      input.click()
    })
  }

  async selectFolder(_defaultPath?: string): Promise<string | null> {
    // Folder selection not available in browser mode
    return null
  }

  async openPath(_target: string): Promise<boolean> {
    // Opening local folders requires the desktop shell; unavailable in browser mode
    // 浏览器模式无法打开本地目录
    return false
  }

  async selectSavePath(_options?: DialogSaveFileOptions): Promise<string | null> {
    // Save path dialog not available in browser mode
    return null
  }

  // ── Python service ──────────────────────────────────────────────────────────

  async getPythonStatus(): Promise<PythonStatus | null> {
    try {
      const response = await fetch('/health')
      if (!response.ok) return null
      const report = await response.json() as Record<string, unknown>
      return {
        canRetry: true,
        dependencyStatus: (typeof report.dependency_status === 'string'
          ? report.dependency_status : 'unknown') as PythonStatus['dependencyStatus'],
        detail: typeof report.service_name === 'string' ? report.service_name : '',
        lastExitCode: null,
        port: null,
        pythonPath: typeof report.python_executable === 'string' ? report.python_executable : null,
        pythonVersion: typeof report.python_version === 'string' ? report.python_version : null,
        state: 'healthy',
      }
    } catch {
      return null
    }
  }

  onPythonStatusChange(_callback: (status: PythonStatus) => void): () => void {
    // No push-based status in web mode
    return () => {}
  }

  async restartPython(): Promise<PythonStatus | null> {
    // No restart capability in web mode
    return null
  }

  // ── App metadata ────────────────────────────────────────────────────────────

  async getAppMeta(): Promise<AppMeta> {
    // Try reading version from meta tag injected at build time; fall back to
    // package.json version (the meta tag is currently never injected, and the
    // old hardcoded fallback went stale — same class of bug as constants.ts)
    const metaTag = document.querySelector('meta[name="app-version"]')
    const version = metaTag?.getAttribute('content') ?? APP_VERSION

    return {
      appName: 'X-FAIS',
      appVersion: version,
      logDirectory: '',
      platform: 'web',
    }
  }

  // ── pyFAI tools ─────────────────────────────────────────────────────────────

  async checkPyfai(): Promise<PyfaiCheckResult> {
    await this.wsReady

    const taskId = generateUUID()
    this.activeTasks.set(taskId, { command: 'check_pyfai' })

    return new Promise<PyfaiCheckResult>((resolve) => {
      const unsubResult = this.onTaskResult(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve(payload.data as PyfaiCheckResult)
      })

      const unsubError = this.onTaskError(taskId, () => {
        unsubResult()
        unsubError()
        resolve({
          embedded: { available: false, version: null, calib2Path: null, hasQtBinding: false },
          system: { available: false, version: null, calib2Path: null, hasQtBinding: false },
          overall: 'not_found',
        })
      })

      this.ws.send(JSON.stringify({
        type: 'task_submit',
        task_id: taskId,
        route: '/api/check_pyfai',
        payload: {},
      }))
    })
  }

  async launchPyfai(): Promise<{ success: boolean; error?: string }> {
    await this.wsReady

    const taskId = generateUUID()
    this.activeTasks.set(taskId, { command: 'launch_pyfai' })

    return new Promise<{ success: boolean; error?: string }>((resolve) => {
      const unsubResult = this.onTaskResult(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve(payload.data as { success: boolean; error?: string })
      })

      const unsubError = this.onTaskError(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve({ success: false, error: payload.error })
      })

      this.ws.send(JSON.stringify({
        type: 'task_submit',
        task_id: taskId,
        route: '/api/launch_pyfai',
        payload: {},
      }))
    })
  }

  async installPyfai(): Promise<{ success: boolean; command?: string; error?: string }> {
    await this.wsReady

    const taskId = generateUUID()
    this.activeTasks.set(taskId, { command: 'install_pyfai' })

    return new Promise<{ success: boolean; command?: string; error?: string }>((resolve) => {
      const unsubResult = this.onTaskResult(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve(payload.data as { success: boolean; command?: string; error?: string })
      })

      const unsubError = this.onTaskError(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve({ success: false, error: payload.error })
      })

      this.ws.send(JSON.stringify({
        type: 'task_submit',
        task_id: taskId,
        route: '/api/install_pyfai',
        payload: {},
      }))
    })
  }

  async installPyfaiDeps(): Promise<{ success: boolean; output?: string; error?: string }> {
    await this.wsReady

    const taskId = generateUUID()
    this.activeTasks.set(taskId, { command: 'install_pyfai' })

    return new Promise<{ success: boolean; output?: string; error?: string }>((resolve) => {
      const unsubResult = this.onTaskResult(taskId, (payload) => {
        unsubResult()
        unsubError()
        const data = payload.data as { status?: string; output?: string; message?: string }
        if (data?.status === 'error') {
          resolve({ success: false, error: data.message ?? 'pip install failed' })
        } else {
          resolve({ success: true, output: data?.output })
        }
      })

      const unsubError = this.onTaskError(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve({ success: false, error: payload.error })
      })

      this.ws.send(JSON.stringify({
        type: 'task_submit',
        task_id: taskId,
        route: '/api/install_pyfai',
        payload: {},
      }))
    })
  }

  async exportBatPyfai(): Promise<{ success: boolean; error?: string }> {
    await this.wsReady

    const taskId = generateUUID()
    this.activeTasks.set(taskId, { command: 'export_bat_pyfai' })

    return new Promise<{ success: boolean; error?: string }>((resolve) => {
      const unsubResult = this.onTaskResult(taskId, (payload) => {
        unsubResult()
        unsubError()
        const data = payload.data as { status?: string; content?: string; filename?: string; message?: string }
        if (data?.status === 'error') {
          resolve({ success: false, error: data.message ?? 'Export failed' })
          return
        }
        // The backend returns the script text; offer it as a browser download.
        // 后端返回脚本文本；由浏览器触发下载。
        if (typeof data?.content === 'string') {
          const blob = new Blob([data.content], { type: 'text/plain' })
          const url = URL.createObjectURL(blob)
          const a = document.createElement('a')
          a.href = url
          a.download = data.filename ?? 'pyFAI-calib2-launcher.bat'
          a.click()
          URL.revokeObjectURL(url)
        }
        resolve({ success: true })
      })

      const unsubError = this.onTaskError(taskId, (payload) => {
        unsubResult()
        unsubError()
        resolve({ success: false, error: payload.error })
      })

      this.ws.send(JSON.stringify({
        type: 'task_submit',
        task_id: taskId,
        route: '/api/export_bat_pyfai',
        payload: {},
      }))
    })
  }

  // ── Web-mode file operations ────────────────────────────────────────────────

  private async _waitForSession(timeoutMs = 8_000): Promise<boolean> {
    if (this.sessionId) return true
    try {
      await Promise.race([
        this._sessionAcquired,
        new Promise<void>((_, rej) => setTimeout(() => rej(new Error('timeout')), timeoutMs)),
      ])
      return !!this.sessionId
    } catch {
      return false
    }
  }

  /**
   * Upload a file via XMLHttpRequest.
   *
   * fetch() was replaced with XHR because fetch cannot report upload progress,
   * and the previous fixed 15 s AbortController timeout aborted every large
   * upload on remote/server deployments ("很久没上传成功然后报 abort 错误").
   * XHR + upload.onprogress gives real progress; a stalled-connection watchdog
   * (no progress for IDLE_TIMEOUT_MS) replaces the fixed total timeout so slow
   * but alive transfers are never aborted.
   */
  async uploadFile(
    file: File,
    onProgress?: (loaded: number, total: number) => void,
  ): Promise<string> {
    const sessionOk = await this._waitForSession(12_000)
    if (!sessionOk) {
      throw new Error('无法建立连接：未能获取服务器会话 ID，请检查网络连接或刷新页面重试。')
    }

    return new Promise<string>((resolve, reject) => {
      const formData = new FormData()
      formData.append('file', file)

      const xhr = new XMLHttpRequest()
      xhr.open('POST', '/api/upload')
      xhr.responseType = 'json'
      xhr.setRequestHeader('X-Session-Id', this.sessionId)

      const uploadId = uploadStore.begin(file.name, file.size)

      // Watchdog: abort only when the transfer stalls (no progress events).
      // While the body is fully sent we still wait for the server ack, with a
      // longer grace window for the server to finish writing the file.
      const IDLE_TIMEOUT_MS = 60_000
      const ACK_TIMEOUT_MS = 300_000
      let idleTimer: number | undefined
      let stalled = false
      const armWatchdog = (ms: number): void => {
        window.clearTimeout(idleTimer)
        idleTimer = window.setTimeout(() => {
          stalled = true
          xhr.abort()
        }, ms)
      }

      xhr.upload.onprogress = (event): void => {
        uploadStore.progress(uploadId, event.loaded, event.total)
        onProgress?.(event.loaded, event.total)
        armWatchdog(event.loaded >= event.total ? ACK_TIMEOUT_MS : IDLE_TIMEOUT_MS)
      }

      const settle = (): void => {
        window.clearTimeout(idleTimer)
      }

      xhr.onload = (): void => {
        settle()
        const status = xhr.status
        const body = xhr.response as Record<string, unknown> | null
        if (status >= 200 && status < 300) {
          const files = body && Array.isArray(body.files) ? body.files : []
          const firstFile = files[0] as Record<string, unknown> | undefined
          const path = firstFile && typeof firstFile.path === 'string' ? firstFile.path : ''
          if (!path) {
            uploadStore.fail(uploadId, '服务器未返回上传路径')
            reject(new Error('Upload returned no files'))
            return
          }
          uploadStore.complete(uploadId)
          resolve(path)
          return
        }
        const serverError =
          body && typeof body.error === 'string' ? body.error : xhr.statusText
        const hint = status === 413
          ? '（文件可能超过服务器上传大小限制，请调大 Nginx client_max_body_size）'
          : ''
        const message = `上传失败（HTTP ${status}）：${serverError}${hint}`
        uploadStore.fail(uploadId, message)
        reject(new Error(message))
      }

      xhr.onerror = (): void => {
        settle()
        const message = '网络错误，上传中断：请检查与服务器之间的网络连接后重试。'
        uploadStore.fail(uploadId, message)
        reject(new Error(message))
      }

      xhr.onabort = (): void => {
        settle()
        const message = stalled
          ? `上传超时：连接超过 ${IDLE_TIMEOUT_MS / 1000} 秒没有任何进展，已中止。请检查网络后重试。`
          : '上传已取消。'
        uploadStore.fail(uploadId, message)
        reject(new Error(message))
      }

      armWatchdog(IDLE_TIMEOUT_MS)
      xhr.send(formData)
    })
  }

  async downloadFile(serverPath: string, filename: string): Promise<void> {
    const response = await fetch(
      `/api/download?path=${encodeURIComponent(serverPath)}`,
      { headers: { 'X-Session-Id': this.sessionId } },
    )

    if (!response.ok) {
      throw new Error(`Download failed: ${response.status} ${response.statusText}`)
    }

    const blob = await response.blob()
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    a.style.display = 'none'
    document.body.appendChild(a)
    a.click()
    document.body.removeChild(a)
    URL.revokeObjectURL(url)
  }

  // ── Environment detection ───────────────────────────────────────────────────

  isDesktop(): boolean {
    return false
  }
}
