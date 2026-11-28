#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
service_launcher.py — Embedded Python health and WebSocket service entrypoint
service_launcher.py — 内置 Python 健康检查与 WebSocket 服务入口
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import ipaddress
import math
import importlib
import importlib.metadata
import io
import json
import os
import re
import shutil
import socket
import struct
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
import sys
import threading
import time
import traceback
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Awaitable, Callable, Optional

# 确保无论从哪里启动都能找到 python 包 / ensure the python package is importable
# Must run BEFORE the `from services...` import below: importing this module
# directly (e.g. pytest collecting it first) doesn't otherwise have the
# services package on sys.path.
# 必须先于下方 `from services...` 导入执行：单独导入本模块（如 pytest 优先收集）
# 时，services 包尚不在 sys.path 中。
_PACKAGE_DIR = Path(__file__).resolve().parent.parent  # electron/
_PACKAGE_ROOT = Path(__file__).resolve().parent  # python/ (contains services/)
if str(_PACKAGE_DIR) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_DIR))
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from services.export_helper import ExportHelper, IntegrationResult  # noqa: E402
from services.paths import (  # noqa: E402
    audit_payload_read_paths,
    configured_input_roots,
    validate_server_read_path,
    validated_output_path,
    validated_output_path_optional,
)
from services.agent_bridge import AgentBridge, agent_bridge_from_env  # noqa: E402

SERVICE_NAME = "waxs_saxs_embedded_runtime"

# ---------------------------------------------------------------------------
# Business API route registry — stub routes for the WebSocket service
# 业务 API 路由注册表 — WebSocket 服务的桩路由
# ---------------------------------------------------------------------------

API_ROUTES: list[str] = [
    "/api/integrate1d",
    "/api/integrate_azimuth",
    "/api/integrate_cake",
    "/api/integrate_fiber",
    "/api/viewer_config",
    "/api/h5convert",
    "/api/h5convert_scan",
    "/api/h5_extract",
    "/api/h5_list_files",
    "/api/png_generate",
    "/api/export_integration",
    "/api/calibrant_generate",
    "/api/cell_calibrant_generate",
    "/api/manual_calibrant_generate",
    "/api/list_space_groups",
    "/api/bg_subtract",
    "/api/transmission",
    "/api/poni_importer",
    "/api/image_math",
    "/api/image_stitch",
    "/api/orientation_analysis",
    "/api/lamellar_analysis",
    "/api/curve_fitting",
    "/api/check_pyfai",
    "/api/launch_pyfai",
    "/api/install_pyfai",
    "/api/export_bat_pyfai",
    "/api/calibration",
    "/api/ai_context",
    "/api/remote_data",
    "/api/compress",
    "/api/server_fs",
]

THUMBNAIL_CHUNK_SIZE = 24

# Type alias: route handler receives (payload, send_progress, cancel_event)
# 类型别名：路由处理函数接收 (payload, send_progress, cancel_event)
RouteHandler = Callable[
    [dict, Callable[[float, str], Awaitable[None]], asyncio.Event],
    Awaitable[dict],
]


class _LazyImportProxy:
    """延迟导入代理 / Lazy import proxy.

    Keeps heavyweight scientific modules out of the startup path until a
    handler actually touches them.
    保持重量级科学计算模块不进入启动路径，直到处理函数真正访问它们。
    """

    def __init__(self, module_name: str, attribute_name: str | None = None) -> None:
        object.__setattr__(self, "_module_name", module_name)
        object.__setattr__(self, "_attribute_name", attribute_name)
        object.__setattr__(self, "_loaded_target", None)
        object.__setattr__(self, "_overrides", {})

    def _load_target(self) -> Any:
        target = object.__getattribute__(self, "_loaded_target")
        if target is None:
            module = importlib.import_module(object.__getattribute__(self, "_module_name"))
            attribute_name = object.__getattribute__(self, "_attribute_name")
            target = getattr(module, attribute_name) if attribute_name else module
            object.__setattr__(self, "_loaded_target", target)
        return target

    def __getattr__(self, name: str) -> Any:
        overrides = object.__getattribute__(self, "_overrides")
        if name in overrides:
            return overrides[name]
        return getattr(self._load_target(), name)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_"):
            object.__setattr__(self, name, value)
            return
        overrides = object.__getattribute__(self, "_overrides")
        overrides[name] = value

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        return self._load_target()(*args, **kwargs)


# Lightweight proxies so health checks do not import the full processing stack.
# 轻量代理，避免健康检查提前导入整套处理栈。
np = _LazyImportProxy("numpy")
map_coordinates = _LazyImportProxy("scipy.ndimage", "map_coordinates")
H5Handler = _LazyImportProxy("python.services.image_loader", "H5Handler")
ImageLoader = _LazyImportProxy("python.services.image_loader", "ImageLoader")
IntegratorFactory = _LazyImportProxy("python.services.integrator", "IntegratorFactory")
MaskBuilder = _LazyImportProxy("python.services.mask_builder", "MaskBuilder")
ExportHelper = _LazyImportProxy("python.services.export_helper", "ExportHelper")
IntegrationResult = _LazyImportProxy("python.services.export_helper", "IntegrationResult")
AdvancedIntegrationOptions = _LazyImportProxy("python.services.export_helper", "AdvancedIntegrationOptions")
H5Converter = _LazyImportProxy("python.services.h5convert", "H5Converter")
H5Extractor = _LazyImportProxy("python.services.h5_extractor", "H5Extractor")
PNGGenerator = _LazyImportProxy("python.services.pnggenerate", "PNGGenerator")
FiberIntegratorService = _LazyImportProxy("python.services.fiber_integrator", "FiberIntegratorService")
ImageRenderer = _LazyImportProxy("python.services.image_renderer", "ImageRenderer")
fabio = _LazyImportProxy("fabio")
Cell = _LazyImportProxy("pyFAI.crystallography.cell", "Cell")
BgSubtractor = _LazyImportProxy("python.services.bg_subtractor")
Transmission = _LazyImportProxy("python.services.transmission")
PoniImporter = _LazyImportProxy("python.services.poni_importer")
ImageMath = _LazyImportProxy("python.services.image_math")
ImageStitch = _LazyImportProxy("python.services.image_stitch")
PolymerOrientation = _LazyImportProxy("python.services.orientation_analysis")
LamellarAnalysis = _LazyImportProxy("python.services.lamellar_analysis")
CurveFitting = _LazyImportProxy("python.services.curve_fitting")


# ---------------------------------------------------------------------------
# Requirement / health helpers (unchanged from original)
# 依赖/健康辅助函数（保持原有逻辑）
# ---------------------------------------------------------------------------


def normalize_requirement_name(name: str) -> str:
    """标准化依赖名 / Normalize a requirement name."""
    return re.sub(r"[-_.]+", "-", name).strip().lower()


def parse_required_packages(requirements_lock: str) -> list[str]:
    """读取锁文件包名 / Read package names from a lock file."""
    if not requirements_lock or not os.path.isfile(requirements_lock):
        return []
    packages: list[str] = []
    with open(requirements_lock, "r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line or line.startswith("#"):
                continue
            package_name = re.split(r"[<>=;\[]", line, maxsplit=1)[0].strip()
            if package_name:
                packages.append(normalize_requirement_name(package_name))
    return packages


def collect_installed_packages(package_names: list[str] | None = None) -> dict[str, str]:
    """收集已安装分发包 / Collect installed distributions.

    When package names are provided, query only those packages to keep health
    checks lightweight.
    提供包名时仅查询这些包，以保持健康检查轻量。
    """
    installed: dict[str, str] = {}

    if package_names is not None:
        for package_name in package_names:
            normalized_name = normalize_requirement_name(package_name)
            if normalized_name in installed:
                continue
            try:
                installed[normalized_name] = importlib.metadata.version(package_name)
            except importlib.metadata.PackageNotFoundError:
                continue
        return installed

    for distribution in importlib.metadata.distributions():
        name = distribution.metadata.get("Name")
        if not name:
            continue
        installed[normalize_requirement_name(name)] = distribution.version
    return installed


def build_health_report(expected_python: str, requirements_lock: str, ws_port: int | None = None) -> dict[str, Any]:
    """构建健康报告 / Build a health report."""
    required_packages = parse_required_packages(requirements_lock)
    installed = collect_installed_packages(required_packages)
    missing_dependencies = [package for package in required_packages if package not in installed]
    dependency_status = "ready" if not missing_dependencies else "missing"
    python_version = ".".join(str(part) for part in sys.version_info[:3])
    health_ok = python_version.startswith(expected_python) and dependency_status == "ready"

    report: dict[str, Any] = {
        "dependency_status": dependency_status,
        "expected_python": expected_python,
        "health_ok": health_ok,
        "missing_dependencies": missing_dependencies,
        "python_executable": sys.executable,
        "python_version": python_version,
        "service_name": SERVICE_NAME,
    }
    if ws_port is not None:
        report["ws_port"] = ws_port
    return report


# ---------------------------------------------------------------------------
# WebSocket service — connection management, task routing, progress, cancel
# WebSocket 服务 — 连接管理、任务路由、进度、取消
# ---------------------------------------------------------------------------


class SessionManager:
    """Per-session state: temporary files, cancel events, metadata.
    每个 session 的状态：临时文件、取消事件、元数据。
    
    Ensures different access sources never share data (files, caches, tasks).
    确保不同访问源的数据不串台（文件、缓存、任务）。
    """

    def __init__(self) -> None:
        self._sessions: dict[str, dict[str, Any]] = {}
        self._lock = threading.Lock()

    def create_session(self, session_id: str | None = None) -> str:
        """Create a new session and return its ID. 创建新 session 并返回 ID。"""
        sid = session_id or str(uuid.uuid4())
        tmp_dir = tempfile.mkdtemp(prefix=f"xfais_session_{sid[:8]}_")
        with self._lock:
            self._sessions[sid] = {
                "id": sid,
                "tmp_dir": tmp_dir,
                "created_at": __import__("time").monotonic(),
            }
        return sid

    def get_session(self, session_id: str) -> dict[str, Any] | None:
        with self._lock:
            return self._sessions.get(session_id)

    def get_tmp_dir(self, session_id: str) -> str:
        """Get the isolated temp directory for a session. 获取 session 的隔离临时目录。"""
        session = self.get_session(session_id)
        if session is None:
            return tempfile.gettempdir()
        return session["tmp_dir"]

    def destroy_session(self, session_id: str) -> None:
        """Destroy a session and clean up its temp files. 销毁 session 并清理临时文件。"""
        with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is not None:
            tmp_dir = session.get("tmp_dir")
            if tmp_dir and os.path.isdir(tmp_dir):
                try:
                    shutil.rmtree(tmp_dir, ignore_errors=True)
                except Exception:
                    pass

    @property
    def active_count(self) -> int:
        with self._lock:
            return len(self._sessions)

    def live_tmp_dirs(self) -> set[str]:
        """Real paths of every live session's temp dir (for the reaper).
        所有活跃会话临时目录的 real path（供清扫线程判活）。"""
        with self._lock:
            return {
                os.path.realpath(s["tmp_dir"])
                for s in self._sessions.values()
                if s.get("tmp_dir")
            }


# ---------------------------------------------------------------------------
# Session TTL reaper (server mode) / 会话 TTL 清扫线程（服务器模式）
# ---------------------------------------------------------------------------

SESSION_REAPER_INTERVAL_S = 60.0
_SESSION_TTL_ENV = "XFAIS_SESSION_TTL_MINUTES"
_DEFAULT_SESSION_TTL_MIN = 120.0


def _session_ttl_minutes() -> float:
    """TTL for leaked session temp dirs; 0 disables the reaper.
    泄漏会话临时目录的 TTL；0 表示关闭清扫线程。"""
    raw = os.environ.get(_SESSION_TTL_ENV, "").strip()
    if not raw:
        return _DEFAULT_SESSION_TTL_MIN
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_SESSION_TTL_MIN
    return max(0.0, value)


def sweep_session_dirs(session_manager: SessionManager, ttl_seconds: float) -> None:
    """One reaper pass: delete non-live ``xfais_session_*`` dirs older than TTL.
    清扫一轮：删除超过 TTL 且不属于任何活跃会话的会话临时目录。"""
    now = time.time()
    live = session_manager.live_tmp_dirs()
    tmp_root = tempfile.gettempdir()
    try:
        names = os.listdir(tmp_root)
    except OSError:
        return
    for name in names:
        if not name.startswith("xfais_session_"):
            continue
        path = os.path.join(tmp_root, name)
        if not os.path.isdir(path):
            continue
        if os.path.realpath(path) in live:
            continue
        try:
            if now - os.path.getmtime(path) < ttl_seconds:
                continue
        except OSError:
            continue
        shutil.rmtree(path, ignore_errors=True)


def start_session_reaper(session_manager: SessionManager) -> Optional[threading.Thread]:
    """Sweep session temp dirs that no longer belong to a live session.

    Sessions are destroyed when their WebSocket disconnects, but abnormal
    exits can still leak ``xfais_session_*`` dirs. The reaper deletes dirs
    older than the TTL that are not live — the "timeout" half of the
    download-staging lifecycle (the disconnect half already exists).
    ``XFAIS_SESSION_TTL_MINUTES`` overrides the TTL; 0 disables the thread.
    会话临时目录随 WS 断连销毁，异常退出仍可能泄漏；清扫线程删除超过 TTL
    且不属于任何活跃会话的目录（下载暂存生命周期的"超时"半边）。
    """
    ttl_minutes = _session_ttl_minutes()
    if ttl_minutes <= 0:
        return None

    def _loop() -> None:
        while True:
            time.sleep(SESSION_REAPER_INTERVAL_S)
            try:
                sweep_session_dirs(session_manager, ttl_minutes * 60.0)
            except Exception:  # noqa: BLE001
                pass

    thread = threading.Thread(target=_loop, name="xfais-session-reaper", daemon=True)
    thread.start()
    return thread


class WebSocketService:
    """Manages WebSocket connections, task lifecycle and route dispatch.
    管理 WebSocket 连接、任务生命周期和路由分发。
    
    Supports session-based isolation: each connection gets its own session_id,
    ensuring data from different users never mixes.
    支持 session 隔离：每个连接有独立的 session_id，确保不同用户的数据不串台。
    """

    def __init__(self, *, session_manager: SessionManager | None = None) -> None:
        self.routes: dict[str, RouteHandler] = {}
        self.connections: set[Any] = set()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._server: Any = None
        self._shutdown_event: asyncio.Event | None = None
        self._ready_event = threading.Event()
        self._cancel_events: dict[str, asyncio.Event] = {}
        # Session isolation / Session 隔离
        self.session_manager: SessionManager = session_manager or SessionManager()
        # Map: websocket → session_id / WebSocket 连接到 session 的映射
        self._connection_sessions: dict[Any, str] = {}

    # -- public API ---------------------------------------------------------

    def register_route(self, path: str, handler: RouteHandler) -> None:
        """Register a handler for a given API route path."""
        self.routes[path] = handler

    async def start(self, host: str, port: int) -> None:
        """Start the WebSocket server.  Blocks until ``stop()`` is called."""
        import websockets

        self._loop = asyncio.get_running_loop()
        self._shutdown_event = asyncio.Event()

        async with websockets.serve(
            self._handle_connection,
            host,
            port,
            ping_interval=20,
            ping_timeout=60,
            max_size=256 * 1024 * 1024,
        ):
            self._ready_event.set()
            await self._shutdown_event.wait()

    def stop(self) -> None:
        """Signal the running server to shut down."""
        ev = self._shutdown_event
        if ev is not None and self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(ev.set)

    @property
    def ready(self) -> threading.Event:
        """Event that is set once the server is accepting connections."""
        return self._ready_event

    # -- internal -----------------------------------------------------------

    async def _handle_connection(self, websocket: Any) -> None:
        """Handle a single WebSocket connection for its full lifetime.
        Each connection gets its own session_id for data isolation.
        每个 WebSocket 连接获得独立的 session_id，保证数据隔离。
        """
        import websockets

        session_id = self.session_manager.create_session()
        self._connection_sessions[websocket] = session_id
        self.connections.add(websocket)
        try:
            # Send session info to the client / 发送 session 信息给客户端
            try:
                await websocket.send(json.dumps({
                    "type": "session_info",
                    "session_id": session_id,
                }))
            except Exception:
                pass

            async for raw in websocket:
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    await websocket.send(
                        json.dumps({"type": "task_error", "task_id": "", "error": "Invalid JSON", "code": "INVALID_JSON"})
                    )
                    continue
                # Inject session_id into payload for handler isolation / 注入 session_id 以实现处理函数隔离
                if "payload" in data and isinstance(data["payload"], dict):
                    data["payload"]["_session_id"] = session_id
                    data["payload"]["_session_tmp_dir"] = self.session_manager.get_tmp_dir(session_id)
                await self._dispatch(websocket, data)
        except websockets.exceptions.ConnectionClosed:
            pass
        finally:
            self.connections.discard(websocket)
            if _agent_bridge is not None:
                _agent_bridge.handle_disconnect(websocket)
            sid = self._connection_sessions.pop(websocket, None)
            if sid:
                # Cancel all tasks for this session / 取消该 session 的所有任务
                tasks_to_cancel = [
                    tid for tid, ev in list(self._cancel_events.items())
                ]
                for tid in tasks_to_cancel:
                    self._cancel_events[tid].set()
                # Clean up session temp files / 清理 session 临时文件
                self.session_manager.destroy_session(sid)

    async def _dispatch(self, ws: Any, data: dict[str, Any]) -> None:
        """Route an incoming message to the appropriate handler."""
        msg_type = data.get("type")
        if msg_type == "task_submit":
            await self._handle_submit(ws, data)
        elif msg_type == "task_cancel":
            await self._handle_cancel(ws, data)
        elif msg_type == "agent_hello" and _agent_bridge is not None:
            loop = asyncio.get_running_loop()

            def _agent_sender(text: str, _ws: Any = ws, _loop: Any = loop) -> None:
                # Called from HTTP threads: schedule the async send onto this
                # connection's loop and wait for the write to complete.
                asyncio.run_coroutine_threadsafe(_ws.send(text), _loop).result(timeout=5)

            _agent_bridge.handle_hello(ws, data.get("payload") or {}, _agent_sender)
        elif msg_type == "agent_result" and _agent_bridge is not None:
            await _agent_bridge.handle_result(data)
        else:
            await ws.send(
                json.dumps(
                    {
                        "type": "task_error",
                        "task_id": data.get("task_id", ""),
                        "error": f"Unknown message type: {msg_type}",
                        "code": "UNKNOWN_TYPE",
                    }
                )
            )

    async def _handle_submit(self, ws: Any, data: dict[str, Any]) -> None:
        """Accept a new task, reply with *task_accepted*, run in background."""
        task_id = data.get("task_id") or str(uuid.uuid4())
        route = data.get("route", "")
        payload = data.get("payload", {})

        if route not in self.routes:
            await ws.send(
                json.dumps(
                    {
                        "type": "task_error",
                        "task_id": task_id,
                        "error": f"Unknown route: {route}",
                        "code": "ROUTE_NOT_FOUND",
                    }
                )
            )
            return

        cancel_event = asyncio.Event()
        self._cancel_events[task_id] = cancel_event

        await ws.send(json.dumps({"type": "task_accepted", "task_id": task_id}))

        if self._loop is None:
            return
        self._loop.create_task(self._run_task(ws, task_id, route, payload, cancel_event))

    async def _run_task(
        self,
        ws: Any,
        task_id: str,
        route: str,
        payload: dict[str, Any],
        cancel_event: asyncio.Event,
    ) -> None:
        """Execute a registered route handler, emitting progress / complete / error."""
        try:
            handler = self.routes[route]

            if not bool(payload.get("_is_desktop", False)):
                # Server-mode defence-in-depth: the unauthenticated server API
                # must never read files outside the admin whitelist ∪ session
                # workspace. Desktop payloads carry _is_desktop and skip this.
                # 服务器模式纵深防御：未鉴权 API 不得读取管理员白名单与会话
                # 工作区之外的文件；桌面载荷带 _is_desktop，整体放行。
                try:
                    audit_payload_read_paths(
                        payload, session_tmp=payload.get("_session_tmp_dir") or None
                    )
                except ValueError as exc:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "task_error",
                                "task_id": task_id,
                                "error": str(exc),
                                "code": "PATH_DENIED",
                            }
                        )
                    )
                    return

            async def send_progress(progress: float, message: str = "") -> None:
                await ws.send(
                    json.dumps({"type": "task_progress", "task_id": task_id, "progress": progress, "message": message})
                )

            result = await handler(payload, send_progress, cancel_event)

            if cancel_event.is_set():
                return

            # Binary image transfer / 二进制图像传输
            if isinstance(result, dict) and result.get("__binary_png__"):
                png_data: Any = result["__binary_png__"]
                if isinstance(png_data, str):
                    png_data = png_data.encode("utf-8")
                header_payload: dict[str, Any] = {
                    "type": "task_binary",
                    "task_id": task_id,
                    "mime": result.get("mime", "image/png"),
                    "frame": result.get("frame", 0),
                    "width": result.get("width", 0),
                    "height": result.get("height", 0),
                    "status": result.get("status", "ok"),
                    "metadata": result.get("metadata"),
                    "stats": result.get("stats"),
                    "contrast": result.get("contrast"),
                    "thumbnails": result.get("thumbnails"),
                    "nextStart": result.get("nextStart"),
                    "chunkSize": result.get("chunkSize"),
                }
                if "imageData" in result:
                    header_payload["imageData"] = result["imageData"]
                header_json = json.dumps(header_payload)
                header_bytes = header_json.encode("utf-8")
                header_len = len(header_bytes)
                frame_data = header_len.to_bytes(4, "big") + header_bytes + png_data
                await ws.send(frame_data)
            else:
                await ws.send(json.dumps({"type": "task_complete", "task_id": task_id, "result": result}))

        except asyncio.CancelledError:
            # Silently swallowed — cancellation is reported via task_cancelled
            pass
        except Exception as exc:
            traceback.print_exc()
            await ws.send(
                json.dumps(
                    {
                        "type": "task_error",
                        "task_id": task_id,
                        "error": str(exc),
                        "code": "INTERNAL_ERROR",
                    }
                )
            )
        finally:
            self._cancel_events.pop(task_id, None)

    async def _handle_cancel(self, ws: Any, data: dict[str, Any]) -> None:
        """Cancel a running task."""
        task_id = data.get("task_id", "")
        cancel_event = self._cancel_events.get(task_id)
        if cancel_event is not None:
            cancel_event.set()
            await ws.send(json.dumps({"type": "task_cancelled", "task_id": task_id}))
        else:
            await ws.send(
                json.dumps(
                    {
                        "type": "task_error",
                        "task_id": task_id,
                        "error": f"Task not found: {task_id}",
                        "code": "TASK_NOT_FOUND",
                    }
                )
            )


# ---------------------------------------------------------------------------
# Stub route handler — lightweight handler used by framework tests
# 桩路由处理函数 — 框架测试使用的轻量处理函数
# ---------------------------------------------------------------------------


async def stub_route_handler(payload, send_progress, cancel_event):
    await send_progress(0.0, "Initializing...")
    await asyncio.sleep(0.005)
    if cancel_event.is_set():
        raise asyncio.CancelledError()
    await send_progress(0.5, "Processing...")
    await asyncio.sleep(0.005)
    if cancel_event.is_set():
        raise asyncio.CancelledError()
    await send_progress(1.0, "Complete")
    return {"status": "ok", "message": "Not yet implemented"}


# ---------------------------------------------------------------------------
# Real route handlers — call service modules
# 真实路由处理函数 — 调用服务模块
# ---------------------------------------------------------------------------


async def _run_blocking(fn, *args, **kwargs):
    """Run a blocking function in a thread pool. 在线程池中运行阻塞函数。"""
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: fn(*args, **kwargs))


def _orient_to_data(arr, ai) -> Any:
    """No-op passthrough retained for call-site clarity.

    pyFAI's ``array_from_unit`` already returns coordinates aligned with the
    data storage order (``data[row, col]``) — verified against
    ``calc_pos_zyx`` (pyFAI's own pixel→physics mapping) across orientations
    1–4. Earlier code flipped the array for orientation 3, but that was based
    on a flawed synthetic-data test; the real ground truth confirms no flip is
    needed. This helper is kept as a documented no-op so the reasoning is not
    lost.

    pyFAI 的 array_from_unit 返回的坐标已与数据存储顺序（data[row,col]）对齐 ——
    已通过 calc_pos_zyx（pyFAI 自身的像素→物理映射）在 orientation 1–4 下验证。
    早期代码对 orientation 3 做了翻转，但那基于有缺陷的合成数据测试；
    真实 ground truth 证明不需要翻转。保留此 no-op 辅助函数以记录该结论。
    """
    return arr


def _sample_line_profile(
    data: Any,
    row0: float,
    col0: float,
    row1: float,
    col1: float,
    width: int = 1,
    aggregate: str = "mean",
    n_samples: int = 0,
) -> dict[str, Any]:
    """Sample a 2D array along a line segment, optionally across a width band.

    Pure-NumPy/SciPy core used by the ``line_profile`` viewer_config action.
    Kept module-level so it can be unit-tested without spinning up the service.
    Geometry-free: q/2θ/χ projection is done by the caller.

    沿线段（可选带宽）采样 2D 数组。供 viewer_config 的 ``line_profile`` action
    调用的纯 NumPy/SciPy 核心。保持模块级以便无需启动服务即可单测。
    不含几何：q/2θ/χ 的投影由调用方完成。

    Returns a dict with ``distance_px`` (along-line pixel distance from start),
    ``intensity`` (aggregated values), ``grid_rows``/``grid_cols`` (the actual
    sample coordinates, shape ``(width, n_samples)`` — reused by the caller to
    project physics maps onto the identical grid), plus length/n_samples/width.
    """
    rows, cols = int(data.shape[0]), int(data.shape[1])
    # Clamp endpoints into bounds (drawing can slightly overshoot).
    row0 = max(0.0, min(rows - 1.0, float(row0)))
    row1 = max(0.0, min(rows - 1.0, float(row1)))
    col0 = max(0.0, min(cols - 1.0, float(col0)))
    col1 = max(0.0, min(cols - 1.0, float(col1)))

    width = max(1, int(width))
    aggregate = str(aggregate or "mean").lower()

    dr = row1 - row0
    dc = col1 - col0
    length_px = float(math.hypot(dr, dc))
    if length_px < 1e-9:
        n_samples = 1
    else:
        # Default: one sample per pixel along the line. A length-L segment
        # spans L+1 integer pixel centers (e.g. columns 0..9 → 10 points),
        # matching the conventional "line profile" semantics (ImageJ etc.).
        # 默认：沿线条每像素一个采样点。长度为 L 的线段覆盖 L+1 个整数像素中心
        # （如列 0..9 共 10 个点），与惯例的"线剖面"语义一致（ImageJ 等）。
        n_samples = max(2, int(n_samples) or (int(math.ceil(length_px)) + 1))

    ts = np.linspace(0.0, 1.0, n_samples)
    row_c = row0 + ts * dr
    col_c = col0 + ts * dc

    if width == 1:
        rows_grid = row_c[np.newaxis, :]
        cols_grid = col_c[np.newaxis, :]
    else:
        # Perpendicular to the line direction (dr, dc) in (row, col) space is
        # (-dc, dr) (a 90° rotation). Normalized by length. A horizontal line
        # (dr=0) thus spreads the band across ROWS, a vertical line across COLS.
        # 线方向 (dr, dc) 在 (row, col) 空间的垂直方向是 (-dc, dr)（旋转 90°），
        # 除以长度归一化。水平线（dr=0）的带宽沿行方向展开，垂直线沿列方向展开。
        nx = -dc / length_px
        ny = dr / length_px
        offsets = (np.arange(width) - (width - 1) / 2.0)
        rows_grid = row_c[np.newaxis, :] + nx * offsets[:, np.newaxis]
        cols_grid = col_c[np.newaxis, :] + ny * offsets[:, np.newaxis]

    block = map_coordinates(
        data, [rows_grid, cols_grid], order=1, mode="nearest"
    )  # shape: (width, n_samples)
    if aggregate == "sum":
        intensity = block.sum(axis=0)
    else:
        intensity = block.mean(axis=0)
    distance_px = np.linspace(0.0, length_px, n_samples)

    return {
        "distance_px": distance_px,
        "intensity": np.asarray(intensity, dtype=float),
        "grid_rows": rows_grid,
        "grid_cols": cols_grid,
        "length_px": length_px,
        "n_samples": int(n_samples),
        "width": width,
        "aggregate": aggregate,
    }


def _render_thumbnail_item(
    frame_data: Any,
    index: int,
    header: dict[str, Any],
    render_settings: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Render one thumbnail payload for the viewer strip.
    为查看器缩略图条渲染单个缩略图载荷。

    When *render_settings* is provided the thumbnail is rendered with those
    viewer-side settings (sync mode).  Otherwise a per-frame auto-contrast
    fallback is used.
    当提供 *render_settings* 时，缩略图将使用这些查看器设置（同步模式）渲染。
    否则使用每帧自动对比度后备方案。
    """
    stats = ImageRenderer.compute_stats(frame_data)
    if render_settings is not None:
        thumb_settings = render_settings
    else:
        thumb_settings = {
            "cmap": "viridis",
            "use_log": False,
            "clim": (float(stats.get("min", 0.0)), float(stats.get("adjustedMax", 1.0) or 1.0)),
        }
    return {
        "index": index,
        "b64": ImageRenderer.render_thumbnail(frame_data, thumb_settings),
        "header": header,
        "stats": stats,
    }


def _build_render_settings(
    payload: dict[str, Any],
    contrast: dict[str, float],
) -> dict[str, Any]:
    """Build rendering settings from viewer payload + computed contrast.
    基于查看器载荷与计算出的对比度构建渲染设置。"""
    raw_settings = payload.get("settings", {})
    if not isinstance(raw_settings, dict):
        raw_settings = {}

    cmap = raw_settings.get("colormap") or raw_settings.get("cmap") or "viridis"
    use_log = bool(raw_settings.get("use_log", raw_settings.get("useLog", False)))
    clim_mode = raw_settings.get("clim_mode") or raw_settings.get("climMode") or "auto"
    raw_clim = raw_settings.get("clim")

    preview_scale = float(raw_settings.get("preview_scale", 1.0))

    # Log floor: clamp sub-threshold finite values in log mode / 对数阈值
    log_floor = raw_settings.get("log_floor", raw_settings.get("logFloor"))
    if log_floor is not None:
        try:
            log_floor = float(log_floor)
        except (TypeError, ValueError):
            log_floor = None

    if clim_mode == "manual" and isinstance(raw_clim, (list, tuple)) and len(raw_clim) >= 2:
        try:
            vmin = float(raw_clim[0])
            vmax = float(raw_clim[1])
            return {"cmap": cmap, "use_log": use_log, "clim": (vmin, vmax), "preview_scale": preview_scale, "log_floor": log_floor}
        except (TypeError, ValueError):
            pass

    auto_clim = (
        (contrast.get("logMin", 1e-6), contrast.get("logMax", 1.0))
        if use_log else
        (contrast.get("autoMin", 0.0), contrast.get("autoMax", 1.0))
    )
    return {"cmap": cmap, "use_log": use_log, "clim": auto_clim, "preview_scale": preview_scale, "log_floor": log_floor}


def _maybe_downsample(data: Any, render_settings: dict[str, Any]) -> Any:
    preview_scale = render_settings.pop("preview_scale", 1.0)
    if 0 < preview_scale < 1.0:
        step = max(1, int(round(1 / preview_scale)))
        data = data[::step, ::step]
    return data


def _warm_viewer_runtime() -> None:
    """Warm key image modules after service startup.
    在服务启动后预热关键图像模块。"""
    try:
        sample = np.zeros((16, 16), dtype=np.float32)
        ImageRenderer.render_png(sample, ImageRenderer.get_default_settings())
    except Exception as exc:
        print(f"[python-service] Warmup skipped: {exc}")


def _serialize_image_data(data: Any) -> list[list[float | None]]:
    """Convert 2D array data into JSON-safe nested lists.
    将二维数组转换为可 JSON 序列化的嵌套列表。"""
    arr = np.asarray(data, dtype=np.float32)
    arr = np.squeeze(arr)
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D image data, got shape {arr.shape}")

    serialized: list[list[float | None]] = []
    for row in arr.tolist():
        serialized.append([
            None if value is None or not np.isfinite(value) else float(value)
            for value in row
        ])
    return serialized


def _load_fiber_batch_cache(cache_path: str) -> list[dict[str, Any]]:
    """Load serialized GIWAXS batch cache from a .npz file.
    从 .npz 文件加载序列化 GIWAXS 批量缓存。"""
    results: list[dict[str, Any]] = []
    with np.load(cache_path, allow_pickle=True) as cache:
        count = int(cache["count"])
        for idx in range(count):
            results.append({
                "stem": str(cache[f"stem_{idx}"]),
                "filename": str(cache[f"filename_{idx}"]),
                "intensity": np.array(cache[f"intensity_{idx}"], dtype=np.float32),
                "axis_ip": np.array(cache[f"axis_ip_{idx}"], dtype=np.float64),
                "axis_oop": np.array(cache[f"axis_oop_{idx}"], dtype=np.float64),
            })
    return results


def _is_image_like(shape: tuple) -> bool:
    return len(shape) >= 2 and shape[-2] >= 2 and shape[-1] >= 2


def _dataset_kind(shape: tuple) -> str:
    nd = len(shape)
    if nd == 0:
        return "scalar"
    if nd == 1:
        return "1d"
    if _is_image_like(shape):
        return f"{nd}d_image"
    return f"{nd}d"


def _serialize_h5_datasets(datasets: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    """Convert HDF5 dataset scan results to renderer-friendly metadata.
    将 HDF5 数据集扫描结果转换为前端友好的元数据。"""
    serialized: list[dict[str, Any]] = []
    for ds_path, info in datasets.items():
        if not info.get("is_image"):
            continue
        serialized.append({
            "path": ds_path,
            "ndim": int(info.get("ndim", 0) or 0),
            "shape": list(info.get("shape", [])),
            "nFrames": int(info.get("n_frames", 1) or 1),
            "nChannels": int(info.get("n_channels", 0) or 0),
        })
    serialized.sort(key=lambda item: item["path"])
    return serialized


def _resolve_include_image_data(payload: dict[str, Any], default: bool = True) -> bool:
    """Resolve optional image-data inclusion flag from payload.
    从载荷中解析可选的图像数据包含开关。
    """
    value = payload.get("includeImageData")
    if value is None:
        value = payload.get("include_image_data")
    if value is None:
        return default
    if isinstance(value, str):
        return value.strip().lower() not in {"0", "false", "no", "off", ""}
    return bool(value)


def _session_exports_dir(payload: dict[str, Any]) -> Optional[Path]:
    """Resolve ``<session_tmp>/exports`` for WEB-mode output defaults (2026-11-04).
    解析 web 模式导出默认落盘目录 ``<会话临时目录>/exports``（2026-11-04）。

    The session temp tree is the only tree ``/api/download`` will serve, so it is
    the one safe default for a browser export. The derived directory is verified
    to stay inside the session tree before it is created. Returns ``None`` when
    the payload carries no session temp dir (nothing safe to write to).
    会话临时目录是 ``/api/download`` 唯一可回传的目录树，因此是浏览器导出的
    唯一安全默认目标；创建前显式校验其未越出会话目录。载荷没有会话临时目录
    时返回 ``None``（无处可安全写入）。
    """
    session_tmp = str(payload.get("_session_tmp_dir") or "").strip()
    if not session_tmp:
        return None
    session_root = os.path.realpath(session_tmp)
    exports = Path(os.path.realpath(os.path.join(session_root, "exports")))
    try:
        exports.relative_to(session_root)
    except ValueError:
        return None
    exports.mkdir(parents=True, exist_ok=True)
    return exports


# ── export_integration: write integration results to file ────────────
# 导出积分结果到文件
async def handle_export_integration(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Export integration results to the specified file format.
    将积分结果导出为指定格式的文件。"""
    fmt: str = payload.get("format", "txt")
    output_path: str = payload.get("outputPath", "")
    data_type: str = payload.get("dataType", "1d")
    mode: str = payload.get("mode", "single")
    results = payload.get("results", [])

    if not output_path:
        # WEB MODE (2026-11-04): the browser cannot pick a server-side path, so
        # the result is written into the session's temporary tree — the ONLY
        # tree /api/download will serve — and echoed back as ``output_files``
        # for the renderer to fetch. Desktop callers always send a path.
        # 浏览器模式（2026-11-04）：浏览器无法选择服务器路径，结果写入会话临时
        # 目录（/api/download 唯一可回传的目录树），并在 output_files 中回传
        # 供前端取回；桌面调用方始终带路径。
        exports_dir = _session_exports_dir(payload)
        if exports_dir is None:
            return {"success": False, "error": "No output path specified."}
        stamp = time.strftime("%Y%m%d_%H%M%S")
        # Directory output only when the branch below actually writes several
        # files (1-D/cake/azimuth separate, or a cached 2-D fiber batch).
        # 仅当下方分支确实写多个文件时才给出目录（1D/cake/azimuth 分别导出，
        # 或缓存型 2D fiber 批量）。
        _multi_file = mode == "separate" and (
            data_type in {"1d", "azimuth", "cake"}
            or (data_type == "fiber" and bool(payload.get("batchCachePath")))
        )
        if _multi_file:
            output_path = str(exports_dir / f"{data_type}_{stamp}")
        else:
            _ext = {"hdf5": "h5", "h5": "h5", "tiff": "tif"}.get(fmt, fmt)
            output_path = str(exports_dir / f"{data_type}_{stamp}.{_ext}")
    # v0.3.0 hardening: single choke point for user-supplied output paths.
    # A rejected path is reported as a normal task error (the renderer shows
    # it) instead of raising through the dispatcher.
    # 用户路径在本处统一校验；被拒时以常规任务错误返回（由前端展示），
    # 而不是穿透调度器抛异常。
    try:
        output_path = validated_output_path(output_path, field="outputPath")
    except ValueError as exc:
        return {"success": False, "error": str(exc)}
    # A single-file export must not rely on its directory pre-existing (the
    # default web target above is a fresh session sub-directory).
    # 单文件导出不得依赖父目录已存在（上面的 web 默认目标是新建的会话子目录）。
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)

    print(f"[export] type={data_type} fmt={fmt} mode={mode} path={output_path} results={len(results)}", flush=True)
    await send_progress(0.1, f"Preparing {fmt.upper()} export...")

    try:
        if data_type == "1d" or data_type == "azimuth" or data_type == "cake":
            # 1D / azimuth / cake: results is a list of {radial, intensity, label, unit}
            integration_results = []
            for r in results:
                radial = np.array(r.get("radial", []), dtype=np.float64)
                intensity = np.array(r.get("intensity", []), dtype=np.float64)
                if len(radial) == 0 or len(intensity) == 0:
                    continue
                integration_results.append(IntegrationResult(
                    radial=radial,
                    intensity=intensity,
                    label=r.get("label", r.get("filename", "curve")),
                    source_filename=r.get("label", r.get("filename", "unknown")),
                    unit=r.get("unit", "q_nm^-1"),
                    sigma=np.array(r.get("sigma", []), dtype=np.float64) if r.get("sigma") else None,
                ))

            if not integration_results:
                return {"success": False, "error": "No valid results to export."}

            unit_display = ExportHelper.UNIT_LABELS.get(
                integration_results[0].unit, integration_results[0].unit
            )
            if not isinstance(unit_display, str):
                unit_display = str(integration_results[0].unit)

            if mode == "separate":
                out_dir = Path(output_path)
                out_dir.mkdir(parents=True, exist_ok=True)
                written = []
                for idx, ir in enumerate(integration_results):
                    stem = ir.label or f"curve_{idx:04d}"
                    safe_stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
                    if fmt == "txt":
                        content = ExportHelper.to_txt([ir], unit_display)
                        p = Path(validated_output_path(out_dir / f"{safe_stem}.txt", field="export path"))
                        p.write_text(content, encoding="utf-8")
                    elif fmt == "csv":
                        content = ExportHelper.to_txt([ir], unit_display).replace("\t", ",")
                        p = Path(validated_output_path(out_dir / f"{safe_stem}.csv", field="export path"))
                        p.write_text(content, encoding="utf-8")
                    elif fmt == "xy":
                        lines = [f"{ir.radial[i]:.6e}\t{ir.intensity[i]:.6f}" for i in range(min(len(ir.radial), len(ir.intensity)))]
                        p = Path(validated_output_path(out_dir / f"{safe_stem}.xy", field="export path"))
                        p.write_text("\n".join(lines), encoding="utf-8")
                    elif fmt == "hdf5":
                        h5_bytes = ExportHelper.to_hdf5_bytes([ir], unit_display, extra_meta={"data_type": data_type})
                        p = Path(validated_output_path(out_dir / f"{safe_stem}.h5", field="export path"))
                        p.write_bytes(h5_bytes)
                    else:
                        return {"success": False, "error": f"Unsupported format: {fmt}"}
                    written.append(str(p))
                await send_progress(1.0, f"Exported {len(written)} files to {out_dir}")
                return {
                    "success": True,
                    "path": output_path,
                    "files": written,
                    "output_files": written,
                }

            if fmt == "txt":
                content = ExportHelper.to_txt(integration_results, unit_display)
                Path(validated_output_path(output_path, field="outputPath")).write_text(content, encoding="utf-8")
            elif fmt == "csv":
                # CSV: comma-separated variant of TXT
                content = ExportHelper.to_txt(integration_results, unit_display)
                csv_content = content.replace("\t", ",")
                Path(validated_output_path(output_path, field="outputPath")).write_text(csv_content, encoding="utf-8")
            elif fmt == "xy":
                # XY format: two columns per curve, simple
                lines = []
                for r in integration_results:
                    for i in range(min(len(r.radial), len(r.intensity))):
                        lines.append(f"{r.radial[i]:.6e}\t{r.intensity[i]:.6f}")
                    lines.append("")  # blank line between curves
                Path(validated_output_path(output_path, field="outputPath")).write_text("\n".join(lines), encoding="utf-8")
            elif fmt == "hdf5":
                h5_bytes = ExportHelper.to_hdf5_bytes(
                    integration_results, unit_display,
                    extra_meta={"data_type": data_type},
                )
                Path(validated_output_path(output_path, field="outputPath")).write_bytes(h5_bytes)
            else:
                return {"success": False, "error": f"Unsupported format for 1D: {fmt}"}

        elif data_type == "fiber":
            batch_cache_path = payload.get("batchCachePath")
            unit_ip = payload.get("unitIp", "qip_nm^-1")
            unit_oop = payload.get("unitOop", "qoop_nm^-1")
            # PNG export options / PNG 导出选项
            png_opts = payload.get("pngOptions", {}) or {}
            png_show_labels = bool(png_opts.get("showLabels", True))
            png_font_size = int(png_opts.get("fontSize", 12))
            png_cmap = str(png_opts.get("cmap", "viridis"))
            png_use_log = bool(png_opts.get("useLog", False))
            png_clim = png_opts.get("clim")  # [vmin, vmax] or None
            png_dpi = int(png_opts.get("dpi", 150))
            png_no_data_bg = str(png_opts.get("noDataBg", "white"))
            # Publication-style extras / 出版风格附加项
            png_show_colorbar = bool(png_opts.get("showColorbar", True))
            png_show_title = bool(png_opts.get("showTitle", False))
            png_border_width = float(png_opts.get("borderWidth", 1.0) or 0)
            png_edge_color = str(png_opts.get("edgeColor", "black"))
            source_stem = str(payload.get("sourceFile") or "")
            # Custom axis titles + font / 自定义轴标题与字体
            png_x_label = png_opts.get("xLabel") if png_opts.get("xLabel") is not None else None
            png_y_label = png_opts.get("yLabel") if png_opts.get("yLabel") is not None else None
            png_font_family = png_opts.get("fontFamily") or None
            png_show_axis_title = bool(png_opts.get("showAxisTitle", True))
            png_show_ticks = bool(png_opts.get("showTicks", True))
            # Bold + axis flip / 加粗与轴反转
            png_title_bold = bool(png_opts.get("titleBold", False))
            png_axis_title_bold = bool(png_opts.get("axisTitleBold", False))
            png_tick_bold = bool(png_opts.get("tickBold", False))
            png_flip_x = bool(png_opts.get("flipX", True))
            png_flip_y = bool(png_opts.get("flipY", True))
            # Log floor + tick step (problem 2 & 5) / 对数阈值与刻度间隔
            _png_lf = png_opts.get("logFloor")
            png_log_floor = float(_png_lf) if _png_lf is not None else None
            _png_xts = png_opts.get("xTickStep")
            png_x_tick_step = float(_png_xts) if _png_xts is not None else None
            _png_yts = png_opts.get("yTickStep")
            png_y_tick_step = float(_png_yts) if _png_yts is not None else None

            def _export_png(intensity, axis_ip, axis_oop):
                """Render a 2D GIWAXS result as annotated PNG."""
                clim_tuple = tuple(png_clim) if png_clim and len(png_clim) == 2 else None
                title_str = source_stem if png_show_title and source_stem else None
                return ImageRenderer.render_png_mpl(
                    intensity,
                    cmap_name=png_cmap,
                    use_log=png_use_log,
                    clim=clim_tuple,
                    dpi=png_dpi,
                    axis_ip=axis_ip,
                    axis_oop=axis_oop,
                    unit_ip=unit_ip,
                    unit_oop=unit_oop,
                    show_labels=png_show_labels,
                    font_size=png_font_size,
                    title=title_str,
                    no_data_bg=png_no_data_bg,
                    show_colorbar=png_show_colorbar,
                    border_width=png_border_width,
                    edge_color=png_edge_color,
                    x_label=png_x_label,
                    y_label=png_y_label,
                    font_family=png_font_family,
                    show_axis_title=png_show_axis_title,
                    show_ticks=png_show_ticks,
                    title_bold=png_title_bold,
                    axis_title_bold=png_axis_title_bold,
                    tick_bold=png_tick_bold,
                    flip_x=png_flip_x,
                    flip_y=png_flip_y,
                    log_floor=png_log_floor,
                    x_tick_step=png_x_tick_step,
                    y_tick_step=png_y_tick_step,
                )

            if batch_cache_path:
                try:
                    batch_results = _load_fiber_batch_cache(batch_cache_path)
                except Exception as exc:
                    return {"success": False, "error": f"Failed to load GIWAXS batch cache: {exc}"}

                if not batch_results:
                    return {"success": False, "error": "No valid cached 2D data to export."}

                if mode == "separate":
                    out_dir = Path(output_path)
                    out_dir.mkdir(parents=True, exist_ok=True)

                    # Run the ENTIRE batch loop in a single worker thread so
                    # matplotlib's thread-local pyplot state is initialized
                    # once and used sequentially. Previously, calling
                    # _run_blocking per-file assigned different threads from
                    # the pool, and matplotlib's pyplot failed on the 2nd
                    # thread (only the 1st PNG rendered).
                    # 将整个批量循环放在单个工作线程中执行，使 matplotlib 的
                    # 线程局部 pyplot 状态只初始化一次并顺序使用。此前逐文件
                    # 调用 _run_blocking 会分配不同线程，导致 matplotlib 在
                    # 第二个线程上失败（只渲染第一张）。
                    def _export_all_separate():
                        written = []
                        errors = []
                        seen_names: dict[str, int] = {}
                        for idx, item in enumerate(batch_results):
                            stem = str(item.get("stem") or item.get("filename") or f"fiber_{idx:04d}")
                            safe_stem = "".join(c if c.isalnum() or c in "-_." else "_" for c in stem)
                            # Deduplicate file names / 去重文件名
                            if safe_stem in seen_names:
                                seen_names[safe_stem] += 1
                                safe_stem = f"{safe_stem}_{seen_names[safe_stem]}"
                            else:
                                seen_names[safe_stem] = 0
                            intensity = item["intensity"]
                            axis_ip = item["axis_ip"]
                            axis_oop = item["axis_oop"]
                            try:
                                if fmt in ("hdf5", "h5"):
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.h5", field="export path"))
                                    p.write_bytes(ExportHelper.to_hdf5_2d_bytes(intensity, axis_ip, axis_oop, unit_ip, unit_oop))
                                elif fmt in ("tiff", "tif"):
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.tiff", field="export path"))
                                    p.write_bytes(ExportHelper.to_image_bytes(intensity, fmt="tiff"))
                                elif fmt == "edf":
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.edf", field="export path"))
                                    p.write_bytes(ExportHelper.to_image_bytes(intensity, fmt="edf"))
                                elif fmt == "npy":
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.npy", field="export path"))
                                    p.write_bytes(ExportHelper.to_npy_dict(intensity, axis_ip, axis_oop, unit_ip, unit_oop))
                                elif fmt == "csv":
                                    import csv
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.csv", field="export path"))
                                    with open(p, "w", newline="", encoding="utf-8") as f:
                                        writer = csv.writer(f)
                                        writer.writerow(["oop_index", "ip_index", "axis_oop", "axis_ip", "intensity"])
                                        for i, oop_val in enumerate(axis_oop):
                                            for j, ip_val in enumerate(axis_ip):
                                                val = intensity[i][j] if i < len(intensity) and j < len(intensity[i]) else ""
                                                writer.writerow([i, j, f"{oop_val:.6e}", f"{ip_val:.6e}", f"{val:.6e}" if val != "" else ""])
                                elif fmt == "png":
                                    p = Path(validated_output_path(out_dir / f"{safe_stem}.png", field="export path"))
                                    p.write_bytes(_export_png(intensity, axis_ip, axis_oop))
                                else:
                                    return written, errors, f"Unsupported format for fiber: {fmt}"
                                written.append(str(p))
                            except Exception as exc:
                                errors.append(f"{safe_stem}: {exc}")
                        return written, errors, None

                    written, errors, early_error = await _run_blocking(_export_all_separate)
                    if early_error:
                        return {"success": False, "error": early_error}
                    await send_progress(1.0, f"Exported {len(written)} files to {out_dir}")
                    result_dict: dict[str, Any] = {
                        "success": True,
                        "path": output_path,
                        "files": written,
                        "output_files": written,
                    }
                    if errors:
                        result_dict["errors"] = errors
                    return result_dict

                # single/merge mode: export as one file
                if fmt in ("hdf5", "h5"):
                    ExportHelper.write_hdf5_batch_2d_streaming(
                        output_path, batch_results, unit_ip=unit_ip, unit_oop=unit_oop
                    )
                else:
                    # For non-mergeable formats (tiff/edf/npy), pick the result at resultIndex
                    # or the first one. CSV merges all.
                    result_idx = max(0, int(payload.get("resultIndex", 0) or 0))
                    if result_idx >= len(batch_results):
                        result_idx = 0
                    item = batch_results[result_idx]
                    intensity = item["intensity"]
                    axis_ip = item["axis_ip"]
                    axis_oop = item["axis_oop"]

                    if fmt in ("tiff", "tif"):
                        Path(validated_output_path(output_path, field="outputPath")).write_bytes(ExportHelper.to_image_bytes(intensity, fmt="tiff"))
                    elif fmt == "edf":
                        Path(validated_output_path(output_path, field="outputPath")).write_bytes(ExportHelper.to_image_bytes(intensity, fmt="edf"))
                    elif fmt == "npy":
                        Path(validated_output_path(output_path, field="outputPath")).write_bytes(ExportHelper.to_npy_dict(intensity, axis_ip, axis_oop, unit_ip, unit_oop))
                    elif fmt == "csv":
                        import csv
                        with open(validated_output_path(output_path, field="outputPath"), "w", newline="", encoding="utf-8") as f:
                            writer = csv.writer(f)
                            writer.writerow(["result_index", "oop_index", "ip_index", "axis_oop", "axis_ip", "intensity"])
                            for ri, item2 in enumerate(batch_results):
                                I = item2["intensity"]
                                aip = item2["axis_ip"]
                                aoop = item2["axis_oop"]
                                for i, oop_val in enumerate(aoop):
                                    for j, ip_val in enumerate(aip):
                                        val = I[i][j] if i < len(I) and j < len(I[i]) else ""
                                        writer.writerow([ri, i, j, f"{oop_val:.6e}", f"{ip_val:.6e}", f"{val:.6e}" if val != "" else ""])
                    elif fmt == "png":
                        Path(validated_output_path(output_path, field="outputPath")).write_bytes(await _run_blocking(_export_png, intensity, axis_ip, axis_oop))
                    else:
                        return {"success": False, "error": f"Unsupported format for fiber: {fmt}"}
            else:
                # 2D fiber: single result payload
                intensity = np.array(payload.get("intensity", []), dtype=np.float64)
                axis_ip = np.array(payload.get("axisIp", []), dtype=np.float64)
                axis_oop = np.array(payload.get("axisOop", []), dtype=np.float64)

                if intensity.size == 0 or axis_ip.size == 0 or axis_oop.size == 0:
                    return {"success": False, "error": "No valid 2D data to export."}

                intensity = np.nan_to_num(intensity, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

                if fmt in ("hdf5", "h5"):
                    h5_bytes = ExportHelper.to_hdf5_2d_bytes(
                        intensity, axis_ip, axis_oop, unit_ip, unit_oop,
                    )
                    Path(validated_output_path(output_path, field="outputPath")).write_bytes(h5_bytes)
                elif fmt == "tiff" or fmt == "tif":
                    img_bytes = ExportHelper.to_image_bytes(intensity, fmt="tiff")
                    Path(validated_output_path(output_path, field="outputPath")).write_bytes(img_bytes)
                elif fmt == "edf":
                    img_bytes = ExportHelper.to_image_bytes(intensity, fmt="edf")
                    Path(validated_output_path(output_path, field="outputPath")).write_bytes(img_bytes)
                elif fmt == "npy":
                    npy_bytes = ExportHelper.to_npy_dict(
                        intensity, axis_ip, axis_oop, unit_ip, unit_oop,
                    )
                    Path(validated_output_path(output_path, field="outputPath")).write_bytes(npy_bytes)
                elif fmt == "csv":
                    import csv
                    with open(validated_output_path(output_path, field="outputPath"), "w", newline="", encoding="utf-8") as f:
                        writer = csv.writer(f)
                        writer.writerow(["oop_index", "ip_index", "axis_oop", "axis_ip", "intensity"])
                        for i, oop_val in enumerate(axis_oop):
                            for j, ip_val in enumerate(axis_ip):
                                val = intensity[i][j] if i < len(intensity) and j < len(intensity[i]) else ""
                                writer.writerow([i, j, f"{oop_val:.6e}", f"{ip_val:.6e}", f"{val:.6e}" if val != "" else ""])
                elif fmt == "png":
                    Path(validated_output_path(output_path, field="outputPath")).write_bytes(await _run_blocking(_export_png, intensity, axis_ip, axis_oop))
                else:
                    return {"success": False, "error": f"Unsupported format for fiber: {fmt}"}
        else:
            return {"success": False, "error": f"Unknown data type: {data_type}"}

        await send_progress(1.0, f"Exported to {output_path}")
        # ``output_files`` is what the web renderer feeds to /api/download —
        # the browser cannot browse the server filesystem.
        # output_files 供 web 前端交给 /api/download 取回（浏览器无法浏览服务器）。
        return {"success": True, "path": output_path, "output_files": [output_path]}

    except Exception as exc:
        import traceback
        traceback.print_exc()
        return {"success": False, "error": str(exc)}


def _drop_empty_bins(res, drop: bool):
    """Drop fully-masked bins that have no contributing pixels.

    剔除完全被 mask 遮蔽的空 bin——此时 pyFAI 把强度置为 `_empty`（默认 0.0），
    会显示成误导性的零点。判定依据是 `res.count == 0`（有效像素归一化计数为 0），
    而非 `intensity == 0`，以免误删真实低信号 bin。

    Returns ``(radial_list, intensity_list)``. When ``drop`` is False, or when the
    result lacks a usable ``count`` array, the original arrays are returned as-is.
    """
    radial = res.radial
    intensity = res.intensity
    count = getattr(res, "count", None) if drop else None
    if drop and count is not None:
        keep = count > 0  # empty bin 的 count 恰为 0
        radial = radial[keep]
        intensity = intensity[keep]
    return radial.tolist(), intensity.tolist()


def _normalize_max_1d(values: Any) -> tuple[list[float], bool]:
    """Max-intensity normalization for one 1D series: scale so max → 100.

    单条一维强度序列的最大强度归一化：按自身最大值缩放到 0–100（最大值变为
    100）。只有有限值参与最大值判定；最大值缺失（全 NaN/Inf）、非有限或 ≤0
    的序列原样返回并标记 skipped——由调用方汇总为提示，绝不产生 NaN 崩溃。

    Returns ``(values, applied)``. ``applied`` False means the series was left
    unchanged and should be reported to the user.
    """
    arr = np.asarray(values, dtype=float)
    finite = arr[np.isfinite(arr)]
    if finite.size == 0:
        return values, False
    mx = float(finite.max())
    if not math.isfinite(mx) or mx <= 0:
        return values, False
    return (arr / mx * 100.0).tolist(), True


def _normalize_max_2d(arr: Any) -> tuple[Any, bool]:
    """Max-intensity normalization for one 2D map: scale so max → 100.

    单幅二维强度图的最大强度归一化：按自身最大值缩放到 0–100。规则与
    ``_normalize_max_1d`` 相同——只有有限值参与判定，跳过时原样返回。

    Returns ``(arr, applied)``.
    """
    a = np.asarray(arr, dtype=float)
    finite = a[np.isfinite(a)]
    if finite.size == 0:
        return arr, False
    mx = float(finite.max())
    if not math.isfinite(mx) or mx <= 0:
        return arr, False
    return a / mx * 100.0, True


async def _integrate1d_batch_parallel(
    ai,
    files: list[str],
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Optional file-level thread-pool batch for handle_integrate1d (v0.3.0).

    OFF unless payload['parallel'] is truthy — the serial loop in
    handle_integrate1d remains the reference implementation and the default
    behavior. pyFAI's Cython kernels release the GIL inside OpenMP regions,
    so file-level threads overlap I/O + compute. Each worker thread uses its
    OWN clone of the AzimuthalIntegrator: pyFAI caches regrid engines on the
    instance, and concurrent calls sharing one instance are not guaranteed
    thread-safe (a per-thread clone also gives each worker a warm CSR cache).
    v0.3.0 可选文件级线程池批处理。默认关闭——handle_integrate1d 的串行
    循环仍是参考实现与默认行为。每个工作线程使用各自的积分器克隆：
    pyFAI 在实例上缓存重栅格引擎，共享实例的并发调用无线程安全保证
    （线程本地克隆同时让每个 worker 拥有热 CSR 缓存）。
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor

    opts = payload.get("options", {})
    tls = threading.local()

    def _thread_ai():
        cached = getattr(tls, "ai", None)
        if cached is None:
            cached = ai.clone()
            tls.ai = cached
        return cached

    def _one(fpath: str) -> dict:
        """Sync per-file pipeline (load → mask → integrate). 同步单文件流水线。"""
        data, dead_mask, meta = ImageLoader.load(
            fpath,
            payload.get("h5_dataset_path"), payload.get("h5_channel"),
            payload.get("frame_index", 0),
        )
        if data is None:
            raise RuntimeError("No data loaded")
        custom_mask = None
        custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
        if custom_mask_path:
            custom_mask = MaskBuilder.load_mask_file(str(custom_mask_path))
        mask = MaskBuilder.build(
            data,
            payload.get("valid_min", 0.0), payload.get("valid_max", 1e10),
            dead_mask, custom_mask,
        )
        integrate_kwargs = {
            "data": data,
            "npt": opts.get("npt", 1000),
            "unit": opts.get("unit", "q_nm^-1"),
            "mask": mask.astype(np.uint8),
            "method": opts.get("method", "splitpixel"),
            "correctSolidAngle": opts.get("correct_solid_angle", True),
            "polarization_factor": opts.get("polarization_factor"),
        }
        worker_ai = _thread_ai()
        if opts.get("integrator", "ng") == "ng" and hasattr(worker_ai, "integrate1d_ng"):
            res = worker_ai.integrate1d_ng(**integrate_kwargs)
        else:
            res = worker_ai.integrate1d(**integrate_kwargs)
        radial_list, intensity_list = _drop_empty_bins(res, opts.get("drop_empty_bins", True))
        # Max-intensity normalization (optional, off by default).
        # 最大强度归一化（可选，默认关闭）。
        normalize_skipped = False
        if opts.get("normalize_max", False):
            intensity_list, _applied = _normalize_max_1d(intensity_list)
            normalize_skipped = not _applied
        return {
            "radial": radial_list,
            "intensity": intensity_list,
            "label": meta.get("filename", fpath),
            "filename": meta.get("filename", fpath),
            "unit": opts.get("unit", "q_nm^-1"),
            # Internal marker consumed by the aggregation loop below, then
            # stripped from the response. / 下方聚合循环消费的内部标记，随后移除。
            "_normalize_skipped": normalize_skipped,
        }

    try:
        max_workers = int(payload.get("max_workers") or 0)
    except (TypeError, ValueError):
        max_workers = 0
    if max_workers <= 0:
        max_workers = min(4, max(1, (os.cpu_count() or 4) - 2))
    max_workers = max(1, min(max_workers, len(files)))
    print(f"[integrate1d] parallel batch: {len(files)} files × {max_workers} workers", flush=True)

    results: list[dict] = []
    failed: list[dict] = []
    normalize_max = bool(payload.get("options", {}).get("normalize_max", False))
    normalize_warnings: list[str] = []
    loop = asyncio.get_event_loop()

    async def _run_one(fpath: str):
        """Run one file in the pool, tagging failures with their file path.

        asyncio.as_completed yields wrapper coroutines (never the original
        futures), so file identity must travel with the result — the previous
        fut_map[fut] lookup raised KeyError on every completion (bug since
        v0.3.0; the path is off by default so it was never hit).
        asyncio.as_completed 产出的是包装协程而非原 future，文件身份必须随结果
        一起返回——此前的 fut_map[fut] 查找每次完成都触发 KeyError（v0.3.0
        起的缺陷；该路径默认关闭故从未被触发）。
        """
        try:
            return ("ok", fpath, await loop.run_in_executor(pool, _one, fpath))
        except asyncio.CancelledError:
            raise
        except Exception as file_exc:  # noqa: BLE001
            return ("error", fpath, str(file_exc))

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        done = 0
        for coro in asyncio.as_completed([_run_one(fpath) for fpath in files]):
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            done += 1
            outcome, fpath, value = await coro
            if outcome == "ok":
                item = value
                if item.pop("_normalize_skipped", False):
                    normalize_warnings.append(str(item.get("filename", fpath)))
                results.append(item)
            else:
                failed.append({"file": fpath, "reason": value})
                print(f"[integrate1d][parallel] ERROR on {fpath}: {value}", flush=True)
            await send_progress(done / max(len(files), 1), f"Integrating ({done}/{len(files)}) [parallel]")

    await send_progress(1.0, "Complete")
    print(f"[integrate1d][parallel] Done: {len(results)} success, {len(failed)} failed", flush=True)
    if not results and not failed:
        return {"status": "error", "message": "No files provided."}
    if not results:
        return {"status": "error", "message": f"All {len(files)} file(s) failed.", "failed": failed}
    response: dict[str, Any] = {"status": "ok", "results": results, "failed": failed}
    if normalize_max:
        response["normalized"] = True
        response["normalize_warnings"] = normalize_warnings
    return response


async def handle_integrate1d(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """1D radial integration handler. 1D径向积分处理函数。"""
    print(f"[integrate1d] payload keys: {list(payload.keys())}", flush=True)
    print(f"[integrate1d] files count: {len(payload.get('files', []))}", flush=True)
    print(f"[integrate1d] geometry keys: {list(payload.get('geometry', {}).keys())}", flush=True)
    print(f"[integrate1d] options: {payload.get('options', {})}", flush=True)
    await send_progress(0.0, "Loading geometry...")

    geo = payload.get("geometry", {})
    if geo.get("poni_path"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_poni_path, geo["poni_path"])
    elif geo.get("poni_bytes"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_poni_bytes, geo["poni_bytes"].encode())
    elif geo.get("manual"):
        m = geo["manual"]
        ai, cx, cy = await _run_blocking(
            IntegratorFactory.from_manual_params,
            m.get("pixel_size_um", 172.0), m.get("dist_mm", 200.0),
            m.get("wavelength_A", 1.5418), m.get("center_x_px", 512.0),
            m.get("center_y_px", 512.0), m.get("rot1_deg", 0.0),
            m.get("rot2_deg", 0.0), m.get("rot3_deg", 0.0),
        )
    else:
        return {"status": "error", "message": "No geometry parameters provided"}

    if ai is None:
        return {"status": "error", "message": "Failed to create integrator"}

    files = payload.get("files", [])
    if not isinstance(files, list):
        files = [files] if isinstance(files, str) else []
    if len(files) == 0:
        single = payload.get("filePath") or payload.get("file")
        if isinstance(single, str):
            files = [single]
    print(f"[integrate1d] Processing {len(files)} files", flush=True)

    # Optional parallel batch (v0.3.0, OFF by default — see helper docstring).
    # 可选并行批处理（v0.3.0，默认关闭——见上方辅助函数说明）。
    if bool(payload.get("parallel", False)) and len(files) > 1:
        return await _integrate1d_batch_parallel(ai, files, payload, send_progress, cancel_event)

    # Max-intensity normalization (optional, OFF by default): scale each file's
    # curve by its own maximum so the max becomes 100. Groups with a missing,
    # non-finite or non-positive maximum are left unchanged and reported in
    # ``normalize_warnings`` instead of producing NaN.
    # 最大强度归一化（可选，默认关闭）：每条曲线按自身最大值缩放，使最大值变为
    # 100。最大值缺失/非有限/≤0 的组保持原值并记入 ``normalize_warnings``。
    normalize_max = bool(payload.get("options", {}).get("normalize_max", False))
    normalize_warnings: list[str] = []

    results: list[dict] = []
    failed: list[dict] = []
    for i, fpath in enumerate(files):
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        await send_progress((i + 0.5) / max(len(files), 1), f"Integrating ({i+1}/{len(files)}) {fpath}")

        try:
            data, dead_mask, meta = await _run_blocking(
                ImageLoader.load, fpath,
                payload.get("h5_dataset_path"), payload.get("h5_channel"),
                payload.get("frame_index", 0),
            )
            if data is None:
                failed.append({"file": fpath, "reason": "No data loaded"})
                continue

            opts = payload.get("options", {})
            custom_mask = None
            custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
            if custom_mask_path:
                custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))

            mask = await _run_blocking(
                MaskBuilder.build, data,
                payload.get("valid_min", 0.0), payload.get("valid_max", 1e10),
                dead_mask, custom_mask,
            )

            method = opts.get("method", "splitpixel")
            integrator = opts.get("integrator", "ng")
            integrate_kwargs = {
                "data": data,
                "npt": opts.get("npt", 1000),
                "unit": opts.get("unit", "q_nm^-1"),
                "mask": mask.astype(np.uint8),
                "method": method,
                "correctSolidAngle": opts.get("correct_solid_angle", True),
                "polarization_factor": opts.get("polarization_factor"),
            }
            if integrator == "ng" and hasattr(ai, "integrate1d_ng"):
                # v0.3.0: the integration itself runs in the worker pool — a
                # long integration no longer freezes the shared event loop
                # (progress pushes / other users' messages keep flowing).
                # v0.3.0：积分本体进入线程池——长积分不再冻结共享事件循环
                # （进度推送与其他消息不再排队）。
                res = await _run_blocking(ai.integrate1d_ng, **integrate_kwargs)
            else:
                res = await _run_blocking(ai.integrate1d, **integrate_kwargs)
            radial_list, intensity_list = _drop_empty_bins(
                res, opts.get("drop_empty_bins", True)
            )
            if normalize_max:
                intensity_list, _applied = _normalize_max_1d(intensity_list)
                if not _applied:
                    normalize_warnings.append(meta.get("filename", fpath))
            results.append({
                "radial": radial_list,
                "intensity": intensity_list,
                "label": meta.get("filename", fpath),
                "filename": meta.get("filename", fpath),
                "unit": opts.get("unit", "q_nm^-1"),
            })
            print(f"[integrate1d] OK ({i+1}/{len(files)}): {fpath} → {len(radial_list)} points (of {len(res.radial)})", flush=True)
        except Exception as file_exc:
            failed.append({"file": fpath, "reason": str(file_exc)})
            print(f"[integrate1d] ERROR on {fpath}: {file_exc}", flush=True)
            traceback.print_exc()

    await send_progress(1.0, "Complete")
    print(f"[integrate1d] Done: {len(results)} success, {len(failed)} failed out of {len(files)} total", flush=True)
    if not results and not failed:
        return {"status": "error", "message": "No files provided."}
    if not results:
        return {"status": "error", "message": f"All {len(files)} file(s) failed.", "failed": failed}
    response = {"status": "ok", "results": results, "failed": failed}
    if normalize_max:
        response["normalized"] = True
        response["normalize_warnings"] = normalize_warnings
    return response


async def handle_integrate_azimuth(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Azimuthal integration handler. 方位角积分处理函数。"""
    await send_progress(0.0, "Loading geometry...")
    geo = payload.get("geometry", {})
    if geo.get("poni_path"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_poni_path, geo["poni_path"])
    elif geo.get("manual"):
        m = geo["manual"]
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_manual_params, **m)
    else:
        return {"status": "error", "message": "No geometry parameters"}
    if ai is None:
        return {"status": "error", "message": "Failed to create integrator"}

    files = payload.get("files", [])
    # Max-intensity normalization (optional, OFF by default) — same rules as
    # handle_integrate1d. / 最大强度归一化（可选，默认关闭）——规则同 1D 处理。
    normalize_max = bool(payload.get("options", {}).get("normalize_max", False))
    normalize_warnings: list[str] = []
    results: list[dict] = []
    failed: list[dict] = []
    for i, fpath in enumerate(files):
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        await send_progress((i + 0.5) / max(len(files), 1), f"Integrating {fpath}")
        try:
            data, dead_mask, meta = await _run_blocking(
                ImageLoader.load, fpath,
                payload.get("h5_dataset_path"), payload.get("h5_channel"),
                payload.get("frame_index", 0),
            )
            if data is None:
                failed.append({"file": fpath, "reason": "No data loaded"})
                continue
            opts = payload.get("options", {})
            custom_mask = None
            custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
            if custom_mask_path:
                custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))
            mask = await _run_blocking(
                MaskBuilder.build,
                data,
                payload.get("valid_min", 0.0),
                payload.get("valid_max", 1e10),
                dead_mask,
                custom_mask,
            )
            opts = payload.get("options", {})
            kw: dict[str, Any] = {
                "data": data,
                "npt": opts.get("npt", 360),
                "npt_rad": opts.get("npt_rad", 100),
                "unit": opts.get("unit", "chi_deg"),
                # radial_unit 决定 radial_range 的单位。pyFAI 默认为 q_nm^-1，
                # 若不显式传入，用户按 q_A^-1 / 2th_deg / r_mm 填的范围会被误当作 nm^-1。
                "radial_unit": opts.get("radial_unit", "q_nm^-1"),
                "mask": mask.astype(np.uint8),
                "method": opts.get("method", "splitpixel"),
            }
            azimuth_min = opts.get("azimuth_min")
            azimuth_max = opts.get("azimuth_max")
            if azimuth_min is not None and azimuth_max is not None:
                kw["azimuth_range"] = (float(azimuth_min), float(azimuth_max))
            radial_min = opts.get("radial_min")
            radial_max = opts.get("radial_max")
            if radial_min is not None and radial_max is not None:
                kw["radial_range"] = (float(radial_min), float(radial_max))
            res = await _run_blocking(ai.integrate_radial, **kw)
            radial_list, intensity_list = _drop_empty_bins(
                res, opts.get("drop_empty_bins", True)
            )
            if normalize_max:
                intensity_list, _applied = _normalize_max_1d(intensity_list)
                if not _applied:
                    normalize_warnings.append(meta.get("filename", fpath))
            results.append({
                "radial": radial_list,
                "intensity": intensity_list,
                "label": meta.get("filename", fpath),
                "filename": meta.get("filename", fpath),
                "chi": radial_list,
                "unit": opts.get("unit", "chi_deg"),
            })
        except Exception as file_exc:
            failed.append({"file": fpath, "reason": str(file_exc)})
            print(f"[integrate_azimuth] ERROR on {fpath}: {file_exc}", flush=True)
            traceback.print_exc()

    await send_progress(1.0, "Complete")
    if not results and not failed:
        return {"status": "error", "message": "No files provided."}
    if not results:
        return {"status": "error", "message": f"All {len(files)} file(s) failed.", "failed": failed}
    response: dict[str, Any] = {"status": "ok", "results": results, "failed": failed}
    if normalize_max:
        response["normalized"] = True
        response["normalize_warnings"] = normalize_warnings
    return response


async def handle_integrate_cake(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """CAKE 1D sector integration handler. CAKE一维扇区积分处理函数。"""
    await send_progress(0.0, "Loading geometry...")
    geo = payload.get("geometry", {})
    if geo.get("poni_path"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_poni_path, geo["poni_path"])
    elif geo.get("manual"):
        m = geo["manual"]
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_manual_params, **m)
    else:
        return {"status": "error", "message": "No geometry parameters"}
    if ai is None:
        return {"status": "error", "message": "Failed to create integrator"}

    files = payload.get("files", [])
    # Max-intensity normalization (optional, OFF by default) — same rules as
    # handle_integrate1d. / 最大强度归一化（可选，默认关闭）——规则同 1D 处理。
    normalize_max = bool(payload.get("options", {}).get("normalize_max", False))
    normalize_warnings: list[str] = []
    traces: list[dict[str, Any]] = []
    failed: list[dict] = []
    for i, fpath in enumerate(files):
        if cancel_event.is_set():
            raise asyncio.CancelledError()
        await send_progress((i + 0.5) / max(len(files), 1), f"Integrating {fpath}")
        try:
            data, dead_mask, meta = await _run_blocking(
                ImageLoader.load, fpath,
                payload.get("h5_dataset_path"), payload.get("h5_channel"),
                payload.get("frame_index", 0),
            )
            if data is None:
                failed.append({"file": fpath, "reason": "No data loaded"})
                continue
            opts = payload.get("options", {})
            custom_mask = None
            custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
            if custom_mask_path:
                custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))
            mask = await _run_blocking(
                MaskBuilder.build,
                data,
                payload.get("valid_min", 0.0),
                payload.get("valid_max", 1e10),
                dead_mask,
                custom_mask,
            )
            opts = payload.get("options", {})
            azimuth_min = opts.get("azimuth_min")
            azimuth_max = opts.get("azimuth_max")
            integrate_kwargs: dict[str, Any] = {
                "data": data,
                "npt": opts.get("npt_rad", 500),
                "unit": opts.get("unit", "q_nm^-1"),
                "mask": mask.astype(np.uint8),
                "method": opts.get("method", "splitpixel"),
                "correctSolidAngle": opts.get("correct_solid_angle", True),
                "polarization_factor": opts.get("polarization_factor"),
            }
            if azimuth_min is not None and azimuth_max is not None:
                integrate_kwargs["azimuth_range"] = (float(azimuth_min), float(azimuth_max))

            radial_min = opts.get("radial_min")
            radial_max = opts.get("radial_max")
            if radial_min is not None and radial_max is not None:
                integrate_kwargs["radial_range"] = (float(radial_min), float(radial_max))

            res = await _run_blocking(ai.integrate1d, **integrate_kwargs)
            x_list, y_list = _drop_empty_bins(
                res, opts.get("drop_empty_bins", True)
            )
            if normalize_max:
                y_list, _applied = _normalize_max_1d(y_list)
                if not _applied:
                    normalize_warnings.append(meta.get("filename", "") or Path(fpath).name)
            traces.append({
                "x": x_list,
                "y": y_list,
                "name": meta.get("filename", "") or Path(fpath).name,
            })
        except Exception as file_exc:
            failed.append({"file": fpath, "reason": str(file_exc)})
            print(f"[integrate_cake] ERROR on {fpath}: {file_exc}", flush=True)
            traceback.print_exc()

    await send_progress(1.0, "Complete")
    response: dict[str, Any] = {"status": "ok", "traces": traces, "failed": failed}
    if normalize_max:
        response["normalized"] = True
        response["normalize_warnings"] = normalize_warnings
    return response


async def handle_integrate_fiber(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """GIWAXS fiber integration handler. GIWAXS纤维积分处理函数。

    Two modes:
    - Preview (default): batch → .npz cache → return first result + summary
    - Batch-to-folder (outputPath provided): integrate + write to disk one-by-one
    """
    await send_progress(0.0, "Building FiberIntegrator...")

    geo = payload.get("geometry", {})
    fi = await _run_blocking(
        FiberIntegratorService.build_integrator,
        poni_path=geo.get("poni_path"),
        poni_bytes=geo.get("poni_bytes", "").encode() if geo.get("poni_bytes") else None,
        use_poni_rot3=geo.get("use_poni_rot3", True),
        override_rot3_rad=geo.get("override_rot3_rad", 0.0),
        manual_params=geo.get("manual"),
        rot_overrides=geo.get("rot_overrides"),
    )
    if fi is None:
        return {"status": "error", "message": "Failed to build FiberIntegrator"}

    files = payload.get("files", [])
    params = payload.get("params", {})
    opts = payload.get("options", {})
    # Max-intensity normalization (optional, OFF by default): every 2D result
    # is scaled by its own maximum so the max becomes 100 — applied identically
    # to the preview batch (cache + first-frame payload) and the folder export
    # so screen and files always agree.
    # 最大强度归一化（可选，默认关闭）：每幅 2D 结果按自身最大值缩放到 0–100——
    # 预览批量（缓存 + 首帧载荷）与文件夹导出同等生效，保证屏幕与文件一致。
    normalize_max = bool(opts.get("normalize_max", False))
    normalize_warnings: list[str] = []

    # ── Determine mode ──
    output_path = validated_output_path_optional(payload.get("outputPath"), field="outputPath")
    output_format = payload.get("outputFormat", "npy")
    batch_to_folder = bool(output_path)

    if batch_to_folder:
        # ═══════════════════════════════════════════════════════════════
        # BATCH TO FOLDER: integrate + export to disk, one by one
        # ═══════════════════════════════════════════════════════════════
        out_dir = Path(output_path)
        out_dir.mkdir(parents=True, exist_ok=True)
        n_files = len(files)
        generated: list[str] = []
        errors: list[str] = []

        for idx, fpath_str in enumerate(files):
            if cancel_event.is_set():
                raise asyncio.CancelledError()

            fpath = Path(fpath_str)
            await send_progress(
                idx / max(n_files, 1),
                f"Processing [{idx + 1}/{n_files}] {fpath.name}...",
            )

            try:
                raw_data, dead_mask, meta = await _run_blocking(
                    ImageLoader.load, fpath,
                    payload.get("h5_dataset_path"), payload.get("h5_channel"),
                )
                if raw_data is None:
                    errors.append(f"{fpath.name}: failed to load")
                    continue

                custom_mask = None
                custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
                if custom_mask_path:
                    # v0.3.0: mask load/build and the GI integration also run
                    # in the worker pool (this folder-mode path previously ran
                    # them synchronously on the event loop).
                    # v0.3.0：mask 装载/构建与掠入射积分同样进线程池执行
                    # （此前该文件夹模式路径在事件循环上同步执行）。
                    custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))
                final_mask = await _run_blocking(
                    MaskBuilder.build,
                    raw_data, opts.get("valid_min", 0.0), opts.get("valid_max", 1e10),
                    dead_mask, custom_mask,
                )

                result = await _run_blocking(
                    FiberIntegratorService.integrate_single,
                    fi, raw_data, final_mask, params,
                    correct_solid_angle=opts.get("correct_solid_angle", True),
                    polarization_factor=opts.get("polarization_factor"),
                )

                stem = fpath.stem + "_fiber"
                unit_ip = params.get("unit_ip", "qip_nm^-1")
                unit_oop = params.get("unit_oop", "qoop_nm^-1")
                I = result["intensity"]
                qip = result["axis_ip"]
                qoop = result["axis_oop"]

                if normalize_max:
                    I, _applied = _normalize_max_2d(I)
                    if not _applied:
                        normalize_warnings.append(fpath.name)

                if output_format in ("hdf5", "h5"):
                    out_file = Path(validated_output_path(out_dir / f"{stem}.h5", field="output file"))
                    out_file.write_bytes(ExportHelper.to_hdf5_2d_bytes(I, qip, qoop, unit_ip, unit_oop))
                elif output_format in ("tiff", "tif"):
                    out_file = Path(validated_output_path(out_dir / f"{stem}.tiff", field="output file"))
                    out_file.write_bytes(ExportHelper.to_image_bytes(I, fmt="tiff"))
                elif output_format == "edf":
                    out_file = Path(validated_output_path(out_dir / f"{stem}.edf", field="output file"))
                    out_file.write_bytes(ExportHelper.to_image_bytes(I, fmt="edf"))
                elif output_format == "npy":
                    out_file = Path(validated_output_path(out_dir / f"{stem}.npy", field="output file"))
                    out_file.write_bytes(ExportHelper.to_npy_dict(I, qip, qoop, unit_ip, unit_oop))
                else:
                    errors.append(f"{fpath.name}: unsupported format '{output_format}'")
                    continue

                generated.append(str(out_file))

            except Exception as exc:
                errors.append(f"{fpath.name}: {exc}")
                continue

        await send_progress(1.0, f"Complete: {len(generated)} files written")
        response: dict[str, Any] = {
            "status": "ok",
            "generated": generated,
            "errors": errors,
            "count": len(generated),
        }
        if normalize_max:
            response["normalized"] = True
            response["normalize_warnings"] = normalize_warnings
        return response

    # ═══════════════════════════════════════════════════════════════
    # PREVIEW MODE: batch → .npz cache → return first result
    # ═══════════════════════════════════════════════════════════════

    def _batch():
        custom_mask = None
        custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
        if custom_mask_path:
            custom_mask = MaskBuilder.load_mask_file(str(custom_mask_path))
        batch_errors: list[str] = []
        results = FiberIntegratorService.integrate_batch(
            fi, files, params,
            valid_min=opts.get("valid_min", 0.0),
            valid_max=opts.get("valid_max", 1e10),
            h5_dataset_path=payload.get("h5_dataset_path"),
            h5_channel=payload.get("h5_channel"),
            custom_mask=custom_mask,
            correct_solid_angle=opts.get("correct_solid_angle", True),
            polarization_factor=opts.get("polarization_factor"),
            error_collector=batch_errors,
            # v0.3.0 optional parallel batch, OFF by default / 可选并行，默认关
            parallel=bool(payload.get("parallel", False)),
            max_workers=int(payload.get("max_workers") or 0),
        )
        return results, batch_errors

    batch_results, preview_errors = await _run_blocking(_batch)

    if normalize_max:
        # Normalize every cached 2D result (previews, thumbnails and PNG/npz
        # exports all read from this cache → display and export stay in sync).
        # 归一化全部缓存 2D 结果（预览、缩略图与 PNG/npz 导出都读该缓存 →
        # 屏幕与导出始终一致）。
        for item in batch_results:
            intensity = item.get("intensity")
            if intensity is None:
                continue
            norm, applied = _normalize_max_2d(intensity)
            item["intensity"] = norm
            if not applied:
                normalize_warnings.append(str(item.get("filename", item.get("stem", ""))))

    if not batch_results:
        detail = "; ".join(preview_errors[:5]) if preview_errors else "unknown errors"
        return {"status": "error", "message": f"No fiber integration results were produced: {detail}"}

    serialized = []
    for r in batch_results:
        serialized.append({
            "stem": r.get("stem", ""),
            "filename": r.get("filename", ""),
            "intensity_shape": r.get("shape", []),
        })

    with tempfile.NamedTemporaryFile(delete=False, suffix=".npz") as tmp:
        cache_path = tmp.name
    cache_payload: dict[str, Any] = {"count": len(batch_results)}
    for idx, item in enumerate(batch_results):
        cache_payload[f"stem_{idx}"] = str(item.get("stem", ""))
        cache_payload[f"filename_{idx}"] = str(item.get("filename", ""))
        cache_payload[f"intensity_{idx}"] = item.get("intensity")
        cache_payload[f"axis_ip_{idx}"] = item.get("axis_ip")
        cache_payload[f"axis_oop_{idx}"] = item.get("axis_oop")
    np.savez_compressed(cache_path, **cache_payload)

    first = batch_results[0]
    await send_progress(1.0, "Complete")
    response = {
        "status": "ok",
        "intensity": _serialize_image_data(first.get("intensity")) if first.get("intensity") is not None else [],
        "axisIp": first.get("axis_ip").tolist() if first.get("axis_ip") is not None else [],
        "axisOop": first.get("axis_oop").tolist() if first.get("axis_oop") is not None else [],
        "unitIp": params.get("unit_ip", "qip_nm^-1"),
        "unitOop": params.get("unit_oop", "qoop_nm^-1"),
        "results_count": len(batch_results),
        "results_summary": serialized,
        "batchCachePath": cache_path,
    }
    if normalize_max:
        response["normalized"] = True
        response["normalize_warnings"] = normalize_warnings
    return response


async def handle_viewer_config(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Viewer configuration handler. 查看器配置处理函数。"""
    action = payload.get("action")

    # ── resolve_geometry_center: resolve pyFAI/Fit2D beam centre in pixels ──
    if action == "resolve_geometry_center":
        geo = payload.get("geometry", {}) or {}
        try:
            if geo.get("poniPath") or geo.get("poni_path"):
                _ai, center_x, center_y = await _run_blocking(
                    IntegratorFactory.from_poni_path,
                    geo.get("poniPath") or geo.get("poni_path"),
                )
            else:
                _ai, center_x, center_y = await _run_blocking(
                    IntegratorFactory.from_manual_params,
                    float(geo.get("pixel1", 172.0)),
                    float(geo.get("distance", 200.0)),
                    float(geo.get("wavelength", 1.5418)),
                    float(geo.get("centerX", 512.0)),
                    float(geo.get("centerY", 512.0)),
                )
            # center_x/y already align with data storage order (verified against
            # pyFAI calc_pos_zyx); no orientation transform needed.
            # center_x/y 已与数据存储顺序对齐（经 pyFAI calc_pos_zyx 验证），无需 orientation 转换。
            return {"status": "ok", "centerX": center_x, "centerY": center_y}
        except Exception as exc:
            return {"status": "error", "message": f"Failed to resolve geometry center: {exc}"}

    # ── azimuth_mask: render the selected radial-range (qmin–qmax) ring overlay ─
    # Computes a per-pixel radial map via pyFAI (q / 2θ / r in the user's unit),
    # centered on the beam center, and fills the [rad_min, rad_max] band as a
    # semi-transparent gray ring — exactly the pixels integrate_azimuth uses.
    # Optional azimuthal [az_min, az_max] crop narrows the ring to a sector.
    # Result is returned as a binary PNG via the __binary_png__ contract.
    # 通过 pyFAI 计算逐像素径向图（q / 2θ / r，按用户单位），以光束中心为圆心，
    # 将 [rad_min, rad_max] 带填充为半透明灰色圆环 —— 即 integrate_azimuth 实际
    # 积分的像素。可选方位角 [az_min, az_max] 裁剪将圆环收窄为扇区。
    # 结果经 __binary_png__ 二进制帧返回。
    if action == "azimuth_mask":
        await send_progress(0.0, "Computing overlay...")

        def _compute_azimuth_mask(pl: dict[str, Any]) -> dict[str, Any]:
            geo = pl.get("geometry", {}) or {}
            if geo.get("poniPath") or geo.get("poni_path"):
                ai, _cx, _cy = IntegratorFactory.from_poni_path(
                    geo.get("poniPath") or geo.get("poni_path")
                )
            elif geo.get("manual"):
                m = geo["manual"]
                ai, _cx, _cy = IntegratorFactory.from_manual_params(
                    m.get("pixel_size_um", 172.0), m.get("dist_mm", 200.0),
                    m.get("wavelength_A", 1.5418), m.get("center_x_px", 512.0),
                    m.get("center_y_px", 512.0), m.get("rot1_deg", 0.0),
                    m.get("rot2_deg", 0.0), m.get("rot3_deg", 0.0),
                )
            else:
                # Mirror resolve_geometry_center's manual path so a PONI-less
                # geometry (pixel1/pixel2/distance/wavelength/centerX/Y) works.
                # 镜像 resolve_geometry_center 的手动路径，使无 PONI 文件的几何可用。
                ai, _cx, _cy = IntegratorFactory.from_manual_params(
                    float(geo.get("pixel1", geo.get("pixel_size_um", 172.0))),
                    float(geo.get("distance", geo.get("dist_mm", 200.0))),
                    float(geo.get("wavelength", geo.get("wavelength_A", 1.5418))),
                    float(geo.get("centerX", geo.get("center_x_px", 512.0))),
                    float(geo.get("centerY", geo.get("center_y_px", 512.0))),
                )

            # Determine image shape (rows, cols) / 确定图像形状 (行, 列)
            shape = pl.get("shape")
            if shape and isinstance(shape, (list, tuple)) and len(shape) >= 2:
                rows, cols = int(shape[0]), int(shape[1])
            else:
                fpath = pl.get("filePath", "")
                if not fpath:
                    raise ValueError("azimuth_mask requires either 'shape' or 'filePath'")
                info = ImageLoader.probe(fpath)
                rows = int(info["height"])
                cols = int(info["width"])
            img_shape = (rows, cols)

            # Radial range (qmin–qmax) in the user's unit → the gray ring band.
            # 径向范围（qmin–qmax，按用户单位）→ 灰色圆环带。
            rad_unit = pl.get("radial_unit")
            rad_min = pl.get("radial_min")
            rad_max = pl.get("radial_max")
            print(
                f"[azimuth_mask] shape={img_shape} rad_unit={rad_unit!r} "
                f"rad_min={rad_min!r} rad_max={rad_max!r} "
                f"beamCenter=({ai.poni2/ai.pixel2:.1f},{ai.poni1/ai.pixel1:.1f}) "
                f"poniPath={geo.get('poniPath') or geo.get('poni_path')}",
                flush=True,
            )

            if (
                isinstance(rad_unit, str) and rad_unit
                and rad_min is not None and rad_max is not None
                and float(rad_min) < float(rad_max)
            ):
                r = _orient_to_data(ai.array_from_unit(img_shape, typ="center", unit=rad_unit), ai)
                mask = (r >= float(rad_min)) & (r <= float(rad_max))
                print(f"[azimuth_mask] mask pixels: {int(mask.sum())}/{mask.size}", flush=True)
            else:
                # No (valid) radial range → no ring to draw.
                # 无（有效）径向范围 → 无圆环可绘制。
                mask = np.zeros(img_shape, dtype=bool)

            # Optional azimuthal crop narrows the ring to a sector.
            # 可选方位角裁剪将圆环收窄为扇区。
            az_min = pl.get("azimuth_min")
            az_max = pl.get("azimuth_max")
            if az_min is not None and az_max is not None:
                a_lo, a_hi = float(az_min), float(az_max)
                if not (a_lo <= -180.0 and a_hi >= 180.0):
                    chi = _orient_to_data(ai.array_from_unit(img_shape, typ="center", unit="chi_deg"), ai)
                    center = 0.5 * (a_lo + a_hi)
                    half = 0.5 * (a_hi - a_lo)
                    d = (chi - center + 180.0) % 360.0 - 180.0
                    mask = mask & (np.abs(d) <= half)

            png = ImageRenderer.render_mask_png(mask)
            return {
                "__binary_png__": png, "width": cols, "height": rows,
                "mime": "image/png", "status": "ok",
                "metadata": {
                    "radial_unit": rad_unit, "radial_min": rad_min, "radial_max": rad_max,
                    "shape": [rows, cols],
                },
            }

        try:
            result = await _run_blocking(_compute_azimuth_mask, payload)
            await send_progress(1.0, "Done")
            return result
        except Exception as exc:
            traceback.print_exc()
            return {"status": "error", "message": f"Failed to compute azimuth mask: {exc}"}

    # ── pixel_info: read (q, 2θ, chi, intensity) at a clicked pixel ──────
    # Loads the frame, builds the same pyFAI integrator as azimuth_mask, and
    # returns the radial/azimuthal coordinates + intensity for one pixel.
    # 返回单个像素的 (q, 2θ, chi, 强度)，几何与 azimuth_mask 同源。
    if action == "pixel_info":
        await send_progress(0.0, "Reading pixel info...")

        def _compute_pixel_info(pl: dict[str, Any]) -> dict[str, Any]:
            geo = pl.get("geometry", {}) or {}
            if geo.get("poniPath") or geo.get("poni_path"):
                ai, _cx, _cy = IntegratorFactory.from_poni_path(
                    geo.get("poniPath") or geo.get("poni_path")
                )
            elif geo.get("manual"):
                m = geo["manual"]
                ai, _cx, _cy = IntegratorFactory.from_manual_params(
                    m.get("pixel_size_um", 172.0), m.get("dist_mm", 200.0),
                    m.get("wavelength_A", 1.5418), m.get("center_x_px", 512.0),
                    m.get("center_y_px", 512.0), m.get("rot1_deg", 0.0),
                    m.get("rot2_deg", 0.0), m.get("rot3_deg", 0.0),
                )
            else:
                ai, _cx, _cy = IntegratorFactory.from_manual_params(
                    float(geo.get("pixel1", geo.get("pixel_size_um", 172.0))),
                    float(geo.get("distance", geo.get("dist_mm", 200.0))),
                    float(geo.get("wavelength", geo.get("wavelength_A", 1.5418))),
                    float(geo.get("centerX", geo.get("center_x_px", 512.0))),
                    float(geo.get("centerY", geo.get("center_y_px", 512.0))),
                )

            fpath = pl.get("filePath", "")
            if not fpath:
                raise ValueError("pixel_info requires 'filePath'")
            frame_index = max(0, int(pl.get("frame", 0) or 0))
            dataset_path = pl.get("dataset")
            h5_channel = pl.get("channel")

            ext = os.path.splitext(fpath)[1].lower()
            if ext in {".h5", ".hdf5"}:
                if not dataset_path:
                    datasets = H5Handler.find_datasets(fpath)
                    entries = _serialize_h5_datasets(datasets)
                    dataset_path = H5Handler.pick_default_dataset(
                        [item["path"] for item in entries]
                    )
                    if not dataset_path:
                        raise ValueError("No image dataset found")
                data, _dead = H5Handler.load_frame(fpath, dataset_path, frame_index, h5_channel)
            else:
                data, _dead, _meta = ImageLoader.load(fpath, dataset_path, h5_channel)
            if data is None:
                raise ValueError("Failed to load frame")

            rows, cols = int(data.shape[0]), int(data.shape[1])
            # pixelX = column, pixelY = row (ImagePreview's image:click convention).
            # pixelX = 列, pixelY = 行（ImagePreview 的 image:click 约定）。
            col = int(pl.get("pixelX", -1))
            row = int(pl.get("pixelY", -1))
            if not (0 <= row < rows and 0 <= col < cols):
                raise ValueError(
                    f"Pixel ({col},{row}) out of bounds for shape ({rows},{cols})"
                )

            shape = (rows, cols)
            # Rotate geometry arrays into data/display space so q[row, col]
            # matches data[row, col] intensity and the pixel the user clicked.
            # 将几何数组旋转到数据/显示空间，使 q[row,col] 与 data[row,col] 强度及用户点击的像素一致。
            q = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="q_A^-1"), ai)
            two_theta = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="2th_deg"), ai)
            chi = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="chi_deg"), ai)
            intensity = float(data[row, col])
            bcx = ai.poni2 / ai.pixel2
            bcy = ai.poni1 / ai.pixel1

            result = {
                "status": "ok",
                "pixelX": col,
                "pixelY": row,
                "row": row,
                "col": col,
                "q": float(q[row, col]),
                "twoTheta": float(two_theta[row, col]),
                "chi": float(chi[row, col]),
                "intensity": intensity,
                "unit": "q_A^-1",
                "shape": [rows, cols],
                "beamCenterX": float(bcx),
                "beamCenterY": float(bcy),
            }
            print(
                f"[pixel_info] ({col},{row}) q={result['q']:.4f} 2th={result['twoTheta']:.4f} "
                f"chi={result['chi']:.4f} I={intensity} | beamCenter=({bcx:.1f},{bcy:.1f}) "
                f"dist={((col-bcx)**2+(row-bcy)**2)**0.5:.1f}px",
                flush=True,
            )
            return result

        try:
            result = await _run_blocking(_compute_pixel_info, payload)
            await send_progress(1.0, "Done")
            return result
        except Exception as exc:
            traceback.print_exc()
            return {"status": "error", "message": f"Failed to read pixel info: {exc}"}

    # ── line_profile: extract mean intensity along a user-drawn line ────
    # pyFAI has no native "integrate along an arbitrary line segment" API
    # (all its integrators are centered on the beam center). We sample the
    # 2D array directly with scipy.ndimage.map_coordinates; if a PONI/manual
    # geometry is supplied we additionally project q / 2θ / χ onto the line
    # via ai.array_from_unit (same source as pixel_info).
    # pyFAI 没有"沿任意线段积分"的原生 API（所有积分都以光束中心为圆心）。
    # 这里直接用 scipy.ndimage.map_coordinates 采样 2D 数组；若提供 PONI/手动
    # 几何，再用 ai.array_from_unit（与 pixel_info 同源）把 q/2θ/χ 投影到线上。
    if action == "line_profile":
        await send_progress(0.0, "Computing line profile...")

        def _compute_line_profile(pl: dict[str, Any]) -> dict[str, Any]:
            # --- geometry / file / frame parsing (mirrors pixel_info) ---
            geo = pl.get("geometry", {}) or {}
            ai = None
            try:
                if geo.get("poniPath") or geo.get("poni_path"):
                    ai, _cx, _cy = IntegratorFactory.from_poni_path(
                        geo.get("poniPath") or geo.get("poni_path")
                    )
                elif geo.get("manual"):
                    m = geo["manual"]
                    ai, _cx, _cy = IntegratorFactory.from_manual_params(
                        m.get("pixel_size_um", 172.0), m.get("dist_mm", 200.0),
                        m.get("wavelength_A", 1.5418), m.get("center_x_px", 512.0),
                        m.get("center_y_px", 512.0), m.get("rot1_deg", 0.0),
                        m.get("rot2_deg", 0.0), m.get("rot3_deg", 0.0),
                    )
                else:
                    # Fall back to manual params from flat geometry fields.
                    # 从扁平几何字段回退到手动参数。
                    has_any = any(
                        geo.get(k) is not None
                        for k in ("pixel1", "pixel2", "distance", "wavelength",
                                  "centerX", "centerY")
                    )
                    if has_any:
                        ai, _cx, _cy = IntegratorFactory.from_manual_params(
                            float(geo.get("pixel1", geo.get("pixel_size_um", 172.0))),
                            float(geo.get("distance", geo.get("dist_mm", 200.0))),
                            float(geo.get("wavelength", geo.get("wavelength_A", 1.5418))),
                            float(geo.get("centerX", geo.get("center_x_px", 512.0))),
                            float(geo.get("centerY", geo.get("center_y_px", 512.0))),
                        )
            except Exception as exc:  # noqa: BLE001 — geometry is optional
                print(f"[line_profile] geometry unavailable, pixel-only mode: {exc}", flush=True)
                ai = None

            fpath = pl.get("filePath", "")
            if not fpath:
                raise ValueError("line_profile requires 'filePath'")
            frame_index = max(0, int(pl.get("frame", 0) or 0))
            dataset_path = pl.get("dataset")
            h5_channel = pl.get("channel")

            ext = os.path.splitext(fpath)[1].lower()
            if ext in {".h5", ".hdf5"}:
                if not dataset_path:
                    datasets = H5Handler.find_datasets(fpath)
                    entries = _serialize_h5_datasets(datasets)
                    dataset_path = H5Handler.pick_default_dataset(
                        [item["path"] for item in entries]
                    )
                    if not dataset_path:
                        raise ValueError("No image dataset found")
                data, _dead = H5Handler.load_frame(fpath, dataset_path, frame_index, h5_channel)
            else:
                data, _dead, _meta = ImageLoader.load(fpath, dataset_path, h5_channel)
            if data is None:
                raise ValueError("Failed to load frame")

            rows, cols = int(data.shape[0]), int(data.shape[1])
            # pixelX = column, pixelY = row (same convention as pixel_info).
            col0 = int(pl.get("col0", pl.get("pixelX0", -1)))
            row0 = int(pl.get("row0", pl.get("pixelY0", -1)))
            col1 = int(pl.get("col1", pl.get("pixelX1", -1)))
            row1 = int(pl.get("row1", pl.get("pixelY1", -1)))
            for v, name in ((row0, "row0"), (col0, "col0"), (row1, "row1"), (col1, "col1")):
                if v < 0:
                    raise ValueError(f"line_profile: missing or invalid '{name}'")
            # Clamp endpoints into bounds (drawing can slightly overshoot).
            row0 = max(0, min(rows - 1, row0))
            row1 = max(0, min(rows - 1, row1))
            col0 = max(0, min(cols - 1, col0))
            col1 = max(0, min(cols - 1, col1))

            width = max(1, int(pl.get("width", 1) or 1))
            aggregate = str(pl.get("aggregate", "mean") or "mean").lower()
            n_samples_user = int(pl.get("n_samples", 0) or 0)

            # --- sample the line in pixel space (core in _sample_line_profile) ---
            sampled = _sample_line_profile(
                data, row0, col0, row1, col1,
                width=width, aggregate=aggregate, n_samples=n_samples_user,
            )
            intensity = sampled["intensity"]
            # Max-intensity normalization (optional, OFF by default): scale this
            # profile by its own maximum so the max becomes 100. A profile with
            # a missing/non-finite/non-positive maximum is reported, not mangled.
            # 最大强度归一化（可选，默认关闭）：按自身最大值缩放使最大值为 100。
            # 最大值缺失/非有限/≤0 的剖面原样返回并提示，不做破坏性修改。
            normalize_max = bool(pl.get("normalizeMax", False))
            normalize_applied = True
            if normalize_max:
                intensity, normalize_applied = _normalize_max_1d(intensity)
            distance_px = sampled["distance_px"]
            rows_grid = sampled["grid_rows"]
            cols_grid = sampled["grid_cols"]
            length_px = sampled["length_px"]
            n_samples = sampled["n_samples"]

            # --- optional geometry-based x-axis (q / 2θ / χ) ---
            q = two_theta = chi = None
            beam_center = None
            has_geometry = False
            if ai is not None:
                try:
                    shape = (rows, cols)
                    q_arr = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="q_A^-1"), ai)
                    twoth_arr = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="2th_deg"), ai)
                    chi_arr = _orient_to_data(ai.array_from_unit(shape, typ="center", unit="chi_deg"), ai)
                    bcx = float(ai.poni2 / ai.pixel2)
                    bcy = float(ai.poni1 / ai.pixel1)
                    beam_center = {"x": bcx, "y": bcy}
                    has_geometry = True
                    # Project each physics map onto the same sampling grid and
                    # aggregate identically to intensity (mean over width).
                    for arr, agg_name in (
                        (q_arr, "q"), (twoth_arr, "two_theta"), (chi_arr, "chi"),
                    ):
                        blk = map_coordinates(
                            arr, [rows_grid, cols_grid], order=1, mode="nearest"
                        )
                        vals = blk.sum(axis=0) if aggregate == "sum" else blk.mean(axis=0)
                        if agg_name == "q":
                            q = vals
                        elif agg_name == "two_theta":
                            two_theta = vals
                        else:
                            chi = vals
                except Exception as exc:  # noqa: BLE001
                    print(f"[line_profile] geometry projection failed: {exc}", flush=True)
                    has_geometry = False

            result = {
                "status": "ok",
                "distance_px": distance_px.tolist(),
                "intensity": np.asarray(intensity, dtype=float).tolist(),
                "q": q.tolist() if q is not None else None,
                "two_theta": two_theta.tolist() if two_theta is not None else None,
                "chi": chi.tolist() if chi is not None else None,
                "length_px": length_px,
                "n_samples": int(n_samples),
                "width": width,
                "aggregate": aggregate,
                "endpoints": {"row0": row0, "col0": col0, "row1": row1, "col1": col1},
                "has_geometry": has_geometry,
                "beamCenterX": beam_center["x"] if beam_center else None,
                "beamCenterY": beam_center["y"] if beam_center else None,
                "unit": "q_A^-1",
                "shape": [rows, cols],
            }
            if normalize_max:
                result["normalized"] = True
                result["normalize_applied"] = normalize_applied
            print(
                f"[line_profile] ({row0},{col0})->({row1},{col1}) L={length_px:.1f}px "
                f"n={n_samples} w={width} agg={aggregate} geo={has_geometry} "
                f"norm={'on/applied' if normalize_max and normalize_applied else ('on/skipped' if normalize_max else 'off')}",
                flush=True,
            )
            return result

        try:
            result = await _run_blocking(_compute_line_profile, payload)
            await send_progress(1.0, "Done")
            return result
        except Exception as exc:
            traceback.print_exc()
            return {"status": "error", "message": f"Failed to compute line profile: {exc}"}

    # ── png_export: render a single frame with custom settings ──────────
    if action == "png_export":
        await send_progress(0.0, "Rendering PNG export...")
        fpath = payload.get("filePath", "")
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        frame_index = max(0, int(payload.get("frame", 0) or 0))
        dataset_path = payload.get("dataset")
        h5_channel = payload.get("channel")
        output_path = validated_output_path_optional(
            payload.get("output_path") or payload.get("outputPath"), field="output_path"
        )
        user_settings = payload.get("settings", {})
        dpi = int(user_settings.get("dpi", 100))

        ext = os.path.splitext(fpath)[1].lower()
        if ext in {".h5", ".hdf5"}:
            if not dataset_path:
                datasets = await _run_blocking(H5Handler.find_datasets, fpath)
                entries = _serialize_h5_datasets(datasets)
                dataset_path = H5Handler.pick_default_dataset([item["path"] for item in entries])
                if not dataset_path:
                    return {"status": "error", "message": "No image dataset found"}
            data, _dead = await _run_blocking(
                H5Handler.load_frame, fpath, dataset_path, frame_index, h5_channel,
            )
        else:
            data, _dead, _meta = await _run_blocking(
                ImageLoader.load, fpath, dataset_path, h5_channel,
            )
        if data is None:
            return {"status": "error", "message": "Failed to load frame"}

        render_settings = {
            "cmap": user_settings.get("colormap") or user_settings.get("cmap", "viridis"),
            "use_log": bool(user_settings.get("use_log", False)),
            "clim": tuple(user_settings.get("clim", (0.0, 1.0))),
            "show_colorbar": bool(user_settings.get("show_colorbar", False)),
        }
        if render_settings["show_colorbar"]:
            png_bytes = await _run_blocking(
                ImageRenderer.render_png_mpl, data,
                render_settings["cmap"], render_settings["use_log"],
                render_settings["clim"], dpi,
            )
        else:
            png_bytes = await _run_blocking(ImageRenderer.render_png, data, render_settings)
            if dpi != 100:
                from PIL import Image as _PILImage
                import io as _io

                def _rescale_png(raw: bytes, target_dpi: int) -> bytes:
                    img = _PILImage.open(_io.BytesIO(raw))
                    s = target_dpi / 100
                    img = img.resize(
                        (int(img.width * s), int(img.height * s)),
                        _PILImage.Resampling.NEAREST,
                    )
                    buf = _io.BytesIO()
                    img.save(buf, format="PNG", optimize=True)
                    return buf.getvalue()

                png_bytes = await _run_blocking(_rescale_png, png_bytes, dpi)

        if output_path:
            output_file = Path(str(output_path))

            def _write_png_bytes(target: Path, raw_bytes: bytes) -> str:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw_bytes)
                return str(target)

            saved_path = await _run_blocking(_write_png_bytes, output_file, png_bytes)
            await send_progress(1.0, "Complete")
            return {"status": "ok", "savedPath": saved_path}

        b64 = base64.b64encode(png_bytes).decode()
        await send_progress(1.0, "Complete")
        return {"status": "ok", "pngB64": b64}

    # ── preview: fast 256×256 thumbnail for instant display / 快速256×256预览 ──
    if action == "preview":
        await send_progress(0.0, "Generating preview…")
        fpath = payload.get("filePath", payload.get("files", [None])[0])
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        ext = os.path.splitext(fpath)[1].lower()
        dataset_path = payload.get("dataset") or payload.get("h5_dataset_path")
        h5_channel = payload.get("channel") if payload.get("channel") is not None else payload.get("h5_channel")
        frame_index = max(0, int(payload.get("frame", payload.get("frame_index", 0)) or 0))

        # Load single frame / 加载单帧
        if ext in {".h5", ".hdf5"}:
            if not dataset_path:
                datasets = await _run_blocking(H5Handler.find_datasets, fpath)
                entries = _serialize_h5_datasets(datasets)
                dataset_path = H5Handler.pick_default_dataset([item["path"] for item in entries])
                if not dataset_path:
                    return {"status": "error", "message": "No image dataset found"}
            data, _dead = await _run_blocking(
                H5Handler.load_frame, fpath, dataset_path, frame_index, h5_channel,
            )
        else:
            result = await _run_blocking(ImageLoader.load, fpath)
            data, _dead, _meta = result

        if data is None:
            return {"status": "error", "message": "Failed to load frame"}

        # Fast downscale via slicing / 快速降采样（numpy切片，极快）
        h, w = data.shape
        scale = max(1, max(h, w) // 256)
        if scale > 1:
            preview_data = data[::scale, ::scale]
        else:
            preview_data = data

        # Render with thumbnail sync settings when provided / 提供同步设置时按其渲染缩略图
        raw_thumb_settings = payload.get("thumb_render_settings")
        _auto_clim = (0.0, float(np.nanmax(preview_data)) if np.any(np.isfinite(preview_data)) else 1.0)
        if isinstance(raw_thumb_settings, dict) and raw_thumb_settings.get("cmap"):
            raw_clim = raw_thumb_settings.get("clim")
            # clim may be None/[None,None] from JSON — fall back to auto
            if raw_clim is not None and isinstance(raw_clim, (list, tuple)):
                clim_vals = tuple(raw_clim)
                if all(isinstance(v, (int, float)) and np.isfinite(v) for v in clim_vals) and len(clim_vals) >= 2:
                    safe_clim = clim_vals[:2]
                else:
                    safe_clim = _auto_clim
            else:
                safe_clim = _auto_clim
            settings = {
                "cmap": raw_thumb_settings.get("cmap", "viridis"),
                "use_log": bool(raw_thumb_settings.get("use_log", False)),
                "clim": safe_clim,
            }
        else:
            settings = {
                "cmap": "viridis",
                "use_log": False,
                "clim": _auto_clim,
            }
        rgb = ImageRenderer._apply_colormap_lut(preview_data, settings)
        from PIL import Image as _PILImg
        import io as _io
        img = _PILImg.fromarray(rgb)
        img.thumbnail((256, 256), _PILImg.Resampling.NEAREST)
        buf = _io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        preview_png_bytes = buf.getvalue()

        await send_progress(1.0, "Complete")
        import base64 as _b64
        preview_b64 = _b64.b64encode(preview_png_bytes).decode("ascii")
        return {
            "status": "ok",
            "previewB64": preview_b64,
            "mime": "image/png",
            "width": int(w),
            "height": int(h),
            "frame": frame_index,
            "origHeight": int(h),
            "origWidth": int(w),
        }

    # ── fiber_result_preview: cached GIWAXS 2D result preview / 缓存GIWAXS结果预览 ──
    if action == "fiber_result_preview":
        await send_progress(0.0, "Loading GIWAXS result preview...")
        cache_path = payload.get("batchCachePath") or payload.get("batch_cache_path") or ""
        if not cache_path:
            return {"status": "error", "message": "No batchCachePath provided"}

        result_index = max(0, int(payload.get("resultIndex", payload.get("result_index", 0)) or 0))
        thumbnail_only = bool(payload.get("thumbnailOnly", payload.get("thumbnail_only", False)))
        try:
            batch_results = await _run_blocking(_load_fiber_batch_cache, cache_path)
        except Exception as exc:
            return {"status": "error", "message": f"Failed to load GIWAXS batch cache: {exc}"}

        if result_index >= len(batch_results):
            return {"status": "error", "message": f"Invalid result index: {result_index}"}

        item = batch_results[result_index]
        intensity = item["intensity"]
        stats = ImageRenderer.compute_stats(intensity)
        gmin_lin, gmax_lin = ImageRenderer.global_range([intensity], use_log=False)
        gmin_log, gmax_log = ImageRenderer.global_range([intensity], use_log=True)
        contrast = {
            "autoMin": float(gmin_lin),
            "autoMax": float(gmax_lin),
            "logMin": float(gmin_log),
            "logMax": float(gmax_log),
        }
        render_settings = _build_render_settings(payload, contrast)
        display_b64 = await _run_blocking(ImageRenderer.render_thumbnail, intensity, render_settings, (768, 768))
        preview_b64 = await _run_blocking(ImageRenderer.render_thumbnail, intensity, render_settings, (160, 160))
        await send_progress(1.0, "Complete")
        result_payload = {
            "status": "ok",
            "metadata": {
                "width": int(intensity.shape[1]),
                "height": int(intensity.shape[0]),
                "filename": item.get("filename", ""),
                "stem": item.get("stem", ""),
            },
            "stats": stats,
            "contrast": contrast,
            "displayB64": display_b64,
            "previewB64": preview_b64,
            "axisIp": item["axis_ip"].tolist(),
            "axisOop": item["axis_oop"].tolist(),
            "imageData": _serialize_image_data(intensity),
            "filename": item.get("filename", ""),
            "stem": item.get("stem", ""),
        }
        if thumbnail_only:
            # 缩略图模式不需要发送完整的 intensity 数据以节省带宽
            result_payload.pop("imageData", None)
            return result_payload
        return result_payload

    # ── fiber_result_mpl_preview: matplotlib-rendered preview with axes / 带坐标轴的出版质量预览 ──
    # Renders the cached 2D result via render_png_mpl so the user sees exactly
    # what the exported PNG will look like (axes, colorbar, no-data fill).
    # 通过 render_png_mpl 渲染缓存结果，所见即所得（与导出 PNG 一致）。
    if action == "fiber_result_mpl_preview":
        await send_progress(0.0, "Rendering annotated preview...")
        cache_path = payload.get("batchCachePath") or payload.get("batch_cache_path") or ""
        if not cache_path:
            return {"status": "error", "message": "No batchCachePath provided"}

        result_index = max(0, int(payload.get("resultIndex", payload.get("result_index", 0)) or 0))
        try:
            batch_results = await _run_blocking(_load_fiber_batch_cache, cache_path)
        except Exception as exc:
            return {"status": "error", "message": f"Failed to load GIWAXS batch cache: {exc}"}

        if result_index >= len(batch_results):
            return {"status": "error", "message": f"Invalid result index: {result_index}"}

        item = batch_results[result_index]
        intensity = item["intensity"]
        axis_ip = item["axis_ip"]
        axis_oop = item["axis_oop"]
        unit_ip = str(payload.get("unitIp", "qip_nm^-1"))
        unit_oop = str(payload.get("unitOop", "qoop_nm^-1"))

        opts = payload.get("pngOptions", {}) or payload.get("png_options", {}) or {}
        cmap_name = str(opts.get("cmap", opts.get("colormap", "viridis")))
        use_log = bool(opts.get("useLog", opts.get("use_log", False)))
        show_labels = bool(opts.get("showLabels", opts.get("show_labels", True)))
        font_size = int(opts.get("fontSize", opts.get("font_size", 12)))
        no_data_bg = str(opts.get("noDataBg", opts.get("no_data_bg", "white")))
        dpi = int(opts.get("dpi", 150))
        # Publication-style extras / 出版风格附加项
        show_colorbar = bool(opts.get("showColorbar", opts.get("show_colorbar", True)))
        show_title = bool(opts.get("showTitle", opts.get("show_title", False)))
        border_width = float(opts.get("borderWidth", opts.get("border_width", 1.0)) or 0)
        edge_color = str(opts.get("edgeColor", opts.get("edge_color", "black")))
        title_str = opts.get("title") if show_title else None
        # Custom axis titles + font / 自定义轴标题与字体
        x_label = opts.get("xLabel") if opts.get("xLabel") is not None else None
        y_label = opts.get("yLabel") if opts.get("yLabel") is not None else None
        font_family = opts.get("fontFamily") or None
        show_axis_title = bool(opts.get("showAxisTitle", True))
        show_ticks = bool(opts.get("showTicks", True))
        # Bold + axis flip / 加粗与轴反转
        title_bold = bool(opts.get("titleBold", False))
        axis_title_bold = bool(opts.get("axisTitleBold", False))
        tick_bold = bool(opts.get("tickBold", False))
        flip_x = bool(opts.get("flipX", True))
        flip_y = bool(opts.get("flipY", True))
        # Log floor + tick step (problem 2 & 5) / 对数阈值与刻度间隔
        _lf = opts.get("logFloor")
        log_floor = float(_lf) if _lf is not None else None
        _xts = opts.get("xTickStep")
        x_tick_step = float(_xts) if _xts is not None else None
        _yts = opts.get("yTickStep")
        y_tick_step = float(_yts) if _yts is not None else None

        # Resolve clim: forwarded value wins, else auto from data / 解析对比度
        clim_raw = opts.get("clim")
        if clim_raw and len(clim_raw) == 2 and clim_raw[0] is not None and clim_raw[1] is not None:
            clim_tuple = (float(clim_raw[0]), float(clim_raw[1]))
        else:
            stats_ = ImageRenderer.compute_stats(intensity)
            if use_log:
                clim_tuple = (max(float(stats_["min"]), 1e-6),
                              float(stats_["adjustedMax"] or stats_["max"]) or 1.0)
            else:
                clim_tuple = (float(stats_["min"]),
                              float(stats_["adjustedMax"] or stats_["max"]) or 1.0)

        png_bytes = await _run_blocking(
            lambda: ImageRenderer.render_png_mpl(
                intensity,
                cmap_name=cmap_name,
                use_log=use_log,
                clim=clim_tuple,
                dpi=dpi,
                axis_ip=axis_ip,
                axis_oop=axis_oop,
                unit_ip=unit_ip,
                unit_oop=unit_oop,
                show_labels=show_labels,
                font_size=font_size,
                title=title_str,
                no_data_bg=no_data_bg,
                show_colorbar=show_colorbar,
                border_width=border_width,
                edge_color=edge_color,
                x_label=x_label,
                y_label=y_label,
                font_family=font_family,
                show_axis_title=show_axis_title,
                show_ticks=show_ticks,
                title_bold=title_bold,
                axis_title_bold=axis_title_bold,
                tick_bold=tick_bold,
                flip_x=flip_x,
                flip_y=flip_y,
                log_floor=log_floor,
                x_tick_step=x_tick_step,
                y_tick_step=y_tick_step,
            )
        )
        mpl_b64 = base64.b64encode(png_bytes).decode()
        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "mplPreviewB64": mpl_b64,
            "showLabels": show_labels,
        }

    # ── fiber_exported_preview: load exported result from disk / 从磁盘加载导出结果 ──
    if action == "fiber_exported_preview":
        await send_progress(0.0, "Loading exported GIWAXS result...")
        fpath = payload.get("filePath") or payload.get("file_path") or ""
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        try:
            ext = os.path.splitext(fpath)[1].lower()
            if ext in (".npy",):
                data_dict = await _run_blocking(
                    lambda: np.load(fpath, allow_pickle=True).item()
                )
                intensity = np.asarray(data_dict.get("intensity", []), dtype=np.float32)
                axis_ip = np.asarray(data_dict.get("qip", data_dict.get("axis_ip", [])), dtype=np.float64)
                axis_oop = np.asarray(data_dict.get("qoop", data_dict.get("axis_oop", [])), dtype=np.float64)
            elif ext in (".h5", ".hdf5"):
                import h5py
                def _load_h5(p: str) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
                    with h5py.File(p, "r") as fh:
                        grp = fh.get("results", fh)
                        # find first dataset group or root datasets
                        keys = list(grp.keys())
                        if "intensity" in keys:
                            I = grp["intensity"][()]
                            qip = grp.get("axis_ip", grp.get("qip", np.array([])))[()]
                            qoop = grp.get("axis_oop", grp.get("qoop", np.array([])))[()]
                        elif keys:
                            sub = grp[keys[0]]
                            I = sub.get("intensity", np.array([]))[()]
                            qip = sub.get("axis_ip", sub.get("qip", np.array([])))[()]
                            qoop = sub.get("axis_oop", sub.get("qoop", np.array([])))[()]
                        else:
                            I = np.array([])
                            qip = np.array([])
                            qoop = np.array([])
                    return I, qip, qoop
                intensity, axis_ip, axis_oop = await _run_blocking(_load_h5, fpath)
            else:
                # TIFF/EDF: load as raw image, no calibrated axes
                raw_data, _dead, _meta = await _run_blocking(ImageLoader.load, Path(fpath))
                if raw_data is None:
                    return {"status": "error", "message": f"Failed to load {fpath}"}
                intensity = raw_data.astype(np.float32)
                axis_ip = np.arange(intensity.shape[1], dtype=np.float64)
                axis_oop = np.arange(intensity.shape[0], dtype=np.float64)
        except Exception as exc:
            return {"status": "error", "message": f"Failed to load preview: {exc}"}

        if intensity.size == 0:
            return {"status": "error", "message": "No intensity data found"}

        stats = ImageRenderer.compute_stats(intensity)
        gmin_lin, gmax_lin = ImageRenderer.global_range([intensity], use_log=False)
        gmin_log, gmax_log = ImageRenderer.global_range([intensity], use_log=True)
        contrast = {
            "autoMin": float(gmin_lin), "autoMax": float(gmax_lin),
            "logMin": float(gmin_log), "logMax": float(gmax_log),
        }
        render_settings = _build_render_settings(payload, contrast)
        display_b64 = await _run_blocking(ImageRenderer.render_thumbnail, intensity, render_settings, (768, 768))
        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "displayB64": display_b64,
            "imageData": _serialize_image_data(intensity),
            "axisIp": axis_ip.tolist(),
            "axisOop": axis_oop.tolist(),
            "contrast": contrast,
            "stats": stats,
        }

    # ── probe: metadata only, no pixel data / 仅元数据，无像素数据 ──
    if action == "probe":
        await send_progress(0.0, "Inspecting file…")
        fpath = payload.get("filePath", payload.get("files", [None])[0])
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        ext = os.path.splitext(fpath)[1].lower()
        metadata: dict[str, Any] = {"fileType": ext.lstrip(".")}

        if ext in {".h5", ".hdf5"}:
            await send_progress(0.5, "Scanning HDF5 structure…")
            datasets = await _run_blocking(H5Handler.find_datasets, fpath)
            dataset_entries = _serialize_h5_datasets(datasets)
            dataset_path = H5Handler.pick_default_dataset([item["path"] for item in dataset_entries])

            metadata["h5Datasets"] = dataset_entries
            metadata["nChannels"] = 0
            if dataset_path and dataset_entries:
                selected = next((item for item in dataset_entries if item["path"] == dataset_path), dataset_entries[0])
                metadata["totalFrames"] = int(selected.get("nFrames", 1))
                metadata["nChannels"] = int(selected.get("nChannels", 0))
                metadata["selectedDataset"] = dataset_path
            else:
                metadata["totalFrames"] = 1
        else:
            try:
                probe_meta = await _run_blocking(ImageLoader.probe, fpath)
                metadata["totalFrames"] = int(probe_meta.get("n_frames", 1) or 1)
                if probe_meta.get("height") is not None and probe_meta.get("width") is not None:
                    metadata["height"] = int(probe_meta["height"])
                    metadata["width"] = int(probe_meta["width"])
                metadata["nChannels"] = 0
            except Exception:
                metadata["totalFrames"] = 1
                metadata["nChannels"] = 0

        await send_progress(1.0, "Complete")
        return {"status": "ok", "metadata": metadata}

    # ── load_all: thumbnails + stats for every frame ────────────────────
    if action == "load_all":
        await send_progress(0.0, "Loading all frames...")
        fpath = payload.get("filePath", "")
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        dataset_path = payload.get("dataset")
        h5_channel = payload.get("channel")
        ext = os.path.splitext(fpath)[1].lower()

        metadata: dict[str, Any] = {"fileType": ext.lstrip(".")}

        if ext in {".h5", ".hdf5"}:
            await send_progress(0.15, "Inspecting HDF5 datasets...")
            datasets = await _run_blocking(H5Handler.find_datasets, fpath)
            dataset_entries = _serialize_h5_datasets(datasets)
            dataset_path = dataset_path or H5Handler.pick_default_dataset(
                [item["path"] for item in dataset_entries]
            )
            if not dataset_path:
                return {"status": "error", "message": "No image dataset found"}

            await send_progress(0.3, "Reading all frames...")
            frames = await _run_blocking(H5Handler.load_all_frames, fpath, dataset_path, h5_channel)
            if not frames:
                return {"status": "error", "message": "No frames available"}

            selected_info = next((item for item in dataset_entries if item["path"] == dataset_path), None)
            metadata.update({
                "totalFrames": int(selected_info.get("nFrames", len(frames)) if selected_info else len(frames)),
                "h5Datasets": dataset_entries,
                "nChannels": int(selected_info.get("nChannels", 0) if selected_info else 0),
                "selectedDataset": dataset_path,
            })
            if h5_channel is not None:
                metadata["selectedChannel"] = h5_channel

            all_data = [frm[0] for frm in frames if frm[0] is not None]
        else:
            await send_progress(0.3, "Reading all frames...")
            frame_list = await _run_blocking(ImageLoader.load_all_frames, fpath)
            valid = [f for f in frame_list if f[0] is not None]
            if not valid:
                return {"status": "error", "message": "Failed to load image data"}

            metadata.update({
                "totalFrames": int(valid[0][2].get("n_frames", len(valid)) or len(valid)),
                "nChannels": 0,
            })
            all_data = [f[0] for f in valid]

        if not all_data:
            return {"status": "error", "message": "No image data available"}

        h, w = all_data[0].shape
        metadata.update({"height": int(h), "width": int(w)})

        await send_progress(0.5, "Computing contrast & thumbnails...")
        if cancel_event.is_set():
            raise asyncio.CancelledError()

        gmin_lin, gmax_lin = ImageRenderer.global_range(all_data, use_log=False)
        gmin_log, gmax_log = ImageRenderer.global_range(all_data, use_log=True)

        thumb_settings = {
            "cmap": "viridis",
            "use_log": False,
            "clim": (gmin_lin, gmax_lin),
        }

        n = len(all_data)
        thumbnails: list[dict[str, Any]] = []
        for idx in range(n):
            if cancel_event.is_set():
                raise asyncio.CancelledError()

            frm_data = all_data[idx]
            stats = ImageRenderer.compute_stats(frm_data)
            b64 = ImageRenderer.render_thumbnail(frm_data, thumb_settings)

            header: dict[str, Any] = {
                "filename": os.path.basename(fpath),
                "frameIndex": idx,
            }
            if dataset_path:
                header["dataset"] = dataset_path
            if h5_channel is not None:
                header["channel"] = h5_channel

            thumbnails.append({"index": idx, "b64": b64, "header": header, "stats": stats})
            if idx % max(1, n // 10) == 0:
                await send_progress(0.5 + 0.5 * (idx / n), f"Thumbnail {idx + 1}/{n}")

        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "metadata": metadata,
            "contrast": {
                "autoMin": float(gmin_lin),
                "autoMax": float(gmax_lin),
                "logMin": float(gmin_log),
                "logMax": float(gmax_log),
            },
            "thumbnails": thumbnails,
        }

    # ── open_file: one-shot open with first frame + metadata + first thumbs ──
    if action == "open_file":
        await send_progress(0.0, "Opening file...")
        fpath = payload.get("filePath", payload.get("files", [None])[0])
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        ext = os.path.splitext(fpath)[1].lower()
        frame_index = max(0, int(payload.get("frame_index", 0) or 0))
        dataset_path = payload.get("dataset") or payload.get("h5_dataset_path")
        h5_channel = payload.get("channel") if payload.get("channel") is not None else payload.get("h5_channel")

        metadata: dict[str, Any] = {
            "fileType": ext.lstrip("."),
            "frameIndex": frame_index,
        }
        effective_frame_index = frame_index

        thumbnails: list[dict[str, Any]] = []
        next_start: int | None = None
        total_frames = 1

        if ext in {".h5", ".hdf5"}:
            await send_progress(0.15, "Scanning HDF5 datasets...")
            datasets = await _run_blocking(H5Handler.find_datasets, fpath)
            dataset_entries = _serialize_h5_datasets(datasets)
            dataset_path = dataset_path or H5Handler.pick_default_dataset([item["path"] for item in dataset_entries])
            if not dataset_path:
                return {"status": "error", "message": "No image dataset found"}

            selected_info = next((item for item in dataset_entries if item["path"] == dataset_path), None)
            total_frames = int(selected_info.get("nFrames", 1) if selected_info else 1)
            metadata.update({
                "totalFrames": total_frames,
                "h5Datasets": dataset_entries,
                "nChannels": int(selected_info.get("nChannels", 0) if selected_info else 0),
                "selectedDataset": dataset_path,
            })
            if h5_channel is not None:
                metadata["selectedChannel"] = h5_channel

            await send_progress(0.4, "Reading first frame...")
            data, _dead_mask = await _run_blocking(H5Handler.load_frame, fpath, dataset_path, frame_index, h5_channel)
            if total_frames > 1:
                next_start = 0
        else:
            await send_progress(0.4, "Reading image data...")
            probe_meta = await _run_blocking(ImageLoader.probe, fpath)
            total_frames = int(probe_meta.get("n_frames", 1) or 1)
            data, _dead_mask, load_meta = await _run_blocking(ImageLoader.load_frame, fpath, frame_index)
            if data is None:
                return {"status": "error", "message": "Failed to load image data"}
            metadata.update({
                "totalFrames": total_frames,
                "nChannels": 0,
            })
            if probe_meta.get("height") is not None and probe_meta.get("width") is not None:
                metadata["height"] = int(probe_meta["height"])
                metadata["width"] = int(probe_meta["width"])
            effective_frame_index = int(load_meta.get("frame_index", frame_index) or frame_index)
            metadata["frameIndex"] = effective_frame_index
            if total_frames > 1:
                next_start = 0

        if cancel_event.is_set():
            raise asyncio.CancelledError()

        if data is None:
            return {"status": "error", "message": "No image data available"}

        height, width = data.shape
        metadata.update({
            "frameIndex": effective_frame_index,
            "height": int(height),
            "width": int(width),
        })

        await send_progress(0.8, "Rendering image...")
        stats = ImageRenderer.compute_stats(data)
        gmin_lin, gmax_lin = ImageRenderer.global_range([data], use_log=False)
        gmin_log, gmax_log = ImageRenderer.global_range([data], use_log=True)
        contrast = {
            "autoMin": float(gmin_lin),
            "autoMax": float(gmax_lin),
            "logMin": float(gmin_log),
            "logMax": float(gmax_log),
        }
        render_settings = _build_render_settings(payload, contrast)
        data = _maybe_downsample(data, render_settings)
        png_bytes = ImageRenderer.render_png(data, render_settings)

        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "__binary_png__": png_bytes,
            "mime": "image/png",
            "width": int(data.shape[1]),
            "height": int(data.shape[0]),
            "frame": effective_frame_index,
            "metadata": metadata,
            "stats": stats,
            "contrast": contrast,
            "thumbnails": thumbnails,
            "nextStart": next_start,
            "chunkSize": THUMBNAIL_CHUNK_SIZE,
        }

    # ── load_thumbnails_chunk: page-based thumbnail loading ──────
    if action == "load_thumbnails_chunk":
        await send_progress(0.0, "Loading thumbnail chunk...")
        fpath = payload.get("filePath", "")
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        start = max(0, int(payload.get("start", 0) or 0))
        count = max(1, int(payload.get("count", THUMBNAIL_CHUNK_SIZE) or THUMBNAIL_CHUNK_SIZE))
        dataset_path = payload.get("dataset")
        h5_channel = payload.get("channel")
        ext = os.path.splitext(fpath)[1].lower()

        # Sync mode: use viewer render settings for thumbnails / 同步模式
        raw_thumb_settings = payload.get("thumb_render_settings")
        thumb_render: dict[str, Any] | None = None
        if isinstance(raw_thumb_settings, dict) and raw_thumb_settings.get("cmap"):
            thumb_render = {
                "cmap": raw_thumb_settings["cmap"],
                "use_log": bool(raw_thumb_settings.get("use_log", False)),
                "clim": tuple(raw_thumb_settings.get("clim", (0.0, 1.0))),
            }

        thumbnails: list[dict[str, Any]] = []
        total_frames = 1

        if ext in {".h5", ".hdf5"}:
            if not dataset_path:
                datasets = await _run_blocking(H5Handler.find_datasets, fpath)
                dataset_entries = _serialize_h5_datasets(datasets)
                dataset_path = H5Handler.pick_default_dataset([item["path"] for item in dataset_entries])
                if not dataset_path:
                    return {"status": "error", "message": "No image dataset found"}
            else:
                dataset_entries = _serialize_h5_datasets(await _run_blocking(H5Handler.find_datasets, fpath))

            selected_info = next((item for item in dataset_entries if item["path"] == dataset_path), None)
            total_frames = int(selected_info.get("nFrames", 1) if selected_info else 1)
            end = min(total_frames, start + count)

            for frame_index in range(start, end):
                if cancel_event.is_set():
                    raise asyncio.CancelledError()
                frame_data, _dead_mask = await _run_blocking(
                    H5Handler.load_frame, fpath, dataset_path, frame_index, h5_channel,
                )
                header = {"filename": os.path.basename(fpath), "frameIndex": frame_index, "dataset": dataset_path}
                if h5_channel is not None:
                    header["channel"] = h5_channel
                thumbnails.append(await _run_blocking(_render_thumbnail_item, frame_data, frame_index, header, thumb_render))
        else:
            if start > 0:
                probe_meta = await _run_blocking(ImageLoader.probe, fpath)
                total_frames = int(probe_meta.get("n_frames", 1) or 1)
                if start >= total_frames:
                    await send_progress(1.0, "Complete")
                    return {"status": "ok", "thumbnails": [], "totalFrames": total_frames, "nextStart": None}
            else:
                probe_meta = await _run_blocking(ImageLoader.probe, fpath)
                total_frames = int(probe_meta.get("n_frames", 1) or 1)

            end = min(total_frames, start + count)
            for frame_index in range(start, end):
                frame_data, _dead_mask, _meta = await _run_blocking(ImageLoader.load_frame, fpath, frame_index)
                if frame_data is None:
                    continue
                header = {"filename": os.path.basename(fpath), "frameIndex": frame_index}
                thumbnails.append(await _run_blocking(_render_thumbnail_item, frame_data, frame_index, header, thumb_render))

        next_start = start + len(thumbnails)
        if next_start >= total_frames:
            next_start = None

        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "thumbnails": thumbnails,
            "totalFrames": total_frames,
            "nextStart": next_start,
            "chunkSize": count,
        }

    # ── batch_png_export: export multiple files to PNG in one action ──
    if action == "batch_png_export":
        files_list = payload.get("files", [])
        if not files_list:
            return {"status": "error", "message": "No files provided"}

        user_settings = payload.get("settings", {})
        dpi = int(user_settings.get("dpi", 100))
        show_colorbar = bool(user_settings.get("show_colorbar", False))
        cmap_name = user_settings.get("colormap") or user_settings.get("cmap") or "viridis"
        use_log = bool(user_settings.get("use_log", False))
        raw_clim = user_settings.get("clim")

        if isinstance(raw_clim, (list, tuple)) and len(raw_clim) >= 2 and raw_clim[0] is not None:
            clim = (float(raw_clim[0]), float(raw_clim[1]))
        else:
            clim = None

        generated = 0
        errors: list[str] = []
        n = len(files_list)

        for i, entry in enumerate(files_list):
            if cancel_event.is_set():
                break

            in_path = entry.get("input", "") if isinstance(entry, dict) else str(entry)
            out_path = entry.get("output", "") if isinstance(entry, dict) else ""

            if not in_path or not out_path:
                continue

            await send_progress(i / n, f"Exporting {i + 1}/{n}...")

            try:
                ext = os.path.splitext(in_path)[1].lower()
                if ext in {".h5", ".hdf5"}:
                    datasets = await _run_blocking(H5Handler.find_datasets, in_path)
                    entries = _serialize_h5_datasets(datasets)
                    ds_path = H5Handler.pick_default_dataset([item["path"] for item in entries])
                    if not ds_path:
                        errors.append(os.path.basename(in_path))
                        continue
                    data, _dead = await _run_blocking(H5Handler.load_frame, in_path, ds_path, 0, None)
                else:
                    data, _dead, _meta = await _run_blocking(ImageLoader.load, in_path)

                if data is None:
                    errors.append(os.path.basename(in_path))
                    continue

                frame_clim = clim
                if frame_clim is None:
                    stats = ImageRenderer.compute_stats(data)
                    frame_clim = (float(stats["min"]), float(stats["adjustedMax"] or stats["max"]))

                if show_colorbar:
                    png_bytes = await _run_blocking(
                        ImageRenderer.render_png_mpl, data,
                        cmap_name, use_log, frame_clim, dpi,
                    )
                else:
                    from PIL import Image as _Img
                    render_settings = {
                        "cmap": cmap_name,
                        "use_log": use_log,
                        "clim": frame_clim,
                    }
                    rgb = ImageRenderer._apply_colormap_lut(data, render_settings)
                    img = _Img.fromarray(rgb)
                    if dpi != 100:
                        s = dpi / 100
                        img = img.resize(
                            (int(img.width * s), int(img.height * s)),
                            _Img.Resampling.NEAREST,
                        )
                    buf = io.BytesIO()
                    img.save(buf, format="PNG", optimize=True)
                    png_bytes = buf.getvalue()

                Path(out_path).parent.mkdir(parents=True, exist_ok=True)
                Path(out_path).write_bytes(png_bytes)
                generated += 1

            except Exception as exc:
                errors.append(f"{os.path.basename(in_path)}: {exc}")

        await send_progress(1.0, "Complete")
        return {"status": "ok", "generated": generated, "errors": errors}

    # ── scan_folder: list image files in a directory ──────────
    if action == "scan_folder":
        folder = payload.get("folder", "")
        if not folder:
            return {"status": "error", "message": "Missing folder path"}
        
        is_desktop = bool(payload.get("_is_desktop", False))
        
        if not is_desktop:
            session_tmp_dir = payload.get("_session_tmp_dir", "")
            if not session_tmp_dir:
                return {"status": "error", "message": "Session not initialized"}
            
            real_tmp_dir = os.path.realpath(session_tmp_dir)
            real_folder = os.path.realpath(folder)
            
            if not real_folder.startswith(real_tmp_dir + os.sep) and real_folder != real_tmp_dir:
                return {"status": "error", "message": "Access denied: can only scan uploaded files"}
        else:
            real_folder = os.path.realpath(folder)
        
        if not os.path.isdir(real_folder):
            return {"status": "error", "message": "Invalid folder path"}
        
        recursive = bool(payload.get("recursive", False))
        image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}
        files: list[str] = []
        if recursive:
            for root, _dirs, filenames in os.walk(real_folder):
                for fn in sorted(filenames):
                    if os.path.splitext(fn)[1].lower() in image_exts:
                        files.append(os.path.join(root, fn))
        else:
            for fn in sorted(os.listdir(real_folder)):
                full = os.path.join(real_folder, fn)
                if os.path.isfile(full) and os.path.splitext(fn)[1].lower() in image_exts:
                    files.append(full)
        return {"status": "ok", "files": files, "count": len(files)}

    # ── load / load_preview: single frame (fast path) ──
    if action in {"load", "load_preview"}:
        await send_progress(0.0, "Loading image...")
        fpath = payload.get("filePath", payload.get("files", [None])[0])
        if not fpath:
            return {"status": "error", "message": "No filePath provided"}

        include_image_data = _resolve_include_image_data(payload, default=True)
        ext = os.path.splitext(fpath)[1].lower()
        # Frontend sends 'frame', fall back to 'frame_index' / 前端发送 'frame'，回退到 'frame_index'
        frame_index = max(0, int(payload.get("frame", payload.get("frame_index", 0)) or 0))
        dataset_path = payload.get("dataset") or payload.get("h5_dataset_path")
        h5_channel = payload.get("channel") if payload.get("channel") is not None else payload.get("h5_channel")
        fname = os.path.basename(fpath)

        metadata: dict[str, Any] = {
            "fileType": ext.lstrip("."),
            "frameIndex": frame_index,
        }

        # Open failures must RAISE (→ task_error → 前端 toast)。A plain
        # {"status": "error"} return also becomes a task_error via the result
        # adapter, but raising keeps every caller on one loud, explained path —
        # a corrupt TIFF/H5 must never leave the canvas blank without a message.
        # 打不开必须抛异常（→ task_error → 前端 toast）。虽然结果适配层会把
        # status:'error' 转成错误帧，但统一走异常路径可保证每个调用方都得到
        # 带解释的报错——损坏的 TIFF/H5 绝不能无声地留下空白画布。
        if ext in {".h5", ".hdf5"}:
            if not dataset_path:
                await send_progress(0.2, "Scanning HDF5 datasets...")
                try:
                    datasets = await _run_blocking(H5Handler.find_datasets, fpath)
                except Exception as exc:  # noqa: BLE001 — re-raised with a user-facing message
                    raise IOError(
                        f"无法读取 H5 文件（文件损坏或不是 HDF5）：{fname} / "
                        f"Cannot read H5 file (corrupt or not HDF5): {fname}: {exc}"
                    ) from exc
                dataset_entries = _serialize_h5_datasets(datasets)
                dataset_path = H5Handler.pick_default_dataset([item["path"] for item in dataset_entries])
                if not dataset_path:
                    raise ValueError(
                        f"H5 文件中未找到图像数据集：{fname} / "
                        f"No image dataset found in H5 file: {fname}"
                    )
            else:
                dataset_entries = []

            await send_progress(0.5, "Reading frame…")
            try:
                data, _dead_mask = await _run_blocking(
                    H5Handler.load_frame, fpath, dataset_path, frame_index, h5_channel,
                )
            except Exception as exc:  # noqa: BLE001 — re-raised with a user-facing message
                raise IOError(
                    f"无法从 H5 文件读取图像数据：{fname} / "
                    f"Cannot read image data from H5 file: {fname}: {exc}"
                ) from exc

            if dataset_entries:
                selected_info = next((item for item in dataset_entries if item["path"] == dataset_path), None)
                metadata.update({
                    "totalFrames": int(selected_info.get("nFrames", 1) if selected_info else 1),
                    "h5Datasets": dataset_entries,
                    "nChannels": int(selected_info.get("nChannels", 0) if selected_info else 0),
                    "selectedDataset": dataset_path,
                })
            else:
                metadata["selectedDataset"] = dataset_path

            if h5_channel is not None:
                metadata["selectedChannel"] = h5_channel
        else:
            await send_progress(0.5, "Reading image data...")
            try:
                probe_meta = await _run_blocking(ImageLoader.probe, fpath)
                data, _dead_mask, meta = await _run_blocking(ImageLoader.load_frame, fpath, frame_index)
            except Exception as exc:  # noqa: BLE001 — re-raised with a user-facing message
                raise IOError(
                    f"无法打开图像文件（文件损坏或格式不受支持）：{fname} / "
                    f"Cannot open image file (corrupt or unsupported format): {fname}: {exc}"
                ) from exc
            if data is None or data.ndim < 2 or data.size == 0:
                raise IOError(
                    f"无法从文件解码出有效图像数据：{fname} / "
                    f"No valid image data could be decoded from file: {fname}"
                )
            metadata.update({
                "totalFrames": int(probe_meta.get("n_frames", 1) or 1),
                "nChannels": 0,
            })

        if cancel_event.is_set():
            raise asyncio.CancelledError()

        if data is None:
            raise IOError(
                f"未能加载到图像数据：{fname} / No image data available: {fname}"
            )

        height, width = data.shape
        metadata.update({
            "frameIndex": frame_index,
            "height": int(height),
            "width": int(width),
        })

        await send_progress(0.85, "Rendering image…")

        stats = ImageRenderer.compute_stats(data)
        gmin_lin, gmax_lin = ImageRenderer.global_range([data], use_log=False)
        gmin_log, gmax_log = ImageRenderer.global_range([data], use_log=True)
        contrast = {
            "autoMin": float(gmin_lin),
            "autoMax": float(gmax_lin),
            "logMin": float(gmin_log),
            "logMax": float(gmax_log),
        }

        render_settings = _build_render_settings(payload, contrast)
        data = _maybe_downsample(data, render_settings)
        png_bytes = ImageRenderer.render_png(data, render_settings)

        await send_progress(1.0, "Complete")
        result = {
            "status": "ok",
            "__binary_png__": png_bytes,
            "mime": "image/png",
            "width": int(data.shape[1]),
            "height": int(data.shape[0]),
            "frame": frame_index,
            "metadata": metadata,
            "stats": stats,
            "contrast": contrast,
        }
        if include_image_data:
            result["imageData"] = _serialize_image_data(data)
        return result

    # ── mask-maker: draw shape (delegates to silx.image.shapes) ─────────
    if action == "draw_shape":
        await send_progress(0.0, "Applying shape...")
        mask_bytes = base64.b64decode(payload["mask_data"])
        mask = np.frombuffer(mask_bytes, dtype=np.uint8).reshape(
            payload["height"], payload["width"]
        ).copy()

        mask = MaskBuilder.apply_shape(
            mask,
            shape_type=payload["shape_type"],
            params=payload["params"],
            level=payload.get("level", 1),
            do_mask=payload.get("do_mask", True),
        )
        return {
            "status": "ok",
            "mask_data": base64.b64encode(mask.tobytes()).decode(),
            "masked_pixels": int(np.count_nonzero(mask)),
        }

    # ── mask-maker: apply threshold ─────────────────────────────────────
    if action == "apply_threshold":
        await send_progress(0.0, "Applying threshold...")
        mask_bytes = base64.b64decode(payload["mask_data"])
        mask = np.frombuffer(mask_bytes, dtype=np.uint8).reshape(
            payload["height"], payload["width"]
        ).copy()

        file_path = payload["filePath"]
        frame = payload.get("frame", 0)
        ext = os.path.splitext(file_path)[1].lower()
        dataset_path = payload.get("dataset") or payload.get("h5_dataset_path")
        h5_channel = payload.get("channel") if payload.get("channel") is not None else payload.get("h5_channel")

        if ext in {".h5", ".hdf5"}:
            if not dataset_path:
                datasets = await _run_blocking(H5Handler.find_datasets, file_path)
                entries = _serialize_h5_datasets(datasets)
                dataset_path = H5Handler.pick_default_dataset([item["path"] for item in entries])
                if not dataset_path:
                    return {"status": "error", "message": "No image dataset found"}
            data, _dead = await _run_blocking(
                H5Handler.load_frame, file_path, dataset_path, frame, h5_channel,
            )
        else:
            data, _dead, _meta = await _run_blocking(ImageLoader.load_frame, file_path, frame)

        if data is None:
            return {"status": "error", "message": "Failed to load pixel data"}

        mask = MaskBuilder.apply_threshold(
            mask,
            data,
            mode=payload["mode"],
            threshold=payload.get("threshold"),
            threshold_min=payload.get("threshold_min"),
            threshold_max=payload.get("threshold_max"),
            level=payload.get("level", 1),
            do_mask=payload.get("do_mask", True),
        )
        return {
            "status": "ok",
            "mask_data": base64.b64encode(mask.tobytes()).decode(),
            "masked_pixels": int(np.count_nonzero(mask)),
        }

    # ── mask-maker: export mask ─────────────────────────────────────────
    if action == "export_mask":
        await send_progress(0.0, "Exporting mask...")
        mask_bytes = base64.b64decode(payload["mask_data"])
        mask = np.frombuffer(mask_bytes, dtype=np.uint8).reshape(
            payload["height"], payload["width"]
        )
        export_fmt = str(payload.get("format") or "edf")
        # WEB MODE (2026-11-04): no save dialog exists, so an empty save_path
        # lands in the session's temporary tree — the only tree /api/download
        # serves — and the path is echoed back via ``output_files``.
        # 浏览器模式（2026-11-04）：没有保存对话框，save_path 为空时写入会话
        # 临时目录（/api/download 唯一可回传的目录），并经 output_files 回传。
        save_path = validated_output_path_optional(
            payload.get("save_path") or payload.get("savePath") or "", field="save_path"
        )
        if not save_path:
            exports_dir = _session_exports_dir(payload)
            if exports_dir is None:
                return {"status": "error", "message": "Missing save_path"}
            ext = {"tif": "tif", "tiff": "tif", "hdf5": "h5", "h5": "h5", "nxs": "h5"}.get(
                export_fmt, export_fmt
            )
            save_path = str(exports_dir / f"mask_{time.strftime('%Y%m%d_%H%M%S')}.{ext}")
        Path(save_path).parent.mkdir(parents=True, exist_ok=True)
        result = MaskBuilder.export_mask(
            mask,
            export_fmt,
            save_path,
            header=payload.get("header"),
        )
        if isinstance(result, dict) and result.get("status") == "ok":
            result["output_files"] = [save_path]
        return result

    # ── mask-maker: load existing mask ──────────────────────────────────
    if action == "load_mask":
        await send_progress(0.0, "Loading mask...")
        mask_array = MaskBuilder.load_mask_file(payload["file_path"])
        mask_uint8 = mask_array.astype(np.uint8)
        return {
            "status": "ok",
            "mask_data": base64.b64encode(mask_uint8.tobytes()).decode(),
            "shape": list(mask_uint8.shape),
            "masked_pixels": int(np.count_nonzero(mask_uint8)),
        }

    # ── fiber_1d_roi: 1D GIWAXS integration from ROI / ROI区域1D GIWAXS积分 ──
    if action == "fiber_1d_roi":
        await send_progress(0.0, "Building FiberIntegrator for 1D ROI...")
        geo = payload.get("geometry", {})
        fiber_params = payload.get("fiberParams", {})
        file_path = payload.get("filePath", "")
        files_list = payload.get("files")  # optional batch / 可选批量
        ip_range = payload.get("ipRange")
        oop_range = payload.get("oopRange")
        npt_1d = int(payload.get("npt1d", 100))
        print(f"[fiber_1d_roi] ipRange={ip_range!r} oopRange={oop_range!r} filePath={file_path!r} files={files_list!r}", flush=True)

        # Resolve file list: single file or batch / 解析文件列表
        if isinstance(files_list, list) and len(files_list) > 0:
            target_files = files_list
        elif file_path:
            target_files = [file_path]
        else:
            return {"status": "error", "message": "No filePath or files provided"}

        if not ip_range or len(ip_range) != 2 or not oop_range or len(oop_range) != 2:
            return {"status": "error", "message": "Invalid ipRange or oopRange"}

        try:
            fi = await _run_blocking(
                FiberIntegratorService.build_integrator,
                poni_path=geo.get("poni_path") or geo.get("poniPath"),
                poni_bytes=geo.get("poni_bytes", "").encode() if geo.get("poni_bytes") else (geo.get("poniBytes", "").encode() if geo.get("poniBytes") else None),
                use_poni_rot3=geo.get("use_poni_rot3", geo.get("usePoniRot3", True)),
                override_rot3_rad=geo.get("override_rot3_rad", geo.get("overrideRot3Rad", 0.0)),
                manual_params=geo.get("manual"),
                rot_overrides=geo.get("rot_overrides"),
            )
        except Exception as exc:
            return {"status": "error", "message": f"Failed to build FiberIntegrator: {exc}"}

        if fi is None:
            return {"status": "error", "message": "Failed to build FiberIntegrator"}

        # Pre-compute shared params / 预计算共享参数
        incident_rad = math.radians(float(fiber_params.get("incidentAngleDeg", 0.0)))
        tilt_rad = math.radians(float(fiber_params.get("tiltAngleDeg", 0.0)))
        sample_orientation = int(fiber_params.get("sampleOrientation", 1))
        unit_ip = str(fiber_params.get("unitIp", "qip_nm^-1"))
        unit_oop = str(fiber_params.get("unitOop", "qoop_nm^-1"))
        mask_config = payload.get("maskConfig", {}) or {}
        custom_mask_path = mask_config.get("customMaskPath")
        abs_intensity = bool(payload.get("absoluteIntensity", False))
        pos_q_only = bool(payload.get("positiveQOnly", False))
        correct_sa = bool(payload.get("correctSolidAngle", True))
        # Max-intensity normalization (optional, OFF by default): each file's
        # OOP and IP profiles are scaled independently by their own maxima.
        # 最大强度归一化（可选，默认关闭）：每个文件的面外/面内剖面各自独立
        # 按自身最大值缩放到 0–100。
        normalize_max = bool(payload.get("normalizeMax", False))
        normalize_warnings: list[str] = []

        all_results: list[dict[str, Any]] = []
        n_files = len(target_files)

        for fi_idx, fpath_str in enumerate(target_files):
            if cancel_event.is_set():
                raise asyncio.CancelledError()

            fpath = Path(fpath_str)
            fname = fpath.name
            await send_progress(
                max(0.1, fi_idx / max(n_files, 1) * 0.8 + 0.1),
                f"[{fi_idx + 1}/{n_files}] {fname}",
            )

            try:
                raw_data, dead_mask, _meta = await _run_blocking(
                    ImageLoader.load, fpath,
                    payload.get("h5DatasetPath"), payload.get("h5Channel"),
                )
                if raw_data is None:
                    all_results.append({"filename": fname, "error": "Failed to load"})
                    continue

                custom_mask = None
                if custom_mask_path:
                    custom_mask = MaskBuilder.load_mask_file(str(custom_mask_path))
                final_mask = MaskBuilder.build(
                    raw_data,
                    mask_config.get("valueRangeMin", 0.0),
                    mask_config.get("valueRangeMax", 1e10),
                    dead_mask, custom_mask,
                )

                def _run_1d(data, mask, vertical: bool):
                    # vertical_integration=True → X = qoop (integrate over IP);
                    # vertical_integration=False → X = qip (integrate over OOP).
                    # 两个方向都算：用户通常同时需要面外和面内剖面。
                    return fi.integrate1d_grazing_incidence(
                        data=data,
                        npt_ip=npt_1d,
                        npt_oop=npt_1d,
                        unit_ip=unit_ip,
                        unit_oop=unit_oop,
                        ip_range=tuple(ip_range),
                        oop_range=tuple(oop_range),
                        vertical_integration=vertical,
                        sample_orientation=sample_orientation,
                        incident_angle=incident_rad,
                        tilt_angle=tilt_rad,
                        mask=mask.astype(np.uint8),
                        correctSolidAngle=correct_sa,
                    )

                def _post_1d(res1d):
                    """Extract + post-process one 1D profile / 提取并后处理一条1D剖面。"""
                    radial = res1d.radial if hasattr(res1d, "radial") else res1d[0]
                    intensity = res1d.intensity if hasattr(res1d, "intensity") else res1d[1]
                    sigma = res1d.sigma if hasattr(res1d, "sigma") else None
                    if abs_intensity:
                        intensity = np.abs(intensity)
                    if pos_q_only:
                        radial = np.abs(radial)
                        sort_idx = np.argsort(radial)
                        radial = radial[sort_idx]
                        intensity = intensity[sort_idx]
                        if sigma is not None:
                            sigma = sigma[sort_idx]
                    return (
                        radial.tolist(),
                        [float(v) if math.isfinite(v) else None for v in intensity.tolist()],
                        [float(v) if math.isfinite(v) else None for v in sigma.tolist()] if sigma is not None else None,
                    )

                # X = qoop (vertical) — the original behavior / 原有方向
                res_oop = await _run_blocking(_run_1d, raw_data, final_mask, True)
                r_oop, i_oop, s_oop = _post_1d(res_oop)
                # X = qip (horizontal) — in-plane profile / 面内剖面
                res_ip = await _run_blocking(_run_1d, raw_data, final_mask, False)
                r_ip, i_ip, s_ip = _post_1d(res_ip)

                if normalize_max:
                    i_oop, _applied_oop = _normalize_max_1d(i_oop)
                    i_ip, _applied_ip = _normalize_max_1d(i_ip)
                    if not (_applied_oop and _applied_ip):
                        normalize_warnings.append(fname)

                all_results.append({
                    "filename": fname,
                    # X = qoop / 面外剖面（兼容旧前端字段名）
                    "radial": r_oop,
                    "intensity": i_oop,
                    "sigma": s_oop,
                    # X = qip / 面内剖面（新增）
                    "radial_ip": r_ip,
                    "intensity_ip": i_ip,
                    "sigma_ip": s_ip,
                })
            except Exception as exc:
                all_results.append({"filename": fname, "error": str(exc)})

        await send_progress(1.0, f"1D ROI integration complete ({len(all_results)} files)")
        response: dict[str, Any] = {
            "status": "ok",
            "results": all_results,
            "unit": unit_oop,   # X axis of radial/intensity (vertical integration)
            "unit_ip": unit_ip,  # X axis of radial_ip/intensity_ip (horizontal integration)
            "ipRange": list(ip_range),
            "oopRange": list(oop_range),
        }
        if normalize_max:
            response["normalized"] = True
            response["normalize_warnings"] = normalize_warnings
        return response

    # ── default fallback: scan datasets ─────────────────────────────────
    await send_progress(0.0, "Inspecting files...")
    files = payload.get("files", [])
    datasets: dict[str, Any] = {}
    for i, fpath in enumerate(files):
        await send_progress((i + 1) / max(len(files), 1), f"Scanning {fpath}")
        ext = os.path.splitext(fpath)[1].lower()
        if ext == ".h5":
            try:
                ds_info = await _run_blocking(H5Handler.find_datasets, fpath)
                datasets[fpath] = ds_info
            except Exception:
                datasets[fpath] = {"error": "Failed to inspect"}
    await send_progress(1.0, "Complete")
    return {"status": "ok", "datasets": datasets}


async def handle_h5convert(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """H5 conversion handler. H5格式转换处理函数。"""
    import time as _time
    await send_progress(0.0, "Initializing conversion...")

    from services.h5convert import NAMING_MODES

    source_dir = payload.get("source_dir", "") or payload.get("sourceDir", "")
    output_dir = validated_output_path_optional(
        payload.get("output_dir", "") or payload.get("outputDir", ""), field="output_dir"
    )
    master_suffix = payload.get("master_suffix", "") or payload.get("refSuffix", "_master")
    table_format = payload.get("table_format", "csv") or payload.get("format", "csv")
    image_format = payload.get("image_format", "tiff") or payload.get("imageFormat", "tiff")
    naming_mode = payload.get("naming_mode", "") or payload.get("namingMode", "") or "parent_folder"
    if naming_mode not in NAMING_MODES:
        naming_mode = "parent_folder"
    flat_output = bool(payload.get("flat_output", False) or payload.get("flatOutput", False))

    converter = H5Converter(
        root_dir=source_dir,
        output_dir=output_dir,
        master_suffix=master_suffix,
        table_format=table_format,
        image_format=image_format,
        naming_mode=naming_mode,
        flat_output=flat_output,
    )

    dataset_config = payload.get("dataset_config", {}) or payload.get("datasets", {})
    datasets_list = payload.get("datasets", [])
    if isinstance(datasets_list, list):
        dataset_config = {item["path"]: item for item in datasets_list if isinstance(item, dict) and "path" in item}

    stop_event = threading.Event()

    def _on_stop():
        stop_event.set()
    cancel_event.add_done_callback(lambda _: _on_stop()) if hasattr(cancel_event, 'add_done_callback') else None

    t0 = _time.monotonic()
    loop = asyncio.get_event_loop()

    def _log(msg: str):
        pass

    def _progress(frac: float):
        asyncio.run_coroutine_threadsafe(
            send_progress(frac, f"Converting {int(frac * 100)}%..."), loop
        )

    def _run():
        converter.scan()
        converter.inspect_datasets()
        if dataset_config:
            # The UI sends its COMPLETE selection: anything unlisted was
            # deliberately unchecked (e.g. Nexus instrument flatfield / pixel
            # masks) and must not fall back to inspect()'s default
            # export=True (regression: unchecked flatfields were converted).
            # UI 发来的是完整选择：未列出的即被用户取消勾选（如 Nexus 仪器
            # 平场/像素掩码），不得回退到 inspect() 默认的 export=True
            # （回归缺陷：未勾选的平场图也被转换了）。
            converter.set_all_export(False)
        for ds_path, cfg in dataset_config.items():
            channels = cfg.get("channels") if isinstance(cfg, dict) else None
            export = cfg.get("export", True) if isinstance(cfg, dict) else True
            converter.set_dataset_config(ds_path, export=export, channels=channels)
        return converter.convert(log_fn=_log, progress_fn=_progress, stop_event=stop_event)

    stats = await _run_blocking(_run)
    elapsed = round(_time.monotonic() - t0, 2)
    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "total": stats.get("files_processed", 0),
        "success": stats.get("images_exported", 0) + stats.get("files_processed", 0),
        "failed": stats.get("errors", 0),
        "elapsed": elapsed,
        "stats": stats,
    }


async def handle_h5convert_scan(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """H5 scan handler: scan directory and inspect datasets. H5扫描处理函数。"""
    import h5py as _h5py

    from services.h5convert import is_master_file, scan_h5_files

    await send_progress(0.0, "Scanning directory...")
    source_dir = payload.get("source_dir", "") or payload.get("sourceDir", "")
    master_suffix = payload.get("master_suffix", "") or payload.get("refSuffix", "_master")
    recursive = bool(payload.get("recursive", True))

    if not source_dir or not os.path.isdir(source_dir):
        return {"status": "error", "message": "Invalid source directory."}

    all_h5 = scan_h5_files(source_dir, recursive=recursive)
    if not all_h5:
        return {
            "status": "error",
            "message": "No H5 files found (supported: .h5, .nxs, .hdf5).",
        }

    sfx = master_suffix.strip() or "_master"
    masters = [f for f in all_h5 if is_master_file(os.path.basename(f), sfx)]
    suffix_matched = bool(masters)
    if not masters:
        masters = [all_h5[0]]

    ref_file = masters[0]
    # Honest target count: the converter converts suffix-matched files when any
    # match, else ALL found files (fallback) — report that, not the fallback
    # reference count.
    # 如实报告目标数：转换器有后缀匹配文件时转换匹配者，否则回退转换全部
    # 扫描到的文件——报告真实数量，而不是回退后的参考文件数。
    convert_files = masters if suffix_matched else all_h5
    target_count = len(convert_files)

    await send_progress(0.5, "Inspecting datasets...")

    datasets = []
    try:
        with _h5py.File(ref_file, "r") as f:
            def _visit(name: str, obj: Any) -> None:
                if not isinstance(obj, _h5py.Dataset):
                    return
                shape = obj.shape
                nd = len(shape)
                datasets.append({
                    "path": name,
                    "shape": str(shape),
                    "dtype": str(obj.dtype),
                    "ndim": nd,
                    "kind": _dataset_kind(shape),
                })
            f.visititems(_visit)
    except Exception as exc:
        return {"status": "error", "message": f"Failed to inspect H5: {exc}"}

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "datasets": datasets,
        "totalH5": len(all_h5),
        "targetH5": target_count,
        "suffixMatched": suffix_matched,
        "refFile": os.path.basename(ref_file),
    }


async def handle_h5_extract(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """H5 extraction handler. H5提取处理函数。"""
    import time as _time
    await send_progress(0.0, "Starting extraction...")

    source_dir = payload.get("source_dir", "") or payload.get("sourceDir", "")
    output_dir = validated_output_path_optional(
        payload.get("output_dir", "") or payload.get("targetDir", "") or payload.get("outputDir", ""),
        field="output_dir",
    )
    suffix_filter = payload.get("suffix_filter", "") or payload.get("suffix", "")
    prepend_folder = payload.get("prepend_folder", True) or payload.get("prependFolder", True)
    prefix = payload.get("prefix", "")
    conflict_policy = payload.get("conflict_policy", "rename") or payload.get("conflictPolicy", "rename")

    extractor = H5Extractor(
        source_dir=source_dir,
        target_dir=output_dir,
        suffix_filter=suffix_filter,
        prepend_folder=bool(prepend_folder),
        prefix=prefix,
        conflict_policy=conflict_policy,
    )

    stop_event = threading.Event()

    t0 = _time.monotonic()
    loop = asyncio.get_event_loop()

    def _log(msg: str):
        pass

    def _progress(frac: float):
        asyncio.run_coroutine_threadsafe(
            send_progress(frac, f"Extracting {int(frac * 100)}%..."), loop
        )

    def _run():
        return extractor.extract(log_fn=_log, progress_fn=_progress, stop_event=stop_event)

    stats = await _run_blocking(_run)
    elapsed = round(_time.monotonic() - t0, 2)
    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "total": stats.get("total_files", 0),
        "success": stats.get("success_count", 0),
        "failed": stats.get("errors", 0),
        "elapsed": elapsed,
        "stats": stats,
    }


async def handle_h5_list_files(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Scan directory for H5 files and return file list with metadata.
    扫描目录中的 H5 文件并返回带有元数据的文件列表。"""
    await send_progress(0.0, "扫描 H5 文件...")

    from services.h5convert import matches_suffix_filter, scan_h5_files

    source_dir = payload.get("source_dir", "") or payload.get("sourceDir", "")
    suffix_filter = (payload.get("suffix_filter", "") or payload.get("suffix", "")).strip()
    recursive = bool(payload.get("recursive", True))

    if not source_dir or not os.path.isdir(source_dir):
        return {"status": "error", "message": "无效的源目录。"}

    all_h5 = scan_h5_files(source_dir, recursive=recursive)

    # Apply suffix filter / 应用后缀过滤
    filtered = [f for f in all_h5 if matches_suffix_filter(os.path.basename(f), suffix_filter)]

    # Build file info list / 构建文件信息列表
    files_info: list[dict[str, Any]] = []
    for fpath in sorted(filtered):
        try:
            stat = os.stat(fpath)
            files_info.append({
                "path": fpath,
                "name": os.path.basename(fpath),
                "size": stat.st_size,
                "parentDir": os.path.basename(os.path.dirname(fpath)),
            })
        except OSError:
            continue

    await send_progress(1.0, "完成")
    return {
        "status": "ok",
        "files": files_info,
        "total": len(files_info),
    }


def _cif_parse_error_hint(err_msg: str) -> str:
    """Generate a helpful hint for common CIF parse errors.
    为常见 CIF 解析错误生成有帮助的提示信息。"""
    err_lower = err_msg.lower()

    if "no structure" in err_lower:
        return ("提示：CIF 文件中未找到可解析的晶体结构。请确认文件包含 _atom_site_* 数据。\n"
                "Hint: No crystal structure found in CIF. Make sure the file contains _atom_site_* data.")
    if "occupancy" in err_lower:
        return ("提示：CIF 中存在无序原子位点（occupancy 异常），可尝试手动修正占有率值。\n"
                "Hint: Disordered atomic sites detected. Try fixing occupancy values manually.")
    if "custom" in err_lower:
        return ("提示：CIF 使用了 'Custom' 空间群名称，请替换为标准 H-M 符号（如 P2₁/c）。\n"
                "Hint: 'Custom' space group name is not supported. Use a standard H-M symbol.")
    if "space group" in err_lower or "symmetry" in err_lower:
        return ("提示：CIF 的空间群信息可能不标准，请检查 _symmetry_space_group_name_H-M 字段。\n"
                "Hint: The space group information may be non-standard. Check _symmetry_space_group_name_H-M.")
    if "parse" in err_lower or "syntax" in err_lower or "unexpected" in err_lower:
        return ("提示：CIF 文件格式可能有误，请检查是否包含非标准关键字或缺少必要字段。\n"
                "Hint: The CIF file format may be invalid. Check for non-standard keys or missing required fields.")
    if "not enough" in err_lower or "incomplete" in err_lower:
        return ("提示：CIF 文件信息不完整，缺少必要的晶体学数据（如晶胞参数或原子坐标）。\n"
                "Hint: The CIF file is incomplete. Lattice parameters or atomic coordinates may be missing.")

    return ("提示：请确认 CIF 文件是标准晶体结构文件（含晶胞参数和原子坐标），可从 CSD/ICSD/COD 等数据库获取。\n"
            "Hint: Ensure the CIF file is a standard crystal structure file with lattice parameters and atomic coordinates. "
            "Valid sources: CSD, ICSD, COD databases.")


async def handle_calibrant_generate(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Calibrant generator handler. 标样生成器处理函数。

    Converts a CIF crystal structure file to a PyFAI .d calibrant file
    using pymatgen's XRD calculator.
    使用 pymatgen 的 XRD 计算器将 CIF 晶体结构文件转换为 PyFAI .d 标样文件。
    """
    await send_progress(0.0, "Reading CIF file...")

    file_path: str = payload.get("filePath", "")
    intensity_threshold: float = payload.get("intensityThreshold", 1.0)
    wavelength: str = "CuKa"

    if not file_path:
        return {"status": "error", "message": "No CIF file path provided."}

    try:
        with open(file_path, "r", encoding="utf-8") as fh:
            cif_content = fh.read()
    except Exception as exc:
        return {"status": "error", "message": f"Failed to read CIF file: {exc}"}

    try:
        from pymatgen.core import Structure
        from pymatgen.analysis.diffraction.xrd import XRDCalculator
    except ImportError:
        return {"status": "error", "message": "pymatgen is not installed. Please install it: pip install pymatgen"}

    # Try parsing; retry strategies for known CIF issues:
    # 1. Empty file → early check with clear message
    # 2. 'Custom' spacegroup → strip that line and retry
    # 3. occupancy sum > 1 (no structures) → increase occupancy_tolerance and retry
    # 尝试解析；针对已知 CIF 问题的重试策略：
    # 1. 空文件 → 提前检查并给出明确提示
    # 2. 'Custom' 空间群 → 去掉该行后重试
    # 3. 占有率总和 > 1（no structures）→ 提高 occupancy_tolerance 后重试
    if not cif_content.strip():
        return {"status": "error", "message":
                "CIF 文件为空，请提供有效的晶体结构 CIF 文件。\n"
                "The CIF file is empty. Please provide a valid CIF file with crystal structure data."}

    structure = None
    parse_error = None
    retried_occupancy = False
    retried_custom = False

    for attempt in range(3):
        try:
            kwargs = {"fmt": "cif"}
            if attempt >= 1:
                # Retry with higher occupancy tolerance for disordered structures
                # 针对无序结构提高占有率容差
                kwargs["occupancy_tolerance"] = 3.0
            structure = await _run_blocking(Structure.from_str, cif_content, **kwargs)
            break
        except Exception as exc:
            parse_error = str(exc)
            err_msg = str(exc)

            if "Custom" in err_msg and not retried_custom:
                retried_custom = True
                # Strip lines containing 'Custom' and retry
                # 去掉包含 'Custom' 的行后重试
                lines = cif_content.splitlines()
                filtered = [line for line in lines
                            if not (line.strip().startswith("_symmetry_space_group_name_H-M")
                                    and "Custom" in line)]
                cif_content = "\n".join(filtered)
                continue

            if ("Invalid CIF file with no structures" in err_msg
                    or "occupancies" in err_msg.lower()
                    or "occupancy" in err_msg.lower()):
                if not retried_occupancy:
                    retried_occupancy = True
                    # Retry with higher occupancy_tolerance
                    # 用提高后的 occupancy_tolerance 重试
                    continue
                else:
                    return {"status": "error", "message":
                            "CIF 文件中存在占有率超限的无序原子（occupancy sum > 1），"
                            "已尝试提高容差仍无法解析。请检查 CIF 文件中 _atom_site_occupancy 数据，"
                            "或将无序组分拆分为独立结构。\n"
                            "The CIF file contains disordered atoms with occupancy sum > 1. "
                            "Please check the _atom_site_occupancy values in your CIF file "
                            "or split disordered sites into separate structures."}

            # All other errors → return with a helpful hint
            hint = _cif_parse_error_hint(err_msg)
            return {"status": "error", "message": f"CIF parse error: {parse_error}\n{hint}"}

    if structure is None:
        hint = _cif_parse_error_hint(parse_error or "")
        return {"status": "error", "message": f"CIF parse error: {parse_error}\n{hint}"}

    await send_progress(0.3, "Calculating XRD pattern...")

    try:
        calculator = await _run_blocking(lambda: XRDCalculator(wavelength="CuKa"))
        pattern = await _run_blocking(calculator.get_pattern, structure)
    except Exception as exc:
        return {"status": "error", "message": f"XRD calculation failed: {exc}"}

    await send_progress(0.6, "Filtering peaks...")

    # pattern.x = 2θ, pattern.y = intensity
    # pattern.x = 2θ, pattern.y = 强度
    two_theta = pattern.x
    intensities = pattern.y

    if len(intensities) == 0:
        return {"status": "error", "message": "No diffraction peaks found."}

    max_intensity = float(np.max(intensities))
    if max_intensity <= 0:
        return {"status": "error", "message": "All intensities are zero."}

    # Convert to relative intensity and filter
    # 转换为相对强度并过滤
    rel_intensities = (intensities / max_intensity) * 100.0
    threshold = float(intensity_threshold)

    # Build hkl list from pattern.hkls (pymatgen 2023+ API, works in 2026.x)
    # 从 pattern.hkls 构建 hkl 列表（pymatgen 2023+ API，在 2026.x 可用）
    hkls_raw = None
    try:
        hkls_raw = pattern.hkls
        hkl_list = []
        for entry in hkls_raw:
            if entry and len(entry) > 0:
                first = entry[0]
                if isinstance(first, dict) and "hkl" in first:
                    hkl_raw = first["hkl"]
                    # pymatgen returns 4-index (h k i l) for hexagonal, 3-index (h k l) otherwise
                    # 4-index Miller-Bravais: i = -(h+k), drop it for pyFAI .d format
                    h = int(hkl_raw[0])
                    k = int(hkl_raw[1])
                    l = int(hkl_raw[3]) if len(hkl_raw) >= 4 else int(hkl_raw[2])
                    hkl_list.append((str(h), str(k), str(l)))
                else:
                    hkl_list.append(("", "", ""))
            else:
                hkl_list.append(("", "", ""))
    except Exception:
        hkl_list = [("", "", "")] * len(two_theta)

    # Build all detected peaks (unfiltered for chart) and filtered peaks (for table/.d file)
    # 构建全部峰（未过滤，用于图表）和过滤后峰（用于表格/.d文件）
    all_peaks = []
    filtered_peaks = []
    for i in range(len(two_theta)):
        rel_i = float(rel_intensities[i])
        tt = float(two_theta[i])
        wavelength_A = calculator.wavelength
        d_spacing = wavelength_A / (2.0 * np.sin(np.radians(tt / 2.0)))
        h, k, l = hkl_list[i] if i < len(hkl_list) else ("", "", "")
        hkl_str = f"({h} {k} {l})" if h != "" or k != "" or l != "" else "—"
        mult = 0
        if hkls_raw is not None and i < len(hkls_raw) and hkls_raw[i] and len(hkls_raw[i]) > 0:
            mult = hkls_raw[i][0].get("multiplicity", 0)
        peak = {
            "dSpacing": round(d_spacing, 6),
            "intensity": round(rel_i, 1),
            "twoTheta": round(tt, 4),
            "hkl": hkl_str,
            "multiplicity": mult,
        }
        all_peaks.append(peak)
        if rel_i >= threshold:
            filtered_peaks.append(peak)

    # Sort filtered peaks by d-spacing descending (PyFAI .d file convention)
    # 过滤后按 d 值降序排列（PyFAI .d 文件惯例）
    filtered_peaks.sort(key=lambda p: p["dSpacing"], reverse=True)

    if not filtered_peaks:
        return {"status": "error", "message": "No peaks retained above threshold. Please lower the threshold."}

    # Extract crystal info
    # 提取晶体信息
    formula = structure.composition.reduced_formula
    lattice = structure.lattice
    lattice_params = {
        "a": round(lattice.a, 4),
        "b": round(lattice.b, 4),
        "c": round(lattice.c, 4),
        "alpha": round(lattice.alpha, 2),
        "beta": round(lattice.beta, 2),
        "gamma": round(lattice.gamma, 2),
    }

    await send_progress(0.8, "Generating .d file...")

    # Build .d file content with proper format
    # 构建 .d 文件内容（标准格式）
    cell_str = f"a={lattice.a:.4f} b={lattice.b:.4f} c={lattice.c:.4f} alpha={lattice.alpha:.2f} beta={lattice.beta:.2f} gamma={lattice.gamma:.2f}"
    d_lines = [
        f"# Calibrant: {formula} ({formula})",
        f"# Cell: {cell_str}",
        "# Ref:",
        "",
        "# d_spacing  # (h k l)  mult  intensity",
    ]
    for p in filtered_peaks:
        d_lines.append(f"  {p['dSpacing']:.8f}  # {p['hkl']:>8s}  {p['multiplicity']:>4d}  {p['intensity']:.1f}")
    d_file_content = "\n".join(d_lines) + "\n"

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "formula": formula,
        "latticeParams": lattice_params,
        "peaks": filtered_peaks,
        "allPeaks": all_peaks,
        "dFileContent": d_file_content,
        "peaksCount": len(filtered_peaks),
        "wavelength": wavelength,
        "twoTheta": [float(x) for x in two_theta],
        "intensity": [float(y) for y in intensities],
    }


async def handle_png_generate(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """PNG generation handler. PNG生成处理函数。"""
    await send_progress(0.0, "Initializing PNG generation...")
    gen = PNGGenerator(
        source_folder=payload.get("source_dir", ""),
        output_folder=payload.get("output_dir", ""),
        template=payload.get("template"),
        recursive=payload.get("recursive", True),
    )

    def _run():
        return gen.generate()

    stats = await _run_blocking(_run)
    await send_progress(1.0, "Complete")
    return {"status": "ok", "stats": stats}


# Crystal system → space group number ranges / 晶系 → 空间群编号范围
CRYSTAL_SYSTEM_RANGES: dict[str, tuple[int, int]] = {
    "triclinic": (1, 2),
    "monoclinic": (3, 15),
    "orthorhombic": (16, 74),
    "tetragonal": (75, 142),
    "rhombohedral": (143, 167),
    "hexagonal": (168, 194),
    "cubic": (195, 230),
}

# Lattice type restrictions by crystal system / 各晶系允许的点阵类型
LATTICE_TYPES_BY_SYSTEM: dict[str, list[str]] = {
    "triclinic": ["P"],
    "monoclinic": ["P", "B", "A", "C", "I", "F"],
    "orthorhombic": ["P", "C", "A", "B", "I", "F"],
    "tetragonal": ["P", "I"],
    "rhombohedral": ["P", "R"],
    "hexagonal": ["P", "R"],
    "cubic": ["P", "I", "F"],
}

def get_cell_params(lattice: str) -> list[str]:
    required = {
        "cubic": ["a"],
        "tetragonal": ["a", "c"],
        "hexagonal": ["a", "c"],
        "rhombohedral": ["a", "alpha"],
        "orthorhombic": ["a", "b", "c"],
        "monoclinic": ["a", "b", "c", "beta"],
        "triclinic": ["a", "b", "c", "alpha", "beta", "gamma"],
    }
    return required.get(lattice, ["a", "b", "c", "alpha", "beta", "gamma"])


async def handle_cell_calibrant_generate(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Cell-based calibrant generator. 晶胞参数标样生成器。

    Uses pyFAI Cell class to generate .D file from unit cell parameters.
    使用 pyFAI Cell 类从晶胞参数生成 .D 标样文件。
    """
    await send_progress(0.0, "Initializing cell parameters...")

    lattice: str = payload.get("lattice", "cubic")
    lattice_type: str = payload.get("latticeType", "P")
    space_group_num: int = payload.get("spaceGroupNumber", 1)
    long_name: str = payload.get("longName", "")
    doi: str = payload.get("doi", "")
    dmin: float = payload.get("dmin", 0.7)
    a: float = payload.get("a", 1.0)
    b: float = payload.get("b", 1.0)
    c: float = payload.get("c", 1.0)
    alpha: float = payload.get("alpha", 90.0)
    beta: float = payload.get("beta", 90.0)
    gamma: float = payload.get("gamma", 90.0)

    try:
        await send_progress(0.1, "Creating crystal cell...")
        cell = Cell(a=a, b=b, c=c, alpha=alpha, beta=beta, gamma=gamma,
                    lattice=lattice, lattice_type=lattice_type)

        if space_group_num > 0:
            import re as _re
            from pyFAI.crystallography.space_groups import ReflectionCondition
            for _name in dir(ReflectionCondition):
                _m = _re.match(r"^group(\d+)_(.+)$", _name)
                if _m and int(_m.group(1)) == space_group_num:
                    cell.selection_rules.append(getattr(ReflectionCondition, _name))
                    break

        await send_progress(0.3, f"Calculating reflections (dmin={dmin} Å)...")

        import tempfile as _tf, os as _os, shutil as _shutil
        tmp_dir = _tf.mkdtemp(prefix="cell_calibrant_")
        try:
            stem = long_name.replace(" ", "_") if long_name else "calibrant"
            cell.save(stem, long_name=long_name or "User-defined calibrant",
                      doi=doi or "", dmin=dmin, dest_dir=tmp_dir)

            d_file_path = _os.path.join(tmp_dir, f"{stem}.D")
            with open(d_file_path, "r", encoding="utf-8", errors="replace") as fh:
                d_file_content = fh.read()

            await send_progress(0.6, "Parsing reflections...")
            peaks = []
            for line in d_file_content.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = line.split("#")
                if len(parts) < 2:
                    continue
                try:
                    d_val = float(parts[0].strip())
                except ValueError:
                    continue
                comment = parts[1].strip()
                hkl_match = __import__("re").search(r"\((-?\d+)\s+(-?\d+)\s+(-?\d+)(?:\s+(-?\d+))?\)", comment)
                if hkl_match:
                    # For 4-index (h k i l), skip i (group 3)
                    h, k = hkl_match.group(1), hkl_match.group(2)
                    l = hkl_match.group(4) if hkl_match.group(4) else hkl_match.group(3)
                    hkl_str = f"({h} {k} {l})"
                else:
                    hkl_str = ""
                mult_match = __import__("re").search(r"\)\s+(\d+)", comment)
                mult = int(mult_match.group(1)) if mult_match else 0
                peaks.append({"dSpacing": round(d_val, 6), "hkl": hkl_str,
                              "multiplicity": mult, "intensity": 1.0})

            peaks.sort(key=lambda p: p["dSpacing"], reverse=True)

            await send_progress(0.8, "Building response...")
            result = {
                "status": "ok",
                "dFileContent": d_file_content,
                "peaks": peaks,
                "peaksCount": len(peaks),
                "latticeParams": {"a": round(a, 4), "b": round(b, 4), "c": round(c, 4),
                                  "alpha": round(alpha, 2), "beta": round(beta, 2), "gamma": round(gamma, 2)},
                "lattice": lattice, "latticeType": lattice_type,
                "spaceGroupNumber": space_group_num, "longName": long_name, "dmin": dmin,
            }
            await send_progress(1.0, "Complete")
            return result
        finally:
            if _os.path.exists(tmp_dir):
                _shutil.rmtree(tmp_dir)
    except Exception as exc:
        return {"status": "error", "message": f"Cell calibrant generation failed: {exc}"}


async def handle_list_space_groups(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """List all space groups with metadata. 列出所有空间群。"""
    import re as _re
    from pyFAI.crystallography.space_groups import ReflectionCondition
    groups: list[dict[str, Any]] = []
    for name in dir(ReflectionCondition):
        m = _re.match(r"^group(\d+)_(.+)$", name)
        if m:
            num = int(m.group(1))
            cs = "triclinic"
            for sys_name, (lo, hi) in CRYSTAL_SYSTEM_RANGES.items():
                if lo <= num <= hi:
                    cs = sys_name
                    break
            groups.append({"number": num, "hmSymbol": m.group(2).replace("_", " ").replace("bar", "̄"),
                           "hmRaw": m.group(2), "crystalSystem": cs})
    groups.sort(key=lambda g: g["number"])
    return {"status": "ok", "spaceGroups": groups}


async def handle_manual_calibrant_generate(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Manual calibrant generator. 手动标样生成器。

    Accepts a list of d-spacing (or q / 2θ) values from the user and
    generates a .D calibrant file.
    接受用户输入的 d 值（或 q / 2θ）列表，生成 .D 标样文件。
    """
    import re as _re
    import math as _math

    await send_progress(0.0, "Parsing input values...")

    text: str = payload.get("values", "")
    unit: str = payload.get("unit", "d")
    wavelength: float = payload.get("wavelength", 1.5406)

    if not text.strip():
        return {"status": "error", "message": "No values provided / 未输入任何数值。"}

    # Extract all numbers from the text (one per line or space/comma separated)
    # 从文本中提取所有数值
    numbers = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        # Split by whitespace, comma, semicolon
        parts = _re.split(r"[\s,;]+", line)
        for p in parts:
            p = p.strip()
            if not p:
                continue
            try:
                v = float(p)
                numbers.append(v)
            except ValueError:
                continue

    if not numbers:
        return {"status": "error", "message": "No numeric values found in input / 未找到有效的数值。"}

    await send_progress(0.3, f"Converting {len(numbers)} values to d-spacing...")

    # Convert to d-spacing
    # 转换为 d 值
    d_values = []
    for v in numbers:
        if v <= 0:
            continue
        if unit == "d":
            d = v
        elif unit == "q":
            # q = 2π / d → d = 2π / q
            d = 2.0 * _math.pi / v
        elif unit == "2theta":
            # Bragg: nλ = 2d sinθ → d = λ / (2 sin(θ))
            theta_rad = _math.radians(v / 2.0)
            sin_t = _math.sin(theta_rad)
            if sin_t <= 0:
                continue
            d = wavelength / (2.0 * sin_t)
        else:
            continue
        if d > 0:
            d_values.append(round(d, 6))

    if not d_values:
        return {"status": "error", "message": "No valid d-spacing values after conversion / 转换后没有有效的 d 值。"}

    d_values.sort(reverse=True)

    await send_progress(0.6, "Generating .D file...")

    # Build .D file content
    # 构建 .D 文件内容
    unit_label = {"d": "d (Å)", "q": "q (Å⁻¹)", "2theta": "2θ (°)"}.get(unit, unit)
    lines = [
        "# Calibrant: User Manual Input",
        "",
        f"# Input unit: {unit_label}",
        f"# Wavelength: {wavelength} Å" if unit == "2theta" else "",
        "",
        "# d_spacing  # (h k l)  mult  intensity",
    ]
    # Remove empty strings from wavelength line
    lines = [l for l in lines if l]

    peaks = []
    for i, d in enumerate(d_values):
        d_str = f"{d:.8f}"
        hkl_idx = i + 1
        hkl_str = f"({hkl_idx} 0 0)"
        comment = f"# {hkl_str:>8s}      1    100.0"
        lines.append(f"  {d_str}  {comment}")
        peaks.append({"dSpacing": d, "hkl": hkl_str, "multiplicity": 1})

    d_file_content = "\n".join(lines) + "\n"

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "dFileContent": d_file_content,
        "peaks": peaks,
        "peaksCount": len(peaks),
    }


# ---------------------------------------------------------------------------
# Background subtraction handler / 背景扣除处理函数
# ---------------------------------------------------------------------------


async def _handle_bg_subtract_single(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Single-file background subtraction. 单文件背景扣除。"""
    await send_progress(0.0, "Loading sample image...")
    sample_path = payload.get("sample_path", "")
    bg_path = payload.get("bg_path", "")
    transmission = float(payload.get("transmission", 1.0))
    output_format = payload.get("output_format", "h5")

    if not sample_path:
        return {"status": "error", "message": "Missing sample_path"}
    if not bg_path:
        return {"status": "error", "message": "Missing bg_path"}

    # Load sample image / 加载样品图像
    sample_result = await _run_blocking(ImageLoader.load, sample_path)
    if isinstance(sample_result, tuple):
        sample_data = sample_result[0]
    elif isinstance(sample_result, dict):
        sample_data = sample_result.get("data")
    else:
        sample_data = sample_result
    if sample_data is None:
        return {"status": "error", "message": f"Failed to load sample: {sample_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Load background image / 加载背景图像
    await send_progress(0.3, "Loading background image...")
    bg_result = await _run_blocking(ImageLoader.load, bg_path)
    if isinstance(bg_result, tuple):
        bg_data = bg_result[0]
    elif isinstance(bg_result, dict):
        bg_data = bg_result.get("data")
    else:
        bg_data = bg_result
    if bg_data is None:
        return {"status": "error", "message": f"Failed to load background: {bg_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Perform subtraction / 执行扣除
    await send_progress(0.6, "Computing subtraction...")
    result = await _run_blocking(
        BgSubtractor.subtract_with_reference, sample_data, bg_data, transmission,
    )

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Render preview PNG / 渲染预览PNG
    await send_progress(0.8, "Rendering preview...")
    stats = ImageRenderer.compute_stats(result)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))
    render_settings = {
        "cmap": "viridis",
        "use_log": False,
        "clim": auto_clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, result, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(result.shape[-1]),
        "height": int(result.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(result)),
            "max": float(np.nanmax(result)),
        },
    }


async def _handle_bg_ionchamber_match(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Ionchamber file matching with transmission calculation.
    电离室文件匹配并计算透射率。

    Transmission is calculated as: sample_ion_intensity / bg_ion_intensity
    透射率计算公式: 样品电离室强度 / 背景电离室强度
    """
    await send_progress(0.0, "Matching ionchamber files...")
    data_files = payload.get("data_files", [])
    ionchamber_files = payload.get("ionchamber_files", [])
    bg_path = payload.get("bg_path", "")
    bg_ionchamber_path = payload.get("bg_ionchamber_path", "")
    ionchamber_channel = payload.get("ionchamber_channel", "Ionchamber0")
    ionchamber_method = payload.get("ionchamber_method", "median")
    # Dual-channel (before/after) transmission mode / 前后通道透射模式（2026-11-04）
    ionchamber_mode = payload.get("ionchamber_mode", "single")
    sample_before = payload.get("ionchamber_sample_before", "Ionchamber0")
    sample_after = payload.get("ionchamber_sample_after", "Ionchamber1")
    bg_before = payload.get("ionchamber_bg_before", "Ionchamber0")
    bg_after = payload.get("ionchamber_bg_after", "Ionchamber1")
    if ionchamber_mode not in ("single", "dual"):
        return {
            "status": "error",
            "message": (
                f"Invalid ionchamber_mode '{ionchamber_mode}' "
                f"(expected 'single' or 'dual'). / 无效的电离室模式。"
            ),
        }
    if ionchamber_mode == "dual" and (sample_before == sample_after
                                      or bg_before == bg_after):
        return {
            "status": "error",
            "message": (
                "Dual-channel mode requires different before/after channels "
                "for both sample and background. / 前后通道模式下，样品与背景"
                "的前后通道必须各自不同，否则公式恒为 1。"
            ),
        }

    if not data_files:
        sample_folder = payload.get("sample_folder", "")
        if sample_folder and os.path.isdir(sample_folder):
            image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}
            data_files = [
                os.path.join(sample_folder, fn)
                for fn in sorted(os.listdir(sample_folder))
                if os.path.isfile(os.path.join(sample_folder, fn))
                and os.path.splitext(fn)[1].lower() in image_exts
            ]

    if not ionchamber_files:
        ionchamber_folder = payload.get("ionchamber_folder", "")
        if ionchamber_folder and os.path.isdir(ionchamber_folder):
            # Prefer real ionchamber files (known extensions); fall back to
            # "everything but images" only when none matched, so folders that
            # also hold reports/CSV results never become transmission donors.
            # 优先按电离室扩展名收集；一个都没匹配到才回退到"非图像即候选"，
            # 避免同目录的报告/结果文件混进透射率来源。
            _ion_exts = {".ionchamber", ".txt", ".log", ".csv"}
            _image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5", ".png", ".jpg", ".jpeg"}
            ionchamber_files = [
                os.path.join(ionchamber_folder, fn)
                for fn in sorted(os.listdir(ionchamber_folder))
                if os.path.isfile(os.path.join(ionchamber_folder, fn))
                and os.path.splitext(fn)[1].lower() in _ion_exts
            ] or [
                os.path.join(ionchamber_folder, fn)
                for fn in sorted(os.listdir(ionchamber_folder))
                if os.path.isfile(os.path.join(ionchamber_folder, fn))
                and os.path.splitext(fn)[1].lower() not in _image_exts
            ]

    if not data_files:
        return {"status": "error", "message": "Missing data_files"}
    if not ionchamber_files:
        return {"status": "error", "message": "Missing ionchamber_files"}

    # A background ionchamber file is mandatory here: without it no
    # transmission can be computed. The old code silently returned a table
    # with an empty transmission column, which users read as "the feature
    # did nothing". Fail loudly with an actionable message instead.
    # 背景电离室文件是本动作的必需项：没有它算不出任何透射率。旧实现静默返回
    # 一整列“—”的匹配表，用户会以为功能失效。现在直接明确报错。
    if not bg_ionchamber_path:
        return {
            "status": "error",
            "message": (
                "Missing bg_ionchamber_path: select a background ionchamber file "
                "to compute transmission. / 缺少背景电离室文件，无法计算透射率。"
            ),
        }
    if not os.path.isfile(bg_ionchamber_path):
        return {
            "status": "error",
            "message": f"Background ionchamber file not found: {bg_ionchamber_path}",
        }

    # Match ionchamber files to data files / 匹配电离室文件到数据文件
    matches = await _run_blocking(
        BgSubtractor.match_ionchamber, data_files, ionchamber_files,
    )

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    min_score = float(payload.get("min_score", 0.0))
    regex_pattern = payload.get("regex_pattern", "") or ""
    import re as _re
    _regex_compiled = _re.compile(regex_pattern) if regex_pattern else None

    # Load background ionchamber data / 加载背景电离室数据
    await send_progress(0.5, f"Loading background ionchamber: {os.path.basename(bg_ionchamber_path)}")
    try:
        bg_ion_df = await _run_blocking(
            BgSubtractor.parse_ionchamber_file, bg_ionchamber_path,
        )
    except Exception as exc:
        return {
            "status": "error",
            "message": (
                f"Failed to read background ionchamber file "
                f"{os.path.basename(bg_ionchamber_path)}: {exc}"
            ),
        }
    if bg_ion_df is None:
        return {
            "status": "error",
            "message": (
                f"Failed to parse background ionchamber file "
                f"{os.path.basename(bg_ionchamber_path)}: no valid data rows found. "
                f"Expected 'Y-M-D H:M:S  Ionchamber0  Ionchamber1  Ionchamber2'. "
                f"/ 背景电离室文件解析失败，请检查文件格式。"
            ),
        }

    # Compute transmission for each match / 计算每个匹配的透射率
    await send_progress(0.6, "Computing transmissions...")
    results = []
    computed_count = 0
    unmatched_count = 0
    failed_count = 0
    for i, match in enumerate(matches):
        if cancel_event.is_set():
            return {"status": "cancelled", "message": "Cancelled by user"}

        match_score = match.get("score")
        if min_score > 0 and match_score is not None and float(match_score) < min_score:
            continue

        data_file_path = match.get("data_file", "")
        if _regex_compiled is not None:
            data_fn = os.path.basename(data_file_path)
            if not _regex_compiled.search(data_fn):
                continue

        entry = {
            "data_file": data_file_path,
            "matched_ion": match.get("matched_ion", ""),
            "score": match_score,
            "method": match.get("method", ""),
            "transmission": None,
        }

        ion_path = match.get("matched_ion")
        if not ion_path:
            entry["transmission_computed"] = False
            entry["note"] = "No ionchamber file matched"
            unmatched_count += 1
        else:
            try:
                sample_ion_df = await _run_blocking(
                    BgSubtractor.parse_ionchamber_file, ion_path,
                )
                if sample_ion_df is None:
                    entry["error"] = (
                        f"Failed to parse ionchamber file: "
                        f"{os.path.basename(str(ion_path))}"
                    )
                    entry["transmission_computed"] = False
                    failed_count += 1
                else:
                    if ionchamber_mode == "dual":
                        transmission = await _run_blocking(
                            BgSubtractor.calc_transmission_dual,
                            sample_ion_df, bg_ion_df,
                            sample_before, sample_after,
                            bg_before, bg_after,
                            ionchamber_method,
                        )
                    else:
                        transmission = await _run_blocking(
                            BgSubtractor.calc_transmission, sample_ion_df, bg_ion_df,
                            ionchamber_channel, ionchamber_method,
                        )
                    entry["transmission"] = float(transmission)
                    entry["transmission_computed"] = True
                    computed_count += 1
            except Exception as exc:
                entry["error"] = str(exc)
                entry["transmission_computed"] = False
                failed_count += 1

        results.append(entry)

        if (i + 1) % 5 == 0:
            await send_progress(0.6 + 0.4 * (i + 1) / len(matches), f"Computed {i + 1}/{len(matches)}...")

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "matches": results,
        "count": len(results),
        "computed_count": computed_count,
        "unmatched_count": unmatched_count,
        "failed_count": failed_count,
        "bg_ionchamber_loaded": True,
    }


def _merge_payload_transmissions(files: list[str], payload_map: Any) -> dict[str, float]:
    """Merge imported per-file transmissions onto the batch file list.

    The transmission-file import (2026-10-25) finally gives the existing
    frontend per-file transmission channel a backend consumer: the renderer
    sends ``payload["transmissions"] = {<path or basename>: <T>}`` and this
    helper resolves each key onto an actual file. A full-path hit wins;
    otherwise the key's normcase'd basename must match exactly one file
    (ambiguous basenames are skipped so a wrong file never inherits a
    transmission). Non-numeric, non-finite, and ≤ 0 values are dropped — a
    transmission of 0 would divide by zero in ``subtract_with_reference``.

    透过率文件导入（2026-10-25）终于让既有前端的逐文件透过率通路有了后端
    消费者：渲染层发送 ``payload["transmissions"] = {<路径或 basename>: <T>}``，
    本函数把每个键解析到真实文件。完整路径命中优先；否则按键的 normcase
    basename 要求在当前文件列表中唯一命中（重名跳过，避免张冠李戴）。
    非数值、非有限、≤0 的值一律丢弃——T=0 会让 subtract_with_reference
    除零。
    """
    merged: dict[str, float] = {}
    if not isinstance(payload_map, dict) or not files:
        return merged

    basename_counts: dict[str, int] = {}
    basename_first: dict[str, str] = {}
    for fpath in files:
        key = os.path.normcase(os.path.basename(str(fpath)))
        basename_counts[key] = basename_counts.get(key, 0) + 1
        basename_first.setdefault(key, str(fpath))

    exact = {str(fpath) for fpath in files}
    for raw_key, raw_value in payload_map.items():
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value) or value <= 0.0:
            continue
        key_str = str(raw_key)
        if key_str in exact:
            merged[key_str] = value
            continue
        base_key = os.path.normcase(os.path.basename(key_str))
        if basename_counts.get(base_key, 0) == 1:
            merged[basename_first[base_key]] = value
    return merged


async def _handle_bg_transmission_file_match(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Match an imported transmission file (CSV/JSON) to data files.

    Accepts ``data_files`` or a ``sample_folder`` to scan (same image
    extensions as the ionchamber matcher). Parsing + matching live in
    services/transmission.py so this handler is a thin, validating wrapper.
    把导入的透过率文件（CSV/JSON）匹配到数据文件。接受 ``data_files`` 或
    待扫描的 ``sample_folder``（图像扩展名与电离室匹配一致）。解析与匹配在
    services/transmission.py 中，本处理函数只做校验与转发。
    """
    await send_progress(0.0, "Reading transmission file...")
    data_files = payload.get("data_files", [])
    if not data_files:
        sample_folder = payload.get("sample_folder", "")
        if sample_folder and os.path.isdir(sample_folder):
            image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}
            data_files = [
                os.path.join(sample_folder, fn)
                for fn in sorted(os.listdir(sample_folder))
                if os.path.isfile(os.path.join(sample_folder, fn))
                and os.path.splitext(fn)[1].lower() in image_exts
            ]

    if not data_files:
        return {"status": "error", "message": "Missing data_files"}

    transmission_file = payload.get("transmission_file", "")
    if not transmission_file:
        return {"status": "error", "message": "Missing transmission_file"}
    if not os.path.isfile(transmission_file):
        return {
            "status": "error",
            "message": f"Transmission file not found: {transmission_file}",
        }

    file_list = [str(f) for f in data_files if f]
    try:
        entries = await _run_blocking(
            Transmission.parse_transmission_file, transmission_file,
        )
        matches = await _run_blocking(
            Transmission.match_transmission_entries, file_list, entries,
        )
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read transmission file: {exc}",
        }

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    await send_progress(1.0, "Complete")
    return {"status": "ok", "matches": matches, "count": len(matches)}


async def _handle_bg_log_ct0_parse(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Parse a beamline acquisition log ("计算文件") and suggest Ct0 pairings.

    Step 1 of the log-import flow: parse the fixed-format log (ordered
    ``Pil Ct0`` readings per Position block, plus the blank/open-beam
    reference), and when ``data_files`` / ``sample_folder`` are supplied also
    return auto-matched suggestions (filename first, log order as a flagged
    fallback — see ``services.transmission.match_log_ct0``). The user reviews
    and adjusts the pairing in the UI, then confirms via ``log_ct0_transmission``.
    日志导入流程第一步：解析固定格式采集日志（各 Position 块的有序 ``Pil Ct0``
    读数 + blank 开放光路参考），若提供 ``data_files`` / ``sample_folder`` 则
    一并给出自动匹配建议（文件名优先、日志顺序兜底并标注——见
    ``services.transmission.match_log_ct0``）。用户在配对表中核对/调整后经
    ``log_ct0_transmission`` 确认计算。
    """
    await send_progress(0.0, "Reading acquisition log...")
    data_files = payload.get("data_files", [])
    if not data_files:
        sample_folder = payload.get("sample_folder", "")
        if sample_folder and os.path.isdir(sample_folder):
            image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}
            data_files = [
                os.path.join(sample_folder, fn)
                for fn in sorted(os.listdir(sample_folder))
                if os.path.isfile(os.path.join(sample_folder, fn))
                and os.path.splitext(fn)[1].lower() in image_exts
            ]

    log_file = payload.get("log_file", "")
    if not log_file:
        return {"status": "error", "message": "Missing log_file"}
    if not os.path.isfile(log_file):
        return {"status": "error", "message": f"Log file not found: {log_file}"}

    try:
        parsed = await _run_blocking(Transmission.parse_pilatus_log, log_file)
    except Exception as exc:
        return {
            "status": "error",
            "message": f"Failed to read acquisition log: {exc}",
        }

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    matches: list[dict[str, Any]] = []
    file_list = [str(f) for f in data_files if f]
    if file_list:
        try:
            matches = await _run_blocking(
                Transmission.match_log_ct0, file_list, parsed["entries"],
            )
        except Exception as exc:
            return {
                "status": "error",
                "message": f"Failed to match log readings: {exc}",
            }

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "entries": parsed["entries"],
        "blank": parsed["blank"],
        "matches": matches,
        "count": len(parsed["entries"]),
    }


async def _handle_bg_log_ct0_transmission(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Compute transmissions from user-confirmed log Ct0 assignments.

    Step 2 of the log-import flow. Input: ``assignments`` =
    ``[{"data_file", "ct0", "position"?}, ...]`` (as confirmed in the pairing
    table) and ``blank_ct0`` (the open-beam reference value). Every ct0 must
    be a finite positive number; T = ct0 / blank_ct0 — generally below 100%,
    and a result above 100% is reported in the row's note rather than
    silently accepted. Rows keep their data_file identity so the renderer can
    merge the values into its per-file transmission map.
    日志导入流程第二步。输入：``assignments`` = ``[{"data_file", "ct0",
    "position"?}, ...]``（配对表确认结果）与 ``blank_ct0``（开放光路参考值）。
    每个 ct0 必须为有限正数；T = ct0 / blank_ct0——一般小于 100%，结果 >100%
    时在该行 note 中提示而非静默接受。行保留 data_file 标识，渲染层据此并入
    逐文件透过率表。
    """
    await send_progress(0.0, "Computing log transmissions...")

    blank_ct0 = payload.get("blank_ct0")
    try:
        blank_value = float(blank_ct0)
    except (TypeError, ValueError):
        blank_value = float("nan")
    if not math.isfinite(blank_value) or blank_value <= 0.0:
        return {
            "status": "error",
            "message": (
                "Missing or invalid blank Ct0 reference (open-beam reading "
                "must be a finite positive number). / 缺少或无效的 blank Ct0 "
                "参考值（开放光路读数必须为有限正数）。"
            ),
        }

    assignments = payload.get("assignments")
    if not isinstance(assignments, list) or not assignments:
        return {"status": "error", "message": "Missing assignments"}

    matches: list[dict[str, Any]] = []
    computed_count = 0
    for i, item in enumerate(assignments):
        if not isinstance(item, dict):
            continue
        data_file = str(item.get("data_file", ""))
        position = str(item.get("position", ""))
        try:
            ct0 = float(item.get("ct0"))
        except (TypeError, ValueError):
            ct0 = float("nan")
        entry: dict[str, Any] = {
            "data_file": data_file,
            "position": position,
            "ct0": ct0 if math.isfinite(ct0) else None,
            "transmission": None,
            "note": "",
        }
        if not data_file:
            entry["note"] = "Row has no data file / 该行缺少数据文件"
        elif not math.isfinite(ct0) or ct0 <= 0.0:
            entry["note"] = (
                "Invalid Ct0 reading (must be a finite positive number) / "
                "Ct0 读数无效（必须为有限正数）"
            )
        else:
            entry["transmission"] = ct0 / blank_value
            computed_count += 1
            if entry["transmission"] > 1.0:
                entry["note"] = (
                    "Transmission above 100% — check the pairing or the "
                    "blank reference / 透过率大于 100%，请核对配对或 blank 参考"
                )
        matches.append(entry)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "matches": matches,
        "blank_ct0": blank_value,
        "count": len(matches),
        "computed_count": computed_count,
    }


async def _handle_bg_transmission_log_parse(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Parse a position-numbered transmission log TEXT and compute a T(%) map.
    解析「按位置编号记录的透过率日志」文本并计算逐位置透过率映射。

    Text-only / 纯文本：前端传 ``log_text``（粘贴/上传的日志内容），绝不传
    文件路径——本动作不 open 任何文件、不做任何文件读写（桌面/Web 通用）。
    返回扁平信封（与 ionchamber_match 一致，前端按 ``payload.data`` 读取）：
    ``parse`` 为原样解析结果，``transmissions`` 为 key -> T(%) 映射（键恒为
    字符串，JSON 中不会出现 None 字典键），另附 ``reference_key`` /
    ``reference_position`` / ``counter`` / ``warnings`` / ``count``。
    """
    await send_progress(0.0, "Parsing transmission log...")

    log_text = payload.get("log_text")
    if not isinstance(log_text, str) or not log_text.strip():
        return {"status": "error", "message": "Missing log_text / 缺少日志文本"}

    # 5 MB 上限，防误选大文件 / 5 MB cap against a wrongly-picked large file
    max_bytes = BgSubtractor.MAX_TRANSMISSION_LOG_BYTES
    if len(log_text.encode("utf-8", errors="ignore")) > max_bytes:
        return {
            "status": "error",
            "message": (
                f"log_text exceeds {max_bytes} bytes (5 MB) limit. "
                f"/ 日志文本超过 5 MB 上限。"
            ),
        }

    log_format = payload.get("format", "auto")
    counter = payload.get("counter", "Pil Ct0")
    ref_position = payload.get("ref_position", None)

    try:
        parsed = await _run_blocking(
            BgSubtractor.parse_transmission_log, log_text, log_format, counter,
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # pragma: no cover - defensive
        return {"status": "error", "message": f"Failed to parse log: {exc}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # 能给参考时计算透过率映射 / compute the map when a reference is available
    try:
        computed = await _run_blocking(
            BgSubtractor.compute_transmission_map, parsed, ref_position,
        )
    except ValueError as exc:
        computed = {
            "reference_key": None,
            "reference_position": None,
            "counter": counter,
            "transmissions": {},
            "warnings": [f"Transmission not computed: {exc} / 未计算透过率：{exc}"],
        }

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "parse": parsed,
        "transmissions": computed["transmissions"],
        "reference_key": computed.get("reference_key"),
        "reference_position": computed["reference_position"],
        "counter": computed["counter"],
        "warnings": list(parsed.get("warnings", []))
                     + list(computed.get("warnings", [])),
        "count": len(parsed.get("positions", [])),
    }


async def _handle_bg_subtract_batch(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Batch background subtraction. 批量背景扣除。

    Accepts either ``folder_path`` (batch mode) or ``data_files`` (multi-file
    single mode) as the source of files to process.
    接受 ``folder_path``（批量模式）或 ``data_files``（单文件模式多选）作为待处理文件来源。
    """
    await send_progress(0.0, "Scanning files...")
    folder_path = payload.get("folder_path", "")
    data_files_raw = payload.get("data_files")
    bg_path = payload.get("bg_path", "")
    ionchamber_folder = payload.get("ionchamber_folder")
    bg_ionchamber_path = payload.get("bg_ionchamber_path", "")
    ionchamber_channel = payload.get("ionchamber_channel", "Ionchamber0")
    ionchamber_method = payload.get("ionchamber_method", "median")
    # Dual-channel (before/after) transmission mode / 前后通道透射模式（2026-11-04）
    ionchamber_mode = payload.get("ionchamber_mode", "single")
    sample_before = payload.get("ionchamber_sample_before", "Ionchamber0")
    sample_after = payload.get("ionchamber_sample_after", "Ionchamber1")
    bg_before = payload.get("ionchamber_bg_before", "Ionchamber0")
    bg_after = payload.get("ionchamber_bg_after", "Ionchamber1")
    if ionchamber_mode not in ("single", "dual"):
        return {
            "status": "error",
            "message": (
                f"Invalid ionchamber_mode '{ionchamber_mode}' "
                f"(expected 'single' or 'dual'). / 无效的电离室模式。"
            ),
        }
    if ionchamber_mode == "dual" and (sample_before == sample_after
                                      or bg_before == bg_after):
        return {
            "status": "error",
            "message": (
                "Dual-channel mode requires different before/after channels "
                "for both sample and background. / 前后通道模式下，样品与背景"
                "的前后通道必须各自不同，否则公式恒为 1。"
            ),
        }
    output_dir = validated_output_path_optional(payload.get("output_dir", ""), field="output_dir")
    transmission = float(payload.get("transmission", 1.0))
    output_format = payload.get("output_format", "h5")

    # Collect file list from folder or explicit data_files / 从文件夹或显式 data_files 收集文件列表
    image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}

    if data_files_raw and isinstance(data_files_raw, list) and len(data_files_raw) > 0:
        files: list[str] = [str(f) for f in data_files_raw if f]
    elif folder_path:
        if not os.path.isdir(folder_path):
            return {"status": "error", "message": f"Invalid folder: {folder_path}"}
        files = [
            os.path.join(folder_path, fn)
            for fn in sorted(os.listdir(folder_path))
            if os.path.isfile(os.path.join(folder_path, fn))
            and os.path.splitext(fn)[1].lower() in image_exts
        ]
    else:
        return {"status": "error", "message": "Missing folder_path or data_files"}

    if not bg_path:
        return {"status": "error", "message": "Missing bg_path"}

    # For data_files mode without explicit output_dir, save alongside originals
    # 对于 data_files 模式没有显式输出目录的情况，保存在源文件旁边
    if not output_dir:
        if folder_path:
            return {"status": "error", "message": "Missing output_dir"}
        # Use the directory of the first file / 使用第一个文件所在目录
        output_dir = os.path.dirname(files[0]) if files else ""

    if not files:
        return {"status": "error", "message": "No image files found"}

    # Load background once / 加载背景一次
    await send_progress(0.05, "Loading background...")
    bg_result = await _run_blocking(ImageLoader.load, bg_path)
    if isinstance(bg_result, tuple):
        bg_data = bg_result[0]
    elif isinstance(bg_result, dict):
        bg_data = bg_result.get("data")
    else:
        bg_data = bg_result
    if bg_data is None:
        return {"status": "error", "message": f"Failed to load background: {bg_path}"}

    # Auto-match ionchamber files if folder provided / 如提供文件夹则自动匹配电离室文件
    transmissions: dict[str, float] = {}
    # Transmission-file import (2026-10-25): the renderer's per-file
    # transmissions (from an imported transmission.csv/json) are merged FIRST,
    # so the ionchamber block below can override them with freshly computed
    # values. Keys are full paths or basenames; see
    # ``_merge_payload_transmissions`` for the resolution rules.
    # 透过率文件导入（2026-10-25）：渲染层的逐文件透过率（来自导入的
    # transmission.csv/json）先合并，下方电离室块计算出的值再覆盖它。键可为
    # 完整路径或 basename，解析规则见 ``_merge_payload_transmissions``。
    transmissions.update(
        _merge_payload_transmissions(files, payload.get("transmissions"))
    )
    if ionchamber_folder:
        # Ionchamber mode was explicitly requested: every file must end up with
        # a computed transmission. Previously a missing/unparsable background
        # ionchamber file (or a per-file parse failure) was printed to stdout
        # and the run silently continued with T = 1.0, producing wrong results
        # that looked successful. Every failure below is now an explicit error.
        # 用户显式选择了电离室模式：每个文件都必须有由电离室算出的透射率。旧实现
        # 在缺背景电离室/解析失败/逐文件失败时只打印日志，然后用 T=1.0 静默继续，
        # 产出“看起来成功”的错误结果。现在每种失败都明确报错。
        if not os.path.isdir(ionchamber_folder):
            return {
                "status": "error",
                "message": f"Ionchamber folder not found: {ionchamber_folder}",
            }
        await send_progress(0.1, "Matching ionchamber files...")
        # Same whitelist-first rule as _handle_bg_ionchamber_match: known
        # ionchamber extensions win; non-image fallback only when none match.
        # 与 _handle_bg_ionchamber_match 一致的白名单优先规则：已知电离室
        # 扩展名优先；一个都没匹配到才回退到非图像候选。
        _ion_exts = {".ionchamber", ".txt", ".log", ".csv"}
        _image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5", ".png", ".jpg", ".jpeg"}
        ion_files = [
            os.path.join(ionchamber_folder, fn)
            for fn in sorted(os.listdir(ionchamber_folder))
            if os.path.isfile(os.path.join(ionchamber_folder, fn))
            and os.path.splitext(fn)[1].lower() in _ion_exts
        ] or [
            os.path.join(ionchamber_folder, fn)
            for fn in sorted(os.listdir(ionchamber_folder))
            if os.path.isfile(os.path.join(ionchamber_folder, fn))
            and os.path.splitext(fn)[1].lower() not in _image_exts
        ]
        if not ion_files:
            return {
                "status": "error",
                "message": f"No ionchamber files found in folder: {ionchamber_folder}",
            }
        if not bg_ionchamber_path:
            return {
                "status": "error",
                "message": (
                    "Missing bg_ionchamber_path: ionchamber transmission cannot "
                    "be computed without a background ionchamber file. "
                    "/ 缺少背景电离室文件，无法按电离室计算透射率。"
                ),
            }
        if not os.path.isfile(bg_ionchamber_path):
            return {
                "status": "error",
                "message": f"Background ionchamber file not found: {bg_ionchamber_path}",
            }

        # Load background ionchamber once / 一次性加载背景电离室数据
        try:
            bg_ion_df = await _run_blocking(
                BgSubtractor.parse_ionchamber_file, bg_ionchamber_path,
            )
        except Exception as exc:
            return {
                "status": "error",
                "message": (
                    f"Failed to read background ionchamber file "
                    f"{os.path.basename(bg_ionchamber_path)}: {exc}"
                ),
            }
        if bg_ion_df is None:
            return {
                "status": "error",
                "message": (
                    f"Failed to parse background ionchamber file "
                    f"{os.path.basename(bg_ionchamber_path)}: no valid data rows found. "
                    f"/ 背景电离室文件解析失败，请检查文件格式。"
                ),
            }

        matches = await _run_blocking(
            BgSubtractor.match_ionchamber, files, ion_files,
        )
        transmission_errors: list[tuple[str, str]] = []
        for match in matches:
            data_f = match.get("data_file", "")
            # match_ionchamber() returns "matched_ion" (not "ionchamber_file")
            ion_path = match.get("matched_ion")
            if not ion_path:
                if data_f not in transmissions:
                    transmission_errors.append((data_f, "no ionchamber file matched"))
                continue
            try:
                sample_ion_df = await _run_blocking(
                    BgSubtractor.parse_ionchamber_file, ion_path,
                )
                if sample_ion_df is None:
                    if data_f not in transmissions:
                        transmission_errors.append(
                            (data_f,
                             f"cannot parse {os.path.basename(str(ion_path))}")
                        )
                    continue
                if ionchamber_mode == "dual":
                    t = await _run_blocking(
                        BgSubtractor.calc_transmission_dual,
                        sample_ion_df, bg_ion_df,
                        sample_before, sample_after,
                        bg_before, bg_after,
                        ionchamber_method,
                    )
                else:
                    t = await _run_blocking(
                        BgSubtractor.calc_transmission, sample_ion_df, bg_ion_df,
                        ionchamber_channel, ionchamber_method,
                    )
                transmissions[data_f] = float(t)
            except Exception as exc:
                if data_f not in transmissions:
                    transmission_errors.append((data_f, str(exc)))

        if transmission_errors:
            preview = "; ".join(
                f"{os.path.basename(path) or path}: {reason}"
                for path, reason in transmission_errors[:5]
            )
            extra = (
                f" (+{len(transmission_errors) - 5} more)"
                if len(transmission_errors) > 5 else ""
            )
            return {
                "status": "error",
                "message": (
                    f"Ionchamber transmission could not be computed for "
                    f"{len(transmission_errors)} file(s): {preview}{extra}. "
                    f"Aborted instead of silently falling back to T=1. "
                    f"/ 电离室透射率未能对全部文件计算，已中止，避免静默按 T=1 扣除。"
                ),
                "transmission_errors": [
                    {"data_file": path, "error": reason}
                    for path, reason in transmission_errors
                ],
            }

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Ensure output directory exists / 确保输出目录存在
    os.makedirs(output_dir, exist_ok=True)

    # Process each file / 处理每个文件
    total = len(files)
    success_count = 0
    failed_files: list[str] = []
    # Absolute paths of successfully exported files — the web frontend feeds
    # these to /api/download so browser users get their results back.
    # 成功导出文件的绝对路径列表——web 前端将其交给 /api/download，让浏览器
    # 用户能取回结果（浏览器无法浏览服务器目录）。
    output_files: list[str] = []
    start_time = time.time()

    for i, fpath in enumerate(files):
        if cancel_event.is_set():
            return {
                "status": "cancelled",
                "message": "Cancelled by user",
                "success_count": success_count,
                "failed_count": len(failed_files),
                "failed_files": failed_files,
                "output_files": output_files,
                "output_dir": output_dir,
                "elapsed": round(time.time() - start_time, 2),
            }

        filename = os.path.basename(fpath)
        progress = 0.15 + 0.85 * (i / total)
        await send_progress(progress, f"Processing {filename}...")

        try:
            # Load sample / 加载样品
            sample_result = await _run_blocking(ImageLoader.load, fpath)
            if isinstance(sample_result, tuple):
                sample_data = sample_result[0]
            elif isinstance(sample_result, dict):
                sample_data = sample_result.get("data")
            else:
                sample_data = sample_result
            if sample_data is None:
                failed_files.append(filename)
                continue

            # Determine transmission for this file / 确定此文件的透射率
            file_transmission = transmissions.get(fpath, transmission)

            # Subtract / 扣除
            result = await _run_blocking(
                BgSubtractor.subtract_with_reference, sample_data, bg_data, file_transmission,
            )

            # Save result in requested format / 以请求格式保存结果
            if output_format == "edf":
                out_name = os.path.splitext(filename)[0] + "_subtracted.edf"
                out_path = os.path.join(output_dir, out_name)

                def _save_edf(path: str, data: Any) -> None:
                    import fabio
                    edf = fabio.edfimage.EdfImage(data=data)
                    edf.write(path)

                await _run_blocking(_save_edf, out_path, result)
            elif output_format == "tif":
                out_name = os.path.splitext(filename)[0] + "_subtracted.tif"
                out_path = os.path.join(output_dir, out_name)

                def _save_tif(path: str, data: Any) -> None:
                    import fabio
                    tif = fabio.tifimage.TifImage(data=data)
                    tif.write(path)

                await _run_blocking(_save_tif, out_path, result)
            else:
                out_name = os.path.splitext(filename)[0] + "_subtracted.h5"
                out_path = os.path.join(output_dir, out_name)

                def _save_h5(path: str, data: Any) -> None:
                    import h5py
                    with h5py.File(path, "w") as hf:
                        hf.create_dataset("data", data=data, compression="gzip")

                await _run_blocking(_save_h5, out_path, result)
            output_files.append(out_path)
            success_count += 1

        except Exception as exc:
            print(f"[bg_subtract] batch: failed to process {filename}: {exc}", flush=True)
            failed_files.append(filename)
            continue

    elapsed = time.time() - start_time
    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "success_count": success_count,
        "failed_count": len(failed_files),
        "failed_files": failed_files,
        "output_files": output_files,
        "output_dir": output_dir,
        "elapsed": round(elapsed, 2),
    }


async def _handle_bg_subtract_scan_folder(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    image_exts = {".edf", ".tif", ".tiff", ".h5", ".hdf5"}
    folder = payload.get("folder", "")
    if not folder or not os.path.isdir(folder):
        return {"status": "error", "message": f"Invalid folder: {folder}"}
    await send_progress(0.5, "Scanning...")
    files = [
        os.path.join(folder, fn)
        for fn in sorted(os.listdir(folder))
        if os.path.isfile(os.path.join(folder, fn))
        and os.path.splitext(fn)[1].lower() in image_exts
    ]
    await send_progress(1.0, "Complete")
    return {"status": "ok", "files": files, "count": len(files)}


# ---------------------------------------------------------------------------
# Direct-beam transmission measurement (2026-10-25)
# 直通光透过率测量（2026-10-25）
# ---------------------------------------------------------------------------


async def _handle_transmission_preview(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Render one image for the transmission region picker. 透过率取区预览。

    The renderer overlays the rect / polygon on this PNG (client-side, same
    canvas contract as the mask editor), so the payload mirrors
    ``_handle_bg_subtract_preview`` and returns the identical response shape
    including ``__binary_png__``.
    渲染层在同一 PNG 上叠加方形框/多折框（客户端，与掩膜编辑器同一画布约定），
    因此载荷与 ``_handle_bg_subtract_preview`` 一致，返回形状（含
    ``__binary_png__``）也完全相同。
    """
    # Accept multiple param names for compatibility / 兼容多种参数名
    file_path = payload.get("file_path") or payload.get("path") or ""
    if not file_path:
        return {"status": "error", "message": "Missing file_path"}

    if not os.path.isfile(file_path):
        return {"status": "error", "message": f"File not found: {file_path}"}

    await send_progress(0.2, "Loading image...")
    load_result = await _run_blocking(ImageLoader.load, file_path)
    if isinstance(load_result, tuple):
        data = load_result[0]
    elif isinstance(load_result, dict):
        data = load_result.get("data")
    else:
        data = load_result
    if data is None:
        return {"status": "error", "message": f"Failed to load image: {file_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    await send_progress(0.6, "Rendering preview...")
    stats = ImageRenderer.compute_stats(data)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))

    cmap = payload.get("cmap", "viridis") or "viridis"
    use_log = bool(payload.get("use_log", False))
    clim_min = payload.get("clim_min")
    clim_max = payload.get("clim_max")
    if clim_min is not None and clim_max is not None:
        clim = (float(clim_min), float(clim_max))
    else:
        clim = auto_clim

    render_settings = {
        "cmap": cmap,
        "use_log": use_log,
        "clim": clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, data, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(data.shape[-1]),
        "height": int(data.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(data.shape),
            "dtype": str(data.dtype),
            "min": float(np.nanmin(data)),
            "max": float(np.nanmax(data)),
        },
    }


async def _handle_transmission_integrate(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Integrate every file over the same rect / polygon region.

    Full integration semantics (no threshold / no centre-of-mass weighting,
    optional border-median background) live in
    ``services.transmission.region_pixel_sum``. A failing file is recorded in
    ``failed`` and does not stop the batch. When ``reference`` is supplied,
    ``transmission = I / I_ref`` is attached to every successful row.
    对同一方形框/多折框区域逐文件积分。完全积分语义（无阈值、无质心加权，
    可选边缘中位背景）在 ``services.transmission.region_pixel_sum``。单个文件
    失败只记入 ``failed`` 不中断批处理；提供 ``reference`` 时给每个成功行附加
    ``transmission = I / I_ref``。
    """
    files_raw = payload.get("files")
    if not isinstance(files_raw, list) or not files_raw:
        return {"status": "error", "message": "files (non-empty list) is required / 需要非空的 files 列表"}
    files = [str(f) for f in files_raw if f]
    if not files:
        return {"status": "error", "message": "files (non-empty list) is required / 需要非空的 files 列表"}

    region = payload.get("region")
    if not isinstance(region, dict):
        return {"status": "error", "message": "region (rect or polygon) is required / 需要 region（方形框或多折框）"}
    # Structural validation up front so an unusable region is a request-level
    # error, not one failure per file. / 先做结构校验：非法区域应整体报错，
    # 而不是每个文件各报一次。
    try:
        await _run_blocking(Transmission.validate_region, region)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    subtract_border = bool(payload.get("subtract_border", False))
    reference = payload.get("reference") or ""

    total = len(files)
    rows: list[dict[str, Any]] = []
    failed: list[dict[str, str]] = []

    for i, fpath in enumerate(files):
        if cancel_event.is_set():
            return {
                "status": "cancelled",
                "message": "Cancelled by user",
                "rows": rows,
                "failed": failed,
            }
        await send_progress(i / total, f"Integrating {os.path.basename(fpath)}...")
        try:
            if not os.path.isfile(fpath):
                raise ValueError(f"File not found: {fpath}")
            load_result = await _run_blocking(ImageLoader.load, fpath)
            if isinstance(load_result, tuple):
                data = load_result[0]
            elif isinstance(load_result, dict):
                data = load_result.get("data")
            else:
                data = load_result
            if data is None:
                raise ValueError(f"Failed to load image: {fpath}")
            stats = await _run_blocking(
                Transmission.region_pixel_sum, data, region, subtract_border,
            )
            row = {"file": fpath}
            row.update(stats)
            # ``compute_transmission_rows`` and the CSV column speak
            # "intensity"; the region integral IS that intensity. Keep
            # ``total`` too so the UI can show the raw integral unchanged.
            # 比值计算与 CSV 列名用 "intensity"，而区域积分值就是该强度；
            # 同时保留 total，供界面原样显示积分值。
            row["intensity"] = stats["total"]
            rows.append(row)
        except Exception as exc:
            failed.append({"file": fpath, "error": str(exc)})

    if cancel_event.is_set():
        return {
            "status": "cancelled",
            "message": "Cancelled by user",
            "rows": rows,
            "failed": failed,
        }

    if reference:
        try:
            rows = await _run_blocking(
                Transmission.compute_transmission_rows, rows, reference,
            )
        except ValueError as exc:
            return {
                "status": "error",
                "message": str(exc),
                "rows": rows,
                "failed": failed,
            }

    await send_progress(1.0, "Complete")
    return {"status": "ok", "rows": rows, "failed": failed}


async def _handle_transmission_export(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Write the transmission table as CSV or JSON.

    Default file name is ``transmission.csv`` / ``transmission.json`` inside
    ``output_dir`` (or the first row's folder, or the process CWD). Both the
    directory and the final file path pass through the output-path choke
    point — writing to a user-supplied path never bypasses validation.
    把透过率表写成 CSV 或 JSON。默认文件名为 ``output_dir``（或首行文件所在
    目录，或进程当前目录）下的 ``transmission.csv`` / ``transmission.json``。
    目录与最终文件路径都过输出路径收口，写盘不绕过校验。
    """
    rows_raw = payload.get("rows")
    if not isinstance(rows_raw, list) or not rows_raw:
        return {"status": "error", "message": "rows (non-empty list) is required / 需要非空的 rows 列表"}

    rows: list[dict[str, Any]] = []
    for index, item in enumerate(rows_raw):
        if not isinstance(item, dict):
            return {
                "status": "error",
                "message": f"rows[{index}] must be an object / rows[{index}] 必须是对象",
            }
        file_value = item.get("file")
        if not isinstance(file_value, str) or not file_value.strip():
            return {
                "status": "error",
                "message": f"rows[{index}] is missing file / rows[{index}] 缺少 file",
            }
        try:
            transmission_value = float(item.get("transmission"))
        except (TypeError, ValueError):
            return {
                "status": "error",
                "message": (
                    f"rows[{index}] ({file_value}) has no valid transmission / "
                    f"rows[{index}]（{file_value}）没有有效透过率"
                ),
            }
        if not math.isfinite(transmission_value):
            return {
                "status": "error",
                "message": (
                    f"rows[{index}] ({file_value}) has a non-finite transmission / "
                    f"rows[{index}]（{file_value}）透过率不是有限数值"
                ),
            }
        intensity_value = 0.0
        raw_intensity = item.get("intensity")
        if raw_intensity is not None and not (
            isinstance(raw_intensity, str) and not raw_intensity.strip()
        ):
            try:
                intensity_value = float(raw_intensity)
            except (TypeError, ValueError):
                return {
                    "status": "error",
                    "message": (
                        f"rows[{index}] ({file_value}) has an invalid intensity / "
                        f"rows[{index}]（{file_value}）强度无效"
                    ),
                }
            if not math.isfinite(intensity_value):
                return {
                    "status": "error",
                    "message": (
                        f"rows[{index}] ({file_value}) has a non-finite intensity / "
                        f"rows[{index}]（{file_value}）强度不是有限数值"
                    ),
                }
        rows.append({
            "file": file_value,
            "intensity": intensity_value,
            "transmission": transmission_value,
        })

    export_format = str(payload.get("format") or "csv").strip().lower()
    if export_format not in ("csv", "json"):
        return {
            "status": "error",
            "message": f"Unknown format {export_format!r}: expected 'csv' or 'json' / 未知导出格式",
        }

    try:
        output_dir = validated_output_path_optional(
            payload.get("output_dir", ""), field="output_dir",
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    if not output_dir:
        output_dir = os.path.dirname(rows[0]["file"]) if rows[0]["file"] else ""
    if not output_dir:
        output_dir = os.getcwd()

    os.makedirs(output_dir, exist_ok=True)
    file_name = "transmission.csv" if export_format == "csv" else "transmission.json"
    try:
        out_path = validated_output_path(
            os.path.realpath(os.path.join(output_dir, file_name)),
            field="output_path",
        )
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    await send_progress(0.5, "Exporting...")
    try:
        if export_format == "csv":
            written = await _run_blocking(
                Transmission.export_transmission_csv, rows, out_path,
            )
        else:
            written = await _run_blocking(
                Transmission.export_transmission_json, rows, out_path,
            )
    except Exception as exc:
        return {"status": "error", "message": f"Export failed: {exc}"}

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "output_files": [os.path.abspath(str(written or out_path))],
        "output_dir": output_dir,
    }


async def handle_transmission(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Handle direct-beam transmission requests. 直通光透过率请求处理函数。

    Actions:
      - preview: Render one image for the region picker / 取区预览
      - integrate: Integrate files over the region (+ optional ratio)
      - export: Write transmission.csv / transmission.json
      - scan_folder: Reuse the background module's image-folder scan
    """
    action = payload.get("action", "integrate")

    if action == "preview":
        return await _handle_transmission_preview(payload, send_progress, cancel_event)
    elif action == "integrate":
        return await _handle_transmission_integrate(payload, send_progress, cancel_event)
    elif action == "export":
        return await _handle_transmission_export(payload, send_progress, cancel_event)
    elif action == "scan_folder":
        return await _handle_bg_subtract_scan_folder(payload, send_progress, cancel_event)
    else:
        return {"status": "error", "message": f"Unknown action: {action}"}


async def _handle_bg_subtract_preview(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
    do_subtract: bool = False,
) -> dict[str, Any]:
    """Preview an image file (sample / background / result). 预览图像文件。

    With ``do_subtract=True`` (the ``preview_result`` action) the sample is
    actually background-subtracted before rendering, honoring ``bg_path``
    and ``transmission`` from the payload; without a loadable background it
    falls back to rendering the raw sample.
    ``do_subtract=True``（``preview_result`` 动作）时先真实扣除背景再渲染，
    使用载荷中的 ``bg_path`` 与 ``transmission``；背景不可加载时回退渲染
    原始样品图。
    """
    # Accept multiple param names for compatibility / 兼容多种参数名
    file_path = (
        payload.get("file_path")
        or payload.get("sample_path")
        or payload.get("bg_path")
        or ""
    )
    if not file_path:
        return {"status": "error", "message": "Missing file_path"}

    if not os.path.isfile(file_path):
        return {"status": "error", "message": f"File not found: {file_path}"}

    await send_progress(0.2, "Loading image...")
    load_result = await _run_blocking(ImageLoader.load, file_path)
    if isinstance(load_result, tuple):
        data = load_result[0]
    elif isinstance(load_result, dict):
        data = load_result.get("data")
    else:
        data = load_result
    if data is None:
        return {"status": "error", "message": f"Failed to load image: {file_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    if do_subtract:
        # preview_result: subtract before rendering; fall back to the raw
        # sample when no usable background is available. / preview_result：
        # 先扣除再渲染；背景不可用时回退原始样品图。
        bg_path_prev = payload.get("bg_path") or ""
        if bg_path_prev and os.path.isfile(bg_path_prev):
            await send_progress(0.4, "Subtracting background...")
            bg_result = await _run_blocking(ImageLoader.load, bg_path_prev)
            if isinstance(bg_result, tuple):
                bg_data = bg_result[0]
            elif isinstance(bg_result, dict):
                bg_data = bg_result.get("data")
            else:
                bg_data = bg_result
            if bg_data is not None:
                try:
                    transmission = float(payload.get("transmission", 1.0))
                except (TypeError, ValueError):
                    transmission = 1.0
                if transmission <= 0:
                    transmission = 1.0
                data = await _run_blocking(
                    BgSubtractor.subtract_with_reference,
                    data, bg_data, transmission,
                )
        if cancel_event.is_set():
            return {"status": "cancelled", "message": "Cancelled by user"}

    await send_progress(0.6, "Rendering preview...")
    stats = ImageRenderer.compute_stats(data)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))

    cmap = payload.get("cmap", "viridis") or "viridis"
    use_log = bool(payload.get("use_log", False))
    clim_min = payload.get("clim_min")
    clim_max = payload.get("clim_max")
    if clim_min is not None and clim_max is not None:
        clim = (float(clim_min), float(clim_max))
    else:
        clim = auto_clim

    render_settings = {
        "cmap": cmap,
        "use_log": use_log,
        "clim": clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, data, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(data.shape[-1]),
        "height": int(data.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(data.shape),
            "dtype": str(data.dtype),
            "min": float(np.nanmin(data)),
            "max": float(np.nanmax(data)),
        },
    }


async def handle_bg_subtract(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Handle background subtraction requests. 背景扣除请求处理函数。

    Actions:
      - subtract: Single file subtraction (sample / T - background)
      - preview_sample / preview_background / preview_result: Preview image file
      - ionchamber_match: Auto-match ionchamber files to data files
      - transmission_log_parse: Parse a position-numbered transmission log (text)
      - transmission_file_match: Match an imported transmission CSV/JSON to data files
      - batch: Batch process a folder of files
      - scan_folder: Scan folder and return list of image files
    """
    action = payload.get("action", "subtract")

    if action == "subtract":
        return await _handle_bg_subtract_single(payload, send_progress, cancel_event)
    elif action == "preview_result":
        # Result preview must render the SUBTRACTED image, not the raw sample
        # (legacy behaviour rendered the sample untouched, which masked the
        # missing export and showed the wrong panel). / 结果预览必须渲染扣除
        # 后的图像，而非原图（旧行为原样渲染样品图，既掩盖了不导出缺陷，
        # 面板显示也是错的）。
        return await _handle_bg_subtract_preview(
            payload, send_progress, cancel_event, do_subtract=True,
        )
    elif action in ("preview_sample", "preview_background"):
        return await _handle_bg_subtract_preview(payload, send_progress, cancel_event)
    elif action == "ionchamber_match":
        return await _handle_bg_ionchamber_match(payload, send_progress, cancel_event)
    elif action == "log_ct0_parse":
        return await _handle_bg_log_ct0_parse(payload, send_progress, cancel_event)
    elif action == "log_ct0_transmission":
        return await _handle_bg_log_ct0_transmission(payload, send_progress, cancel_event)
    elif action == "transmission_log_parse":
        return await _handle_bg_transmission_log_parse(payload, send_progress, cancel_event)
    elif action == "transmission_file_match":
        return await _handle_bg_transmission_file_match(
            payload, send_progress, cancel_event,
        )
    elif action == "batch":
        return await _handle_bg_subtract_batch(payload, send_progress, cancel_event)
    elif action == "scan_folder":
        return await _handle_bg_subtract_scan_folder(payload, send_progress, cancel_event)
    else:
        return {"status": "error", "message": f"Unknown action: {action}"}


# ---------------------------------------------------------------------------
# PONI importer handler / PONI导入器处理函数
# ---------------------------------------------------------------------------


async def _handle_poni_importer_parse(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Parse a PONI file and extract geometry parameters. 解析PONI文件并提取几何参数。"""
    await send_progress(0.0, "Loading PONI file...")
    file_path = payload.get("filePath") or payload.get("file_path", "")

    if not file_path:
        return {"status": "error", "message": "Missing file_path"}

    if not os.path.isfile(file_path):
        return {"status": "error", "message": f"File not found: {file_path}"}

    await send_progress(0.5, "Parsing PONI file...")
    poni_data = await _run_blocking(PoniImporter.parse_poni_file, file_path)

    if poni_data is None:
        return {"status": "error", "message": "Failed to parse PONI file"}

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "poni_data": poni_data,
    }


async def _handle_poni_importer_export(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Export PONI data to various formats. 导出PONI数据为各种格式。"""
    await send_progress(0.0, "Preparing export...")
    poni_data = payload.get("poni_data")
    export_format = payload.get("format", "json")

    if not poni_data:
        return {"status": "error", "message": "Missing poni_data"}

    # export_to_poni always emits a valid `Detector:` line: a registered
    # pyFAI name when one is given, otherwise the generic `Detector` class
    # configured with pixel1/pixel2 (+ optional max_shape). The only hard
    # precondition is a usable pixel size for that generic fallback, so we
    # validate that instead of requiring a preset detector name — this lets
    # users export a custom (non-registry) detector from the PONI importer.
    if export_format == "poni":
        pixel_size = poni_data.get("pixel_size")
        try:
            pixel_ok = pixel_size is not None and float(pixel_size) > 0
        except (TypeError, ValueError):
            pixel_ok = False
        if not pixel_ok:
            return {
                "status": "error",
                "message": (
                    "Missing or invalid pixel_size — enter a pixel size in "
                    "the PONI importer before exporting a .poni file."
                ),
            }

    await send_progress(0.5, "Exporting...")

    try:
        result: dict[str, Any] = {"status": "ok"}

        if export_format == "json":
            json_str = await _run_blocking(PoniImporter.export_to_json, poni_data)
            result["exported_content"] = json_str
        elif export_format == "poni":
            # Prefer output_path; fall back to output_dir + timestamped name.
            # v0.3.0 hardening: both go through the output-path choke point;
            # the fallback name is a server-side literal, so a validated
            # output_dir + literal join stays inside the allowed root.
            output_path = validated_output_path_optional(
                payload.get("output_path"), field="output_path"
            )
            if not output_path:
                output_dir = validated_output_path_optional(
                    payload.get("output_dir") or payload.get("outputDir") or "",
                    field="output_dir",
                )
                if output_dir:
                    import time
                    default_name = f"calibration_{int(time.time())}.poni"
                    output_path = os.path.join(output_dir, default_name)
                else:
                    # WEB MODE (2026-11-04): no save dialog — write into the
                    # session's temporary tree so the renderer can fetch it
                    # through /api/download. The old literal "exported.poni"
                    # landed in the SERVER CWD, unreachable from the browser.
                    # 浏览器模式（2026-11-04）：没有保存对话框，写入会话临时目录
                    # 供前端经 /api/download 取回；旧的 "exported.poni" 落在
                    # 服务器当前目录，浏览器取不到。
                    exports_dir = _session_exports_dir(payload)
                    if exports_dir is None:
                        output_path = "exported.poni"
                    else:
                        import time
                        output_path = str(
                            exports_dir / f"calibration_{int(time.time())}.poni"
                        )
            exported_path = await _run_blocking(PoniImporter.export_to_poni, poni_data, output_path)
            result["exported_path"] = exported_path
        elif export_format == "params":
            manual_params = await _run_blocking(PoniImporter.export_to_manual_params, poni_data)
            result["exported_params"] = manual_params
        else:
            return {"status": "error", "message": f"Unknown format: {export_format}"}

        await send_progress(1.0, "Complete")
        return result

    except Exception as exc:
        return {"status": "error", "message": f"Export failed: {str(exc)}"}


async def handle_poni_importer(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Handle PONI importer requests. PONI导入器请求处理函数。

    Actions:
      - parse: Parse a .poni file and extract parameters
      - export: Export PONI data to JSON/poni/params format
      - probe_image: Read image shape from EDF/TIFF/HDF5 (incl. 4D HDF5)
      - match_detector: Look up a pyFAI detector by 2-D image shape
    """
    action = payload.get("action", "parse")

    if action == "parse":
        return await _handle_poni_importer_parse(payload, send_progress, cancel_event)
    elif action == "export":
        return await _handle_poni_importer_export(payload, send_progress, cancel_event)
    elif action == "probe_image":
        return await _handle_poni_importer_probe_image(payload, send_progress, cancel_event)
    elif action == "match_detector":
        return await _handle_poni_importer_match_detector(payload, send_progress, cancel_event)
    else:
        return {"status": "error", "message": f"Unknown action: {action}"}


async def _handle_poni_importer_probe_image(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Read the 2-D image shape from an EDF/TIFF/HDF5 file for detector matching.

    For HDF5, scans datasets (handling 4-D `frames×channels×rows×cols`) and
    returns all image-like datasets so the user can pick one. For EDF/TIFF,
    returns the single image's (rows, cols) directly.
    / 从 EDF/TIFF/HDF5 读取图像形状供探测器匹配。"""
    await send_progress(0.0, "Probing image...")
    fpath = payload.get("filePath") or payload.get("file_path") or ""
    if not fpath:
        return {"status": "error", "message": "Missing filePath"}
    if not os.path.isfile(fpath):
        return {"status": "error", "message": f"File not found: {fpath}"}

    ext = os.path.splitext(fpath)[1].lower()

    if ext in {".h5", ".hdf5"}:
        await send_progress(0.4, "Scanning HDF5 datasets...")
        try:
            datasets = await _run_blocking(H5Handler.find_datasets, fpath)
        except Exception as exc:
            return {"status": "error", "message": f"Failed to read HDF5: {exc}"}
        entries = _serialize_h5_datasets(datasets)
        # Attach per-dataset (rows, cols) for the frontend to feed back into
        # match_detector without re-reading the file.
        for entry in entries:
            shape = entry.get("shape") or []
            if len(shape) >= 2:
                entry["height"] = int(shape[-2])
                entry["width"] = int(shape[-1])
        if not entries:
            return {"status": "error", "message": "No image datasets found in HDF5"}
        default_path = H5Handler.pick_default_dataset([item["path"] for item in entries])
        await send_progress(1.0, "Complete")
        return {
            "status": "ok",
            "isH5": True,
            "datasets": entries,
            "default_path": default_path,
        }

    # EDF / TIFF
    await send_progress(0.5, "Reading image header...")
    try:
        probe_meta = await _run_blocking(ImageLoader.probe, fpath)
    except Exception as exc:
        return {"status": "error", "message": f"Failed to probe image: {exc}"}
    height = int(probe_meta.get("height", 0) or 0)
    width = int(probe_meta.get("width", 0) or 0)
    n_frames = int(probe_meta.get("n_frames", 1) or 1)
    if height <= 0 or width <= 0:
        return {"status": "error", "message": "Could not determine image dimensions"}
    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "isH5": False,
        "shape": [height, width],
        "height": height,
        "width": width,
        "n_frames": n_frames,
    }


async def _handle_poni_importer_match_detector(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Look up a pyFAI-registered detector by 2-D image shape.
    / 根据图像形状查找 pyFAI 注册的探测器。"""
    await send_progress(0.2, "Matching detector...")
    shape = payload.get("shape")
    if shape is None:
        return {"status": "error", "message": "Missing shape"}
    try:
        matched = await _run_blocking(PoniImporter.match_detector_by_shape, shape)
    except Exception as exc:
        return {"status": "error", "message": f"Detector match failed: {exc}"}
    await send_progress(1.0, "Complete")
    return {"status": "ok", "matched": matched}


# ---------------------------------------------------------------------------
# Image Math handler / 图像运算处理函数
# ---------------------------------------------------------------------------


async def _handle_image_math_compute(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Compute image arithmetic: result = image1 * factor1 ± image2 * factor2.
    计算图像运算：result = image1 * factor1 ± image2 * factor2。"""
    await send_progress(0.0, "Loading image 1...")
    image1_path = payload.get("image1_path", "")
    image2_path = payload.get("image2_path", "")
    factor1 = float(payload.get("factor1", 1.0))
    factor2 = float(payload.get("factor2", 1.0))
    operation = payload.get("operation", "subtract")

    if not image1_path:
        return {"status": "error", "message": "Missing image1_path"}
    if not image2_path:
        return {"status": "error", "message": "Missing image2_path"}

    # Load image 1 / 加载图像1
    img1_result = await _run_blocking(ImageLoader.load, image1_path)
    if isinstance(img1_result, tuple):
        img1_data = img1_result[0]
    elif isinstance(img1_result, dict):
        img1_data = img1_result.get("data")
    else:
        img1_data = img1_result
    if img1_data is None:
        return {"status": "error", "message": f"Failed to load image1: {image1_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Load image 2 / 加载图像2
    await send_progress(0.3, "Loading image 2...")
    img2_result = await _run_blocking(ImageLoader.load, image2_path)
    if isinstance(img2_result, tuple):
        img2_data = img2_result[0]
    elif isinstance(img2_result, dict):
        img2_data = img2_result.get("data")
    else:
        img2_data = img2_result
    if img2_data is None:
        return {"status": "error", "message": f"Failed to load image2: {image2_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Perform arithmetic / 执行运算
    await send_progress(0.6, "Computing image arithmetic...")
    result = await _run_blocking(
        ImageMath.image_arithmetic, img1_data, img2_data, factor1, factor2, operation,
    )

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Render preview PNG / 渲染预览PNG
    await send_progress(0.8, "Rendering preview...")
    stats = ImageRenderer.compute_stats(result)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))
    render_settings = {
        "cmap": "viridis",
        "use_log": False,
        "clim": auto_clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, result, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(result.shape[-1]),
        "height": int(result.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(result)),
            "max": float(np.nanmax(result)),
        },
    }


async def _handle_image_math_save(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Compute image arithmetic and save the result to disk.
    计算图像运算并将结果保存到磁盘。

    Saves to ``<output_dir>/<image1_stem>_<operation>_<image2_stem>.<ext>`` in
    the format given by ``output_format`` (h5 / edf / tif).
    按 ``output_format``（h5 / edf / tif）格式保存到
    ``<output_dir>/<image1主名>_<运算>_<image2主名>.<扩展名>``。
    """
    await send_progress(0.0, "Loading image 1...")
    image1_path = payload.get("image1_path", "")
    image2_path = payload.get("image2_path", "")
    factor1 = float(payload.get("factor1", 1.0))
    factor2 = float(payload.get("factor2", 1.0))
    operation = payload.get("operation", "subtract")
    output_dir = validated_output_path_optional(payload.get("output_dir", ""), field="output_dir")
    output_format = payload.get("output_format", "tif")

    if not image1_path:
        return {"status": "error", "message": "Missing image1_path"}
    if not image2_path:
        return {"status": "error", "message": "Missing image2_path"}
    if not output_dir:
        return {"status": "error", "message": "Missing output_dir"}

    # Load image 1 / 加载图像1
    img1_result = await _run_blocking(ImageLoader.load, image1_path)
    if isinstance(img1_result, tuple):
        img1_data = img1_result[0]
    elif isinstance(img1_result, dict):
        img1_data = img1_result.get("data")
    else:
        img1_data = img1_result
    if img1_data is None:
        return {"status": "error", "message": f"Failed to load image1: {image1_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Load image 2 / 加载图像2
    await send_progress(0.3, "Loading image 2...")
    img2_result = await _run_blocking(ImageLoader.load, image2_path)
    if isinstance(img2_result, tuple):
        img2_data = img2_result[0]
    elif isinstance(img2_result, dict):
        img2_data = img2_result.get("data")
    else:
        img2_data = img2_result
    if img2_data is None:
        return {"status": "error", "message": f"Failed to load image2: {image2_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Perform arithmetic / 执行运算
    await send_progress(0.6, "Computing image arithmetic...")
    result = await _run_blocking(
        ImageMath.image_arithmetic, img1_data, img2_data, factor1, factor2, operation,
    )

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Save result in requested format / 以请求格式保存结果
    await send_progress(0.8, "Saving result...")
    os.makedirs(output_dir, exist_ok=True)
    img1_stem = os.path.splitext(os.path.basename(image1_path))[0]
    img2_stem = os.path.splitext(os.path.basename(image2_path))[0]
    out_name = f"{img1_stem}_{operation}_{img2_stem}.{output_format}"
    out_path = os.path.join(output_dir, out_name)

    # Replace NaN/Inf with 0 before writing (fabio cannot handle them)
    # 写入前将 NaN/Inf 替换为 0（fabio 无法处理这些值）
    save_arr = np.nan_to_num(result, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    if output_format == "edf":
        def _save_edf(path: str, data: Any) -> None:
            import fabio
            fabio.edfimage.EdfImage(data=data).write(path)
        await _run_blocking(_save_edf, out_path, save_arr)
    elif output_format == "tif":
        def _save_tif(path: str, data: Any) -> None:
            import fabio
            fabio.tifimage.TifImage(data=data).write(path)
        await _run_blocking(_save_tif, out_path, save_arr)
    else:  # h5 / hdf5
        def _save_h5(path: str, data: Any) -> None:
            import h5py
            with h5py.File(path, "w") as hf:
                hf.create_dataset("data", data=data, compression="gzip")
        await _run_blocking(_save_h5, out_path, save_arr)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "output_path": out_path,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(result)),
            "max": float(np.nanmax(result)),
        },
    }


async def _handle_image_math_preview(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Preview an image file for image math. 预览图像运算中的图像文件。"""
    file_path = (
        payload.get("file_path")
        or payload.get("image1_path")
        or payload.get("image2_path")
        or ""
    )
    if not file_path:
        return {"status": "error", "message": "Missing file_path"}

    if not os.path.isfile(file_path):
        return {"status": "error", "message": f"File not found: {file_path}"}

    await send_progress(0.2, "Loading image...")
    load_result = await _run_blocking(ImageLoader.load, file_path)
    if isinstance(load_result, tuple):
        data = load_result[0]
    elif isinstance(load_result, dict):
        data = load_result.get("data")
    else:
        data = load_result
    if data is None:
        return {"status": "error", "message": f"Failed to load image: {file_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    await send_progress(0.6, "Rendering preview...")
    stats = ImageRenderer.compute_stats(data)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))

    cmap = payload.get("cmap", "viridis") or "viridis"
    use_log = bool(payload.get("use_log", False))
    clim_min = payload.get("clim_min")
    clim_max = payload.get("clim_max")
    if clim_min is not None and clim_max is not None:
        clim = (float(clim_min), float(clim_max))
    else:
        clim = auto_clim

    render_settings = {
        "cmap": cmap,
        "use_log": use_log,
        "clim": clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, data, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(data.shape[-1]),
        "height": int(data.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(data.shape),
            "dtype": str(data.dtype),
            "min": float(np.nanmin(data)),
            "max": float(np.nanmax(data)),
        },
    }


async def _handle_image_math_preview_result(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Compute and preview the arithmetic result. 计算并预览运算结果。"""
    image1_path = payload.get("image1_path", "")
    image2_path = payload.get("image2_path", "")
    factor1 = float(payload.get("factor1", 1.0))
    factor2 = float(payload.get("factor2", 1.0))
    operation = payload.get("operation", "subtract")

    if not image1_path:
        return {"status": "error", "message": "Missing image1_path"}
    if not image2_path:
        return {"status": "error", "message": "Missing image2_path"}

    # Load both images / 加载两张图像
    await send_progress(0.1, "Loading images...")
    img1_result = await _run_blocking(ImageLoader.load, image1_path)
    if isinstance(img1_result, tuple):
        img1_data = img1_result[0]
    elif isinstance(img1_result, dict):
        img1_data = img1_result.get("data")
    else:
        img1_data = img1_result
    if img1_data is None:
        return {"status": "error", "message": f"Failed to load image1: {image1_path}"}

    img2_result = await _run_blocking(ImageLoader.load, image2_path)
    if isinstance(img2_result, tuple):
        img2_data = img2_result[0]
    elif isinstance(img2_result, dict):
        img2_data = img2_result.get("data")
    else:
        img2_data = img2_result
    if img2_data is None:
        return {"status": "error", "message": f"Failed to load image2: {image2_path}"}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Compute / 计算
    await send_progress(0.5, "Computing...")
    result = await _run_blocking(
        ImageMath.image_arithmetic, img1_data, img2_data, factor1, factor2, operation,
    )

    # Render / 渲染
    await send_progress(0.7, "Rendering preview...")
    stats = ImageRenderer.compute_stats(result)
    auto_clim = (stats.get("autoMin", 0.0), stats.get("autoMax", 1.0))

    cmap = payload.get("cmap", "viridis") or "viridis"
    use_log = bool(payload.get("use_log", False))
    clim_min = payload.get("clim_min")
    clim_max = payload.get("clim_max")
    if clim_min is not None and clim_max is not None:
        clim = (float(clim_min), float(clim_max))
    else:
        clim = auto_clim

    render_settings = {
        "cmap": cmap,
        "use_log": use_log,
        "clim": clim,
    }
    png_bytes = await _run_blocking(ImageRenderer.render_png, result, render_settings)

    await send_progress(1.0, "Complete")
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(result.shape[-1]),
        "height": int(result.shape[-2]),
        "stats": stats,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(result)),
            "max": float(np.nanmax(result)),
        },
    }


async def handle_image_math(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Handle image math (arithmetic) requests. 图像运算（算术）请求处理函数。

    Actions:
      - compute: Load two images, perform arithmetic, return stats + preview PNG
      - save: Compute and save the result to output_dir in the requested format
      - preview_image1: Preview image1 file
      - preview_image2: Preview image2 file
      - preview_result: Compute and preview the arithmetic result
    """
    action = payload.get("action", "compute")

    if action == "compute":
        return await _handle_image_math_compute(payload, send_progress, cancel_event)
    elif action == "save":
        return await _handle_image_math_save(payload, send_progress, cancel_event)
    elif action in ("preview_image1", "preview_image2"):
        return await _handle_image_math_preview(payload, send_progress, cancel_event)
    elif action == "preview_result":
        return await _handle_image_math_preview_result(payload, send_progress, cancel_event)
    else:
        return {"status": "error", "message": f"Unknown action: {action}"}


# ---------------------------------------------------------------------------
# Image Stitch handler / 图像拼接处理函数
# ---------------------------------------------------------------------------


def _build_stitch_image_list(
    payload: dict[str, Any],
) -> tuple[list[dict[str, Any]], str]:
    """Extract and validate the images list from a stitch payload.
    从拼接请求 payload 中提取并校验 images 列表。

    Each entry is normalized to absolute micron offsets; the caller is
    responsible for converting relative offsets to absolute before sending
    (frontend performs relative→absolute accumulation).
    每项归一化为绝对微米偏移；调用方负责在发送前将相对偏移转换为绝对偏移
    （前端完成相对→绝对的累加）。

    Returns (images_list, error_message). On error, images_list is empty.
    返回 (images_list, error_message)；出错时 images_list 为空。
    """
    raw_images = payload.get("images") or payload.get("image_list") or []
    if not isinstance(raw_images, list) or len(raw_images) < 2:
        return [], (
            "At least 2 images required. "
            "至少需要 2 张图像。"
        )

    strategy = str(payload.get("strategy", "mean")).lower()
    normalized: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_images):
        if not isinstance(item, dict):
            return [], f"image #{idx + 1}: invalid entry (not an object). 第 {idx + 1} 张图：条目格式无效。"
        path = item.get("path") or item.get("file_path") or ""
        if not path:
            return [], f"image #{idx + 1}: missing path. 第 {idx + 1} 张图：缺少文件路径。"
        pixel_size_um = item.get("pixel_size_um")
        if pixel_size_um is None or float(pixel_size_um) <= 0:
            return [], (
                f"image #{idx + 1}: pixel_size_um must be > 0. "
                f"第 {idx + 1} 张图：pixel_size_um 必须 > 0。"
            )
        # Offsets are already absolute microns (frontend converts relative→absolute).
        # 偏移已是绝对微米值（前端已将相对偏移转换为绝对）。
        off_x_um = float(item.get("offset_x_um", 0.0) or 0.0)
        off_y_um = float(item.get("offset_y_um", 0.0) or 0.0)
        normalized.append({
            "path": str(path),
            "pixel_size_um": float(pixel_size_um),
            "offset_x_um": off_x_um,
            "offset_y_um": off_y_um,
        })

    return normalized, strategy


async def _load_stitch_images(
    images_meta: list[dict[str, Any]],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> tuple[list[tuple[Any, float, float, float]], str]:
    """Load all stitch images, returning (loaded, error_message).
    加载所有拼接图像，返回 (loaded, error_message)。

    On success loaded is a list of (data, pixel_size_um, off_x_um, off_y_um).
    成功时 loaded 为 [(data, pixel_size_um, off_x_um, off_y_um), ...]。
    """
    loaded: list[tuple[Any, float, float, float]] = []
    n = len(images_meta)
    for idx, meta in enumerate(images_meta):
        if cancel_event.is_set():
            return [], "Cancelled by user"
        await send_progress(
            float(idx) / float(n) * 0.5,
            f"Loading image {idx + 1}/{n}...",
        )
        load_result = await _run_blocking(ImageLoader.load, meta["path"])
        if isinstance(load_result, tuple):
            data = load_result[0]
        elif isinstance(load_result, dict):
            data = load_result.get("data")
        else:
            data = load_result
        if data is None:
            return [], f"Failed to load image #{idx + 1}: {meta['path']}"
        loaded.append((data, meta["pixel_size_um"], meta["offset_x_um"], meta["offset_y_um"]))
    return loaded, ""


def _resolve_stitch_clim(payload: dict[str, Any], stats: dict[str, float]) -> tuple[float, float]:
    """Resolve contrast limits. Uses correct stats keys (min, adjustedMax),
    avoiding the legacy autoMin/autoMax typo found elsewhere.
    解析对比度上下限。使用正确的统计键（min、adjustedMax），
    避免他处遗留的 autoMin/autoMax 错误。
    """
    clim_min = payload.get("clim_min")
    clim_max = payload.get("clim_max")
    if clim_min is not None and clim_max is not None:
        return (float(clim_min), float(clim_max))
    # Correct keys: compute_stats returns min/adjustedMax (not autoMin/autoMax).
    # 正确键名：compute_stats 返回 min/adjustedMax（非 autoMin/autoMax）。
    return (float(stats.get("min", 0.0)), float(stats.get("adjustedMax", 1.0)))


async def _handle_image_stitch_compute(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Stitch multiple images into one large canvas and return a preview PNG.
    将多张图像拼接为一张大画布并返回预览 PNG。"""
    images_meta, strategy = _build_stitch_image_list(payload)
    if not images_meta:
        return {"status": "error", "message": strategy}

    loaded, err = await _load_stitch_images(images_meta, send_progress, cancel_event)
    if err:
        if err == "Cancelled by user":
            return {"status": "cancelled", "message": err}
        return {"status": "error", "message": err}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Perform stitching / 执行拼接
    await send_progress(0.6, "Stitching images...")
    try:
        result, meta = await _run_blocking(ImageStitch.stitch, loaded, strategy)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Render preview PNG / 渲染预览 PNG
    await send_progress(0.85, "Rendering preview...")
    stats = ImageRenderer.compute_stats(result)
    cmap = payload.get("cmap", "viridis") or "viridis"
    use_log = bool(payload.get("use_log", False))
    clim = _resolve_stitch_clim(payload, stats)
    render_settings = {"cmap": cmap, "use_log": use_log, "clim": clim}
    png_bytes = await _run_blocking(ImageRenderer.render_png, result, render_settings)

    await send_progress(1.0, "Complete")
    finite = result[np.isfinite(result)]
    return {
        "status": "ok",
        "__binary_png__": png_bytes,
        "mime": "image/png",
        "width": int(result.shape[-1]),
        "height": int(result.shape[-2]),
        "stats": stats,
        "stitch_meta": meta,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(finite)) if finite.size else 0.0,
            "max": float(np.nanmax(finite)) if finite.size else 0.0,
        },
    }


async def _handle_image_stitch_save(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Stitch images and save the result to disk.
    拼接图像并将结果保存到磁盘。

    Saves to ``<output_dir>/stitched.<ext>`` (or output_path if provided),
    in the format given by ``output_format`` (h5 / edf / tif).
    按 ``output_format``（h5 / edf / tif）保存到
    ``<output_dir>/stitched.<ext>``（若提供 output_path 则用其值）。
    """
    images_meta, strategy = _build_stitch_image_list(payload)
    if not images_meta:
        return {"status": "error", "message": strategy}

    output_dir = validated_output_path_optional(payload.get("output_dir", ""), field="output_dir")
    output_format = payload.get("output_format", "tif")
    output_path = validated_output_path_optional(payload.get("output_path"), field="output_path")
    if not output_path:
        if not output_dir:
            return {"status": "error", "message": "Missing output_dir or output_path"}
        output_path = os.path.join(output_dir, f"stitched.{output_format}")

    loaded, err = await _load_stitch_images(images_meta, send_progress, cancel_event)
    if err:
        if err == "Cancelled by user":
            return {"status": "cancelled", "message": err}
        return {"status": "error", "message": err}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    await send_progress(0.6, "Stitching images...")
    try:
        result, meta = await _run_blocking(ImageStitch.stitch, loaded, strategy)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}

    if cancel_event.is_set():
        return {"status": "cancelled", "message": "Cancelled by user"}

    # Save / 保存（写入前将 NaN/Inf 替换为 0，fabio 无法处理这些值）
    await send_progress(0.85, "Saving result...")
    save_arr = np.nan_to_num(result, nan=0.0, posinf=0.0, neginf=0.0).astype(np.float32)

    def _save(_path: str, _data: Any, _fmt: str) -> None:
        if _fmt == "edf":
            import fabio
            fabio.edfimage.EdfImage(data=_data).write(_path)
        elif _fmt == "tif":
            import fabio
            fabio.tifimage.TifImage(data=_data).write(_path)
        else:  # h5 / hdf5
            import h5py
            with h5py.File(_path, "w") as hf:
                hf.create_dataset("data", data=_data, compression="gzip")

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)
    await _run_blocking(_save, output_path, save_arr, output_format)

    await send_progress(1.0, "Complete")
    finite = result[np.isfinite(result)]
    return {
        "status": "ok",
        "output_path": output_path,
        "stitch_meta": meta,
        "result": {
            "shape": list(result.shape),
            "dtype": str(result.dtype),
            "min": float(np.nanmin(finite)) if finite.size else 0.0,
            "max": float(np.nanmax(finite)) if finite.size else 0.0,
        },
    }


async def handle_image_stitch(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Handle image stitching requests. 图像拼接请求处理函数。

    Actions:
      - compute: Load images, stitch into one canvas, return preview PNG
      - save: Stitch and save the result to output_dir/output_path
    """
    action = payload.get("action", "compute")

    if action == "compute":
        return await _handle_image_stitch_compute(payload, send_progress, cancel_event)
    elif action == "save":
        return await _handle_image_stitch_save(payload, send_progress, cancel_event)
    else:
        return {"status": "error", "message": f"Unknown action: {action}"}


async def _orientation_load_context(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
    fpath: str | None = None,
) -> tuple[Any, Any, Any, dict[str, Any], str | None]:
    """Load integrator + image + mask ONCE for orientation analysis.
    为取向分析一次性加载积分器 + 图像 + 掩膜。

    The context is reused across the primary ring and every Wilchinsky
    reflection ring, so the image is read and masked only once per file.
    上下文在主环带与各 Wilchinsky 反射环带之间复用，每张图像只读取与掩膜一次。
    Returns (ai, data, mask, meta, error); error is None on success.
    返回 (ai, data, mask, meta, error)；成功时 error 为 None。
    """
    await send_progress(0.1, "Loading geometry... / 加载几何...")
    geo = payload.get("geometry", {})
    if geo.get("poni_path"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_poni_path, geo["poni_path"])
    elif geo.get("manual"):
        ai, cx, cy = await _run_blocking(IntegratorFactory.from_manual_params, **geo["manual"])
    else:
        return None, None, None, {}, "No geometry parameters / 无几何参数"
    if ai is None:
        return None, None, None, {}, "Failed to create integrator / 积分器创建失败"

    if fpath is None:
        files = payload.get("files", [])
        if not files:
            return None, None, None, {}, "No files / 无文件"
        fpath = files[0]
    if cancel_event.is_set():
        raise asyncio.CancelledError()
    await send_progress(0.35, f"Loading {fpath} / 加载 {fpath}")
    try:
        data, dead_mask, meta = await _run_blocking(
            ImageLoader.load, fpath,
            payload.get("h5_dataset_path"), payload.get("h5_channel"),
            payload.get("frame_index", 0),
        )
    except Exception as exc:
        return None, None, None, {}, f"Failed to load image: {exc} / 图像加载失败：{exc}"
    if data is None:
        return None, None, None, {}, "No data loaded / 无数据"

    opts = payload.get("options", {})
    custom_mask = None
    custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
    if custom_mask_path:
        custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))
    mask = await _run_blocking(
        MaskBuilder.build, data,
        payload.get("valid_min", 0.0), payload.get("valid_max", 1e10),
        dead_mask, custom_mask,
    )
    return ai, data, mask, meta, None


def _orientation_integrate_ring(
    ai: Any, data: Any, mask: Any, opts: dict[str, Any],
    radial_range: tuple[float, float] | None = None,
) -> tuple[Any, Any]:
    """Integrate one azimuthal I(χ) ring on an already-loaded context.
    在已加载的上下文上积分一条方位角 I(χ) 环带。

    radial_range overrides opts radial_min/max — used for the per-Wilchinsky-
    reflection rings, each centered on its own (hkl) peak.
    radial_range 覆盖 opts 的 radial_min/max——用于各 Wilchinsky 反射环带，
    每条环带对准各自 (hkl) 衍射环。
    """
    kw: dict[str, Any] = {
        "data": data,
        "npt": opts.get("npt", 360),
        "npt_rad": opts.get("npt_rad", 100),
        "unit": opts.get("unit", "chi_deg"),
        "radial_unit": opts.get("radial_unit", "q_nm^-1"),
        "mask": mask.astype(np.uint8),
        "method": opts.get("method", "splitpixel"),
    }
    azimuth_min = opts.get("azimuth_min")
    azimuth_max = opts.get("azimuth_max")
    if azimuth_min is not None and azimuth_max is not None:
        kw["azimuth_range"] = (float(azimuth_min), float(azimuth_max))
    if radial_range is not None:
        kw["radial_range"] = (float(radial_range[0]), float(radial_range[1]))
    else:
        radial_min = opts.get("radial_min")
        radial_max = opts.get("radial_max")
        if radial_min is not None and radial_max is not None:
            kw["radial_range"] = (float(radial_min), float(radial_max))
    res = ai.integrate_radial(**kw)
    return _drop_empty_bins(res, opts.get("drop_empty_bins", True))


def _wilchinsky_ring_ranges(payload: dict[str, Any]) -> list[tuple[float, float] | None]:
    """Wilchinsky rings needing auto-integration (no manual cos²).
    需要自动积分的 Wilchinsky 环带（未手动给 cos²）。

    One radial range per reflection that declares radial_min/radial_max but no
    explicit cos²; None entries keep the manual/absent value as-is.
    每个声明了 radial_min/radial_max 且未显式给 cos² 的反射返回一个径向范围；
    None 条目保持手动值/缺省不变。
    """
    w_opts = payload.get("wilchinsky") or {}
    ranges: list[tuple[float, float] | None] = []
    for ref in (w_opts.get("reflections") or []):
        rmin = ref.get("radial_min") if isinstance(ref, dict) else None
        rmax = ref.get("radial_max") if isinstance(ref, dict) else None
        has_cos2 = isinstance(ref.get("cos2"), (int, float)) if isinstance(ref, dict) else False
        if (not has_cos2 and rmin is not None and rmax is not None
                and float(rmin) < float(rmax)):
            ranges.append((float(rmin), float(rmax)))
        else:
            ranges.append(None)
    return ranges


def _wilchinsky_opts_with_curves(opts: dict[str, Any], ring_profiles: list) -> dict[str, Any]:
    """Per-file opts copy with each ring's I(χ) attached to its reflection.
    每文件一份 opts 副本，把各环带 I(χ) 挂到对应反射上。"""
    w_src = dict(opts.get("wilchinsky") or {})
    refls: list[dict[str, Any]] = []
    for ref, prof in zip(w_src.get("reflections") or [], ring_profiles):
        if prof is not None:
            chi_r, int_r = prof
            refls.append({**ref, "chi": chi_r, "intensity": int_r})
        else:
            refls.append(dict(ref))
    w_src["reflections"] = refls
    return {**opts, "wilchinsky": w_src}


async def handle_orientation_analysis(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Polymer orientation analysis handler. 聚合物取向度分析处理函数。

    Input modes / 输入模式:
      - input_mode "image": integrate an image+PONI to I(χ) first, then analyze.
        Multiple files under the SAME experimental conditions (geometry, radial
        range, methods…) run as a batch: one analysis per file + a summary.
        同一实验条件（几何、径向范围、方法…）下的多文件按批处理：逐文件分析并汇总。
        Wilchinsky reflections may each declare their own radial range
        (radial_min/radial_max): one extra I(χ) ring is integrated per
        reflection — the image is loaded once — and each ⟨cos²χ⟩ is computed
        automatically, so the chart shows a curve per reflection.
        Wilchinsky 各反射可各自声明径向范围（radial_min/radial_max）：每个反射
        额外积分一条 I(χ) 环带（图像仅加载一次），⟨cos²χ⟩ 自动求出，图表按
        反射逐条显示曲线。
      - input_mode "curves": use caller-supplied chi/intensity arrays directly.
    """
    input_mode = payload.get("input_mode", "curves")
    opts = {
        "methods": payload.get("methods", ["hermans"]),
        "geometry": payload.get("scattering_geometry", "transmission"),
        "symmetry": payload.get("symmetry", "auto"),
        "missing": payload.get("missing", "interp"),
        "background": payload.get("background", {"mode": "constant"}),
        "hermans": payload.get("hermans", {}),
        "fwhm": payload.get("fwhm", {}),
        "wilchinsky": payload.get("wilchinsky", {}),
        "crystallinity": payload.get("crystallinity"),
    }
    options = payload.get("options", {})

    if input_mode == "image":
        files = payload.get("files", []) or []
        if not files:
            return {"status": "error", "message": "No files / 无文件"}
        ring_ranges = _wilchinsky_ring_ranges(payload)
        rings_needed = "wilchinsky" in opts["methods"] and any(r is not None for r in ring_ranges)

        if len(files) == 1:
            ai, data, mask, meta, err = await _orientation_load_context(
                payload, send_progress, cancel_event,
            )
            if err:
                return {"status": "error", "message": err}
            await send_progress(0.55, "Integrating azimuthally / 方位角积分中")
            try:
                chi_list, intensity_list = _orientation_integrate_ring(ai, data, mask, options)
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                return {"status": "error",
                        "message": f"Azimuthal integration failed: {exc} / 方位角积分失败：{exc}"}
            if not chi_list or len(chi_list) < 2:
                return {"status": "error", "message": "Insufficient azimuthal data. / 方位角数据不足。"}
            file_opts = opts
            if rings_needed:
                ring_profiles: list = []
                for rng in ring_ranges:
                    if rng is None:
                        ring_profiles.append(None)
                        continue
                    await send_progress(
                        0.6,
                        f"Integrating reflection ring {rng[0]:g}–{rng[1]:g} / 积分反射环带 {rng[0]:g}–{rng[1]:g}")
                    try:
                        ring_profiles.append(
                            _orientation_integrate_ring(ai, data, mask, options, radial_range=rng))
                    except Exception as exc:  # noqa: BLE001
                        traceback.print_exc()
                        return {"status": "error",
                                "message": (f"Reflection ring {rng[0]:g}–{rng[1]:g} failed: {exc} "
                                            f"/ 反射环带积分失败：{exc}")}
                file_opts = _wilchinsky_opts_with_curves(opts, ring_profiles)
            try:
                result = await _run_blocking(
                    PolymerOrientation.analyze_orientation, chi_list, intensity_list, **file_opts)
            except ValueError as exc:
                return {"status": "error", "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                return {"status": "error", "message": f"Orientation analysis failed: {exc}"}
            await send_progress(1.0, "Complete / 完成")
            result["status"] = "ok"
            label = meta.get("filename", files[0])
            if label is not None:
                result["source_label"] = label
            return result

        # ── Batch: same conditions, one analysis per file / 批量：同条件逐文件 ──
        items: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        n = len(files)
        for i, fpath in enumerate(files):
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            base = i / n
            span = 1.0 / n

            async def _file_progress(p: float, msg: str, _b: float = base, _s: float = span) -> None:
                await send_progress(min(_b + p * _s, 0.999), f"[{i + 1}/{n}] {msg}")

            try:
                ai, data, mask, meta, err = await _orientation_load_context(
                    payload, _file_progress, cancel_event, fpath=str(fpath),
                )
                if err:
                    failed.append({"file": str(fpath), "reason": err})
                    continue
                chi_list, intensity_list = _orientation_integrate_ring(ai, data, mask, options)
                if not chi_list or len(chi_list) < 2:
                    failed.append({"file": str(fpath), "reason": "Insufficient azimuthal data / 方位角数据不足"})
                    continue
                file_opts = opts
                if rings_needed:
                    ring_profiles = []
                    for rng in ring_ranges:
                        ring_profiles.append(
                            _orientation_integrate_ring(ai, data, mask, options, radial_range=rng)
                            if rng is not None else None
                        )
                    file_opts = _wilchinsky_opts_with_curves(opts, ring_profiles)
                result = await _run_blocking(
                    PolymerOrientation.analyze_orientation, chi_list, intensity_list, **file_opts)
                result["status"] = "ok"
                result["source_label"] = meta.get("filename") or str(fpath)
                items.append(result)
            except ValueError as exc:
                failed.append({"file": str(fpath), "reason": str(exc)})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                failed.append({"file": str(fpath), "reason": f"Orientation analysis failed: {exc}"})

        await send_progress(1.0, "Complete / 完成")
        if not items:
            reasons = "; ".join(f.get("reason", "") for f in failed[:3])
            return {"status": "error", "message": f"All {n} files failed. {reasons}"}
        return {
            "status": "ok",
            "batch": True,
            "items": items,
            "failed": failed,
        }

    # Curves mode / 曲线模式
    chi_list = payload.get("chi", [])
    intensity_list = payload.get("intensity", [])
    if not chi_list or len(chi_list) < 2:
        return {"status": "error", "message": "Insufficient azimuthal data. / 方位角数据不足。"}
    try:
        result = await _run_blocking(
            PolymerOrientation.analyze_orientation, chi_list, intensity_list, **opts)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return {"status": "error", "message": f"Orientation analysis failed: {exc}"}
    await send_progress(1.0, "Complete / 完成")
    result["status"] = "ok"
    return result


# ---------------------------------------------------------------------------
# pyFAI-calib2 tool helpers (web mode) / pyFAI-calib2 工具辅助（Web 模式）
# ---------------------------------------------------------------------------

def _pyfai_current_env() -> dict[str, Any]:
    """Probe pyFAI + Qt binding in the CURRENT interpreter (the backend env).

    在当前解释器（即后端环境）中探测 pyFAI 与 Qt 绑定。Web 模式下后端即用户的
    Python 环境——pyFAI 必然存在（后端依赖它），缺少的通常是 Qt 绑定。
    """
    info: dict[str, Any] = {"available": False, "version": None, "calib2Path": None, "hasQtBinding": False}
    try:
        import pyFAI  # noqa: F401
        info["version"] = getattr(pyFAI, "version", None) or getattr(pyFAI, "__version__", None)
        info["available"] = True
    except Exception:
        return info
    for mod in ("PySide6", "PyQt6", "PyQt5"):
        try:
            __import__(f"{mod}.QtWidgets")
            info["hasQtBinding"] = True
            break
        except Exception:
            continue
    return info


async def handle_check_pyfai(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Web-mode pyFAI availability check. Web 模式 pyFAI 可用性检查。

    The single (current) interpreter is reported as the "system" environment;
    there is no embedded runtime in web mode.
    单一（当前）解释器报告为 system 环境；Web 模式没有内嵌运行时。
    """
    await send_progress(0.3, "Checking pyFAI... / 正在检查 pyFAI...")
    cur = await _run_blocking(_pyfai_current_env)
    unavailable = {"available": False, "version": None, "calib2Path": None, "hasQtBinding": False}
    overall = "system_only" if cur["available"] else "not_found"
    await send_progress(1.0, "Complete / 完成")
    return {"status": "ok", "embedded": unavailable, "system": cur, "overall": overall}


async def handle_launch_pyfai(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Launch pyFAI-calib2 from the backend interpreter (desktop loopback only).

    从后端解释器启动 pyFAI-calib2（仅桌面回环链路）。服务器（web）模式明确
    禁用：GUI 进程只会出现在服务器主机上，浏览器端既看不到也无法操作。
    """
    if not bool(payload.get("_is_desktop", False)):
        return {
            "status": "error",
            "code": "DESKTOP_ONLY",
            "message": (
                "pyFAI-calib2 launcher is desktop-only and disabled in server mode; "
                "use the exported launcher script on your own machine instead. "
                "/ pyFAI-calib2 启动器仅桌面版可用（服务器模式已禁用），"
                "请使用「导出启动脚本」在本机运行。"
            ),
        }
    import subprocess as _sp

    cur = await _run_blocking(_pyfai_current_env)
    if not cur["available"]:
        return {"status": "error", "message": "pyFAI is not available in the backend environment. / 后端环境中不可用。"}
    if not cur["hasQtBinding"]:
        return {
            "status": "error",
            "message": (
                "pyFAI-calib2 needs a Qt binding (PySide6/PyQt6/PyQt5) which is "
                "missing in this environment. Install via: pip install PySide6 "
                "/ 缺少 Qt 绑定，请运行: pip install PySide6"
            ),
        }

    await send_progress(0.4, "Launching pyFAI-calib2... / 正在启动...")
    # stderr → temp log file (NOT a pipe): an unread PIPE blocks the child
    # once its 64 KB buffer fills, and a pipe ties calib2 to this backend's
    # lifetime. The file keeps the early-failure message readable.
    # stderr → 临时日志文件（而非管道）：不读取的 PIPE 会在 64KB 缓冲写满后
    # 阻塞子进程，且管道会把 calib2 绑定到本后端的生存期。文件仍可读取
    # 早期失败信息。
    log_path = os.path.join(tempfile.gettempdir(), f"x-fais-calib2-{int(time.time())}.log")
    try:
        err_fh = open(log_path, "ab")
        try:
            kwargs: dict[str, Any] = {
                "stdin": _sp.DEVNULL,
                "stdout": _sp.DEVNULL,
                "stderr": err_fh,
            }
            if sys.platform == "win32":
                kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            else:
                kwargs["start_new_session"] = True
            proc = _sp.Popen([sys.executable, "-m", "pyFAI.app.calib2"], **kwargs)
        finally:
            err_fh.close()  # child inherits the handle; parent drops its copy
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": f"Failed to launch pyFAI-calib2: {exc} / 启动失败：{exc}"}

    # Give the GUI process a moment to fail fast (e.g. Qt errors) before reporting.
    # 给 GUI 进程片刻时间以便快速失败（如 Qt 错误），再报告结果。
    await asyncio.sleep(1.2)
    if proc.poll() is not None and proc.returncode not in (0, None):
        tail = ""
        try:
            with open(log_path, "rb") as fh:
                tail = fh.read()[-400:].decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            pass
        return {"status": "error", "message": f"pyFAI-calib2 exited early ({proc.returncode}). {tail}"}

    await send_progress(1.0, "Launched / 已启动")
    return {"status": "ok"}


async def handle_install_pyfai(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Install/repair pyFAI + PySide6 into the backend env via pip (desktop only).

    通过 pip 安装/修复 pyFAI + PySide6（仅桌面回环链路）。服务器（web）模式
    明确禁用：不允许通过未鉴权 API 改动服务器 Python 环境。
    """
    if not bool(payload.get("_is_desktop", False)):
        return {
            "status": "error",
            "code": "DESKTOP_ONLY",
            "message": (
                "Installing pyFAI into the server environment is disabled in server mode. "
                "/ 服务器模式禁止改动服务器 Python 环境（安装 pyFAI 仅桌面版可用）。"
            ),
        }
    await send_progress(0.05, "Running pip install... / 正在执行 pip install...")
    try:
        proc = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
            "pyfai", "PySide6",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
    except Exception as exc:  # noqa: BLE001
        return {"status": "error", "message": f"Failed to start pip: {exc} / 无法启动 pip：{exc}"}

    chunks: list[bytes] = []
    total = 0
    assert proc.stdout is not None
    while True:
        line = await proc.stdout.readline()
        if not line:
            break
        chunks.append(line)
        total += len(line)
        await send_progress(min(0.95, 0.05 + total / 5_000_000), line.decode("utf-8", "replace").strip()[:120])
        if cancel_event.is_set():
            proc.kill()
            return {"status": "error", "message": "Cancelled / 已取消"}

    code = await proc.wait()
    output = b"".join(chunks).decode("utf-8", "replace")
    await send_progress(1.0, "Done / 完成")
    if code != 0:
        return {"status": "error", "message": output[-800:]}
    return {"status": "ok", "command": "pip install pyfai PySide6", "output": output[-2000:]}


def _generate_calib2_script() -> str:
    """Cross-platform launcher script text for pyFAI-calib2 (web mode export).

    生成 pyFAI-calib2 启动脚本文本（Web 模式导出）。
    """
    if sys.platform == "win32":
        return (
            "@echo off\r\n"
            "chcp 65001 >nul\r\n"
            "echo ============================================\r\n"
            "echo   pyFAI-calib2 launcher (X-FAIS)\r\n"
            "echo ============================================\r\n"
            "where python >nul 2>&1\r\n"
            "if %errorlevel% neq 0 (\r\n"
            "    echo [ERROR] Python not found. Install Python 3.8+ first.\r\n"
            "    pause\r\n"
            "    exit /b 1\r\n"
            ")\r\n"
            "python -c \"import pyFAI\" >nul 2>&1\r\n"
            "if %errorlevel% neq 0 (\r\n"
            "    echo [ERROR] pyFAI not installed. Run: pip install pyfai PySide6\r\n"
            "    pause\r\n"
            "    exit /b 1\r\n"
            ")\r\n"
            "python -c \"from PySide6 import QtWidgets\" >nul 2>&1\r\n"
            "if %errorlevel% neq 0 (\r\n"
            "    echo [ERROR] Qt binding missing. Run: pip install PySide6\r\n"
            "    pause\r\n"
            "    exit /b 1\r\n"
            ")\r\n"
            "echo Launching pyFAI-calib2...\r\n"
            "python -m pyFAI.app.calib2\r\n"
        )
    return (
        "#!/usr/bin/env bash\n"
        "# pyFAI-calib2 launcher (X-FAIS)\n"
        "if ! command -v python3 &>/dev/null; then\n"
        "    echo \"[ERROR] python3 not found.\"\n"
        "    exit 1\n"
        "fi\n"
        "python3 -c 'import pyFAI' &>/dev/null || { echo \"[ERROR] pyFAI missing: pip3 install pyfai PySide6\"; exit 1; }\n"
        "python3 -c 'from PySide6 import QtWidgets' &>/dev/null || { echo \"[ERROR] Qt binding missing: pip3 install PySide6\"; exit 1; }\n"
        "exec python3 -m pyFAI.app.calib2\n"
    )


async def handle_export_bat_pyfai(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Return a pyFAI-calib2 launcher script for browser download (web mode).

    返回 pyFAI-calib2 启动脚本内容供浏览器下载（Web 模式）。后端不落盘——
    由前端保存，规避任何服务端路径写入。
    """
    content = _generate_calib2_script()
    is_win = sys.platform == "win32"
    filename = "pyFAI-calib2-launcher." + ("bat" if is_win else "sh")
    await send_progress(1.0, "Ready / 就绪")
    return {"status": "ok", "content": content, "filename": filename}


async def _lamellar_extract_profile(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
    fpath: str | None = None,
) -> tuple[Any, Any, str | None, str | None]:
    """Extract one I(q) radial profile from an image + geometry.
    从图像+几何提取一条径向分布 I(q)，供片晶分析使用。

    `fpath` overrides payload["files"][0] so batch mode can loop over files
    while reusing the same geometry/mask/options.
    fpath 覆盖 payload["files"][0]，使批量模式可在同一几何/掩膜/选项下循环文件。
    The radial q window is ONE-SIDED-OPTIONAL: a lone radial_min (e.g. to cut
    the beamstop when a mask already handles the rest) or a lone radial_max is
    applied on its own — integration runs unbounded and the result is filtered
    afterwards, so the bin resolution never degrades.
    径向 q 窗口上下限各自独立可选：仅填 radial_min（例如已用 mask 处理其余部
    分、只需切除直射束）或仅填 radial_max 均可生效——积分不限范围、事后过滤，
    bin 分辨率不受影响。
    On success error is None. 返回 (q_list, i_list, label, error)。
    """
    await send_progress(0.1, "Loading geometry... / 加载几何...")
    geo = payload.get("geometry", {})
    if geo.get("poni_path"):
        ai, _cx, _cy = await _run_blocking(IntegratorFactory.from_poni_path, geo["poni_path"])
    elif geo.get("manual"):
        ai, _cx, _cy = await _run_blocking(IntegratorFactory.from_manual_params, **geo["manual"])
    else:
        ai, _cx, _cy = await _run_blocking(
            IntegratorFactory.from_manual_params,
            float(geo.get("pixel1", geo.get("pixel_size_um", 172.0))),
            float(geo.get("distance", geo.get("dist_mm", 200.0))),
            float(geo.get("wavelength", geo.get("wavelength_A", 1.5418))),
            float(geo.get("centerX", geo.get("center_x_px", 512.0))),
            float(geo.get("centerY", geo.get("center_y_px", 512.0))),
        )
    if ai is None:
        return [], [], None, "Failed to create integrator / 积分器创建失败"

    if fpath is None:
        files = payload.get("files", [])
        if not files:
            return [], [], None, "No files / 无文件"
        fpath = files[0]
    if cancel_event.is_set():
        raise asyncio.CancelledError()
    await send_progress(0.35, f"Loading {fpath} / 加载 {fpath}")
    try:
        data, dead_mask, meta = await _run_blocking(
            ImageLoader.load, fpath,
            payload.get("h5_dataset_path"), payload.get("h5_channel"),
            payload.get("frame_index", 0),
        )
    except Exception as exc:  # noqa: BLE001
        return [], [], None, f"Failed to load image: {exc} / 图像加载失败：{exc}"
    if data is None:
        return [], [], None, "No data loaded / 无数据"

    opts = payload.get("options", {})
    custom_mask = None
    custom_mask_path = opts.get("custom_mask_path") or payload.get("custom_mask_path")
    if custom_mask_path:
        custom_mask = await _run_blocking(MaskBuilder.load_mask_file, str(custom_mask_path))
    mask = await _run_blocking(
        MaskBuilder.build, data,
        payload.get("valid_min", 0.0), payload.get("valid_max", 1e10),
        dead_mask, custom_mask,
    )

    integrate_kwargs: dict[str, Any] = {
        "data": data,
        "npt": opts.get("npt", 1000),
        "unit": "q_nm^-1" if payload.get("q_unit", "nm^-1") == "nm^-1" else "q_A^-1",
        "mask": mask.astype(np.uint8),
        "method": opts.get("method", "splitpixel"),
        "correctSolidAngle": opts.get("correct_solid_angle", True),
    }
    await send_progress(0.6, "Integrating radially / 径向积分中")
    if hasattr(ai, "integrate1d_ng"):
        res = ai.integrate1d_ng(**integrate_kwargs)
    else:
        res = ai.integrate1d(**integrate_kwargs)
    radial, inten = _drop_empty_bins(res, opts.get("drop_empty_bins", True))

    # One-sided-optional q filter AFTER integration (resolution-preserving).
    # 积分后过滤（保分辨率），上下限各自独立可选。
    radial_min = opts.get("radial_min")
    radial_max = opts.get("radial_max")
    q_arr = np.asarray(radial, dtype=float)
    keep = np.ones(q_arr.shape, dtype=bool)
    if radial_min is not None:
        keep &= q_arr >= float(radial_min)
    if radial_max is not None:
        keep &= q_arr <= float(radial_max)
    q_list = q_arr[keep].tolist()
    i_list = np.asarray(inten, dtype=float)[keep].tolist()
    if len(q_list) < 8:
        return [], [], None, (
            f"q window left {len(q_list)} points (<8); relax radial limits. "
            f"q 窗口后仅剩 {len(q_list)} 点（<8）；请放宽径向上/下限。"
        )
    label = meta.get("filename", fpath)
    return q_list, i_list, label, None


async def handle_lamellar_analysis(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """SAXS lamellar structure analysis handler. SAXS 片晶结构分析处理函数。

    Correlation-function (Strobl–Schneider) pipeline with per-step curves;
    the Bragg peak method was removed in v0.2.6. Image mode integrates
    image+geometry to I(q) first; multiple files run as a batch under the
    FIRST file's tuned conditions (frontend warns about possible deviation).
    v0.2.6 起改为相关函数（Strobl–Schneider）流水线并逐步输出曲线，已移除
    Bragg 峰法。图像模式先将图像+几何积分成 I(q)；多文件按第一个文件调好的
    条件批量处理（前端会提示批量可能存在偏离）。
    """
    input_mode = payload.get("input_mode", "curves")
    q_unit = payload.get("q_unit", "nm^-1")

    def _analyze(q_list: Any, i_list: Any) -> dict[str, Any]:
        opts: dict[str, Any] = {
            "q_unit": q_unit,
            "background": payload.get("background", {"mode": "auto"}),
            "minority_phase": payload.get("minority_phase", "crystalline"),
            "correlation": payload.get("correlation", {}),
            "porod": payload.get("porod", {}),
            # Manual tangent window (each side optional) — user-driven refit.
            # 手动切线窗口（逐边可选）——用户驱动的重新拟合。
            "tangent": payload.get("tangent", {}),
        }
        if input_mode != "image":
            # Curves mode: optional one-sided q filter on the pasted profile.
            # 曲线模式：对粘贴曲线做上下限各自可选的 q 过滤。
            q_min = payload.get("q_min")
            q_max = payload.get("q_max")
            if q_min is not None or q_max is not None:
                opts["q_min"] = q_min
                opts["q_max"] = q_max
        return LamellarAnalysis.analyze_lamellar(q_list, i_list, **opts)

    if input_mode == "image":
        files = payload.get("files", []) or []
        if not files:
            return {"status": "error", "message": "No files / 无文件"}

        if len(files) == 1:
            q_list, i_list, label, err = await _lamellar_extract_profile(
                payload, send_progress, cancel_event,
            )
            if err:
                return {"status": "error", "message": err}
            if not q_list or len(q_list) < 8:
                return {"status": "error", "message": "Insufficient SAXS data (≥8 q points needed). / SAXS 数据不足（至少 8 个 q 点）。"}
            try:
                result = await _run_blocking(_analyze, q_list, i_list)
            except ValueError as exc:
                return {"status": "error", "message": str(exc)}
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                return {"status": "error", "message": f"Lamellar analysis failed: {exc}"}
            await send_progress(1.0, "Complete / 完成")
            result["status"] = "ok"
            result["source_label"] = label or str(files[0])
            return result

        # ── Batch: first file's tuned conditions applied to every file /
        #    批量：把第一个文件调好的条件应用到所有文件 ──
        items: list[dict[str, Any]] = []
        failed: list[dict[str, str]] = []
        n = len(files)
        for i, fpath in enumerate(files):
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            base = i / n
            span = 1.0 / n

            async def _file_progress(p: float, msg: str, _b: float = base, _s: float = span) -> None:
                await send_progress(min(_b + p * _s, 0.999), f"[{i + 1}/{n}] {msg}")

            try:
                q_list, i_list, label, err = await _lamellar_extract_profile(
                    payload, _file_progress, cancel_event, fpath=str(fpath),
                )
                if err:
                    failed.append({"file": str(fpath), "reason": err})
                    continue
                if not q_list or len(q_list) < 8:
                    failed.append({"file": str(fpath), "reason": "Insufficient SAXS data / SAXS 数据不足"})
                    continue
                result = await _run_blocking(_analyze, q_list, i_list)
                result["status"] = "ok"
                result["source_label"] = label or str(fpath)
                items.append(result)
            except ValueError as exc:
                failed.append({"file": str(fpath), "reason": str(exc)})
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                failed.append({"file": str(fpath), "reason": f"Lamellar analysis failed: {exc}"})

        await send_progress(1.0, "Complete / 完成")
        if not items:
            reasons = "; ".join(f.get("reason", "") for f in failed[:3])
            return {"status": "error", "message": f"All {n} files failed. {reasons}"}
        return {
            "status": "ok",
            "batch": True,
            "items": items,
            "failed": failed,
        }

    # Curves mode / 曲线模式
    q_list = payload.get("q", [])
    i_list = payload.get("intensity", [])
    if not q_list or len(q_list) < 8:
        return {"status": "error", "message": "Insufficient SAXS data (≥8 q points needed). / SAXS 数据不足（至少 8 个 q 点）。"}
    try:
        result = await _run_blocking(_analyze, q_list, i_list)
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return {"status": "error", "message": f"Lamellar analysis failed: {exc}"}
    await send_progress(1.0, "Complete / 完成")
    result["status"] = "ok"
    return result


async def handle_curve_fitting(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """1-D diffraction curve-fitting handler. 一维衍射曲线拟合处理函数。

    Three actions over the SAME stateless payload (region/smoothing/background/
    peaks/options), so the frontend can drive its interactive preview loop:
      - preview   : region + smoothing + background curves (+ auto peak detect)
      - evaluate  : model curves from the CURRENT peak parameters (no fitting)
      - fit       : full pipeline + Levenberg–Marquardt refinement
    The frontend owns the curve arrays (paste/file), every call re-derives the
    processed view from the raw data — no session state to go stale.
    同一无状态载荷（选区/平滑/背景/峰/选项）下的三种动作，供前端驱动交互式
    预览循环：preview（选区+平滑+背景曲线，可选自动寻峰）、evaluate（按当前
    峰参数求模型曲线，不拟合）、fit（完整流水线 + LM 精修）。曲线数组由前端
    持有（粘贴/文件），每次调用都从原始数据重新推导处理视图——无会话状态可
    过期。
    """
    action = str(payload.get("action", "preview"))
    x = payload.get("x") or []
    y = payload.get("y") or []
    if not isinstance(x, list) or not isinstance(y, list) or not x or not y:
        return {"status": "error", "message": "No curve data / 无曲线数据"}
    if len(x) != len(y):
        return {"status": "error", "message": "x and y lengths differ / x 与 y 长度不一致"}

    common: dict[str, Any] = {
        "region": payload.get("region"),
        "smoothing": payload.get("smoothing"),
        "background": payload.get("background"),
    }

    try:
        if action == "preview":
            await send_progress(0.3, "Processing preview / 生成预览")
            result = await _run_blocking(
                CurveFitting.preview_pipeline, x, y, **common,
                detect=payload.get("detect"),
            )
        elif action == "evaluate":
            await send_progress(0.3, "Evaluating model / 求值模型曲线")
            result = await _run_blocking(
                CurveFitting.evaluate_model, x, y, **common,
                peaks=payload.get("peaks"),
            )
        elif action == "fit":
            if cancel_event.is_set():
                raise asyncio.CancelledError()
            await send_progress(0.2, "Preparing pipeline / 准备流水线")
            result = await _run_blocking(
                CurveFitting.fit_curve, x, y, **common,
                peaks=payload.get("peaks"),
                options=payload.get("options"),
            )
        else:
            return {"status": "error", "message": f"Unknown action / 未知动作: {action}"}
    except ValueError as exc:
        return {"status": "error", "message": str(exc)}
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        return {"status": "error", "message": f"Curve fitting failed: {exc} / 曲线拟合失败：{exc}"}

    await send_progress(1.0, "Complete / 完成")
    result["status"] = "ok"
    result["action"] = action
    return result


async def handle_calibration(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Built-in geometry calibration wizard (pyFAI refinement engine, v0.3.0).

    Thin forwarder — the engine lives in services/calibration.py so the
    heavyweight pyFAI imports stay out of this module's import path.
    内置几何校正向导（pyFAI 精化引擎，v0.3.0）。仅做转发——引擎位于
    services/calibration.py，重量级 pyFAI 导入不进入本模块导入路径。
    """
    from services.calibration import handle_calibration as _run

    return await _run(payload, send_progress, cancel_event)


async def handle_ai_context(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Deterministic context computation for the AI assistant (v0.3.0).

    'poni_summary': parse a .poni and derive the reachable q range — the
    numbers the assistant's template decision is based on. Pure math, no AI.
    AI 助手的确定性上下文计算（v0.3.0）。'poni_summary'：解析 .poni 并推导
    可达 q 范围——模板决策所依据的数字。纯计算，无 AI 参与。
    """
    from services.ai_context import handle_ai_context as _run

    return await _run(payload, send_progress, cancel_event)


async def handle_remote_data(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """SFTP remote-data download service (desktop-only, v0.3.x).

    Thin forwarder — the engine lives in services/remote_data.py so the
    paramiko import stays out of this module's import path.
    SFTP 远程数据下载服务（桌面版专用）。仅做转发——引擎位于
    services/remote_data.py，paramiko 导入不进入本模块导入路径。
    """
    from services.remote_data import handle_remote_data as _run

    return await _run(payload, send_progress, cancel_event)


async def handle_compress(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Lossless data compression (TIFF Deflate / HDF5 Bitshuffle+LZ4 / EDF Zlib).

    Thin forwarder — the engine lives in services/compressor.py so the
    tifffile/hdf5plugin imports stay out of this module's import path.
    数据无损压缩（TIFF Deflate / HDF5 Bitshuffle+LZ4 / EDF Zlib）。仅做转发
    ——引擎位于 services/compressor.py，tifffile/hdf5plugin 导入不进入本模块
    导入路径。
    """
    from services.compressor import handle_compress as _run

    return await _run(payload, send_progress, cancel_event)


SERVER_FS_MAX_ENTRIES = 5000
SERVER_FS_MAX_TOTAL_BYTES = 64 * 1024 * 1024 * 1024


async def handle_server_fs(
    payload: dict[str, Any],
    send_progress: Callable[[float, str], Awaitable[None]],
    cancel_event: asyncio.Event,
) -> dict[str, Any]:
    """Browse admin-opened server folders and stage downloads (server mode).

    Read-only surface over ``XFAIS_INPUT_ROOTS``: list the roots, list a
    folder, and stage selected files into the session workspace (optionally
    with lossless compression) so ``/api/download`` can serve them. Paths are
    re-validated here AND swept by the dispatch audit; nothing outside the
    whitelist/session workspace is ever touched. Desktop mode uses native
    dialogs and never calls this route.
    服务器模式浏览管理员开放目录并暂存下载（只读）：列出根目录、浏览子
    目录、把所选文件暂存进会话工作区（可选无损压缩）后经 /api/download
    回传。路径在此处与分发审计双重校验；白名单/会话工作区之外一律不碰。
    桌面模式使用本地对话框，不经过本路由。
    """
    action = str(payload.get("action") or "")

    if action == "list_roots":
        roots = [r for r in configured_input_roots() if os.path.isdir(r)]
        return {
            "status": "ok",
            "configured": bool(roots),
            "roots": [
                {"path": root, "name": os.path.basename(root) or root}
                for root in roots
            ],
        }

    session_tmp = payload.get("_session_tmp_dir") or None

    if action == "list":
        try:
            target = validate_server_read_path(
                payload.get("path", ""), session_tmp=session_tmp, field="path"
            )
        except ValueError as exc:
            return {"status": "error", "code": "PATH_DENIED", "message": str(exc)}
        if not os.path.isdir(target):
            return {
                "status": "error",
                "code": "NOT_A_DIRECTORY",
                "message": f"Not a directory: {target} / 不是目录：{target}",
            }
        try:
            names = os.listdir(target)
        except OSError as exc:
            return {"status": "error", "code": "LIST_FAILED", "message": str(exc)}
        names.sort(key=str.lower)
        dirs: list[dict[str, Any]] = []
        files: list[dict[str, Any]] = []
        truncated = False
        for name in names:
            if len(dirs) + len(files) >= SERVER_FS_MAX_ENTRIES:
                truncated = True
                break
            full = os.path.join(target, name)
            try:
                if os.path.isdir(full):
                    dirs.append({"name": name, "kind": "dir"})
                    continue
                size = os.path.getsize(full)
            except OSError:
                continue
            files.append({"name": name, "kind": "file", "size": size})
        return {
            "status": "ok",
            "path": target,
            "entries": dirs + files,
            "truncated": truncated,
        }

    if action == "download_prepare":
        raw_paths = payload.get("paths")
        if not isinstance(raw_paths, list) or not raw_paths:
            return {
                "status": "error",
                "code": "NO_FILES",
                "message": "No files selected / 未选择文件",
            }
        compress = bool(payload.get("compress", False))
        validated: list[str] = []
        try:
            for raw in raw_paths:
                validated.append(
                    validate_server_read_path(raw, session_tmp=session_tmp, field="file path")
                )
        except ValueError as exc:
            return {"status": "error", "code": "PATH_DENIED", "message": str(exc)}
        regular = [p for p in validated if os.path.isfile(p)]
        missing = len(validated) - len(regular)
        if not regular:
            return {
                "status": "error",
                "code": "NO_FILES",
                "message": "None of the selected paths is a regular file / 所选路径中没有普通文件",
            }

        session_root = os.path.realpath(session_tmp) if session_tmp else ""
        if not session_root or not os.path.isdir(session_root):
            return {
                "status": "error",
                "code": "NO_SESSION",
                "message": "Session not initialized / 会话未初始化",
            }
        stage_root = os.path.join(session_root, "downloads", time.strftime("%Y%m%d-%H%M%S"))

        total_bytes = 0
        for src in regular:
            try:
                total_bytes += os.path.getsize(src)
            except OSError:
                pass
        if total_bytes > SERVER_FS_MAX_TOTAL_BYTES:
            return {
                "status": "error",
                "code": "TOO_LARGE",
                "message": (
                    "Selection exceeds the staging budget "
                    f"({SERVER_FS_MAX_TOTAL_BYTES} bytes) / 所选文件总体积超过暂存上限"
                ),
            }

        os.makedirs(stage_root, exist_ok=True)

        if compress:
            # Lossless compression via the v0.5.0 engine (TIFF→Deflate,
            # HDF5→Bitshuffle+LZ4, EDF→Zlib). Other formats are reported by
            # the compressor as skipped; the destination is backend-chosen
            # inside the session workspace, so the user-output gate does not
            # apply (containment is enforced by this handler).
            # 经 v0.5.0 无损压缩引擎处理（TIFF→Deflate、HDF5→Bitshuffle+LZ4、
            # EDF→Zlib）；其余格式由压缩器计为跳过。输出目录由后端自选
            # （会话工作区内），不适用用户输出路径门，containment 由本函数保证。
            from services.compressor import compress_files_for_staging

            report = await compress_files_for_staging(
                regular, stage_root, send_progress, cancel_event
            )
            if report.get("status") == "error":
                return report
            out_files = []
            for item in report.get("files", []):
                out_path = item.get("outputPath")
                if item.get("status") == "ok" and out_path and os.path.isfile(out_path):
                    out_files.append(
                        {
                            "path": out_path,
                            "filename": os.path.basename(out_path),
                            "size": os.path.getsize(out_path),
                        }
                    )
            if not out_files:
                return {
                    "status": "error",
                    "code": "NOTHING_STAGED",
                    "message": (
                        "No compressible file produced output (only TIFF/HDF5 are supported) "
                        "/ 没有产生可下载的压缩结果（仅支持 TIFF/HDF5）"
                    ),
                }
            return {
                "status": "ok",
                "compressed": True,
                "outputDir": stage_root,
                "files": out_files,
                "skippedUnsupported": missing,
                "report": {
                    "total": report.get("total"),
                    "success": report.get("success"),
                    "failed": report.get("failed"),
                    "skipped": report.get("skipped"),
                    "ratio": report.get("ratio"),
                },
            }

        # Plain staging copy (no compression): same lifecycle as compressed
        # staging — inside the session workspace, destroyed on disconnect/TTL.
        # 纯暂存拷贝（不压缩）：与压缩暂存同一生命周期——会话工作区内，
        # 断连/TTL 即销毁。
        staged: list[dict[str, Any]] = []
        failed: list[dict[str, Any]] = []
        used_names: set[str] = set()
        for idx, src in enumerate(regular):
            if cancel_event.is_set():
                return {"status": "error", "code": "CANCELLED", "message": "Cancelled / 已取消"}
            base = os.path.basename(src)
            stem, suffix = os.path.splitext(base)
            dest = os.path.join(stage_root, base)
            counter = 1
            while dest in used_names or os.path.exists(dest):
                dest = os.path.join(stage_root, f"{stem}_{counter}{suffix}")
                counter += 1
            used_names.add(dest)
            await send_progress(
                idx / max(1, len(regular)),
                f"staging {base} / 正在暂存 {base}",
            )
            try:
                fd, tmp_path = tempfile.mkstemp(dir=stage_root, prefix="stage-", suffix=suffix)
                try:
                    with os.fdopen(fd, "wb") as dst_fh, open(src, "rb") as src_fh:
                        shutil.copyfileobj(src_fh, dst_fh)
                    os.replace(tmp_path, dest)
                except Exception:
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                    raise
            except OSError as exc:
                failed.append({"path": src, "message": str(exc)})
                continue
            staged.append(
                {"path": dest, "filename": os.path.basename(dest), "size": os.path.getsize(dest)}
            )
        if not staged:
            return {
                "status": "error",
                "code": "NOTHING_STAGED",
                "message": "; ".join(f["message"] for f in failed[:3]) or "staging failed",
            }
        return {
            "status": "ok",
            "compressed": False,
            "outputDir": stage_root,
            "files": staged,
            "failed": failed,
            "skippedUnsupported": missing,
        }

    return {
        "status": "error",
        "code": "UNKNOWN_ACTION",
        "message": f"Unknown action: {action!r} / 未知操作：{action!r}",
    }


# Route → handler mapping / 路由→处理函数映射
ROUTE_HANDLERS: dict[str, RouteHandler] = {
    "/api/integrate1d": handle_integrate1d,
    "/api/integrate_azimuth": handle_integrate_azimuth,
    "/api/integrate_cake": handle_integrate_cake,
    "/api/integrate_fiber": handle_integrate_fiber,
    "/api/viewer_config": handle_viewer_config,
    "/api/h5convert": handle_h5convert,
    "/api/h5convert_scan": handle_h5convert_scan,
    "/api/h5_extract": handle_h5_extract,
    "/api/h5_list_files": handle_h5_list_files,
    "/api/png_generate": handle_png_generate,
    "/api/export_integration": handle_export_integration,
    "/api/calibrant_generate": handle_calibrant_generate,
    "/api/cell_calibrant_generate": handle_cell_calibrant_generate,
    "/api/manual_calibrant_generate": handle_manual_calibrant_generate,
    "/api/list_space_groups": handle_list_space_groups,
    "/api/bg_subtract": handle_bg_subtract,
    "/api/transmission": handle_transmission,
    "/api/poni_importer": handle_poni_importer,
    "/api/image_math": handle_image_math,
    "/api/image_stitch": handle_image_stitch,
    "/api/orientation_analysis": handle_orientation_analysis,
    "/api/lamellar_analysis": handle_lamellar_analysis,
    "/api/curve_fitting": handle_curve_fitting,
    "/api/check_pyfai": handle_check_pyfai,
    "/api/launch_pyfai": handle_launch_pyfai,
    "/api/install_pyfai": handle_install_pyfai,
    "/api/export_bat_pyfai": handle_export_bat_pyfai,
    "/api/calibration": handle_calibration,
    "/api/ai_context": handle_ai_context,
    "/api/remote_data": handle_remote_data,
    "/api/compress": handle_compress,
    "/api/server_fs": handle_server_fs,
}


# ---------------------------------------------------------------------------
# Module-level WebSocket service reference for shutdown coordination
# 模块级 WebSocket 服务引用，用于关机协调
# ---------------------------------------------------------------------------

_ws_service: WebSocketService | None = None

# Agent bridge (v0.3.5 AI build) — relays external MCP agent commands to the
# renderer's persistent agent WebSocket link. None in builds without the AI
# layer or when the operator disabled it via XFAIS_AGENT_BRIDGE.
# Agent 桥（v0.3.5 AI 版）——把外部 MCP agent 的命令中继到渲染层常驻的
# agent WebSocket 链路。无 AI 层或 XFAIS_AGENT_BRIDGE 关闭时为 None。
_agent_bridge: AgentBridge | None = None


# ---------------------------------------------------------------------------
# HTTP health handler — existing endpoints preserved, ws_port added
# HTTP 健康处理程序 — 保留现有端点，添加 ws_port
# ---------------------------------------------------------------------------


class HealthHandler(BaseHTTPRequestHandler):
    """Embedded HTTP health service.
    内置 HTTP 健康服务。
    """

    expected_python: str = ""
    requirements_lock: str = ""
    ws_port: int | None = None
    cached_report: dict[str, Any] | None = None

    def _write_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle_agent_bridge_post(self) -> None:
        """POST /api/agent_command | /api/agent_task — MCP agent bridge entry.

        Reads a size-capped JSON body, forwards to the AgentBridge (whitelist
        + optional token enforced there), and writes the relayed reply. The
        bridge makes no outbound connections itself.
        """
        if _agent_bridge is None or not _agent_bridge.enabled:
            self._write_json({"ok": False, "error": "agent bridge disabled"}, HTTPStatus.FORBIDDEN)
            return
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError:
            length = 0
        from services.agent_bridge import MAX_COMMAND_BYTES

        if length <= 0 or length > MAX_COMMAND_BYTES:
            self._write_json({"ok": False, "error": "bad body size"}, HTTPStatus.BAD_REQUEST)
            return
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            self._write_json({"ok": False, "error": "invalid JSON"}, HTTPStatus.BAD_REQUEST)
            return
        if not isinstance(body, dict):
            self._write_json({"ok": False, "error": "body must be an object"}, HTTPStatus.BAD_REQUEST)
            return
        headers = {"x-agent-token": self.headers.get("X-Agent-Token", "")}
        if self.path == "/api/agent_command":
            payload = body.get("payload")
            result = _agent_bridge.command(
                str(body.get("command", "")),
                payload if isinstance(payload, dict) else {},
                int(body.get("timeout_ms", 15_000) or 15_000),
                headers,
            )
        else:
            params = body.get("params")
            result = _agent_bridge.run_task(
                str(body.get("command", "")),
                params if isinstance(params, dict) else {},
                int(body.get("timeout_s", 60) or 60),
                headers,
            )
        status = HTTPStatus(result.get("status", 200))
        self._write_json(result, status)

    def do_GET(self) -> None:  # noqa: N802
        if self.path.startswith("/api/download"):
            if _ws_service is not None:
                DownloadHandler.handle(self, _ws_service.session_manager)
            else:
                self._write_json({"error": "Service not ready"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if self.path != "/health":
            self._write_json({"error": "not-found"}, HTTPStatus.NOT_FOUND)
            return

        report = dict(self.cached_report or build_health_report(self.expected_python, self.requirements_lock, ws_port=self.ws_port))
        if self.ws_port is not None:
            report["ws_port"] = self.ws_port
        self._write_json(report)

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/api/upload":
            if _ws_service is not None:
                UploadHandler.handle(self, _ws_service.session_manager)
            else:
                self._write_json({"error": "Service not ready"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if self.path in ("/api/agent_command", "/api/agent_task"):
            self._handle_agent_bridge_post()
            return
        if self.path == "/shutdown":
            self._write_json({"ok": True})
            # Stop WebSocket service first
            if _ws_service is not None:
                _ws_service.stop()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        if self.path == "/crash":
            self._write_json({"ok": True, "mode": "forced-crash"})
            sys.stdout.flush()
            sys.stderr.flush()
            os._exit(17)
        self._write_json({"error": "not-found"}, HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: Any) -> None:
        """Write to stdout for Electron capture / 写入 stdout 供 Electron 捕获。"""
        print(f"[python-service] {self.address_string()} - {format % args}")


# ---------------------------------------------------------------------------
# CLI helpers
# ---------------------------------------------------------------------------


def run_health(expected_python: str, requirements_lock: str) -> int:
    """CLI one-shot health check / 命令行一次性健康检查。"""
    report = build_health_report(expected_python, requirements_lock)
    print(json.dumps(report, ensure_ascii=False))
    return 0 if report["health_ok"] else 1


def _find_free_port(host: str = '127.0.0.1') -> int:
    """Reserve and return a free TCP port on the given host.
    在指定主机上预留并返回一个空闲 TCP 端口。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind((host, 0))
        return s.getsockname()[1]


def _start_ws_in_thread(service: WebSocketService, host: str, port: int) -> None:
    """Run the WebSocket server in a dedicated thread with its own event loop."""
    try:
        asyncio.run(service.start(host, port))
    except Exception as exc:
        print(f"[python-service] WebSocket error: {exc}")
        import traceback
        traceback.print_exc()


def _start_parent_watchdog() -> None:
    """Exit this process as soon as the parent (Electron) dies.

    父进程（Electron）死亡时立即退出本进程。

    The desktop app passes the parent PID via XFAIS_PARENT_PID. Without this
    watchdog, a crash / force-kill of the app leaves the backend python.exe
    orphaned under the install directory — and the NSIS installer's running-app
    check (which matches ANY process under $INSTDIR) then deadlocks with
    "X-FAIS 无法关闭，请手动关闭它". Never active in standalone/web mode
    (no env var → no watchdog).
    桌面版通过 XFAIS_PARENT_PID 传入父进程 PID。若无此看门狗，应用崩溃/被
    强杀时后端 python.exe 会滞留在安装目录下——NSIS 安装器的进程检查
    （匹配 $INSTDIR 下任意进程）随之死锁在“无法关闭”提示。独立/Web 模式
    无该环境变量，看门狗不生效。
    """
    raw = os.environ.get("XFAIS_PARENT_PID", "").strip()
    if not raw:
        return
    try:
        parent_pid = int(raw)
    except ValueError:
        return
    if parent_pid <= 0 or parent_pid == os.getpid():
        return

    def _watch() -> None:  # pragma: no cover - platform/timing dependent
        try:
            if sys.platform == "win32":
                import ctypes
                import time as _time

                k32 = ctypes.windll.kernel32
                SYNCHRONIZE = 0x00100000
                ERROR_ACCESS_DENIED = 5
                # Obtain a waitable handle; access-denied means the parent is
                # alive but protected (keep retrying), any other error (e.g.
                # 87 = invalid parameter) means it no longer exists.
                # 获取可等待句柄；拒绝访问=父进程仍存活仅受保护（继续重试），
                # 其他错误（如 87 无效参数）= 父进程已不存在。
                handle = 0
                while True:
                    handle = k32.OpenProcess(SYNCHRONIZE, False, parent_pid)
                    if handle:
                        break
                    if k32.GetLastError() != ERROR_ACCESS_DENIED:
                        os._exit(0)
                    _time.sleep(2.0)
                try:
                    WAIT_TIMEOUT = 0x00000102
                    while k32.WaitForSingleObject(handle, 2000) == WAIT_TIMEOUT:
                        pass
                finally:
                    k32.CloseHandle(handle)
            else:
                import time as _time

                while True:
                    try:
                        os.kill(parent_pid, 0)
                    except ProcessLookupError:
                        break
                    except PermissionError:
                        pass  # Exists but owned by another user → keep watching. / 仍在运行
                    _time.sleep(2.0)
        except Exception:  # noqa: BLE001 — never let the watchdog crash the service
            pass
        os._exit(0)

    threading.Thread(target=_watch, name="parent-watchdog", daemon=True).start()


def run_server(host: str, port: int, expected_python: str, requirements_lock: str) -> int:
    """Start the combined HTTP + WebSocket service / 启动 HTTP + WebSocket 组合服务。"""
    global _ws_service

    _start_parent_watchdog()

    report = build_health_report(expected_python, requirements_lock)
    print(json.dumps({"startup": report}, ensure_ascii=False))
    if not report["health_ok"]:
        return 2

    session_mgr = SessionManager()
    ws_service = WebSocketService(session_manager=session_mgr)
    _ws_service = ws_service
    for route in API_ROUTES:
        handler_fn = ROUTE_HANDLERS.get(route)
        if handler_fn is None:
            continue
        ws_service.register_route(route, handler_fn)

    # Reserve a dedicated port for the WebSocket server and launch it.
    # 为 WebSocket 服务器预留独立端口并启动。
    ws_port = _find_free_port(host)
    cached_report = dict(report)
    cached_report["ws_port"] = ws_port
    handler = type("ConfiguredHealthHandler", (HealthHandler,), {
        "expected_python": expected_python,
        "requirements_lock": requirements_lock,
        "ws_port": ws_port,
        "cached_report": cached_report,
    })

    # Start the WebSocket server in a background thread and wait until it is
    # accepting connections before proceeding to start the HTTP server.
    # 在后台线程启动 WebSocket 服务器，并等待其就绪后再启动 HTTP 服务器。
    ws_thread = threading.Thread(
        target=_start_ws_in_thread,
        args=(ws_service, host, ws_port),
        daemon=True,
    )
    ws_thread.start()
    if not ws_service.ready.wait(timeout=15):
        print(f"[python-service] WARNING: WebSocket server did not become ready within 15s on port {ws_port}")

    global _agent_bridge
    _agent_bridge = agent_bridge_from_env(ws_service, http_port=port, ws_port=ws_port, mode="desktop")
    if _agent_bridge.enabled:
        print(f"[python-service] Agent bridge on (desktop loopback): POST /api/agent_command")
        import atexit

        atexit.register(_agent_bridge.shutdown)

    print(f"[python-service] HTTP on {host}:{port}, WebSocket on {host}:{ws_port}")

    threading.Thread(target=_warm_viewer_runtime, daemon=True).start()

    with ThreadingHTTPServer((host, port), handler) as httpd:
        httpd.serve_forever()
    return 0


# ---------------------------------------------------------------------------
# CORS-aware HTTP handler for standalone web deployment
# 用于独立 Web 部署的带 CORS 支持的 HTTP 处理程序
# ---------------------------------------------------------------------------

_CORS_HEADERS = {
    "Access-Control-Allow-Origin": "*",
    "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    "Access-Control-Allow-Headers": "Content-Type, Authorization, X-Session-Id",
    "Access-Control-Max-Age": "86400",
}


class WebHealthHandler(BaseHTTPRequestHandler):
    """HTTP handler for standalone web server mode with CORS + WebSocket upgrade.
    独立 Web 服务器模式的 HTTP 处理程序（带 CORS 支持 + WebSocket 升级）。
    """

    expected_python: str = ""
    requirements_lock: str = ""
    ws_port: int | None = None
    cached_report: dict[str, Any] | None = None
    dist_dir: str = ""

    def _handle_agent_bridge_post(self) -> None:
        # Shared with the desktop handler without changing the class
        # hierarchy (static-file serving behaviour stays independent).
        HealthHandler._handle_agent_bridge_post(self)

    protocol_version = "HTTP/1.1"

    # MIME types for static file serving
    _MIME_TYPES: dict[str, str] = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".eot": "application/vnd.ms-fontobject",
    }

    # -- WebSocket upgrade support (single-port mode) --------------------------

    def _handle_ws_upgrade(self) -> None:
        """Handle WebSocket upgrade request on /ws path.
        处理 /ws 路径上的 WebSocket 升级请求。
        """
        ws_key = self.headers.get("Sec-WebSocket-Key", "")
        if not ws_key:
            self._write_json({"error": "Missing Sec-WebSocket-Key"}, HTTPStatus.BAD_REQUEST)
            return

        # Compute accept key per RFC 6455
        accept_val = base64.b64encode(
            hashlib.sha1((ws_key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()
        ).decode()

        # Send 101 Switching Protocols
        self.send_response(HTTPStatus.SWITCHING_PROTOCOLS)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept_val)
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        # The connection speaks WebSocket from here on; once the WS loop in
        # this handler returns, the HTTP keep-alive loop must not try to
        # parse another request off the raw socket.
        self.close_connection = True

        # Create a new session for this connection
        session_id = _ws_service.session_manager.create_session() if _ws_service else ""

        # Send session_info
        self._ws_send(json.dumps({"type": "session_info", "session_id": session_id}))

        # Run the WebSocket message loop with its own asyncio event loop
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        task_ok = True
        try:
            while True:
                raw = self._ws_recv()
                if raw is None:
                    break
                try:
                    data = json.loads(raw)
                    msg_type = data.get("type", "")

                    if msg_type == "task_submit":
                        task_id = data.get("task_id", "")
                        route = data.get("route", "")
                        payload = data.get("payload", {})
                        if not isinstance(payload, dict):
                            payload = {}
                        # Inject session isolation fields, mirroring
                        # WebSocketService._handle_connection so handlers that
                        # read payload["_session_tmp_dir"] (e.g. scan_folder)
                        # work in standalone web mode too.
                        # 注入 session 隔离字段，与 WebSocketService 的注入保持
                        # 一致，使读取 payload["_session_tmp_dir"] 的处理函数
                        # （如 scan_folder）在独立 web 模式下同样可用。
                        payload["_session_id"] = session_id
                        payload["_session_tmp_dir"] = (
                            _ws_service.session_manager.get_tmp_dir(session_id)
                            if _ws_service else ""
                        )
                        cancel_event = asyncio.Event()
                        if _ws_service is not None:
                            _ws_service._cancel_events[task_id] = cancel_event

                        handler_fn = ROUTE_HANDLERS.get(route) if _ws_service else None
                        if handler_fn is None:
                            self._ws_send(json.dumps({
                                "type": "task_error",
                                "task_id": task_id,
                                "error": f"Unknown route: {route}",
                                "code": "UNKNOWN_ROUTE",
                            }))
                            continue

                        if not bool(payload.get("_is_desktop", False)):
                            # Server-mode read-whitelist sweep (see paths.py):
                            # mirror of WebSocketService._run_task.
                            # 服务器模式读取白名单扫描（见 paths.py），与
                            # WebSocketService._run_task 保持一致。
                            try:
                                audit_payload_read_paths(
                                    payload,
                                    session_tmp=payload.get("_session_tmp_dir") or None,
                                )
                            except ValueError as exc:
                                self._ws_send(json.dumps({
                                    "type": "task_error",
                                    "task_id": task_id,
                                    "error": str(exc),
                                    "code": "PATH_DENIED",
                                }))
                                continue

                        async def _send_progress(pct: float, msg: str = "") -> None:
                            if task_ok:
                                self._ws_send(json.dumps({
                                    "type": "task_progress",
                                    "task_id": task_id,
                                    "progress": pct,
                                    "message": msg,
                                }))

                        try:
                            # Route handlers expect (payload, send_progress,
                            # cancel_event); the session id travels inside
                            # payload["_session_id"] instead.
                            # 路由处理函数签名为 (payload, send_progress,
                            # cancel_event)；session id 通过
                            # payload["_session_id"] 传递。
                            result = loop.run_until_complete(
                                handler_fn(payload, _send_progress, cancel_event)
                            )
                            if not task_ok:
                                continue
                            # Check for binary payload
                            if isinstance(result, dict):
                                bin_data = result.pop("__binary_png__", None)
                                if bin_data is not None:
                                    header = json.dumps({
                                        "type": "task_binary",
                                        "task_id": task_id,
                                        **{k: v for k, v in result.items() if k != "data"},
                                    }).encode("utf-8")
                                    frame = struct.pack("!I", len(header)) + header + bin_data
                                    self._ws_send(frame, binary=True)

                                self._ws_send(json.dumps({
                                    "type": "task_complete",
                                    "task_id": task_id,
                                    "result": result,
                                }))
                            else:
                                self._ws_send(json.dumps({
                                    "type": "task_complete",
                                    "task_id": task_id,
                                    "result": result,
                                }))
                        except asyncio.CancelledError:
                            self._ws_send(json.dumps({
                                "type": "task_cancelled",
                                "task_id": task_id,
                            }))
                        except Exception as exc:
                            if task_ok:
                                task_ok = False
                                self._ws_send(json.dumps({
                                    "type": "task_error",
                                    "task_id": task_id,
                                    "error": str(exc),
                                    "code": "TASK_FAILED",
                                }))

                    elif msg_type == "task_cancel":
                        task_id = data.get("task_id", "")
                        if _ws_service is not None:
                            ev = _ws_service._cancel_events.pop(task_id, None)
                            if ev is not None:
                                ev.set()

                    elif msg_type == "agent_hello" and _agent_bridge is not None:
                        # Register this connection as the agent link. Sends
                        # happen from OTHER request threads, so they must not
                        # interleave with this loop's own writes → one lock.
                        # 注册本连接为 agent 链路。发送来自其它请求线程，
                        # 与本循环自身的写入互斥 → 共用一把锁。
                        agent_send_lock = threading.Lock()

                        def _agent_sender(text: str, _h=self, _lk=agent_send_lock) -> None:
                            with _lk:
                                _h._ws_send(text)

                        _agent_bridge.handle_hello(self, data.get("payload") or {}, _agent_sender)

                    elif msg_type == "agent_result" and _agent_bridge is not None:
                        # handle_result is async only for symmetry with the
                        # desktop path; it does no I/O, so drive it on a
                        # throwaway loop (this thread has none running).
                        _result_loop = asyncio.new_event_loop()
                        try:
                            _result_loop.run_until_complete(_agent_bridge.handle_result(data))
                        finally:
                            _result_loop.close()

                except (json.JSONDecodeError, KeyError):
                    continue
        except (ConnectionResetError, BrokenPipeError, OSError):
            pass
        finally:
            loop.close()
            if _agent_bridge is not None:
                _agent_bridge.handle_disconnect(self)
            # Cleanup session
            if _ws_service is not None and session_id:
                try:
                    _ws_service.session_manager.destroy_session(session_id)
                except Exception as exc:
                    # Cleanup must never mask the disconnect path.
                    print(f"[web-server] session cleanup failed for {session_id[:8]}: {exc}", flush=True)

    def _ws_send(self, data: str | bytes, binary: bool = False) -> None:
        """Send a WebSocket frame. Supports text and binary.
        发送 WebSocket 帧。支持文本和二进制。
        """
        if isinstance(data, str):
            payload = data.encode("utf-8")
            opcode = 0x01  # text
        else:
            payload = data
            opcode = 0x02  # binary

        mask_bit = 0x80  # server frames are NOT masked
        frame = bytearray()
        frame.append(0x80 | opcode)  # FIN + opcode

        length = len(payload)
        if length < 126:
            frame.append(mask_bit | length if False else length)
        elif length < 65536:
            frame.append(126)
            frame.extend(struct.pack("!H", length))
        else:
            frame.append(127)
            frame.extend(struct.pack("!Q", length))

        frame.extend(payload)
        self.wfile.write(bytes(frame))
        self.wfile.flush()

    def _ws_recv(self) -> str | None:
        """Receive a single WebSocket text frame. Returns None on close.
        接收单个 WebSocket 文本帧。关闭时返回 None。
        """
        try:
            header = self.rfile.read(2)
            if len(header) < 2:
                return None

            opcode = header[0] & 0x0F
            masked = (header[1] & 0x80) != 0
            length = header[1] & 0x7F

            if opcode == 0x08:  # close
                return None

            if length == 126:
                ext = self.rfile.read(2)
                length = struct.unpack("!H", ext)[0]
            elif length == 127:
                ext = self.rfile.read(8)
                length = struct.unpack("!Q", ext)[0]

            mask_key = self.rfile.read(4) if masked else b""

            payload = self.rfile.read(length)
            if masked and mask_key:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))

            if opcode == 0x02:  # binary — not expected from client, skip
                return None

            return payload.decode("utf-8", errors="replace")
        except (ConnectionResetError, BrokenPipeError, OSError):
            return None

    # -- HTTP handlers ----------------------------------------------------------

    def _write_json(self, payload: dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self) -> bool:
        """Serve static files from dist directory."""
        if not self.dist_dir:
            return False

        # Normalize path
        path = self.path.split("?")[0].split("#")[0]
        if path == "/":
            path = "/index.html"

        # Build file path (prevent directory traversal)
        file_path = os.path.normpath(os.path.join(self.dist_dir, path.lstrip("/")))
        if not file_path.startswith(self.dist_dir):
            self.send_error(HTTPStatus.FORBIDDEN)
            return True

        # Try to serve the file
        if os.path.isfile(file_path):
            ext = os.path.splitext(file_path)[1].lower()
            content_type = self._MIME_TYPES.get(ext, "application/octet-stream")

            try:
                file_size = os.path.getsize(file_path)
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", content_type)
                self.send_header("Content-Length", str(file_size))
                # Cache static assets
                if ext in (".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".woff", ".woff2", ".ttf"):
                    self.send_header("Cache-Control", "public, max-age=31536000, immutable")
                elif ext == ".html":
                    # HTML entry must revalidate so a new build is picked up;
                    # hashed assets keep their immutable cache.
                    self.send_header("Cache-Control", "no-cache")
                for k, v in _CORS_HEADERS.items():
                    self.send_header(k, v)
                self.end_headers()

                if self.command != "HEAD":
                    with open(file_path, "rb") as f:
                        shutil.copyfileobj(f, self.wfile)
                return True
            except OSError:
                pass

        # SPA fallback: serve index.html for unmatched routes
        if not os.path.splitext(path)[1]:
            index_path = os.path.join(self.dist_dir, "index.html")
            if os.path.isfile(index_path):
                self.send_response(HTTPStatus.OK)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                # SPA fallback serves index.html — same revalidate rule as .html
                self.send_header("Cache-Control", "no-cache")
                index_size = os.path.getsize(index_path)
                self.send_header("Content-Length", str(index_size))
                for k, v in _CORS_HEADERS.items():
                    self.send_header(k, v)
                self.end_headers()

                if self.command != "HEAD":
                    with open(index_path, "rb") as f:
                        shutil.copyfileobj(f, self.wfile)
                return True

        return False

    def do_HEAD(self) -> None:  # noqa: N802
        if self.path == "/health":
            self.do_GET()
            return
        if not self._serve_static():
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_OPTIONS(self) -> None:  # noqa: N802
        self.send_response(HTTPStatus.NO_CONTENT)
        for k, v in _CORS_HEADERS.items():
            self.send_header(k, v)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        # WebSocket upgrade on /ws
        if self.path == "/ws" and self.headers.get("Upgrade", "").lower() == "websocket":
            self._handle_ws_upgrade()
            return

        if self.path.startswith("/api/download"):
            if _ws_service is not None:
                DownloadHandler.handle(self, _ws_service.session_manager)
            else:
                self._write_json({"error": "Service not ready"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if self.path == "/health":
            report = dict(self.cached_report or build_health_report(
                self.expected_python, self.requirements_lock or "", ws_port=self.ws_port))
            if self.ws_port is not None:
                report["ws_port"] = self.ws_port
            report["mode"] = "web_server"
            # 服务器端不支持 AI：共享 Jev 转发已拆除，恒为 False。
            report["jev_api"] = False
            self._write_json(report)
            return

        # Try to serve static files
        if self._serve_static():
            return

        self._write_json({"error": "not-found", "hint": "Available: GET /health"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:  # noqa: N802
        if self.path == "/api/upload":
            if _ws_service is not None:
                UploadHandler.handle(self, _ws_service.session_manager)
            else:
                self._write_json({"error": "Service not ready"}, HTTPStatus.SERVICE_UNAVAILABLE)
            return
        if self.path in ("/api/agent_command", "/api/agent_task"):
            self._handle_agent_bridge_post()
            return
        if self.path == "/api/ai/systemone":
            # 服务器端不支持 AI（v0.5.0 起）：共享 Jev 转发已拆除。
            # Server mode does not support AI — the shared-Jev forwarder is
            # removed; clients fall back to on-device rule routing.
            self._write_json(
                {
                    "ok": False,
                    "error": "server mode does not support AI / 服务器端不支持 AI",
                    "hint": "AI assistance is desktop-only in this deployment",
                },
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
            return
        if self.path == "/shutdown":
            self._write_json({"ok": True})
            if _ws_service is not None:
                _ws_service.stop()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
            return
        self._write_json({"error": "not-found"}, HTTPStatus.NOT_FOUND)

    def log_message(self, format: str, *args: Any) -> None:
        # flush=True keeps request logs visible promptly under redirected
        # (block-buffered) stdout, matching the startup banner above.
        print(f"[web-server] {self.address_string()} - {format % args}", flush=True)


# ---------------------------------------------------------------------------
# Upload / Download HTTP handlers
# ---------------------------------------------------------------------------


class UploadHandler:
    """Handle POST /api/upload — save uploaded files to session-isolated tmp dir."""

    @staticmethod
    def handle(handler: BaseHTTPRequestHandler, session_manager: SessionManager) -> None:
        session_id = handler.headers.get("X-Session-Id")
        if not session_id:
            handler._write_json({"error": "Missing X-Session-Id header"}, HTTPStatus.BAD_REQUEST)
            return

        tmp_dir = session_manager.get_tmp_dir(session_id)
        tmp_dir_real = os.path.realpath(tmp_dir)
        if not os.path.isdir(tmp_dir_real):
            handler._write_json({"error": "Session directory not found"}, HTTPStatus.NOT_FOUND)
            return

        content_type = handler.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            handler._write_json({"error": "Expected multipart/form-data"}, HTTPStatus.BAD_REQUEST)
            return

        # Extract boundary from Content-Type header
        boundary: str | None = None
        for segment in content_type.split(";"):
            segment = segment.strip()
            if segment.startswith("boundary="):
                boundary = segment[9:].strip()
                if boundary.startswith('"') and boundary.endswith('"'):
                    boundary = boundary[1:-1]
                break

        if not boundary:
            handler._write_json({"error": "No boundary in Content-Type"}, HTTPStatus.BAD_REQUEST)
            return

        # Read request body
        content_length_str = handler.headers.get("Content-Length", "")
        try:
            content_length = int(content_length_str)
        except (ValueError, TypeError):
            content_length = 0

        if content_length <= 0:
            handler._write_json({"error": "No data received"}, HTTPStatus.BAD_REQUEST)
            return

        body = handler.rfile.read(content_length)

        # ---- manual multipart parser (stdlib-only) ----
        boundary_bytes = boundary.encode("utf-8")
        parts = body.split(b"--" + boundary_bytes)

        saved_files: list[dict[str, Any]] = []
        for part in parts:
            stripped = part.strip(b" \r\n")
            if stripped in (b"", b"--"):
                continue

            header_end = part.find(b"\r\n\r\n")
            if header_end == -1:
                continue

            headers_bytes = part[:header_end]
            part_body = part[header_end + 4:]
            if part_body.endswith(b"\r\n"):
                part_body = part_body[:-2]

            # Parse Content-Disposition
            headers_text = headers_bytes.decode("utf-8", errors="replace")
            content_disposition: str | None = None
            for line in headers_text.split("\r\n"):
                if line.lower().startswith("content-disposition:"):
                    content_disposition = line[20:].strip()
                    break

            if not content_disposition:
                continue

            # Extract filename (skip non-file form fields)
            raw_filename: str | None = None
            for attr in content_disposition.split(";"):
                attr = attr.strip()
                if attr.lower().startswith("filename="):
                    raw_value = attr[9:].strip()
                    if raw_value.startswith('"') and raw_value.endswith('"'):
                        raw_value = raw_value[1:-1]
                    elif raw_value.startswith("'") and raw_value.endswith("'"):
                        raw_value = raw_value[1:-1]
                    raw_filename = raw_value
                    break

            if not raw_filename:
                continue

            # Security: use only the basename, strip directory components
            safe_name = os.path.basename(raw_filename)
            if not safe_name:
                continue

            # Conflict resolution: add _1, _2, … suffixes
            dest = validated_output_path(os.path.join(tmp_dir_real, safe_name), field="upload dest")
            counter = 1
            while os.path.exists(dest):
                name_part, ext_part = os.path.splitext(safe_name)
                dest = validated_output_path(
                    os.path.join(tmp_dir_real, f"{name_part}_{counter}{ext_part}"), field="upload dest"
                )
                counter += 1

            with open(dest, "wb") as f:
                f.write(part_body)

            saved_files.append({
                "path": dest,
                "filename": os.path.basename(dest),
                "size": len(part_body),
            })

        handler._write_json({"files": saved_files})


class DownloadHandler:
    """Handle GET /api/download — stream a file from session directory."""

    @staticmethod
    def handle(handler: BaseHTTPRequestHandler, session_manager: SessionManager) -> None:
        from urllib.parse import urlparse, parse_qs

        parsed = urlparse(handler.path)
        query_params = parse_qs(parsed.query)

        requested_path = query_params.get("path", [None])[0]
        if not requested_path:
            handler._write_json({"error": "Missing 'path' query parameter"}, HTTPStatus.BAD_REQUEST)
            return

        session_id = handler.headers.get("X-Session-Id")
        if not session_id:
            handler._write_json({"error": "Missing X-Session-Id header"}, HTTPStatus.BAD_REQUEST)
            return

        tmp_dir = session_manager.get_tmp_dir(session_id)
        if not tmp_dir:
            handler._write_json({"error": "Session not found"}, HTTPStatus.NOT_FOUND)
            return

        session_dir = os.path.realpath(tmp_dir)

        # Resolve requested path: absolute → use directly, relative → join with session dir
        if os.path.isabs(requested_path):
            real_path = os.path.realpath(requested_path)
        else:
            real_path = os.path.realpath(os.path.join(session_dir, requested_path))

        # Path traversal protection — the file MUST be inside the session tmp dir
        if not real_path.startswith(session_dir + os.sep) and real_path != session_dir:
            handler._write_json({"error": "Access denied"}, HTTPStatus.FORBIDDEN)
            return

        if not os.path.isfile(real_path):
            handler._write_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return

        # Stream the file back
        file_size = os.path.getsize(real_path)
        filename = os.path.basename(real_path)

        handler.send_response(HTTPStatus.OK)
        handler.send_header("Content-Type", "application/octet-stream")
        handler.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        handler.send_header("Content-Length", str(file_size))
        for k, v in _CORS_HEADERS.items():
            handler.send_header(k, v)
        handler.end_headers()

        with open(real_path, "rb") as f:
            shutil.copyfileobj(f, handler.wfile)


def run_web_server(host: str, port: int, requirements_lock: str | None = None) -> int:
    """Start standalone web server mode (no Electron dependency).
    启动独立 Web 服务器模式（无 Electron 依赖）。
    
    Binds to loopback (127.0.0.1) by default; pass --host 0.0.0.0 to serve
    externally — prefer an authenticated reverse proxy / VPN (no built-in auth).
    Includes CORS headers for browser-based clients.
    HTTP and WebSocket share the same port (WebSocket via /ws upgrade).
    默认绑定回环地址 127.0.0.1；对外服务请传 --host 0.0.0.0——建议前置
    带认证的反向代理/VPN（本服务无内置认证）。
    包含 CORS 头供浏览器客户端使用。
    HTTP 和 WebSocket 共享同一端口（WebSocket 通过 /ws 路径升级）。
    """
    global _ws_service

    python_version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    expected_python = python_version

    report = build_health_report(expected_python, requirements_lock or "")
    # flush: stdout is block-buffered when redirected to a file (systemd
    # StandardOutput=append:) — without it the startup banner only hits the
    # log after the buffer fills, which reads as "service never started".
    # flush：stdout 重定向到文件时为块缓冲——不刷缓冲，启动横幅要等缓冲区
    # 满才落盘，排障时会被误判为"服务没起来"。
    print(json.dumps({"startup": report, "mode": "web_server"}, ensure_ascii=False), flush=True)

    session_mgr = SessionManager()
    ws_service = WebSocketService(session_manager=session_mgr)
    _ws_service = ws_service
    for route in API_ROUTES:
        handler_fn = ROUTE_HANDLERS.get(route)
        if handler_fn is None:
            continue
        ws_service.register_route(route, handler_fn)

    # Session reaper: leaked session dirs (abnormal exits) are reclaimed after
    # the TTL; live sessions are never touched. XFAIS_SESSION_TTL_MINUTES.
    # 会话清扫：异常退出泄漏的目录按 TTL 回收，活跃会话不受影响。
    reaper_thread = start_session_reaper(session_mgr)
    if reaper_thread is None:
        print(
            "[web-server] Session TTL reaper disabled (XFAIS_SESSION_TTL_MINUTES=0).",
            flush=True,
        )

    cached_report = dict(report)
    cached_report["ws_port"] = None

    global _agent_bridge
    # 服务器端不支持 AI / AI 协同（v0.5.0 起）：serve_web 不挂 agent 桥。
    # HTTP /api/agent_command|agent_task 与 WS agent_hello 在 _agent_bridge
    # 为 None 时一律返回 disabled——桥仅存在于桌面版回环链路。
    # Server mode does not support AI or AI collaboration: no agent bridge.
    _agent_bridge = None
    if _agent_bridge.enabled:
        print("[web-server] Agent bridge ENABLED: POST /api/agent_command "
              "(loopback or VPN-recommended; token via XFAIS_AGENT_TOKEN)", flush=True)
        import atexit

        atexit.register(_agent_bridge.shutdown)
    else:
        print("[web-server] Agent bridge disabled — "
              "set XFAIS_AGENT_BRIDGE=1 to let MCP agents operate this deployment", flush=True)

    # Find dist directory for static file serving
    script_dir = os.path.dirname(os.path.abspath(__file__))
    dist_dir = os.path.join(os.path.dirname(script_dir), "dist")
    if not os.path.isdir(dist_dir):
        dist_dir = ""

    handler = type("WebConfiguredHandler", (WebHealthHandler,), {
        "expected_python": expected_python,
        "requirements_lock": requirements_lock or "",
        "ws_port": None,
        "cached_report": cached_report,
        "dist_dir": dist_dir,
    })

    print(f"[web-server] HTTP + WebSocket on {host}:{port} (single-port mode)", flush=True)
    print(f"[web-server] Session isolation enabled. Each client gets isolated temp directory.", flush=True)
    print(f"[web-server] No pyFAI-calib2 launcher — server mode only.", flush=True)
    input_roots = configured_input_roots()
    if input_roots:
        print(
            f"[web-server] Input roots (XFAIS_INPUT_ROOTS): {len(input_roots)} folder(s) "
            "opened for server-mode reads.",
            flush=True,
        )
    else:
        print(
            "[web-server] No input roots configured (XFAIS_INPUT_ROOTS) — "
            "server mode reads session uploads only.",
            flush=True,
        )
    # 服务器端不支持 AI / AI 协同（v0.5.0 起）：serve_web 不挂 agent 桥、
    # 不注册任何 AI 转发路由；AI 仅存在于桌面版。
    print("[web-server] AI support: disabled (server mode does not support AI or AI collaboration).", flush=True)

    threading.Thread(target=_warm_viewer_runtime, daemon=True).start()

    try:
        with ThreadingHTTPServer((host, port), handler) as httpd:
            httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n[web-server] Shutting down...", flush=True)
    return 0


def build_parser() -> argparse.ArgumentParser:
    """Build CLI arguments / 构建 CLI 参数。"""
    parser = argparse.ArgumentParser(description="X-FAIS Python runtime service")
    subparsers = parser.add_subparsers(dest="command", required=True)

    health_parser = subparsers.add_parser("health", help="run a one-shot health check")
    health_parser.add_argument("--expected-python", required=True)
    health_parser.add_argument("--requirements-lock", required=True)

    serve_parser = subparsers.add_parser("serve", help="start the Electron-embedded runtime server")
    serve_parser.add_argument("--host", default="127.0.0.1")
    serve_parser.add_argument("--port", type=int, required=True)
    serve_parser.add_argument("--expected-python", required=True)
    serve_parser.add_argument("--requirements-lock", required=True)

    web_parser = subparsers.add_parser(
        "serve_web",
        help="start standalone web server (no Electron, session-isolated, CORS enabled)",
    )
    web_parser.add_argument("--host", default="127.0.0.1",
                            help="bind address (default: 127.0.0.1, loopback only; to serve "
                                 "externally use an authenticated reverse proxy/VPN — this API "
                                 "has no built-in auth)")
    web_parser.add_argument("--port", type=int, default=8765,
                            help="HTTP port (default: 8765, WebSocket on port+1)")
    web_parser.add_argument("--requirements-lock", default=None,
                            help="optional requirements.lock.txt for dependency check")

    return parser


def main() -> int:
    """Main entrypoint / 主入口。"""
    parser = build_parser()
    args = parser.parse_args()

    if args.command == "health":
        return run_health(args.expected_python, args.requirements_lock)
    if args.command == "serve":
        return run_server(args.host, args.port, args.expected_python, args.requirements_lock)
    if args.command == "serve_web":
        return run_web_server(args.host, args.port, args.requirements_lock)

    parser.error("Unsupported command")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
