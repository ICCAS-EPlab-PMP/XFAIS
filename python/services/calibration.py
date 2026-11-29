#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
calibration.py — pyFAI-based geometry calibration engine (headless core of pyFAI-calib2)
标定服务 — 基于 pyFAI 的几何标定引擎（pyFAI-calib2 的无界面核心）

Implements the full powder-diffraction calibration workflow on top of pyFAI:
实现了完整的粉末衍射标定流程：

  1. ``list_calibrants`` — enumerate the calibrants shipped with pyFAI
     枚举 pyFAI 自带标样
  2. ``setup``           — load a calibration image + calibrant + detector,
                           creating an in-memory session / 加载标定图与标样，
                           建立内存会话
  3. ``detect_peaks``    — automatic peak-group extraction via
                           ``pyFAI.massif.Massif`` / 用 Massif 自动提取峰组
  4. ``update_peaks``    — (re)assign user-edited peak lists to theoretical
                           rings / 将（用户编辑后的）峰列表对齐到理论环
  5. ``refine``          — constrain-fit the geometry
                           (``GeometryRefinement.refine1/2/3``) / 约束精修几何
  6. ``ring_overlay``    — iso-contour polylines of every visible theoretical
                           ring (silx marching squares) / 理论环等值线叠加
  7. ``integrate_preview`` — quick 1-D curve + 2-D cake of the calibrant
                           frame under the CURRENT refined geometry
                           / 以当前精修几何对标定图做 1D/2D 积分预览
  8. ``export_poni``     — persist the refined geometry as a standard .poni
                           (``autoSave`` writes to the OS temp dir and returns
                           the path — the 去积分 auto-import path)
                           / 将精修结果保存为标准 .poni 文件（autoSave 时
                           写入系统临时目录并返回路径——去积分自动导入用）
  9. ``seed_from_poni``  — parse an existing .poni back into seed parameters
                           / 解析已有 .poni 作为初始参数
 10. ``ring_standard``   — internal-standard mode: one ring with a KNOWN value
                           (q / d / 2θ / SD in several units) → circle fit →
                           full geometry, no calibrant needed. The value is
                           OPTIONAL: omitted → the distance defaults to the
                           session's initial guess (internal mode: 200 mm) and
                           only the beam centre is ring-calibrated.
                           / 内标定标：已知数值的单个环（q / d / 2θ / SD 多种
                           单位）→ 圆拟合 → 完整几何，无需标样。数值可选：
                           省略时距离取会话初始猜测（内标模式默认 200 mm），
                           仅束流中心经圆环标定。
11. ``beam_center_com`` — direct-beam centre from a rect/polygon region's
                           intensity-weighted centre of mass (background-
                           subtracted + thresholded); lands through set_center's
                           exact path and feeds ring_standard's fixed-centre
                           branch. / 直通光质心定心：方形框/多折框区域内强度
                           加权质心（扣背景 + 阈值），经 set_center 同一路径
                           落地，供 ring_standard 固定中心分支使用。

All heavy compute (massif, refine, contours) runs in the default
``ThreadPoolExecutor`` so the asyncio event loop is never blocked.
所有重计算（massif、精修、等值线）均在线程池中执行，不阻塞事件循环。

Only headless dependencies are used (numpy / pyFAI / silx) — no GUI.
仅依赖无界面库（numpy / pyFAI / silx），不含任何 GUI 依赖。
"""

from __future__ import annotations

import asyncio
import io
import locale as _locale
import logging
import math
import time
from functools import partial
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from uuid import uuid4

import numpy as np

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module constants / 模块常量
# ---------------------------------------------------------------------------

#: Bounded session cache (FIFO). / 有界会话缓存（先进先出淘汰）。
_MAX_SESSIONS: int = 4

#: Session store keyed by session id. / 以会话 id 为键的会话表。
_SESSIONS: Dict[str, Dict[str, Any]] = {}

#: Ring-index order understood by GeometryRefinement. / 精修器接受的参数顺序。
_PARAM_ORDER: tuple = (
    "dist", "poni1", "poni2", "rot1", "rot2", "rot3", "wavelength",
)

#: Default per-parameter refinement flags. X-FAIS default (v0.3.x 用户反馈):
#: refine distance + beam centre (poni1/poni2) only — rot1–3 stay FIXED
#: (lab detectors are mounted near-normal, freeing tilts with few rings
#: makes the fit degenerate) and the wavelength stays fixed (known source).
#: 各参数默认精修开关：默认只精修距离与光束中心（poni1/poni2）；rot1–3 默认
#: 固定（实验室探测器近似正对光束，环数不多时放开倾角易退化），波长默认固定。
_DEFAULT_FREE: Dict[str, bool] = {
    "dist": True, "poni1": True, "poni2": True,
    "rot1": False, "rot2": False, "rot3": False,
    "wavelength": False,
}

#: Search tolerance (percent) applied around the current guess before
#: refining — mirrors ``pyFAI.gui.cli_calibration.Recalibrate`` (set_tolerance(10),
#: relaxed a little for first guesses further from truth).
#: 精修前在当前初值附近施加的搜索容差（百分比）——对标 pyFAI 官方
#: Recalibrate 流程的 set_tolerance(10)，稍放宽以容忍较差初值。
_REFINE_TOLERANCE_PCT: float = 15.0

#: Maximum theoretical rings rendered by ``ring_overlay``. / 叠加环数上限。
_MAX_OVERLAY_RINGS: int = 64

#: Downsample target for one ring polyline. / 单环折线的降采样点数上限。
_MAX_RING_POINTS: int = 600

#: Peak cap returned by ``pick_peak`` — one click yields the whole clicked
#: massif REGION (seed maximum first, neighbors included), like calib2.
#: 单击拾取返回的峰数上限——一次点击收取整个所点峰群（种子极大优先，含邻近）。
_PICK_PEAK_NMAX: int = 30

#: Default harvest cap for ``ring_pick`` — calib2 sizes full-circle extraction
#: at "360 points for a full circle" (one per degree, RingExtractor._extract);
#: the old fixed 80 starved continuous whole-ring harvests.
#: 环选默认收峰上限——calib2 整环按“每度一点共 360”计（RingExtractor._extract）；
#: 原固定值 80 会截断整环连续收峰。
_RING_PICK_KEEP: int = 360

#: Candidate-pixel floor before ``ring_pick`` relaxes its adaptive threshold
#: from band mean+std to band mean — mirrors calib2's ``size2 < 1000`` rule
#: (RingExtractor._extract). / 环选自适应阈值放宽前的候选像素下限——对标
#: calib2 RingExtractor._extract 的 ``size2 < 1000`` 规则。
_RING_PICK_MIN_PIXELS: int = 1000

#: X-FAIS supplementary calibrants offered in addition to pyFAI's factory
#: set (.D registry). d-spacings in ANGSTROM, descending — exactly the unit
#: and ordering convention of pyFAI's own ``pyFAI/resources/calibration/*.D``
#: files (verified against LaB6.D: "4.15682600 # (1 0 0)"), which
#: ``Calibrant(dspacing=...)`` expects. / X-FAIS 补充标样（pyFAI 工厂标样
#: 之外）。d 间距单位为埃、降序——与 pyFAI 自带 .D 文件（见 LaB6.D）的
#: 单位与排序约定完全一致，直接喂给 ``Calibrant(dspacing=...)``。
#:
# Y2O3 — cubic bixbyite (Ia-3), a = 10.604 Å (standard NIST-class calibrant
# value). d = a / sqrt(h²+k²+l²) for the strong allowed reflections
# (222)(400)(440)(622)(444)(800):
#   10.604/sqrt(12)=3.061111  sqrt(16)=2.651  sqrt(32)=1.87454
#   sqrt(44)=1.598613  sqrt(48)=1.530556  sqrt(64)=1.3255
_CUSTOM_Y2O3_D: List[float] = [
    3.061111, 2.651, 1.87454, 1.598613, 1.530556, 1.3255,
]

# Polypropylene — isotactic α-form powder standard (monoclinic P2₁/c).
#
# PROVENANCE (v0.3.x 用户反馈"丢失了很多线"): the original hand-typed 6-line
# list stopped at d = 3.12 Å (2θ ≈ 28.6° Cu), so every higher-angle ring was
# invisible to picking/overlay. This table was COMPUTED from the published
# crystal structure — Mencik, J. Macromol. Sci. B 6 (1972) 101, COD entry
# 1552371 (P 1 21/c 1; coordinates) on the canonical cell
# a = 6.65 Å, b = 20.78 Å, c = 6.495 Å, β = 99.62° — via full structure
# factors (36 C atoms, Cromer–Mann carbon form factor, Lorentz-polarisation
# weighting). Reflections within 0.4 % in d merge into one line (e.g. 111+050
# at 4.156 Å, the 140/13̄1 doublet at ~4.07 Å). Selection: I ≥ 1 % of the
# (110) line and d ≥ 1.93 Å (2θ ≤ 47.3° Cu Kα) → 39 observable lines, the
# same convention as pyFAI's own .D files (LaB6.D carries >1000).
# 复核锚点：110→6.2526, 040→5.1950, 130→4.7616, 111/050→4.1560,
# 140/13̄1→4.0718, 041→4.0344, 150→3.5102, 060→3.4633, 200/14̄1→3.2851,
# 220/20̄1→3.1386 …，与文献 α-iPP 粉末图一致。
_CUSTOM_PP_D: List[float] = [
    6.2526, 5.1950, 4.7616, 4.1560, 4.0718, 4.0344, 3.9262, 3.6166,
    3.5102, 3.4633, 3.2851, 3.2018, 3.1645, 3.1386, 3.0877, 3.0623,
    2.8588, 2.7257, 2.7044, 2.6933, 2.6543, 2.5552, 2.5046, 2.4224,
    2.4070, 2.3808, 2.3257, 2.3089, 2.1855, 2.1735, 2.1567, 2.1480,
    2.1264, 2.0976, 2.0425, 2.0172, 1.9644, 1.9357, 1.9200,
]

#: name → d-spacing list (Å). Names show up in ``list_calibrants`` and are
#: accepted by ``setup`` (calibrantName / calibrant). / 名称→d 间距列表（埃）。
#: 名称会出现在 ``list_calibrants`` 中并可被 ``setup`` 接受。
_CUSTOM_CALIBRANTS: Dict[str, List[float]] = {
    "Y2O3_custom": list(_CUSTOM_Y2O3_D),
    "Polypropylene_custom": list(_CUSTOM_PP_D),
}

#: Citation block returned by export_poni. / 导出时附带的文献引用信息。
_CITATION: Dict[str, str] = {
    "calib2_paper": (
        "Kieffer, Valls, Blanc & Hennig, J. Synchrotron Rad. 27 (2020) "
        "558-566, doi:10.1107/S1600577520000776"
    ),
    "pyfai_paper": (
        "Ashiotis et al., J. Appl. Cryst. 48 (2015) 510-519, "
        "doi:10.1107/S1600576715004306"
    ),
    "license": "pyFAI is MIT-licensed",
    # Ready-made DOI links so the frontend never has to guess.
    # 现成 DOI 链接，前端无需再兜底猜值。
    "calib2_url": "https://doi.org/10.1107/S1600577520000776",
    "pyfai_url": "https://doi.org/10.1107/S1600576715004306",
}


# ---------------------------------------------------------------------------
# Small helpers / 小工具
# ---------------------------------------------------------------------------

def _err(message_en: str, message_zh: str = "") -> Dict[str, str]:
    """Build a bilingual error payload. / 构造双语错误返回。"""
    msg = f"{message_en}" + (f" / {message_zh}" if message_zh else "")
    return {"status": "error", "message": msg}


#: Bilingual refusal for calibrant-dependent actions (update_peaks / refine /
#: ring_overlay) on an internal-standard session — those need a calibrant's
#: theoretical ring list, which such a session deliberately does not have.
#: 依赖标样的动作（update_peaks / refine / ring_overlay）在内标会话上的双语
#: 拒绝理由——它们需要标样的理论环列表，而内标会话刻意不含标样。
_INTERNAL_MODE_ERR_EN = "Not available in internal-standard mode; use calibrant mode"
_INTERNAL_MODE_ERR_ZH = "内标定标模式下不可用，请使用标样模式"


def _internal_mode_error() -> Dict[str, str]:
    """Bilingual refusal payload for the internal-standard guard.
    内标模式守卫的双语拒绝返回。"""
    return _err(_INTERNAL_MODE_ERR_EN, _INTERNAL_MODE_ERR_ZH)


#: Bilingual refusal for ``set_center`` on a FIXED-CENTRE session (com mode):
#: the direct-beam centroid owns the centre, so a canvas click must not
#: silently overwrite it. / 固定中心会话（直通光模式）上 ``set_center`` 的
#: 双语拒绝理由——中心归直通光质心所有，画布点击不得静默覆盖。
_FIXED_CENTER_ERR_EN = (
    "Beam centre is fixed to the direct-beam centroid in this session; "
    "re-pick the centre in the direct-beam step"
)
_FIXED_CENTER_ERR_ZH = "本会话光束中心已固定为直通光质心；请回到直通光步骤重新定心"


def _fixed_center_error() -> Dict[str, str]:
    """Bilingual refusal payload for the fixed-centre guard.
    固定中心守卫的双语拒绝返回。"""
    return _err(_FIXED_CENTER_ERR_EN, _FIXED_CENTER_ERR_ZH)


def _check_cancel(cancel_event: Optional[asyncio.Event]) -> None:
    """Raise asyncio.CancelledError if the caller requested cancellation.
    若调用方请求取消则抛出 asyncio.CancelledError。"""
    if cancel_event is not None and cancel_event.is_set():
        raise asyncio.CancelledError("calibration cancelled / 标定已取消")


async def _run_blocking(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    """Run ``fn`` in the default thread-pool executor. / 在默认线程池中执行 fn。"""
    loop = asyncio.get_running_loop()
    call = partial(fn, *args, **kwargs) if kwargs else partial(fn, *args)
    return await loop.run_in_executor(None, call)


async def _progress(send_progress: Optional[Callable], fraction: float, message: str) -> None:
    """Fire a progress callback if provided. / 存在回调时上报进度。"""
    if send_progress is not None:
        await send_progress(float(fraction), message)


def _get_session(session_id: Any) -> Optional[Dict[str, Any]]:
    """Fetch a live calibration session. / 按 id 取会话。"""
    if not isinstance(session_id, str):
        return None
    return _SESSIONS.get(session_id)


def _store_session(session: Dict[str, Any]) -> None:
    """Insert/refresh a session with FIFO eviction beyond the cap.
    插入或刷新会话，超限按先进先出淘汰。"""
    sid = session["id"]
    if sid in _SESSIONS:
        _SESSIONS.pop(sid)
    _SESSIONS[sid] = session
    while len(_SESSIONS) > _MAX_SESSIONS:
        oldest = next(iter(_SESSIONS))
        _SESSIONS.pop(oldest)


def _as_float(value: Any, default: Optional[float] = None) -> Optional[float]:
    """Coerce to float, falling back to ``default``. / 安全转 float。"""
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _sweep_2d(data: np.ndarray) -> np.ndarray:
    """Reduce a loaded array to a plain 2-D frame. / 将加载数组规约为 2D 帧。"""
    arr = np.asarray(data)
    while arr.ndim > 2:
        arr = arr[0]
    return arr


def _massif_mask(session: Dict[str, Any], beyond: bool) -> Optional[np.ndarray]:
    """Picking mask for pyFAI ``Massif`` — the session mask (mask file +
    intensity bounds + dead pixels, see ``setup``), None when the calib2-style
    "extract peaks, beyond masked values" variant is requested.
    供 Massif 使用的拾取掩膜——即会话掩膜（掩膜文件 + 强度上下限 + 死像素）；
    勾选“越过掩码提取”（calib2 Ring 工具）时返回 None 不设掩膜。
    """
    if beyond:
        return None
    mask = session.get("mask")
    if mask is not None:
        return mask
    # Legacy fallback for mask-less sessions: dead pixels only.
    # 无掩膜会话的兜底：仅死像素。
    dead = session["data"] < 0
    return dead if bool(dead.any()) else None


def _session_massif(session: Dict[str, Any], beyond: bool) -> Any:
    """Cached pyFAI ``Massif`` per mask variant (PERFORMANCE, 大图响应过慢).

    ``Massif.__init__`` builds a ``Bilinear`` over the full frame and its
    ``peaks_from_area`` / ``find_peaks`` lazily compute ``get_labeled_massif``
    (binning + gaussian blur + labeling) — together several seconds on a
    2048² frame. calib2 keeps ONE Massif for the lifetime of the peak-picking
    task; the old code rebuilt the object inside every pick_peak / ring_pick /
    detect_peaks call, recomputing the labeled massif each time. This helper
    caches one Massif per mask variant ("masked" = session pick mask, "nomask"
    = the beyond-mask calib2 Ring variant) in the session; the expensive
    labeled-massif state lives INSIDE the Massif and is therefore reused
    automatically. Invalidated by ``setup`` (``massif_cache`` reset), which is
    the only path that can change the image or the mask.
    会话级 Massif 缓存（性能修复：大图响应过慢）。按掩膜变体缓存一个 Massif；
    昂贵的 labeled massif 状态在 Massif 对象内部，随对象复用自动命中。仅在
    setup（可能更换图像/掩膜的唯一路径）时重置缓存。cache 命中会记 INFO 日志
    （测试据 "massif cache: HIT" 断言）。
    """
    from pyFAI.massif import Massif

    mask = None if beyond else _massif_mask(session, False)
    key = "nomask" if mask is None else "masked"
    cache = session.setdefault("massif_cache", {})
    massif = cache.get(key)
    if massif is None:
        massif = Massif(data=session["data"], mask=mask)
        cache[key] = massif
        logger.info(
            "calibration massif cache: MISS → built %s Massif (session %s)",
            key, session.get("id"),
        )
    else:
        logger.info(
            "calibration massif cache: HIT (%s variant, session %s)",
            key, session.get("id"),
        )
    return massif


def _downsample_mask_grid(mask: np.ndarray, max_dim: int = 256) -> Dict[str, Any]:
    """Coarse tile-any downsample of a boolean mask for the canvas overlay.

    The mask is reduced to ≤ ``max_dim``×``max_dim`` tiles; a tile is True
    (1) when ANY of its pixels is masked, so no masked cluster can hide between
    tiles. Grid is returned row-major flattened as 0/1 ints.
    将布尔掩膜降采样为 ≤256×256 的粗网格用于画布叠加；任一像素被屏蔽则该格
    为 1（tile-any），屏蔽簇不会藏在格间。grid 按行优先展平为 0/1。
    """
    h, w = mask.shape
    rows = min(max_dim, int(h))
    cols = min(max_dim, int(w))
    # linspace starts are strictly increasing ints while rows <= h (spacing ≥1),
    # so reduceat segments tile the frame exactly.
    # rows ≤ h 时 linspace 起点严格递增，reduceat 分段恰好铺满整帧。
    row_starts = np.linspace(0, int(h), rows + 1).astype(np.intp)[:-1]
    col_starts = np.linspace(0, int(w), cols + 1).astype(np.intp)[:-1]
    tiles = np.logical_or.reduceat(
        np.logical_or.reduceat(mask, row_starts, axis=0),
        col_starts, axis=1,
    )
    return {
        "rows": int(rows),
        "cols": int(cols),
        "grid": tiles.astype(np.uint8).ravel().tolist(),
    }


def _fit_circle(ys: np.ndarray, xs: np.ndarray) -> tuple:
    """Kåsa algebraic least-squares circle fit through pixel points.

    Minimizes ``a·x²+y² + b·x + c·y + d`` via the linear normal equations
    ``x²+y² = a·x + b·y + c``; center = (a/2, b/2). Extracted from
    ``ring_pick``'s harvest so the internal-standard action and the ring
    extraction share ONE fit implementation (behaviour unchanged).
    像素点上的 Kåsa 代数最小二乘圆拟合：解线性正规方程 x²+y² = a·x+b·y+c，
    圆心 = (a/2, b/2)。由 ring_pick 的收峰逻辑抽出，使内标定标动作与环选
    共享同一份拟合实现（行为不变）。

    Returns / 返回：(cy, cx, radius_px)
    """
    A = np.column_stack([xs, ys, np.ones_like(xs)])
    bb = xs ** 2 + ys ** 2
    sol, *_ = np.linalg.lstsq(A, bb, rcond=None)
    cx, cy = sol[0] / 2.0, sol[1] / 2.0
    radius = math.sqrt(max(sol[2] + cx * cx + cy * cy, 0.0))
    return cy, cx, radius


def _circle_rms_px(ys: np.ndarray, xs: np.ndarray, cy: float, cx: float,
                   radius: float) -> float:
    """Fit RMS in px: mean of |distance_i − radius|. / 拟合 RMS（px）：各点到
    圆心的距离与半径之差的绝对值均值。"""
    dist = np.hypot(ys - cy, xs - cx)
    return float(np.mean(np.abs(dist - radius)))


def _geometry_summary(gr: Any, pixel1: float, pixel2: float) -> Dict[str, Any]:
    """Export a refined geometry in UI-friendly units. / 以界面友好单位导出几何。"""
    return {
        "dist_mm": float(gr.dist) * 1e3,
        "poni1_mm": float(gr.poni1) * 1e3,
        "poni2_mm": float(gr.poni2) * 1e3,
        "rot1_deg": float(gr.rot1) * 180.0 / math.pi,
        "rot2_deg": float(gr.rot2) * 180.0 / math.pi,
        "rot3_deg": float(gr.rot3) * 180.0 / math.pi,
        "wavelength_A": float(gr.wavelength) * 1e10,
        # poni1 runs along rows (y), poni2 along columns (x).
        # poni1 沿行（y），poni2 沿列（x）。
        "center_x_px": float(gr.poni2) / pixel2,
        "center_y_px": float(gr.poni1) / pixel1,
    }


# ---------------------------------------------------------------------------
# Lazy pyFAI / silx access (import cost + testability)
# pyFAI / silx 延迟导入（降低导入开销，便于测试）
# ---------------------------------------------------------------------------

def _pyfai_calibrant_module():
    import pyFAI.calibrant as calibrant_mod
    return calibrant_mod


def _resolve_calibrant(
    calibrant_name: Optional[str],
    calibrant_file: Optional[str],
    wavelength_m: float,
) -> Any:
    """Build a wavelength-synced pyFAI Calibrant from a name or a .D file.
    依据标样名或 .D 文件构建已同步波长的 pyFAI 标样对象。"""
    calibrant_mod = _pyfai_calibrant_module()

    calibrant = None
    name_used = ""
    if calibrant_name:
        name_used = str(calibrant_name)
        if name_used in _CUSTOM_CALIBRANTS:
            # X-FAIS supplementary calibrant (no .D file in pyFAI's registry):
            # build straight from the d-spacing list via the public pyFAI
            # calibrant API, same Å unit a .D file would carry.
            # X-FAIS 补充标样（pyFAI 注册表中无对应 .D 文件）：直接按 d 间距
            # 列表经 pyFAI 公共标样 API 构建，单位（埃）与 .D 文件一致。
            calibrant = calibrant_mod.Calibrant(
                dspacing=list(_CUSTOM_CALIBRANTS[name_used]),
            )
        elif not calibrant_mod.CALIBRANT_FACTORY.has_key(name_used):
            raise KeyError(
                f"Unknown calibrant '{name_used}'. / 未知标样 “{name_used}”。"
            )
        else:
            calibrant = calibrant_mod.get_calibrant(name_used)
    elif calibrant_file:
        path = Path(calibrant_file)
        if not path.is_file():
            raise FileNotFoundError(
                f"Calibrant file not found: {path} / 未找到标样文件：{path}"
            )
        try:
            calibrant = calibrant_mod.Calibrant(filename=str(path))
        except ValueError as exc:
            # pyFAI ≥2026.9 raises its own English-only ValueError HERE for a
            # file that exists but carries no d-spacing lines; surface OUR
            # bilingual message instead (older pyFAI constructs an empty
            # Calibrant, which the d-spacing check below still catches).
            # pyFAI ≥2026.9 对「文件存在但无 d 间距」的标样文件在构造时就抛
            # 纯英文 ValueError；此处换成我们自己的双语报错（旧版 pyFAI 会
            # 构造出空标样，由下方的 d 间距检查兜底）。
            raise ValueError(
                f"Calibrant file '{path.name}' contains no d-spacings. / "
                f"标样文件 “{path.name}” 不含 d 间距数据。"
            ) from exc
        name_used = path.stem
    else:
        raise ValueError(
            "Either calibrantName or calibrantFile is required. / "
            "必须提供 calibrantName 或 calibrantFile 之一。"
        )

    # Sync the ring 2θ list to the session wavelength (PEP8 property setter).
    # NOTE pyFAI ≥2026.9: ``Calibrant(filename=...)`` lazy-loads the .D file,
    # so a file WITHOUT d-spacing lines surfaces pyFAI's raw English
    # ``ValueError`` HERE (at first d-spacing access, i.e. the wavelength
    # sync), not at construction — translate it into our bilingual message.
    # Older pyFAI parses eagerly, keeps an empty d-spacing list and falls into
    # the explicit ``has_dspacing`` branch below with the same wording.
    # 将环 2θ 列表与会话波长同步（PEP8 属性赋值）。
    # 注：pyFAI ≥2026.9 的 ``Calibrant(filename=...)`` 惰性加载 .D 文件，
    # 「文件存在但无 d 间距」的原始英文 ValueError 在首次访问 dspacing（即
    # 此处波长同步）时才抛出——统一翻译为双语报错。旧版 pyFAI 急切解析、
    # 留下空 d 间距列表，落到下方显式检查并给出相同措辞。
    try:
        calibrant.wavelength = float(wavelength_m)
        has_dspacing = bool(len(calibrant.dspacing))
    except ValueError as exc:
        filename = getattr(calibrant, "filename", None) or ""
        if filename:
            raise ValueError(
                f"Calibrant file '{Path(str(filename)).name}' contains no "
                f"d-spacings. / 标样文件 “{Path(str(filename)).name}” 不含 d 间距数据。"
            ) from exc
        raise ValueError(
            f"Calibrant '{name_used}' has no d-spacings. / "
            f"标样 “{name_used}” 不含 d 间距数据。"
        ) from exc
    if not has_dspacing:
        raise ValueError(
            f"Calibrant '{name_used}' has no d-spacings. / "
            f"标样 “{name_used}” 不含 d 间距数据。"
        )
    return calibrant, name_used


# ---------------------------------------------------------------------------
# Action handlers / 各 action 处理函数
# ---------------------------------------------------------------------------

async def _action_list_calibrants(payload: dict) -> dict:
    """Enumerate pyFAI's factory calibrants plus the X-FAIS supplements.
    枚举 pyFAI 工厂标样 + X-FAIS 补充标样。"""
    calibrant_mod = _pyfai_calibrant_module()
    names = sorted(
        set(str(n) for n in calibrant_mod.CALIBRANT_FACTORY.keys())
        | set(_CUSTOM_CALIBRANTS.keys()),
    )
    return {"status": "ok", "calibrants": names}


async def _action_setup(payload: dict, send_progress, cancel_event) -> dict:
    """Load image + calibrant + detector and create a calibration session.
    加载标定图、标样与探测器参数，建立标定会话。

    Payload keys / 载荷键：
      filePath       (str, required)  image path / 图像路径
      frame          (int, optional)  HDF5 frame index / HDF5 帧序号
      calibrantName  (str, optional)  pyFAI factory name / pyFAI 标样名;
                     omit BOTH calibrantName and calibrantFile to open an
                     INTERNAL-STANDARD session (``ring_standard`` computes the
                     geometry directly, no calibrant needed)
                     / 同时省略 calibrantName 与 calibrantFile 即建立「内标
                     定标」会话（由 ring_standard 直接算几何，无需标样）
      calibrantFile  (str, optional)  path to a .D d-spacing file / .D 文件路径
      detectorName   (str, optional)  pyFAI registry detector / pyFAI 注册探测器
      pixelSizeUm    (float, optional) fallback pixel size / 兜底像素尺寸（微米）
      wavelengthA    (float, required) wavelength in Å / 波长（埃）
      distGuessMm    (float, required) initial distance guess / 初始距离猜测（毫米）
      centerX        (float, optional) beam-centre seed in pixels (column, x),
                     from a ring fitted on the image / 束流中心种子（列 x，像素），
                     由图上圆环拟合得到
      centerY        (float, optional) beam-centre seed in pixels (row, y) /
                     束流中心种子（行 y，像素）
      sessionId      (str, optional)  reuse an existing session / 复用已有会话
      maskPath       (str, optional)  mask file (.edf/.npy/.tif/.tiff/.npz)
                                       loaded via MaskBuilder / 掩膜文件
      maskMin        (float, optional) intensity lower bound: data < min is
                                       masked / 强度下限：低于者屏蔽
      maskMax        (float, optional) intensity upper bound: data > max is
                                       masked / 强度上限：高于者屏蔽
    """
    from .image_loader import ImageLoader

    await _progress(send_progress, 0.0, "Setting up calibration session / 正在建立标定会话")
    _check_cancel(cancel_event)

    file_path = payload.get("filePath")
    if not file_path or not Path(str(file_path)).is_file():
        return _err(
            f"Image file not found: {file_path}",
            f"未找到图像文件：{file_path}",
        )

    wavelength_a = _as_float(payload.get("wavelengthA"))
    dist_guess_mm = _as_float(payload.get("distGuessMm"))
    if wavelength_a is None or wavelength_a <= 0:
        return _err("wavelengthA is required and must be > 0 / 必须提供有效波长 wavelengthA（> 0）")
    if dist_guess_mm is None or dist_guess_mm <= 0:
        return _err("distGuessMm is required and must be > 0 / 必须提供有效初始距离 distGuessMm（> 0）")
    wavelength_m = wavelength_a * 1e-10
    dist_guess_m = dist_guess_mm * 1e-3

    frame = int(_as_float(payload.get("frame"), 0.0) or 0.0)

    # -- calibrant / 标样 ---------------------------------------------------
    # Accept both spellings: the canonical `calibrantName` and the frontend's
    # short `calibrant` / `detector` (CalibrationView payload style).
    # 同时接受两种拼写：规范名 calibrantName 与前端简写 calibrant/detector。
    #
    # INTERNAL-STANDARD MODE (内标定标模式): when NEITHER a calibrant name nor
    # a .D file is supplied, the session opens WITHOUT a calibrant instead of
    # erroring — the frontend's 内标定标 branch sums a known ring's value into
    # the geometry via ``ring_standard``. An EMPTY ``Calibrant()`` sentinel is
    # stored so every direct ``session["calibrant"]`` consumer (notably
    # ``_build_refinement``'s constructor argument) keeps working; the
    # calibrant-dependent actions (update_peaks / refine / ring_overlay) refuse
    # this session explicitly.
    # 当标样名与 .D 文件都未提供时，会话在无标样下建立而非报错——前端
    # 「内标定标」分支用 ring_standard 由已知环数值直接算几何。会话存放空的
    # ``Calibrant()`` 哨兵，保证所有直接读取 ``session["calibrant"]`` 的路径
    # （尤其是 _build_refinement 的构造参数）不炸；依赖标样的动作
    # （update_peaks / refine / ring_overlay）则显式拒绝该会话。
    calibrant_sel = payload.get("calibrantName") or payload.get("calibrant")
    calibrant_file = payload.get("calibrantFile")
    internal_standard = not calibrant_sel and not calibrant_file
    if internal_standard:
        calibrant = _pyfai_calibrant_module().Calibrant()
        calibrant_name = None
    else:
        try:
            calibrant, calibrant_name = _resolve_calibrant(
                calibrant_sel, calibrant_file, wavelength_m,
            )
        except (KeyError, ValueError, FileNotFoundError) as exc:
            return _err(str(exc))

    await _progress(send_progress, 0.25, "Loading image / 正在加载图像")
    _check_cancel(cancel_event)

    # -- image / 图像 -------------------------------------------------------
    try:
        data, dead_mask, _meta = await _run_blocking(
            ImageLoader.load, str(file_path), None, None, frame,
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Failed to load image: {exc}", f"图像加载失败：{exc}")
    if data is None:
        return _err("No image data loaded / 未能加载图像数据")
    image = _sweep_2d(data)
    if image.ndim != 2 or min(image.shape) < 8:
        return _err("Image is not a valid 2-D frame / 图像不是有效的 2D 帧")
    shape = (int(image.shape[0]), int(image.shape[1]))

    # -- mask / 掩膜 ----------------------------------------------------------
    # REQ 1 (mask at setup, 防止拾取错误): an optional mask FILE plus optional
    # intensity bounds combine with dead pixels into session["mask"]; EVERY
    # later picking action (pick_peak / ring_pick / detect_peaks) feeds it to
    # Massif and subtracts it from the candidate area, so hot spots / beamstop
    # edges / saturated blobs can never be harvested as peaks.
    # 可选掩膜文件 + 可选强度上下限 + 死像素合并进会话掩膜；后续所有拾取
    # 动作都把该掩膜喂给 Massif 并从候选区扣除——亮点/遮挡/饱和斑绝不会被收峰。
    mask_path = payload.get("maskPath")
    mask_file: Optional[np.ndarray] = None
    if mask_path:
        if not Path(str(mask_path)).is_file():
            return _err(
                f"Mask file not found: {mask_path}",
                f"未找到掩膜文件：{mask_path}",
            )
        try:
            from .mask_builder import MaskBuilder
            mask_file = await _run_blocking(MaskBuilder.load_mask_file, str(mask_path))
        except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
            return _err(f"Failed to load mask file: {exc}", f"掩膜文件加载失败：{exc}")
        if tuple(mask_file.shape) != shape:
            return _err(
                f"Mask shape {tuple(mask_file.shape)} does not match image shape "
                f"{shape}",
                f"掩膜尺寸 {tuple(mask_file.shape)} 与图像 {shape} 不一致",
            )
    mask_min = _as_float(payload.get("maskMin"))
    mask_max = _as_float(payload.get("maskMax"))

    session_mask: Optional[np.ndarray] = None
    if (mask_file is not None or mask_min is not None or mask_max is not None
            or dead_mask is not None):
        session_mask = np.zeros(shape, dtype=bool)
        if mask_file is not None:
            session_mask |= mask_file
        if mask_min is not None:
            session_mask |= image < mask_min
        if mask_max is not None:
            session_mask |= image > mask_max
        # Dead pixels always count / 死像素始终计入.
        session_mask |= image < 0
        if dead_mask is not None and tuple(getattr(dead_mask, "shape", ())) == shape:
            session_mask |= np.asarray(dead_mask, dtype=bool)

    masked_pixels = int(session_mask.sum()) if session_mask is not None else 0
    mask_stats = {
        "maskedPixels": masked_pixels,
        "ratio": float(masked_pixels) / float(shape[0] * shape[1]),
    }
    mask_overlay = (
        _downsample_mask_grid(session_mask) if session_mask is not None else None
    )

    # -- detector / 探测器像素 ---------------------------------------------
    # The resolved Detector INSTANCE is kept in the session so the exported
    # .poni carries the registry identity (Detector: Eiger2_4M + full
    # Detector_config incl. sensor), matching pyFAI-calib2's export; with only
    # pixel sizes the export degrades to an anonymous generic "Detector".
    # 解析出的 Detector 实例保留进会话：导出 .poni 时携带注册表身份
    # （Detector: Eiger2_4M + 完整 Detector_config 含传感器），与 calib2 一致；
    # 只传像素尺寸时导出会退化为匿名的通用 "Detector"。
    pixel_size_um = _as_float(payload.get("pixelSizeUm"))
    pixel1 = pixel2 = None
    detector_name = payload.get("detectorName") or payload.get("detector")
    detector_obj = None
    if detector_name:
        try:
            from pyFAI.detectors import detector_factory
            det = detector_factory(str(detector_name))
            pixel1 = _as_float(getattr(det, "pixel1", None))
            pixel2 = _as_float(getattr(det, "pixel2", None))
            if pixel1 and pixel2 and pixel1 > 0 and pixel2 > 0:
                detector_obj = det
        except Exception as exc:  # noqa: BLE001 — fall back to pixelSizeUm
            logger.warning("detector_factory(%r) failed: %s", detector_name, exc)
            pixel1 = pixel2 = None
            detector_obj = None
    if (pixel1 is None or pixel2 is None or pixel1 <= 0 or pixel2 <= 0):
        if pixel_size_um is None or pixel_size_um <= 0:
            return _err(
                "Cannot resolve pixel size: provide a valid detectorName or "
                "pixelSizeUm / 无法确定像素尺寸：请提供有效的 detectorName 或 pixelSizeUm",
            )
        pixel1 = pixel2 = pixel_size_um * 1e-6
    pixel_size_um = 0.5 * (pixel1 + pixel2) * 1e6

    # -- beam-centre seed / 束流中心种子 --------------------------------------
    # Optional user-supplied centre (px) — typically a circle fitted through
    # ≥3 points the user clicked on ONE diffraction ring, so no internal
    # standard is needed. Stored in pyFAI's metre convention for the session
    # geometry: poni1 runs along rows (y), poni2 along columns (x) — the
    # inverse of _geometry_summary's pixel conversion. No frame-bounds check:
    # the beam centre may legitimately sit outside the image.
    # 可选用户中心（像素）——通常由用户在某一衍射环上点选 ≥3 点拟合圆得到，
    # 无需内标。以 pyFAI 的米制约定存入会话几何：poni1 沿行（y）、poni2 沿列
    # （x），与 _geometry_summary 的像素换算互为逆变换。不做画幅边界校验：
    # 束流中心可以合法地位于图像之外。
    center_x = _as_float(payload.get("centerX"))
    center_y = _as_float(payload.get("centerY"))
    center0: Optional[tuple] = None
    if center_x is not None and center_y is not None:
        center0 = (center_y * float(pixel1), center_x * float(pixel2))

    # -- session / 会话 ------------------------------------------------------
    session_id = payload.get("sessionId")
    session = _get_session(session_id)
    if session is None:
        session = {"id": uuid4().hex}
    session.update(
        {
            "data": image.astype(np.float32, copy=True),
            "calibrant": calibrant,
            "pixel1": float(pixel1),
            "pixel2": float(pixel2),
            "shape": shape,
            "wavelength": wavelength_m,
            "dist0": dist_guess_m,
            # Beam-centre seed (metres, poni1=y·pixel1 / poni2=x·pixel2) or
            # None — consumed by _guess_integrator and _build_refinement as the
            # FIRST-GUESS centre, ahead of guess_poni()'s ellipse estimate.
            # 束流中心种子（米制，poni1=y·pixel1 / poni2=x·pixel2）或 None——
            # 由 _guess_integrator 与 _build_refinement 作为首猜中心消费，
            # 优先于 guess_poni() 的椭圆拟合估计。
            "center0": center0,
            # FIXED-CENTRE session (2026-10-21 direct-beam mode): the centre is
            # already known from the direct beam, so refine must optimise the
            # DISTANCE ONLY and ring_standard must reuse center0 as its fixed
            # centre. / 固定中心会话（2026-10-21 直通光模式）：中心已由直通光
            # 确定，故 refine 只优化距离、ring_standard 以 center0 为固定中心。
            "fixed_center": bool(payload.get("fixedCenter")),
            "peaks": [],
            "gr": None,
            "mask": session_mask,
            # Provenance for the .poni export: registry detector instance +
            # names echoed into the file's comments (calib2-style).
            # 供 .poni 导出的溯源信息：注册表探测器实例 + 写入文件注释的名称
            # （calib2 风格）。
            "detector": detector_obj,
            "detector_name": str(detector_name) if detector_obj is not None else None,
            "calibrant_name": calibrant_name,
            # Internal-standard session flag: True when the session was opened
            # WITHOUT a calibrant (ring_standard path). Guards the
            # calibrant-dependent actions; also reported in ring_standard's
            # response so the UI can label the wizard mode.
            # 内标会话标志：无标样建立（ring_standard 路径）时为 True。
            # 用于拦截依赖标样的动作，并在 ring_standard 响应中回带供界面标注。
            "internal_standard": internal_standard,
            # Last ring_standard result (UI echo: centre / radius / unit /
            # value) — informational only, process restart clears it with the
            # session. / 最近一次 ring_standard 结果（回显用），仅信息性字段，
            # 随进程内会话消亡。
            "ring_standard": None,
            "image_path": str(file_path),
            # Rotation parameters the user has actually engaged (enabled for
            # refinement); see _build_refinement / _write_poni_sync.
            # 用户真正启用过（放开精修）的旋转参数；见 _build_refinement /
            # _write_poni_sync。
            "engaged_rot": set(),
            # PERFORMANCE (大图响应过慢): picking caches die with the frame.
            # setup is the ONLY path that can change the image or the mask,
            # so resetting here covers every invalidation case.
            # setup 是唯一可能更换图像/掩膜的路径，在此重置即覆盖全部失效场景。
            "massif_cache": {},
            "tth_cache": None,
        },
    )
    _store_session(session)

    await _progress(send_progress, 1.0, "Session ready / 会话就绪")
    return {
        "status": "ok",
        "sessionId": session["id"],
        "shape": [shape[0], shape[1]],
        "calibrantName": calibrant_name,
        "pixelSizeUm": pixel_size_um,
        "wavelengthA": wavelength_a,
        "distMm": dist_guess_mm,
        "maskStats": mask_stats,
        "maskOverlay": mask_overlay,
        # Echo of the accepted centre seed (px) — null when not supplied /
        # partially supplied. 已接受的中心种子回显（像素）；未提供或只提供
        # 一半时为 null。
        "seededCenterPx": (
            {"x": center_x, "y": center_y} if center0 is not None else None
        ),
    }


async def _action_detect_peaks(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Automatic peak-group extraction with pyFAI.massif.Massif.
    用 pyFAI.massif.Massif 自动提取峰组。

    Sensitivity mapping (pyFAI 2026.3.0 has no direct "sensitivity" knob on
    Massif, so it drives the two underlying controls of
    ``Massif.peaks_from_area``):
    灵敏度映射（2026.3.0 的 Massif 没有 “灵敏度” 旋钮，因此映射到
    ``peaks_from_area`` 的两个底层控制量）：
      * intensity cutoff = data_max * lerp(0.5 → 0.1, sensitivity)
        — higher sensitivity lowers the cutoff so fainter rings contribute;
        更高的灵敏度降低强度阈值，让弱环也能出点；
      * keep            = 60 + 340 * sensitivity
        — total control points retained (with dmin = 10 px de-duplication).
        控制点总数上限（配合 dmin = 10 px 去重）。

    Internal-standard sessions are deliberately NOT refused here (unlike
    update_peaks / refine / ring_overlay): this action has no calibrant
    dependency, the internal-standard wizard never reaches it, and leaving it
    callable keeps the API orthogonal. / 内标会话在此故意不拦（与
    update_peaks / refine / ring_overlay 不同）：本动作无标样依赖，内标向导
    也不会走到它，放开可保持 API 正交。
    """
    await _progress(send_progress, 0.0, "Detecting peaks / 正在自动寻峰")
    _check_cancel(cancel_event)

    # Default 0.2 since 2026-10-22 (user report: 0.5 made massif peak
    # recognition too wide; the advanced UI area is now expanded by default).
    # 默认 0.2（2026-10-22 用户反馈 0.5 下峰识别过宽；高级区已默认展开）。
    sensitivity = _as_float(payload.get("sensitivity"), 0.2)
    if sensitivity is None:
        sensitivity = 0.2
    sensitivity = min(max(sensitivity, 0.0), 1.0)

    def _massif_pick(session: Dict[str, Any], beyond_mask: bool, cutoff: float,
                     keep: int, dmin: float) -> list:
        # Contiguous default: the SESSION mask (mask file + thresholds + dead
        # pixels) blocks extraction; the calib2-style "extract beyond masked
        # values" toggle disables it. Masked pixels are ALSO removed from the
        # candidate area — peaks_from_area admits any position inside the area,
        # so the area must exclude masked ones for them to be truly unpickable.
        # PERFORMANCE: the Massif comes from the session cache (labeled-massif
        # state is reused instead of being rebuilt per call).
        # 默认连续提取：会话掩膜（文件 + 阈值 + 死像素）阻断提取；勾选“越过掩码
        # 提取”后禁用。掩膜像素同时从候选区扣除；Massif 改用会话缓存（labeled
        # massif 状态复用，不再每次重建）。
        pick_mask = None if beyond_mask else _massif_mask(session, False)
        massif = _session_massif(session, beyond_mask)
        image = session["data"]
        area = image > cutoff
        if pick_mask is not None:
            area = area & ~pick_mask
        if not area.any():
            return []
        return massif.peaks_from_area(area, Imin=cutoff, keep=keep, dmin=dmin)

    data = session["data"]
    data_max = float(np.nanmax(data))
    if not math.isfinite(data_max) or data_max <= 0:
        return _err("Image has no usable signal / 图像无有效信号")
    cutoff = data_max * (0.5 * (1.0 - sensitivity) + 0.1 * sensitivity)
    keep = int(60 + 340 * sensitivity)
    dmin = 10.0
    beyond_mask = bool(payload.get("beyondMask"))

    await _progress(send_progress, 0.2, "Running massif peak picking / 正在运行 massif 寻峰")
    try:
        found = await _run_blocking(
            _massif_pick, session, beyond_mask, cutoff, keep, dmin,
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Peak detection failed: {exc}", f"寻峰失败：{exc}")
    _check_cancel(cancel_event)

    h, w = session["shape"]
    peaks: List[Dict[str, Any]] = []
    for pt in found:
        y = float(pt[0])
        x = float(pt[1])
        if not (0.0 <= y < h and 0.0 <= x < w):
            continue
        iy, ix = int(round(y)), int(round(x))
        iy = min(max(iy, 0), h - 1)
        ix = min(max(ix, 0), w - 1)
        peaks.append(
            {"y": iy, "x": ix, "intensity": float(data[iy, ix]), "ring": None},
        )

    session["peaks"] = peaks

    await _progress(send_progress, 1.0, f"Found {len(peaks)} peaks / 找到 {len(peaks)} 个峰")
    result: Dict[str, Any] = {"status": "ok", "peaks": peaks}
    if not peaks:
        result["message"] = (
            "No peaks found; try raising sensitivity or check the image. / "
            "未找到峰；可尝试提高灵敏度或检查图像。"
        )
    return result


def _guess_integrator(session: Dict[str, Any]):
    """AzimuthalIntegrator for the CURRENT geometry (refined if available, else
    the first guess centre: the user's ring-fitted ``center0`` when a seed was
    supplied, otherwise the image centre). rows=y → poni1, cols=x → poni2.
    以当前几何（有精修结果则用之，否则首猜中心：用户给了圆环拟合的
    ``center0`` 就用它，否则取图像中心）构建积分器。"""
    from pyFAI.integrator.azimuthal import AzimuthalIntegrator

    gr = session.get("gr")
    if gr is not None:
        return AzimuthalIntegrator(
            dist=gr.dist, poni1=gr.poni1, poni2=gr.poni2,
            rot1=gr.rot1, rot2=gr.rot2, rot3=gr.rot3,
            pixel1=session["pixel1"], pixel2=session["pixel2"],
            wavelength=session["wavelength"],
        )
    # User seed priority: centre0 (poni1, poni2) > image centre.
    # 用户种子优先：center0（poni1, poni2）优先于图像中心。
    center0 = session.get("center0")
    if center0 is not None:
        poni1, poni2 = float(center0[0]), float(center0[1])
    else:
        poni1 = 0.5 * session["shape"][0] * session["pixel1"]
        poni2 = 0.5 * session["shape"][1] * session["pixel2"]
    return AzimuthalIntegrator(
        dist=session["dist0"],
        poni1=poni1,
        poni2=poni2,
        pixel1=session["pixel1"], pixel2=session["pixel2"],
        wavelength=session["wavelength"],
    )


def _assign_rings_detailed(
    session: Dict[str, Any],
    ys: np.ndarray,
    xs: np.ndarray,
    kept_rings: Optional[np.ndarray] = None,
    honor_kept: bool = False,
) -> tuple:
    """Assign each peak to the nearest REACHABLE theoretical ring and self-check.

    Returns ``(rings, dtheta_deg, suspect)``:
      rings      — 0-based ring index per peak (``argmin`` of |Δ2θ|; user-kept
                   ring numbers win when ``honor_kept`` and valid);
      dtheta_deg — signed per-peak deviation from the assigned ring's 2θ
                   (degrees; positive = peak sits at larger angle);
      suspect    — per-peak self-check flag, True when the peak lies beyond the
                   midpoint between its assigned ring and the neighbouring ring
                   (i.e. closer to "between rings" than to its own ring).
                   Mirrors the sanity check behind calib2's ring table +
                   geometry residuals, surfaced per peak for the UI's
                   刷新环号/自检 button.

    Unreachable rings (``get_2th()`` → None because sin(θ)>1 at this
    wavelength) map to +inf so they can never be assigned.
    将每个峰匹配到最近的可到达理论环，并做逐峰自检。返回（环号、偏差角
    （度）、可疑标志）。不可达环（get_2th() 为 None）置为 +inf，绝不分配。
    """
    guess = _guess_integrator(session)

    tth_raw = session["calibrant"].get_2th()
    n_rings = len(tth_raw)
    tth_rings = np.array(
        [np.inf if v is None else float(v) for v in tth_raw],
        dtype=np.float64,
    )
    tth_peaks = np.asarray(guess.tth(ys, xs), dtype=np.float64)

    if not np.isfinite(tth_rings).any():
        # Wavelength reaches none of the calibrant's d-spacings — nothing to
        # assign against. Flag everything instead of crashing on all-inf argsort.
        # 波长下无任何可达环——无法分配；全峰标记可疑而非在 inf 上崩溃。
        n = len(tth_peaks)
        return np.zeros(n, dtype=int), np.zeros(n, dtype=np.float64), np.ones(n, dtype=bool)

    diff = np.abs(tth_rings[None, :] - tth_peaks[:, None])
    order = np.argsort(diff, axis=1)
    assigned = order[:, 0].astype(int).copy()
    if honor_kept and kept_rings is not None:
        finite_rings = np.where(np.isfinite(tth_rings))[0]

        def _kept_or_clamp(r) -> int:
            """User ring → kept as-is. Out-of-list indices clamp to the list;
            unreachable indices (sin(θ)>1) clamp IN INDEX SPACE to the nearest
            reachable ring — NEVER re-derived from the current geometry, which
            with a rough centre used to relabel user rings to absurdly high
            numbers (2026-10-23 user report). −1 = fall back to auto.
            用户环号原样保留；越界按标样列表收敛；不可达环按索引距离收敛到
            最近可达环——绝不再按当前几何重排（粗中心下曾把用户环号改成
            超高环号）。−1 = 回退自动分配。"""
            if r is None or not np.isfinite(r) or int(r) < 0:
                return -1
            ri = min(int(r), n_rings - 1)
            if np.isfinite(tth_rings[ri]):
                return ri
            if finite_rings.size == 0:
                return -1
            return int(finite_rings[np.argmin(np.abs(finite_rings - ri))])

        kept = np.asarray([_kept_or_clamp(r) for r in kept_rings], dtype=int)
        use = kept >= 0
        assigned[use] = kept[use]

    deg = 180.0 / math.pi
    dtheta = (tth_peaks - tth_rings[assigned]) * deg
    # Ambiguity scale: distance from the assigned ring to the nearest OTHER
    # ring (excluding the assigned one — with a user-kept wrong ring, the
    # second-closest ring to the peak IS the assigned ring, which would zero
    # the gap and silence the check). / 二义性尺度：所分配环到最近“其它”环的
    # 距离（必须排除自身——用户保留错误环号时，峰的次近环恰为所分配环，
    # 不排除会把间距清零、令自检失明）。
    diff_other = diff.copy()
    rows = np.arange(diff_other.shape[0])
    diff_other[rows, assigned] = np.inf
    other = np.argmin(diff_other, axis=1)
    gap = np.abs(tth_rings[other] - tth_rings[assigned]) * deg
    suspect = np.abs(dtheta) > 0.5 * gap
    # No other reachable ring → no ambiguity to warn about.
    # 没有其它可达环 → 无二义性，不告警。
    suspect &= np.isfinite(gap) & (gap > 0.0)
    return assigned, dtheta, suspect


def _assign_rings(session: Dict[str, Any], ys: np.ndarray, xs: np.ndarray) -> np.ndarray:
    """Backward-compatible thin wrapper: ring indices only.
    兼容旧接口的薄封装：仅返回环号。"""
    rings, _dtheta, _suspect = _assign_rings_detailed(session, ys, xs)
    return rings


def _build_refinement(session: Dict[str, Any], ys: np.ndarray, xs: np.ndarray,
                      rings: np.ndarray) -> Any:
    """Instantiate GeometryRefinement from peaks + current guess geometry.
    依据峰列表与当前初值几何构建 GeometryRefinement。"""
    from pyFAI.geometryRefinement import GeometryRefinement

    data = np.column_stack([ys, xs, rings.astype(np.float64)])
    gr_prev = session.get("gr")
    kwargs: Dict[str, Any] = {
        "data": data,
        "calibrant": session["calibrant"],
        "dist": gr_prev.dist if gr_prev is not None else session["dist0"],
        "pixel1": session["pixel1"],
        "pixel2": session["pixel2"],
        # Registry detector (when the user picked one) → gr.save() writes
        # Detector: <name> + full Detector_config. pixel1/pixel2 stay passed:
        # pyFAI overwrites the detector's pixel sizes with them, and they were
        # derived from this very detector in setup, so identity + sizes agree.
        # 注册表探测器（用户选了探测器时）→ gr.save() 写出 Detector: <名称> +
        # 完整 Detector_config。pixel1/pixel2 仍传：pyFAI 会用它们覆盖探测器的
        # 像素尺寸，而它们本就在 setup 时取自该探测器，身份与尺寸一致。
        "detector": session.get("detector"),
        "wavelength": session["wavelength"],
    }
    if gr_prev is not None:
        # Iterating on a refined geometry: reuse its full parameter set.
        # 在已精修几何上迭代：复用其完整参数。
        kwargs.update(
            poni1=gr_prev.poni1, poni2=gr_prev.poni2,
            rot1=gr_prev.rot1, rot2=gr_prev.rot2, rot3=gr_prev.rot3,
        )
    # else: poni1/poni2 omitted → constructor guess_poni() fits the
    # innermost ring (centroid / ellipse), exactly like pyFAI-calib2.
    # 否则省略 poni1/poni2 → 构造器 guess_poni() 用最内环质心/椭圆拟合，
    # 与 pyFAI-calib2 行为一致。
    gr = GeometryRefinement(**kwargs)
    if gr_prev is None:
        # guess_poni()'s innermost-ring ellipse fit silently seeds rot1/rot2
        # with a tilt estimate. Rotations the user never ENGAGED (enabled for
        # refinement) are pinned back to exactly 0, so the refinement fits
        # dist/poni under — and the exported .poni carries — the same
        # rot=0 geometry (用户反馈：未开 rot1/rot2 却在导出中出现 rot 数据)。
        # The PRE-pin ellipse estimate is kept in the session: when the user
        # engages a rotation for the first time, refine starts from it (not
        # from 0) — pyFAI-calib2's convergence for genuinely tilted detectors.
        # guess_poni() 的最内环椭圆拟合会悄悄给 rot1/rot2 一个倾角估计。用户
        # 从未启用（未放开精修）的旋转角在此钉回恰好 0，使精修在该 rot=0 几何
        # 下拟合 dist/poni，导出的 .poni 也与之自洽。钉零前的椭圆估计保留进
        # 会话：用户首次放开某旋转角时精修从该估计（而非 0）起步——对真有
        # 倾角的探测器保持 calib2 的收敛质量。
        session["guess_rot"] = (float(gr.rot1), float(gr.rot2), float(gr.rot3))
        engaged = session.get("engaged_rot") or set()
        for name in ("rot1", "rot2", "rot3"):
            if name not in engaged:
                setattr(gr, name, 0.0)
        # User-supplied beam centre wins over the guess_poni() ellipse fit:
        # when the frontend sent a circle-fitted centre in the setup payload
        # (no internal standard needed), it seeds poni1/poni2 directly; the
        # ellipse fit still supplies dist and the pre-pin rot estimate above.
        # 用户给定的中心优先于 guess_poni() 椭圆拟合：前端在 setup 载荷中
        # 带来圆环拟合中心（无需内标）时直接作为 poni1/poni2 初值；椭圆拟合
        # 仍提供 dist 与上面保留的钉零前 rot 估计。
        center0 = session.get("center0")
        if center0 is not None:
            gr.poni1, gr.poni2 = float(center0[0]), float(center0[1])
    return gr


def _seed_newly_engaged_rots(session: Dict[str, Any], free: Dict[str, bool],
                             previously_engaged: set) -> None:
    """First-time engagement of a rotation: start the refine from the
    guess_poni() ellipse estimate instead of 0 (never clobbering a value that
    is no longer exactly 0, i.e. already refined or otherwise set).
    用户首次放开某旋转角时，精修从 guess_poni() 的椭圆估计值（而非 0）起步；
    当前值已不是恰好 0（已被精修或另行设置）时绝不覆盖。
    """
    guess_rot = session.get("guess_rot")
    if not guess_rot:
        return
    gr = session.get("gr")
    if gr is None:
        return
    for i, name in enumerate(("rot1", "rot2", "rot3")):
        if free.get(name) and name not in previously_engaged and getattr(gr, name) == 0.0:
            setattr(gr, name, float(guess_rot[i]))


async def _action_update_peaks(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Replace the peak list with the frontend's FULL edited list and assign rings.
    以前端回传的完整峰列表替换会话峰值并分配环号。

    Payload keys / 载荷键：
      sessionId (str, required)
      peaks     (list of {'y','x'(,'ring')}, required; an EMPTY list is a
                tolerated no-op clear — the fix for 完成环选报
                “peaks must be a non-empty list of {'y','x'}”)
      mode      ('assign' (default) | 'keep') — 'keep' honors each peak's own
                ring number (user-edited in the peak table, calib2 semantics)
                and only assigns the ones without one; 'assign' re-derives
                every ring number from the CURRENT geometry (the 刷新环号/自检
                refresh path). / 'keep' 尊重用户在峰表中编辑过的环号，仅对缺失
                者分配；'assign'（默认）全部按当前几何重新分配（自检刷新路径）。
      peaks[*].ringUser (bool, optional) — marks rings the USER set deliberately
                (完成本环 stamp / summary-table renumber). In 'keep' mode such
                rings stay user-owned through refine's automatic refresh;
                'assign' clears every flag. / 标记用户亲手指定的环号：keep 模式
                下这些环号在精修的自动重排中被保留；assign 模式清除全部标记。

    Response peaks carry ``ring`` plus the per-peak self-check fields
    ``dtheta_deg`` (signed deviation from the assigned ring, degrees) and
    ``suspect`` (peak beyond the midpoint toward a neighbouring ring).
    返回的每个峰除 ``ring`` 外还带 ``dtheta_deg`` 与 ``suspect`` 自检字段。
    """
    # Ring assignment needs a calibrant's theoretical rings — internal-
    # standard sessions have none. / 环号分配需要标样的理论环列表，内标会话没有。
    if session.get("internal_standard"):
        return _internal_mode_error()

    await _progress(send_progress, 0.0, "Assigning rings to peaks / 正在为峰分配环号")
    _check_cancel(cancel_event)

    raw_peaks = payload.get("peaks")
    if raw_peaks is None or not isinstance(raw_peaks, list):
        return _err("peaks must be a non-empty list of {'y','x'} / peaks 必须是非空的 {'y','x'} 列表")
    if not raw_peaks:
        # STEP 1 fix: an empty list means "clear", not an error. The old
        # hard error here was the toast the user saw right after 完成环选 when
        # the ring harvest had yielded nothing (frontend then pushed its
        # still-empty list). Clear the session peaks and succeed.
        # 空列表 = 清空而非报错。原硬报错正是“完成环选”后收峰为空时前端
        # 推送空列表所致的弹窗；此处清空会话峰并返回成功。
        session["peaks"] = []
        await _progress(send_progress, 1.0, "Peak list cleared / 峰列表已清空")
        return {
            "status": "ok",
            "peaks": [],
            # No refinement was built for an empty list, so the renderer must
            # not ask for a theoretical-ring overlay it cannot get.
            # 空列表不建立精修器，前端不应再请求理论环叠加。
            "hasGeometry": session.get("gr") is not None,
            "message": "Peak list cleared (no-op) / 峰列表已清空",
        }

    # RING PROVENANCE (2026-10-20, user bug report): a peak whose ring number
    # was set BY THE USER (ring-by-ring 完成本环 / summary-table renumber /
    # frontend ringUser flag) is marked ``ring_user``; refine keeps those rings
    # instead of re-deriving them. 'assign' mode re-derives everything and
    # clears the flags (刷新环号/自检 stays the full-reset path).
    # 环号溯源（2026-10-20 用户缺陷报告）：凡用户亲手指定的环号（逐一环选完成
    # 本环 / 汇总表改号 / 前端 ringUser 标记）都带 ``ring_user`` 标记；精修保留
    # 这些环号、不再重排。'assign' 模式全部重排并清除标记（刷新环号/自检仍是
    # 全量重置路径）。
    honor_kept = str(payload.get("mode", "assign")) == "keep"

    h, w = session["shape"]
    clean: List[tuple] = []
    for pt in raw_peaks:
        y = _as_float(pt.get("y") if isinstance(pt, dict) else None)
        x = _as_float(pt.get("x") if isinstance(pt, dict) else None)
        if y is None or x is None:
            continue
        if not (0.0 <= y < h and 0.0 <= x < w):
            continue
        ring = None
        ring_user = False
        if isinstance(pt, dict):
            ring_num = _as_float(pt.get("ring"))
            if ring_num is not None and float(ring_num).is_integer() and ring_num >= 0:
                ring = int(ring_num)
            ring_user = bool(pt.get("ringUser"))
        elif isinstance(pt, (list, tuple)) and len(pt) > 2:
            ring_num = _as_float(pt[2])
            if ring_num is not None and float(ring_num).is_integer() and ring_num >= 0:
                ring = int(ring_num)
        clean.append((y, x, ring, ring_user))
    if not clean:
        return _err("No valid peaks inside the image / 图像范围内没有有效峰")

    ys = np.array([p[0] for p in clean], dtype=np.float64)
    xs = np.array([p[1] for p in clean], dtype=np.float64)
    kept = np.array([p[2] for p in clean], dtype=object)

    try:
        rings, dtheta, suspect = await _run_blocking(
            _assign_rings_detailed, session, ys, xs, kept, honor_kept,
        )
        gr = await _run_blocking(_build_refinement, session, ys, xs, rings)
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Peak assignment failed: {exc}", f"峰环分配失败：{exc}")
    _check_cancel(cancel_event)

    session["gr"] = gr
    data = session["data"]
    peaks_out: List[Dict[str, Any]] = []
    for (y, x, user_ring, user_flag), ring, dth, susp in zip(clean, rings, dtheta, suspect):
        iy, ix = int(round(y)), int(round(x))
        iy = min(max(iy, 0), h - 1)
        ix = min(max(ix, 0), w - 1)
        # The ring stays USER-OWNED only when the user supplied one, asked to
        # keep it, and the backend indeed honoured it (an unreachable ring
        # number falls back to nearest → auto again).
        # 仅当用户给了环号、以 keep 模式请求、且后端确实尊重了该环号时才算
        # 用户所有（不可达环号回退最近环 → 重新视为自动）。
        kept_user = bool(
            honor_kept and user_flag and user_ring is not None and int(ring) == int(user_ring)
        )
        peaks_out.append(
            {
                "y": iy, "x": ix,
                "intensity": float(data[iy, ix]),
                "ring": int(ring),
                "ring_user": kept_user,
                "dtheta_deg": float(dth) if np.isfinite(dth) else None,
                "suspect": bool(susp),
            },
        )
    session["peaks"] = peaks_out

    await _progress(send_progress, 1.0, "Peaks updated / 峰列表已更新")
    # ``hasGeometry``: this call just built (or refreshed) the refinement, so
    # the renderer may fetch the theoretical-ring overlay right away — that is
    # the FIRST moment the backend can produce it (2026-11-04, P1-3).
    # hasGeometry：本次调用已建立/刷新精修器，前端可立即取理论环叠加——
    # 这是后端首次具备该能力的时刻（2026-11-04，P1-3）。
    return {
        "status": "ok",
        "peaks": peaks_out,
        "hasGeometry": session.get("gr") is not None,
    }


def _run_refine(gr: Any, passes: int, fix: List[str]) -> None:
    """Synchronous refinement step (executed in the thread pool).
    同步精修（在线程池中执行）。

    Constraint handling / 约束处理（pyFAI 2026.3.0 实测）：
      * ``GeometryRefinement.refine3(maxiter, fix=[names])`` provides a clean
        per-parameter fix API — fixed names are held as constants inside the
        SLSQP optimiser. ``refine2`` is a thin wrapper over ``refine3`` whose
        only extra behaviour is re-defaulting ``fix`` to ``["wavelength"]``
        when handed an EMPTY list; therefore refine2 is called only with a
        non-empty fix list, and an empty list (everything free) goes straight
        to refine3 so a user-freed wavelength is genuinely refined.
        ``refine3(maxiter, fix)`` 提供干净的分参数固定 API（固定项作为常量进入
        SLSQP 优化器）；``refine2`` 只是对 refine3 的薄封装，唯一附加行为是在
        收到空 fix 列表时把 fix 重置为 ``["wavelength"]``。因此仅在 fix 非空时
        调用 refine2，fix 为空（全部自由）时直连 refine3，确保用户放开的波长
        真正参与精修。
      * ``refine1`` (unconstrained leastsq, 6 geometry params, wavelength
        inherently fixed) has NO fix argument, so it is used only when the
        requested fix set is a subset of {"wavelength"}; any geometry
        parameter fixed with passes=1 falls back to refine3's constrained
        solver (documented deviation — refine-then-restore is never used).
        ``refine1``（无约束最小二乘，仅 6 个几何参数，波长天然固定）不支持
        fix 参数，故仅当需要固定的参数是 {"wavelength"} 子集时使用；
        passes=1 且固定了几何参数时退回 refine3 的约束求解器（此处为偏差
        说明——绝不采用“先精修再回写”的做法）。
    """
    gr.set_tolerance(_REFINE_TOLERANCE_PCT)
    if passes <= 1:
        if set(fix) <= {"wavelength"}:
            gr.refine1()
        else:
            gr.refine3(fix=fix)
    elif passes == 2:
        if fix:
            gr.refine2(fix=fix)
        else:
            gr.refine3(fix=fix)
    else:
        gr.refine3(fix=fix)


def _refine_residuals(gr: Any) -> List[Dict[str, Any]]:
    """Per-ring measured-vs-theoretical 2θ residuals (degrees).
    每环实测 2θ 与理论 2θ 之差（度）。"""
    data = np.asarray(gr.data, dtype=np.float64)
    rings = data[:, 2].astype(int)
    tth_rings = np.asarray(gr.calibrant.get_2th(), dtype=np.float64)
    deg = 180.0 / math.pi
    out: List[Dict[str, Any]] = []
    for ring in sorted(set(rings.tolist())):
        sel = rings == ring
        if not sel.any() or ring >= len(tth_rings):
            continue
        tth_meas = float(np.mean(gr.tth(data[sel, 0], data[sel, 1]))) * deg
        tth_theo = float(tth_rings[ring]) * deg
        out.append(
            {
                "ring": int(ring),
                "tth_meas_deg": tth_meas,
                "tth_theo_deg": tth_theo,
                "delta_deg": tth_meas - tth_theo,
            },
        )
    return out


async def _apply_center_seed(
    session: Dict[str, Any], y: float, x: float,
) -> Dict[str, Any]:
    """Apply a beam-centre seed (pixel y/x) to the session — shared by
    ``set_center`` (canvas click) and ``beam_center_com`` (region centroid).

    Writes ``center0`` (poni1, poni2), overrides a live refinement's
    poni1/poni2, and re-derives the ring numbers of AUTO-assigned peaks under
    the new centre (user-owned ``ring_user`` rings honored). Internal-standard
    sessions carry no peaks, so they simply take the centre seed.
    把光束中心种子（像素 y/x）落到会话——``set_center``（画布点击）与
    ``beam_center_com``（区域质心）共用。写入 ``center0``（poni1, poni2）、
    覆写已有精修器的 poni1/poni2，并按新中心重排自动分配的环号（用户所有的
    ring_user 环号保留）。内标会话无峰，直接接受中心种子。
    """
    pixel1 = float(session["pixel1"])
    pixel2 = float(session["pixel2"])
    poni1 = float(y) * pixel1
    poni2 = float(x) * pixel2
    session["center0"] = (poni1, poni2)

    peaks_now = session.get("peaks") or []
    rings_refreshed = 0
    gr = session.get("gr")
    if peaks_now:
        ys = np.array([float(p["y"]) for p in peaks_now], dtype=np.float64)
        xs = np.array([float(p["x"]) for p in peaks_now], dtype=np.float64)
        kept = np.array(
            [
                int(p["ring"]) if (p.get("ring_user") and p.get("ring") is not None) else None
                for p in peaks_now
            ],
            dtype=object,
        )
        try:
            rings, dtheta, suspect = await _run_blocking(
                _assign_rings_detailed, session, ys, xs, kept, True,
            )
            gr = await _run_blocking(_build_refinement, session, ys, xs, rings)
        except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
            return _err(f"Ring re-assignment failed: {exc}", f"环号重排失败：{exc}")
        # The clicked centre WINS over whatever _build_refinement seeded
        # (gr_prev poni or guess_poni's ellipse fit). / 点击中心优先于
        # _build_refinement 的一切种子（前次 poni 或椭圆拟合）。
        gr.poni1, gr.poni2 = poni1, poni2
        session["gr"] = gr
        # Geometry changed → the cached 2θ map behind ring_overlay is stale.
        # 几何已变 → ring_overlay 背后的 2θ 缓存失效。
        session["tth_cache"] = None
        for p, ring, dth, susp in zip(peaks_now, rings, dtheta, suspect):
            if p.get("ring") != int(ring):
                rings_refreshed += 1
                p["ring_user"] = False
            p["ring"] = int(ring)
            p["dtheta_deg"] = float(dth) if np.isfinite(dth) else None
            p["suspect"] = bool(susp)

    geom_src = gr if gr is not None else _guess_integrator(session)
    geometry = _geometry_summary(geom_src, pixel1, pixel2)
    return {
        "status": "ok",
        "geometry": geometry,
        "peaks": peaks_now,
        "rings_refreshed": rings_refreshed,
        "center": {"y": float(y), "x": float(x)},
    }


async def _action_set_center(session: Dict[str, Any], payload: dict) -> dict:
    """Set the beam-centre FIRST GUESS from a canvas click (2026-10-20 feature).

    The click (pixel y/x) becomes the session's ``center0`` seed AND, when a
    refinement already exists, poni1/poni2 of the live geometry. Because the
    centre DEFINES the coordinate system every 2θ is measured in, the ring
    numbers of AUTO-assigned peaks are re-derived under the new centre right
    away (user-owned ``ring_user`` rings are honored, never renumbered), so
    the overlay/table stay consistent — the coordinate-system shift the
    feature request explicitly warned about.
    以画布点击设置光束中心初猜（2026-10-20 新功能）。点击（像素 y/x）写入会话
    ``center0`` 种子；已有精修器时同时改写其 poni1/poni2。中心决定了所有 2θ
    的坐标系，故自动分配的环号立即按新中心重排（用户所有的 ring_user 环号被
    保留、绝不改号），使环叠加与峰表保持一致——即需求中特别提醒的坐标系变化
    联动。
    """
    if session.get("internal_standard"):
        return _internal_mode_error()
    # FIXED-CENTRE session (com mode, 2026-11-04): the direct-beam centroid
    # owns the centre. Allowing a canvas click to overwrite it used to silently
    # undo the whole point of the mode (centre fixed, distance only) — reject
    # it explicitly instead, in both languages.
    # 固定中心会话（直通光模式，2026-11-04）：中心归直通光质心所有。此前画布
    # 点击会静默覆盖它，等于抹掉「中心固定、只优化距离」的全部意义——现显式
    # 双语拒绝。
    if session.get("fixed_center"):
        return _fixed_center_error()

    y = _as_float(payload.get("y"))
    x = _as_float(payload.get("x"))
    if y is None or x is None:
        return _err(
            "y/x (pixel coordinates) required / 需要像素坐标 y/x",
        )
    return await _apply_center_seed(session, y, x)


async def _action_refine(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Constrain-refine the session geometry. / 约束精修会话几何。

    Payload keys / 载荷键：
      sessionId (str, required)
      free      (dict, optional) {dist,poni1,poni2,rot1,rot2,rot3,wavelength}→bool
                defaults: dist/poni1/poni2 free; rot1–3 and wavelength fixed
                / 默认 dist/poni1/poni2 自由，rot1–3 与波长固定
      passes    (int, optional) 1|2|3 (default 2) → refine1 / refine2 / refine3
    """
    # Refinement fits peaks to a calibrant's theoretical rings — internal-
    # standard sessions have no peaks/calibrant to refine.
    # 精修把峰拟合到标样的理论环上——内标会话没有峰也没有标样。
    if session.get("internal_standard"):
        return _internal_mode_error()

    await _progress(send_progress, 0.0, "Refining geometry / 正在精修几何")
    _check_cancel(cancel_event)

    gr = session.get("gr")
    if gr is None:
        return _err(
            "No peaks assigned yet: run update_peaks first / 尚未分配峰：请先执行 update_peaks",
        )

    # BUGFIX 2026-10-13 (user report): refine used whatever ring numbers the
    # LAST update_peaks left inside session["gr"]. A user who never clicked
    # 刷新环号/自检 refined against a stale assignment — e.g. rings numbered
    # when the initial guess was poor — so 精修中心位点 fitted the WRONG
    # theoretical rings. AUTO-assigned rings are therefore re-assigned from
    # the CURRENT geometry and the refinement rebuilt BEFORE every refine.
    #
    # BUGFIX 2026-10-20 (user report, supersedes the blanket refresh): the
    # blanket refresh also STOMPED rings the user had picked deliberately —
    # with a single PARTIAL ring harvested ring-by-ring, nearest-ring under a
    # rough guess geometry relabels it to a "better" ring and the refine then
    # fits the wrong theoretical ring (the serious bug of 0.3.3). User-owned
    # rings (``ring_user``: 完成本环 stamps / summary-table renumber) are now
    # HONORED by the refresh; only auto-assigned peaks re-derive. 刷新环号/自检
    # (update_peaks mode 'assign') remains the explicit full-reset path.
    # 修复（2026-10-13）：精修原先直接用上一次 update_peaks 留在 session["gr"]
    # 里的环号——用户没点「刷新环号/自检」就会拿旧分配（初值差时的分配）去精修。
    # 自动分配的环号仍在每次精修前按当前几何重排并重建精修器。
    # 修复（2026-10-20，取代一刀切重排）：一刀切重排会把用户逐环工作流亲手指定
    # 的环号也冲掉——只收单个不完整环时，粗几何下的最近环重排会把环号改到
    # “更好”的其它环上，精修随之拟合到错误理论环（0.3.3 的严重缺陷）。现在
    # 用户所有的环号（ring_user：完成本环打标 / 汇总表改号）在重排中被保留，
    # 仅自动分配的峰重新推导；「刷新环号/自检」仍是显式全量重置路径。
    peaks_now = session.get("peaks") or []
    rings_refreshed = 0
    if peaks_now:
        ys = np.array([float(p["y"]) for p in peaks_now], dtype=np.float64)
        xs = np.array([float(p["x"]) for p in peaks_now], dtype=np.float64)
        # kept = ring numbers OWNED by the user (None for auto peaks → they
        # re-derive under the current geometry). / kept = 用户所有的环号
        # （自动峰为 None → 按当前几何重新分配）。
        kept = np.array(
            [
                int(p["ring"]) if (p.get("ring_user") and p.get("ring") is not None) else None
                for p in peaks_now
            ],
            dtype=object,
        )
        try:
            rings, dtheta, suspect = await _run_blocking(
                _assign_rings_detailed, session, ys, xs, kept, True,
            )
            gr = await _run_blocking(_build_refinement, session, ys, xs, rings)
        except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
            return _err(f"Ring re-assignment failed: {exc}", f"环号重排失败：{exc}")
        session["gr"] = gr
        for p, ring, dth, susp in zip(peaks_now, rings, dtheta, suspect):
            if p.get("ring") != int(ring):
                rings_refreshed += 1
                p["ring_user"] = False
            p["ring"] = int(ring)
            p["dtheta_deg"] = float(dth) if np.isfinite(dth) else None
            p["suspect"] = bool(susp)
        _check_cancel(cancel_event)

    free_raw = payload.get("free") or {}
    if not isinstance(free_raw, dict):
        return _err("free must be a dict of parameter→bool / free 必须是 参数→bool 的字典")
    free = dict(_DEFAULT_FREE)
    for name in _PARAM_ORDER:
        if name in free_raw:
            free[name] = bool(free_raw[name])
    # FIXED-CENTRE session (direct-beam mode): the centre AND the rotations are
    # given — only the sample-detector DISTANCE is optimised. Overriding the
    # payload here makes the constraint hold even if the client forgets.
    # 固定中心会话（直通光模式）：中心与旋转角都已给出——只优化样品-探测器
    # 距离。此处覆写载荷，客户端漏传也能保证约束成立。
    fixed_center_session = bool(session.get("fixed_center"))
    if fixed_center_session:
        for name in ("poni1", "poni2", "rot1", "rot2", "rot3", "wavelength"):
            free[name] = False
        free["dist"] = True
        if session.get("center0") is None:
            return _err(
                "This session is centre-fixed but carries no centre seed — "
                "restart the wizard with the direct-beam centre",
                "该会话为固定中心但缺少中心种子——请带直通光中心重新建立会话",
            )
    fix = [name for name in _PARAM_ORDER if not free[name]]
    # Remember which rotations the user actually engaged — never-engaged ones
    # are pinned to exactly 0 by _build_refinement and exported as 0.0.
    # 记录用户真正放开过的旋转角——未启用者由 _build_refinement 钉为恰好 0，
    # 导出时写 0.0。
    engaged = session.setdefault("engaged_rot", set())
    previously_engaged = set(engaged)
    for name in ("rot1", "rot2", "rot3"):
        if free[name]:
            engaged.add(name)
    # First-time engagement seeds the refine from the guess_poni() ellipse
    # estimate (calib2-like start for tilted detectors) instead of 0.
    # 首次放开的旋转角从椭圆估计值起步（倾斜探测器的 calib2 式起点），
    # 而非从 0 起步。
    _seed_newly_engaged_rots(session, free, previously_engaged)

    passes = int(_as_float(payload.get("passes"), 2.0) or 2.0)
    passes = min(max(passes, 1), 3)

    await _progress(send_progress, 0.15, f"Refining (passes={passes}) / 精修中（passes={passes}）")
    try:
        await _run_blocking(_run_refine, gr, passes, fix)
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Refinement failed: {exc}", f"精修失败：{exc}")
    _check_cancel(cancel_event)

    chi2: Optional[float] = None
    try:
        chi2 = float(gr.chi2())
    except Exception:  # noqa: BLE001 — chi2 is informational
        chi2 = None

    residuals = await _run_blocking(_refine_residuals, gr)
    geometry = _geometry_summary(gr, session["pixel1"], session["pixel2"])

    await _progress(send_progress, 1.0, "Refinement complete / 精修完成")
    return {
        "status": "ok",
        "geometry": geometry,
        "chi2": chi2,
        "residuals": residuals,
        # True → this run optimised the distance ONLY (fixed-centre session);
        # the UI labels the result accordingly. / True 时本次只优化了距离
        # （固定中心会话）；界面据此标注结果。
        "fixedCenter": fixed_center_session,
        # Auto ring refresh before refining (BUGFIX 2026-10-13): the updated
        # peak list + how many ring numbers were corrected. 精修前自动环号
        # 重排：更新后的峰列表 + 修正的环号数量。
        "peaks": peaks_now,
        "rings_refreshed": rings_refreshed,
    }


def _extract_ring_overlay(session: Dict[str, Any], gr: Any, calibrant: Any,
                          shape: tuple) -> List[Dict[str, Any]]:
    """Synchronous ring-contour extraction (executed in the thread pool).
    同步环等值线提取（在线程池中执行）。

    PERFORMANCE: the full-frame 2θ map (``gr.array_from_unit``) is cached on
    the session keyed by the geometry parameter tuple — unchanged geometry
    (e.g. a re-draw after a failed refine, or repeated overlays) reuses the
    map instead of recomputing it. setup resets the cache.
    性能：整帧 2θ 图按几何参数元组缓存在会话上；几何不变时复用，不再重算。
    """
    from pyFAI.units import TTH_DEG
    from silx.image.marchingsquares import find_contours

    h, w = int(shape[0]), int(shape[1])
    cache_key = (
        float(gr.dist), float(gr.poni1), float(gr.poni2),
        float(gr.rot1), float(gr.rot2), float(gr.rot3),
        float(gr.wavelength), h, w,
    )
    cache = session.get("tth_cache")
    tth_map: Optional[np.ndarray] = None
    if isinstance(cache, dict) and cache.get("key") == cache_key:
        tth_map = cache.get("map")
        logger.info("calibration tth cache: HIT (session %s)", session.get("id"))
    if tth_map is None:
        tth_map = np.asarray(
            gr.array_from_unit(shape=shape, typ="center", unit=TTH_DEG, scale=True),
            dtype=np.float64,
        )
        session["tth_cache"] = {"key": cache_key, "map": tth_map}
        logger.info("calibration tth cache: MISS → built 2θ map (session %s)", session.get("id"))
    map_min = float(tth_map.min())
    map_max = float(tth_map.max())

    tth_rings = np.asarray(calibrant.get_2th(), dtype=np.float64) * 180.0 / math.pi
    d_spacings = calibrant.dspacing

    rings_out: List[Dict[str, Any]] = []
    for ring_idx in range(len(tth_rings)):
        if len(rings_out) >= _MAX_OVERLAY_RINGS:
            break
        level = float(tth_rings[ring_idx])
        if not (map_min <= level <= map_max):
            continue
        polygons = find_contours(tth_map, level=level)
        if not polygons:
            continue
        # One contour level can come back as SEVERAL disconnected polygons — a
        # ring extending beyond the frame is clipped into separate arcs (and
        # border-hugging loops). The old code concatenated them into one flat
        # list, so the canvas bridged the gap between arcs with a straight
        # line across the image (画布错乱). Keep every polygon as its own
        # polyline under ``segments``; the flat ``points`` (concatenation)
        # stays for older consumers.
        # 一个等值层可能返回多段不相连的等值线——超出画布的环被裁成若干弧段
        # （以及贴边环线）。旧实现拼成一列扁平点，前端把段间空隙画成横穿图像
        # 的直线（画布错乱）。现改为每段独立折线（segments）；扁平 points
        # （拼接结果）保留以兼容旧消费方。
        clipped = []
        for poly in polygons:
            p = np.asarray(poly, dtype=np.float64)
            if len(p) < 2:
                continue
            p = p[
                (p[:, 0] >= 0) & (p[:, 0] <= h - 1)
                & (p[:, 1] >= 0) & (p[:, 1] <= w - 1)
            ]
            if len(p) >= 2:
                clipped.append(p)
        total = sum(len(p) for p in clipped)
        if total < 2:
            continue
        # Downsample to <= _MAX_RING_POINTS per ring, allocated PROPORTIONALLY
        # per polygon (the old flat linspace over the concatenation could skip
        # a small arc entirely).
        # Short arcs (< 8 raw points) are kept verbatim: shaving them down to
        # 2–3 points rounds a tiny corner arc into a chord and makes the
        # overlay visibly miss the image edge; the per-segment floor for the
        # proportional budget is 4 points for the same reason.
        # 每环降采样至 ≤600 点，按段长度比例分配（旧的扁平 linspace 可能整段
        # 跳过小弧段）。短弧（原始点数 < 8）原样保留——削到 2~3 点会把小弧段
        # 拉成弦、叠加明显偏离图像边缘；比例分配的每段下限同样抬到 4 点。
        budgets: List[int] = []
        protected: List[bool] = []
        for p in clipped:
            short = len(p) < 8
            protected.append(short)
            budgets.append(len(p) if short else max(4, int(_MAX_RING_POINTS * len(p) / total)))
        overflow = sum(budgets) - _MAX_RING_POINTS
        while overflow > 0:
            shaved = False
            for i in sorted(range(len(budgets)), key=lambda k: -budgets[k]):
                if overflow == 0:
                    break
                if not protected[i] and budgets[i] > 4:
                    budgets[i] -= 1
                    overflow -= 1
                    shaved = True
            if not shaved:
                break  # every shaveable segment at the 4-point floor / 可削段均已到 4 点下限
        segments = []
        for p, budget in zip(clipped, budgets):
            if len(p) > budget:
                idx = np.unique(np.linspace(0, len(p) - 1, budget).round().astype(int))
                p = p[idx]
            segments.append([[float(r), float(c)] for r, c in p])
        d_val = d_spacings[ring_idx] if ring_idx < len(d_spacings) else None
        rings_out.append(
            {
                "ring": int(ring_idx),
                "d_spacing_A": float(d_val) if d_val is not None else None,
                "segments": segments,
                "points": [pt for seg in segments for pt in seg],
            },
        )
    return rings_out


async def _action_ring_overlay(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Compute iso-contour polylines of every visible theoretical ring.
    计算所有可见理论环的等值线折线（ring_overlay）。

    Payload keys / 载荷键：sessionId (str, required)
    """
    # Theoretical rings come from the calibrant — none in internal-standard
    # mode (the picked ring is drawn from the wizard's own fit circle instead).
    # 理论环来自标样——内标模式没有（所点环由向导自身的拟合圆绘制）。
    if session.get("internal_standard"):
        return _internal_mode_error()

    await _progress(send_progress, 0.0, "Building ring overlay / 正在生成理论环叠加")
    _check_cancel(cancel_event)

    gr = session.get("gr")
    if gr is None:
        return _err(
            "No geometry available yet: run update_peaks (and refine) first / "
            "尚无几何信息：请先执行 update_peaks（与 refine）",
        )

    try:
        rings_out = await _run_blocking(
            _extract_ring_overlay, session, gr, session["calibrant"], session["shape"],
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Ring overlay failed: {exc}", f"理论环叠加失败：{exc}")
    _check_cancel(cancel_event)

    await _progress(send_progress, 1.0, f"{len(rings_out)} rings / {len(rings_out)} 个环")
    return {"status": "ok", "rings": rings_out}


#: Payload caps for integrate_preview's 2-D cake (JSON transport budget).
#: integrate_preview 2D cake 的尺寸上限（JSON 传输预算）。
_INTEGRATE_2D_MAX_RAD: int = 400
_INTEGRATE_2D_MAX_AZIM: int = 360


def _finite_round3(values: np.ndarray) -> list:
    """Round to 3 decimals; non-finite → None (strict-JSON safe).
    保留 3 位小数；非有限值转 None（保证严格 JSON 可解析）。"""
    out = []
    for v in np.round(np.asarray(values, dtype=np.float64).ravel(), 3):
        out.append(float(v) if np.isfinite(v) else None)
    return out


def _integrate_preview_sync(session: Dict[str, Any], gr: Any, npt1d: int,
                            npt_rad: int, npt_azim: int, unit: str) -> dict:
    """Synchronous calibrant integration (executed in the thread pool).
    同步标定图积分（在线程池中执行）。"""
    from pyFAI.integrator.azimuthal import AzimuthalIntegrator

    ai = AzimuthalIntegrator(
        dist=gr.dist, poni1=gr.poni1, poni2=gr.poni2,
        rot1=gr.rot1, rot2=gr.rot2, rot3=gr.rot3,
        pixel1=session["pixel1"], pixel2=session["pixel2"],
        wavelength=session["wavelength"],
    )
    data = session["data"]

    res1d = ai.integrate1d(data, npt1d, unit=unit, method="csr")
    res2d = ai.integrate2d(data, npt_rad, npt_azim, unit=unit, method="csr")

    # 2-D cake: pyFAI returns intensity shaped (nAzim, nRad) — rows are
    # azimuth bins, columns radial bins. Downsample each axis by plain
    # striding to the transport caps, then flatten ROW-MAJOR with the
    # rounded/None-sanitized values.
    # 2D cake：pyFAI 的 intensity 形状为 (nAzim, nRad)——行为方位角、列为径向。
    # 按步长降采样到传输上限后行优先展平（3 位小数、非有限值转 None）。
    intensity = np.asarray(res2d.intensity, dtype=np.float64)
    radial = np.asarray(res2d.radial, dtype=np.float64)
    azimuthal = np.asarray(res2d.azimuthal, dtype=np.float64)
    stride_rad = max(1, math.ceil(intensity.shape[1] / _INTEGRATE_2D_MAX_RAD))
    stride_azim = max(1, math.ceil(intensity.shape[0] / _INTEGRATE_2D_MAX_AZIM))
    intensity = intensity[::stride_azim, ::stride_rad]
    radial = radial[::stride_rad]
    azimuthal = azimuthal[::stride_azim]

    return {
        "1d": {
            "x": [float(v) if np.isfinite(v) else None for v in res1d.radial],
            "y": _finite_round3(res1d.intensity),
        },
        "2d": {
            "intensity": _finite_round3(intensity),
            "nRad": int(intensity.shape[1]),
            "nAzim": int(intensity.shape[0]),
            "xRange": [float(radial[0]), float(radial[-1])],
            "yRange": [float(azimuthal[0]), float(azimuthal[-1])],
        },
        "unit": unit,
    }


async def _action_integrate_preview(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Quick 1-D + 2-D integration preview of the CALIBRANT frame under the
    CURRENT refined geometry (calib2 Integration-task parity).
    以当前精修几何对标定图做 1D/2D 积分预览（对标 calib2 的 Integration 任务）。

    Payload keys / 载荷键：
      sessionId   (str, required)
      npt1d       (int, optional) 1-D bins, default 1024 / 1D 点数，默认 1024
      npt2dRad    (int, optional) 2-D radial bins, default 800 (downsampled
                  to ≤400 before transport) / 2D 径向点数，默认 800（传输前
                  降采样到 ≤400）
      npt2dAzim   (int, optional) 2-D azimuth bins, default 360 / 2D 方位角
                  点数，默认 360
      unit        (str, optional) pyFAI unit, default "q_nm^-1" / pyFAI 单位

    The AzimuthalIntegrator is built exactly like ring_overlay's (refined
    GeometryRefinement parameters); no picking mask is applied — this is a
    raw geometry-QC view, like calib2's integration preview.
    积分器构造与 ring_overlay 完全一致（取精修后的几何参数）；不套拾取掩膜——
    这是几何质检视图，与 calib2 的积分预览一致。
    """
    await _progress(send_progress, 0.0, "Integrating calibrant preview / 正在积分标定预览")
    _check_cancel(cancel_event)

    gr = session.get("gr")
    if gr is None:
        return _err(
            "No geometry available yet: run update_peaks (and refine) first / "
            "尚无几何信息：请先执行 update_peaks（与 refine）",
        )

    npt1d = int(_as_float(payload.get("npt1d"), 1024.0) or 1024.0)
    npt_rad = int(_as_float(payload.get("npt2dRad"), 800.0) or 800.0)
    npt_azim = int(_as_float(payload.get("npt2dAzim"), 360.0) or 360.0)
    unit = str(payload.get("unit") or "q_nm^-1")
    npt1d = min(max(npt1d, 16), 8192)
    npt_rad = min(max(npt_rad, 16), 4096)
    npt_azim = min(max(npt_azim, 16), 720)

    await _progress(send_progress, 0.2, "Running 1D + 2D integration / 正在执行 1D + 2D 积分")
    try:
        result = await _run_blocking(
            _integrate_preview_sync, session, gr, npt1d, npt_rad, npt_azim, unit,
        )
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"Integration preview failed: {exc}", f"积分预览失败：{exc}")
    _check_cancel(cancel_event)

    await _progress(send_progress, 1.0, "Integration preview ready / 积分预览就绪")
    return {"status": "ok", **result}


def _write_poni_sync(gr: Any, out_path: Path, session: Dict[str, Any]) -> str:
    """Serialize the refined geometry to ``out_path`` (truncating write).
    将精修几何序列化写入 out_path（覆盖写）。

    Written by hand instead of calling ``Geometry.save``:
      * pyFAI's save opens the file in APPEND mode — re-exporting to the same
        path stacks poni blocks and every reader (pyFAI included) picks the
        STALE first block, so the file no longer matched what the user asked
        for; here the file is always replaced.
      * Calibrant / Image provenance comments are appended, calib2-style.

    Rot1-3 are always written (calib2 format). Rotations the user never
    enabled hold exactly 0.0 — ``_build_refinement`` pins back the tilt that
    guess_poni()'s innermost-ring ellipse fit silently seeds, so the file
    shows ``Rot: 0.0`` instead of a stray fitted number (用户反馈：没开
    rot1/rot2，结果却不是 0).
    改为自行写出而非调用 ``Geometry.save``：
      * pyFAI 的 save 以追加模式打开文件——向同一路径重复导出会堆叠多个 poni
        块，所有读取方（含 pyFAI）都取陈旧的第一个块，文件内容与用户所请不符；
        此处一律整体覆盖。
      * 末尾追加标样/图像溯源注释（calib2 风格）。
    Rot1-3 始终写出（calib2 格式）。用户从未启用的旋转角严格保持 0.0——
    ``_build_refinement`` 会把 guess_poni() 椭圆拟合悄悄塞入的倾角钉回 0，
    文件中呈现为 ``Rot: 0.0`` 而非来路不明的拟合数。
    """
    from pyFAI.io.ponifile import PoniFile

    comments: List[str] = []
    calibrant_name = session.get("calibrant_name")
    if calibrant_name:
        comments.append(f"Calibrant: {calibrant_name}")
    image_path = session.get("image_path")
    if image_path:
        comments.append(f"Image: {image_path}")

    # Internal-standard DEFAULT-DISTANCE annotation (user request): when
    # ring_standard ran WITHOUT a ring value, the distance is the initial
    # guess (dist0), not a fitted one — only the beam centre was
    # ring-calibrated. Marking it here keeps the default traceable wherever
    # the .poni travels, instead of silently passing as a measured geometry.
    # 内标默认距离标注（用户要求）：ring_standard 未提供环数值时，距离取的是
    # 初始猜测（dist0）而非拟合值——仅束流中心经圆环标定。在此写入标注，使
    # 默认距离随 .poni 流转处处可追溯，而非冒充实测几何。
    if (session.get("ring_standard") or {}).get("dist_defaulted"):
        dist_mm = float(gr.dist) * 1e3
        comments.append(
            f"Dist-default: sample-detector distance defaulted to {dist_mm:.1f} mm "
            "(no ring value q/d/2theta/SD provided; only the beam centre is "
            "ring-calibrated) "
            f"/ 距离为默认值 {dist_mm:.1f} mm——未提供环数值，仅束流中心经圆环标定"
        )

    buf = io.StringIO()
    PoniFile(data=gr).write(buf, comments=comments or None)
    text = buf.getvalue()

    # pyFAI's own loader opens .poni with the locale's default encoding (see
    # PoniParser.read_from_file), so mirror calib2's write side: locale
    # encoding first, UTF-8 only when the comments cannot be encoded in it.
    # Geometry data lines are pure ASCII and unaffected either way.
    # pyFAI 自身的加载器按本地默认编码打开 .poni（见 PoniParser.read_from_file），
    # 故与 calib2 的写侧一致：优先本地编码，注释无法编码时才退 UTF-8。
    # 几何数据行是纯 ASCII，不受影响。
    preferred = _locale.getpreferredencoding(False) or "utf-8"
    try:
        text.encode(preferred)
        encoding = preferred
    except UnicodeEncodeError:
        encoding = "utf-8"
    with open(out_path, "w", encoding=encoding) as f:
        f.write(text)
    return str(out_path)


async def _action_export_poni(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Persist the refined geometry as a standard .poni file.
    将精修几何保存为标准 .poni 文件（export_poni）。

    Payload keys / 载荷键：
      sessionId (str, required)
      savePath  (str, optional) explicit destination; a missing ``.poni``
                extension is appended so the file lands under the name the
                user typed / 显式保存路径；缺 .poni 后缀时自动补齐，确保按
                用户输入的命名落盘
      autoSave  (bool, optional) with no savePath, write to the OS temp dir
                (unique name) and return the path — the backend half of the
                wizard's 去积分 auto-import (frontend then routes to
                /workspace/integrate-1d?poni=<path>) / 无 savePath 时写入系统
                临时目录（唯一文件名）并返回路径——去积分自动导入的后端半边。
    """
    await _progress(send_progress, 0.0, "Exporting .poni / 正在导出 .poni")
    _check_cancel(cancel_event)

    gr = session.get("gr")
    if gr is None:
        return _err("No refined geometry to export / 没有可导出的精修几何")

    save_path = payload.get("savePath")
    if not save_path and bool(payload.get("autoSave")):
        import tempfile

        save_path = str(
            Path(tempfile.gettempdir())
            / f"xfais-calib-{time.strftime('%Y%m%d-%H%M%S')}-{uuid4().hex[:6]}.poni"
        )
    if not save_path:
        return _err("savePath is required / 必须提供 savePath")
    out = Path(str(save_path))
    if out.suffix.lower() != ".poni":
        out = out.with_name(out.name + ".poni")
    if out.is_dir():
        return _err(f"savePath is a directory: {out}", f"保存路径是目录：{out}")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        return _err(f"Cannot create output directory: {exc}", f"无法创建输出目录：{exc}")

    try:
        await _run_blocking(_write_poni_sync, gr, out, session)
    except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
        return _err(f"PONI export failed: {exc}", f"PONI 导出失败：{exc}")
    _check_cancel(cancel_event)

    await _progress(send_progress, 1.0, f"Saved {out} / 已保存 {out}")
    return {
        "status": "ok",
        "savePath": str(out),
        "summary": _geometry_summary(gr, session["pixel1"], session["pixel2"]),
        "citation": dict(_CITATION),
    }


async def _action_seed_from_poni(payload: dict, send_progress) -> dict:
    """Parse an existing .poni back into setup-form seed parameters.
    解析已有 .poni，回填 setup 表单的初始参数（seed_from_poni）。

    Payload keys / 载荷键：filePath (str, required)
    """
    await _progress(send_progress, 0.0, "Parsing .poni / 正在解析 .poni")

    from .poni_importer import parse_poni_file

    file_path = payload.get("filePath")
    if not file_path or not Path(str(file_path)).is_file():
        return _err(f"PONI file not found: {file_path}", f"未找到 PONI 文件：{file_path}")

    parsed = await _run_blocking(parse_poni_file, str(file_path))
    if not parsed:
        return _err(f"Failed to parse PONI file: {file_path}", f"PONI 解析失败：{file_path}")

    distance_m = _as_float(parsed.get("distance"))
    wavelength_m = _as_float(parsed.get("wavelength"))
    poni1_m = _as_float(parsed.get("poni1"))
    poni2_m = _as_float(parsed.get("poni2"))
    pixel_m = _as_float(parsed.get("pixel_size"))
    if not pixel_m or pixel_m <= 0:
        pixel_m = _as_float(parsed.get("pixel2_size"))

    deg = 180.0 / math.pi

    def _px(poni_m: Optional[float]) -> Optional[float]:
        """metres → pixels using the parsed pixel size. / 米 → 像素。"""
        if poni_m is None:
            return None
        if not pixel_m or pixel_m <= 0:
            return None
        return poni_m / pixel_m

    seed = {
        "dist_mm": distance_m * 1e3 if distance_m is not None else None,
        "wavelength_A": wavelength_m * 1e10 if wavelength_m is not None else None,
        "pixel_size_um": pixel_m * 1e6 if (pixel_m and pixel_m > 0) else None,
        # poni1 is along rows (y), poni2 along columns (x); the beam-centre-in-
        # pixels conversion is done here from metres / pixel-size because
        # parse_poni_file keeps poni1/poni2 in metres.
        # poni1 沿行（y），poni2 沿列（x）；parse_poni_file 返回的 poni1/poni2
        # 单位是米，故像素换算在此完成。
        "center_x_px": _px(poni2_m),
        "center_y_px": _px(poni1_m),
        "rot1_deg": _as_float(parsed.get("rot1"), 0.0) * deg,
        "rot2_deg": _as_float(parsed.get("rot2"), 0.0) * deg,
        "rot3_deg": _as_float(parsed.get("rot3"), 0.0) * deg,
    }
    await _progress(send_progress, 1.0, "Seed ready / 初始参数就绪")
    return {"status": "ok", "seed": seed}


# ---------------------------------------------------------------------------
# Entry point / 唯一入口
# ---------------------------------------------------------------------------

async def _action_list_detectors(payload: dict) -> dict:
    """Enumerate pyFAI's registered detector names for the setup dropdown.
    枚举 pyFAI 注册的探测器名，供设置表单下拉选择。"""
    def _list() -> list:
        from .poni_importer import _get_pyfai_detector_registry
        return sorted(_get_pyfai_detector_registry())

    try:
        names = await asyncio.get_event_loop().run_in_executor(None, _list)
        return {"status": "ok", "detectors": names}
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to list detectors: {exc}", f"探测器列表获取失败：{exc}")


async def _action_probe_image(payload: dict) -> dict:
    """Peek at an image: shape + auto-detected pyFAI detector (by max_shape).
    预检图像：尺寸 + 按形状自动匹配的 pyFAI 探测器。

    Used by the setup form right after the user picks a file, so the detector
    dropdown can be pre-selected automatically (user may still override).
    供用户选定图像后立即预填探测器下拉（用户仍可手动改选）。
    """
    file_path = payload.get("filePath")
    if not file_path:
        return _err("filePath is required", "缺少 filePath")
    frame = int(_as_float(payload.get("frame"), 0.0) or 0.0)

    def _probe() -> dict:
        from .image_loader import ImageLoader as _Loader
        data, _dead, _meta = _Loader.load(str(file_path), None, None, frame)
        if data is None:
            raise RuntimeError("no data")
        image = _sweep_2d(data)
        shape = (int(image.shape[0]), int(image.shape[1]))
        from .poni_importer import match_detector_by_shape
        matched = match_detector_by_shape(shape)
        return {
            "shape": list(shape),
            "detector": matched["name"] if matched else None,
            "pixelSizeUm": (matched["pixel1_m"] * 1e6) if matched and matched.get("pixel1_m") else None,
        }

    try:
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, _probe)
        return {"status": "ok", "filePath": str(file_path), **result}
    except Exception as exc:  # noqa: BLE001
        return _err(f"Failed to probe image: {exc}", f"图像预检失败：{exc}")


async def _action_pick_peak(payload: dict, session: dict) -> dict:
    """Click picking with massif snapping (calib2 'pick' tool).
    点击拾取，massif 吸附并收取所点峰群（calib2 的 pick 工具）。

    A single click returns ALL peaks of the clicked massif REGION (the seed
    maximum first, then its neighbors) — the same behaviour as pyFAI-calib2,
    where one pick yields the whole resolved group, not a single pixel.
    ``Massif.find_peaks`` is called with ``nmax=_PICK_PEAK_NMAX`` instead of 1
    so the region's neighboring maxima are included.
    单次点击返回所点峰群 REGION 内的全部峰（先是种子极大值，再是邻近峰）——
    与 pyFAI-calib2 一致：一次拾取得到整组已分辨的峰，而非单个像素。
    find_peaks 以 nmax=_PICK_PEAK_NMAX（而非 1）调用，纳入区域内邻近极大。

    The frontend merges every returned point into its peak list and then calls
    ``update_peaks`` for ring assignment, exactly like calib2's peak table.
    The backward-compatible single-peak key ``peak`` equals ``peaks[0]``.
    前端把全部返回点并入峰列表后再调 update_peaks 做环号分配（与 calib2 一致）。
    兼容旧前端的单峰键 ``peak`` 恒等于 ``peaks[0]``。
    """
    y = _as_float(payload.get("y"))
    x = _as_float(payload.get("x"))
    if y is None or x is None:
        return _err("y/x required", "缺少 y/x")

    data = session["data"]
    h, w = session["shape"]
    iy = min(max(int(round(y)), 0), h - 1)
    ix = min(max(int(round(x)), 0), w - 1)

    def _snap() -> list:
        # beyondMask → calib2 "Ring" tool ("Extract peaks, beyond masked
        # values"): dead pixels stop blocking the snap. Default keeps the
        # contiguous ("Arc") behaviour with the SESSION mask (file + thresholds
        # + dead pixels). PERFORMANCE: the Massif comes from the session cache
        # so the labeled massif is computed once per image/mask, not per click.
        # beyondMask 对应 calib2 Ring 工具（越过掩码值提取）；默认保持 Arc
        # （连续）行为并启用会话掩膜；Massif 走会话缓存，labeled massif 每图
        # 每掩膜只算一次。
        massif = _session_massif(session, bool(payload.get("beyondMask")))
        # find_peaks expects an INT (y, x) tuple — float tuples break its
        # internal numpy indexing. / find_peaks 需要 int (y,x) 元组——浮点
        # 元组会破坏其内部 numpy 索引。
        found = massif.find_peaks((iy, ix), nmax=_PICK_PEAK_NMAX)
        out: List[Dict[str, Any]] = []
        for pt in found:
            fy, fx = float(pt[0]), float(pt[1])
            if not (0.0 <= fy < h and 0.0 <= fx < w):
                continue
            py_, px_ = int(round(fy)), int(round(fx))
            py_ = min(max(py_, 0), h - 1)
            px_ = min(max(px_, 0), w - 1)
            if any(p["y"] == py_ and p["x"] == px_ for p in out):
                continue
            out.append(
                {"y": py_, "x": px_, "intensity": float(data[py_, px_])},
            )
        if not out:
            # No massif group at the click — fall back to the raw click point.
            # 点击处无峰群 — 回退为原始点击坐标。
            out.append({"y": iy, "x": ix, "intensity": float(data[iy, ix])})
        return out

    try:
        peaks = await _run_blocking(_snap)
        return {"status": "ok", "peaks": peaks, "peak": peaks[0]}
    except Exception as exc:  # noqa: BLE001
        return _err(f"Peak pick failed: {exc}", f"单峰拾取失败：{exc}")


def _guide_arc(pts: List[tuple], cy: float, cx: float) -> Optional[tuple]:
    """Angular span covered by the guide points around the fitted centre.

    Returns ``(a0, a1)`` in radians (``a1 - a0 ∈ (0, 2π)``, angles measured
    like ``atan2(y - cy, x - cx)``), grown by a small margin, or ``None`` when
    the points encircle the centre (largest angular gap ≤ π) — then the whole
    ring should be harvested. This is the backend of the "extract CONTIGUOUS
    peaks" (calib2 Arc tool) variant: only the arc the user traced is
    harvested, instead of the full circle.
    计算引导点绕拟合圆心的角度覆盖范围（弧度，a1-a0 ∈ (0,2π)，含少量边距）；
    当点环绕圆心（最大角间隙 ≤ π）时返回 None——应收整环。这是“连续提取”
    （calib2 Arc 工具）语义的后端实现：只收用户画过的那段弧，而非整圆。
    """
    angles = sorted(math.atan2(p[0] - cy, p[1] - cx) for p in pts)
    n = len(angles)
    gaps = [(angles[(i + 1) % n] - angles[i]) % (2.0 * math.pi) for i in range(n)]
    biggest = max(range(n), key=lambda i: gaps[i])
    gap = gaps[biggest]
    if gap <= math.pi:
        return None
    # The contiguous arc starts right after the biggest gap and ends on its
    # other side; grow it by ≤ min(gap/4, 30°) so the harvest reaches a little
    # beyond the traced guides (the massif region would, in calib2).
    # 连续弧从最大间隙之后开始、在其另一侧结束；外扩 ≤ min(gap/4, 30°)。
    grow = min(0.25 * gap, math.radians(30.0))
    a0 = angles[(biggest + 1) % n] - grow
    span = min((2.0 * math.pi - gap) + 2.0 * grow, 2.0 * math.pi)
    a0 = math.remainder(a0, 2.0 * math.pi)
    return a0, a0 + span


async def _action_ring_pick(payload: dict, session: dict) -> dict:
    """Ring picking (calib2 ring/arc tools): user clicks ≥3 points on one ring.

    Least-squares circle fit through the points, then a ring-band mask
    ``|r - R| < tolPx`` feeds ``Massif.peaks_from_area`` — the same mechanism
    calib2 uses to harvest all peaks along a drawn ring/arc.
    环选拾取（calib2 的 ring/arc 工具）：用户在同一环上点 ≥3 个点。对点做最小
    二乘圆拟合，构造 |r-R|<tolPx 环带遮罩送入 Massif.peaks_from_area——与
    calib2 沿所画环/弧批量收峰的机制一致。

    Ring-by-ring workflow (REQ 2): ``assignRing`` (int, 0-based pyFAI ring
    index; null = current behaviour) stamps every harvested peak with that ring
    number directly instead of leaving it for theoretical nearest-ring
    assignment — the backend of the wizard's 当前环号 spinner.
    逐环工作流：``assignRing``（0 起环号；null = 原行为）把收到的峰直接打上该
    环号，而非留给理论最近环分配——向导“当前环号”数字框的后端。

    Extraction variants (STEP 0 study of PeakPickingTask.py:1243-1265):
      * ``extractMode="contiguous"`` (default) — calib2 "Arc" tool,
        tooltip "Extract contiguous peaks": harvest ONLY the contiguous arc
        spanned by the guide points (``_guide_arc``), the SESSION mask
        (setup mask file + thresholds + dead pixels) blocks extraction.
        只收引导点连续覆盖的弧段（连续提取，Arc 工具），会话掩膜阻断提取。
      * ``extractMode="beyond_mask"`` (or legacy ``beyondMask: true``) —
        calib2 "Ring" tool, tooltip "Extract peaks, beyond masked values":
        harvest the FULL 360° ring band and disable the massif mask so masked
        positions never block extraction. 收整环且禁用掩码（越过掩码值提取，
        Ring 工具）。
    Threshold is calib2's adaptive rule (RingExtractor._extract): band
    mean+std, relaxed toward the band mean in two steps when fewer than
    ``_RING_PICK_MIN_PIXELS`` candidates survive. The 2026-10-23 sensitivity
    wiring was REMOVED (same-day user feedback: effect invisible — the knob
    stays scoped to the full-image auto-detect only).
    阈值采用 calib2 的自适应规则（环带 mean+std，候选不足时两级放宽到
    mean）。2026-10-23 曾把灵敏度接入环带阈值，同日按用户反馈撤除（效果
    不可感知——灵敏度只作用于全图自动拾取）。

    Centre auto-seed (2026-10-23 user report: 「选完环中心还锚在图片中央，
    不点预估中心偏差很大、环号全乱」): the Kåsa circle fit through the
    user's OWN guide points already determines the beam centre — the FIRST
    successful harvest on a session with NO explicit centre seed (and no
    refinement yet) writes it via ``_apply_center_seed``, so the 2θ coordinate
    system, ring assignment and the refine's starting geometry all follow the
    picked ring instead of the image centre (calib2-like behaviour).
    中心自动落种子（2026-10-23 用户反馈）：对引导点做的圆拟合本身就给出光束
    中心——首个成功收环在会话尚无中心种子（且未精修）时，经
    ``_apply_center_seed`` 写入，使 2θ 坐标系、环号分配与精修初值都跟随所
    选环，而非图像中心（对齐 calib2 行为）。

    Internal-standard sessions are deliberately NOT refused here: the harvest
    needs no calibrant, the internal-standard wizard uses ring_standard instead
    of ring_pick, and leaving the door open keeps the API orthogonal.
    / 内标会话在此故意不拦：收峰不依赖标样，内标向导走 ring_standard 而非
    ring_pick，放开可保持 API 正交。
    """
    raw_pts = payload.get("points") or []
    pts = []
    for p in raw_pts:
        py_, px_ = _as_float(p.get("y") if isinstance(p, dict) else p[0]), _as_float(
            p.get("x") if isinstance(p, dict) else p[1]
        )
        if py_ is not None and px_ is not None:
            pts.append((py_, px_))
    if len(pts) < 3:
        return _err("Ring picking needs at least 3 points on the ring", "环选需要环上至少 3 个点")
    # 2026-10-23 user request: default band half-width 15 → 5 px. The
    # sensitivity knob is intentionally NOT read here any more (see docstring).
    # 默认环带半宽 15→5px（2026-10-23 用户要求）；不再读取灵敏度。
    tol = _as_float(payload.get("tolPx"), 5.0) or 5.0
    keep = int(_as_float(payload.get("keep"), float(_RING_PICK_KEEP)) or _RING_PICK_KEEP)
    mode = str(payload.get("extractMode") or "")
    if not mode:
        mode = "beyond_mask" if payload.get("beyondMask") else "contiguous"
    beyond = mode == "beyond_mask"

    # REQ 2: optional explicit ring stamp on the harvest. / 收峰直接打上的环号。
    assign_ring: Optional[int] = None
    raw_ring = _as_float(payload.get("assignRing"))
    if raw_ring is not None and float(raw_ring).is_integer() and raw_ring >= 0:
        assign_ring = int(raw_ring)

    data = session["data"]
    h, w = session["shape"]

    def _harvest():
        ys = np.array([p[0] for p in pts], dtype=np.float64)
        xs = np.array([p[1] for p in pts], dtype=np.float64)
        # Algebraic circle fit (Kåsa) — shared with ring_standard.
        # 代数圆拟合（Kåsa）——与 ring_standard 共用同一实现。
        cy, cx, radius = _fit_circle(ys, xs)
        yy, xx = np.ogrid[0:h, 0:w]
        band = np.abs(np.hypot(yy - cy, xx - cx) - radius) <= tol

        # Session mask (REQ 1): masked pixels never contribute candidates, are
        # excluded from the band statistics, and (unless beyond_mask) are fed
        # to Massif so they cannot be harvested either.
        # 会话掩膜：屏蔽像素既不进候选、也不进环带统计；非越过掩码模式下
        # 一并喂给 Massif，确保屏蔽处绝不被收峰。
        pick_mask = None if beyond else _massif_mask(session, False)
        valid_band = band if pick_mask is None else (band & ~pick_mask)

        # calib2-style adaptive cutoff from the band's own statistics, with a
        # TWO-step relaxation (std → std/2 → mean) when candidates starve.
        # 基于环带统计的自适应阈值；候选不足时两级放宽。
        sub = data[valid_band]
        mean = float(np.nanmean(sub))
        std = float(np.nanstd(sub))
        upper = mean + std
        area = valid_band & (data > upper)
        if int(area.sum()) < _RING_PICK_MIN_PIXELS:
            upper = mean + 0.5 * std
            area = valid_band & (data > upper)
        if int(area.sum()) < _RING_PICK_MIN_PIXELS:
            upper = mean
            area = valid_band & (data > upper)

        arc = _guide_arc(pts, cy, cx)
        if not beyond and arc is not None:
            a0, a1 = arc
            ang = np.arctan2(yy - cy, xx - cx)
            in_arc = np.mod(ang - a0, 2.0 * math.pi) <= (a1 - a0)
            area = area & in_arc
            arc_out = {"a0": a0, "a1": a1}
        else:
            arc_out = None

        if not area.any():
            return [], radius, cy, cx, arc_out, upper
        # PERFORMANCE: session-cached Massif — the labeled massif behind
        # peaks_from_area is built once per image/mask variant and reused by
        # every subsequent 完成本环 (the dominant cost on large frames).
        # 会话缓存 Massif：peaks_from_area 背后的 labeled massif 每图每掩膜
        # 只构建一次，后续每次完成本环直接复用（大图的主要耗时来源）。
        massif = _session_massif(session, beyond)
        found = massif.peaks_from_area(area, Imin=upper, keep=keep, dmin=8.0)
        out = []
        for pt in found:
            fy, fx = float(pt[0]), float(pt[1])
            if 0.0 <= fy < h and 0.0 <= fx < w:
                iy2, ix2 = int(round(fy)), int(round(fx))
                peak = {"y": iy2, "x": ix2, "intensity": float(data[iy2, ix2])}
                if assign_ring is not None:
                    peak["ring"] = assign_ring
                    # User-owned ring (2026-10-20): survive refine's refresh.
                    # 用户所有的环号：在精修的环号重排中被保留。
                    peak["ring_user"] = True
                out.append(peak)
        return out, radius, cy, cx, arc_out, upper

    try:
        peaks, radius, cy, cx, arc, upper = await _run_blocking(_harvest)
        result: Dict[str, Any] = {
            "status": "ok",
            "peaks": peaks,
            "radiusPx": radius,
            "mode": mode,
            "assignRing": assign_ring,
        }
        # Region description so the frontend can apply its duplicate-handling
        # options ("remove a set of already identified peaks") on the SAME
        # band/arc that was harvested. / 返回收峰区域描述，供前端在同一环带/
        # 弧段上执行“移除已有点”等重复处理选项。
        result["region"] = {
            "cy": float(cy), "cx": float(cx),
            "radiusPx": float(radius), "tolPx": float(tol), "arc": arc,
        }
        result["cutoff"] = float(upper) if math.isfinite(upper) else None

        # Centre auto-seed (2026-10-23 user report — see docstring): only on
        # the FIRST useful harvest of a session that has neither an explicit
        # centre seed nor a refinement yet, and only when the Kåsa fit is
        # sane (centre roughly inside the frame, radius plausible). The
        # circle through the user's OWN guide points beats the image centre
        # as the 2θ origin every time. / 中心自动落种子：仅在尚无中心种子且
        # 未精修的会话、且圆拟合合理（中心大致在画面内、半径可置信）时，
        # 以用户引导点的圆拟合中心取代图像中心作为 2θ 原点。
        if peaks and session.get("center0") is None and session.get("gr") is None:
            r_max = 1.2 * math.hypot(h, w) / 2.0
            center_plausible = (
                math.isfinite(cy)
                and math.isfinite(cx)
                and math.isfinite(radius)
                and 5.0 <= radius <= r_max
                and -0.25 * w <= cx <= 1.25 * w
                and -0.25 * h <= cy <= 1.25 * h
            )
            if center_plausible:
                seed = await _apply_center_seed(session, float(cy), float(cx))
                if seed.get("status") == "ok":
                    result["centerSeeded"] = seed["center"]
                    result["geometry"] = seed.get("geometry")
                    result["rings_refreshed"] = seed.get("rings_refreshed", 0)

        if not peaks:
            result["message"] = (
                "No peaks found in the ring band; check the guide points or "
                "raise the tolerance. / 环带内未找到峰；请检查引导点或提高容差。"
            )
        return result
    except Exception as exc:  # noqa: BLE001
        return _err(f"Ring picking failed: {exc}", f"环选拾取失败：{exc}")


#: Units accepted by ``ring_standard`` for the picked ring's known value.
#: ring_standard 接受的内标环数值单位。
_RING_STANDARD_UNITS: tuple = ("q_A", "q_nm", "tth_deg", "d_A", "d_nm", "dist_mm")

#: Minimum physical sample-detector distance (metres) accepted by
#: ``ring_standard`` — 0.01 mm. / ring_standard 可接受的最小物理样品-探测器
#: 距离（米）——0.01 mm。
_MIN_STANDARD_DIST_M: float = 1e-5

#: Maximum plausible sample-detector distance (metres) — 50 m. Beyond this the
#: value cannot describe a lab geometry: a wrong unit (e.g. an Å value typed
#: as nm) or a 2θ hugging 0 lands here, so the request is refused instead of
#: producing a nonsensical .poni. / ring_standard 可接受的样品-探测器距离上限
#: （米）——50 m。超过即非真实实验几何（单位填错、或 2θ 趋近 0 会落到这里），
#: 直接拒绝而非产出无意义的 .poni。
_MAX_STANDARD_DIST_M: float = 50.0

#: Default relative threshold for ``beam_center_com``: pixels whose background-
#: subtracted weight falls below this fraction of the ROI maximum are dropped
#: (classic T-CoG tail cut — it also removes the residual background pedestal).
#: beam_center_com 的默认相对阈值：扣背景后权重低于 ROI 最大值该比例的像素被
#: 丢弃（经典 T-CoG 尾部截断——顺带清掉残余背景台阶）。
_COM_DEFAULT_THRESHOLD: float = 0.05

#: Border width (pixels) of a rectangular ROI used for the background estimate.
#: 矩形 ROI 背景估计所用的边缘宽度（像素）。
_COM_BORDER_PX: int = 3


def _polygon_mask(verts: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Even-odd point-in-polygon over the integer grid [y0,y1)×[x0,x1).

    Vectorized ray casting: for every pixel centre (row, col) a ray is cast
    toward +x and the polygon edge crossings are counted XOR-wise (vertices on
    the ray are handled by the standard half-open edge rule y_min ≤ y < y_max).
    / 在整数网格 [y0,y1)×[x0,x1) 上做奇偶规则多边形内判定（向量化射线法，
    半开边规则 y_min ≤ y < y_max 处理顶点在射线上的退化情形）。
    """
    rows = np.arange(y0, y1, dtype=np.float64)[:, None]
    cols = np.arange(x0, x1, dtype=np.float64)[None, :]
    inside = np.zeros((y1 - y0, x1 - x0), dtype=bool)
    n = len(verts)
    for i in range(n):
        ay, ax = verts[i]
        by, bx = verts[(i + 1) % n]
        # Half-open edge rule: an edge [a,b] counts crossings only when the
        # ray's y lies in [min, max). / 半开边规则：仅当射线 y 落在 [min, max)
        # 时该边计入穿越。
        ylo, yhi = (ay, by) if ay < by else (by, ay)
        cond = (rows >= ylo) & (rows < yhi)
        if not cond.any():
            continue
        # x intersection of the edge at each row. / 各行上边的交点 x。
        with np.errstate(invalid="ignore", divide="ignore"):
            t = (rows - ay) / (by - ay)
        xint = ax + t * (bx - ax)
        inside ^= cond & (cols < xint)
    return inside


def _region_center_of_mass(
    data: np.ndarray, region: Dict[str, Any], threshold_frac: float,
) -> Dict[str, Any]:
    """Intensity-weighted centre of mass inside a rect / polygon region.

    Pipeline (classic direct-beam centroid, cf. ISO 11146 first moments):
    3×3 median pre-filter (hot pixels) → boundary-median background subtraction
    → clip at 0 → relative threshold → weighted mean of the integer pixel
    coordinates (the same coordinate convention canvas clicks use, so the
    result feeds poni1/poni2 exactly like ``set_center``).

    直通光质心：方形框/多折框区域内的强度加权质心。3×3 中值滤波抑制热像素 →
    边界中位数估计背景并扣除 → 负值截 0 → 相对阈值去尾 → 像素整数坐标加权平均
    （与画布点击同一坐标约定，结果与 set_center 同路写入 poni1/poni2）。

    Raises ValueError (bilingual message) on unusable input. / 输入不可用时
    抛 ValueError（双语信息）。
    """
    from scipy import ndimage  # lazy: keeps the module import light / 惰性导入

    h, w = data.shape
    kind = str(region.get("kind") or "")

    def _bad(msg_en: str, msg_zh: str) -> ValueError:
        return ValueError(f"{msg_en} / {msg_zh}")

    if kind == "rect":
        y0 = _as_float(region.get("y0"))
        y1 = _as_float(region.get("y1"))
        x0 = _as_float(region.get("x0"))
        x1 = _as_float(region.get("x1"))
        if None in (y0, y1, x0, x1):
            raise _bad(
                "rect region needs y0/y1/x0/x1", "方形框区域需要 y0/y1/x0/x1",
            )
        ya, yb = sorted((int(math.floor(y0)), int(math.ceil(y1))))
        xa, xb = sorted((int(math.floor(x0)), int(math.ceil(x1))))
        ya, xa = max(0, ya), max(0, xa)
        yb, xb = min(h, yb), min(w, xb)
        mask = np.ones((yb - ya, xb - xa), dtype=bool)
    elif kind == "poly":
        raw_pts = region.get("points") or []
        verts: List[tuple] = []
        for p in raw_pts:
            if isinstance(p, dict):
                py_, px_ = _as_float(p.get("y")), _as_float(p.get("x"))
            elif isinstance(p, (list, tuple)) and len(p) >= 2:
                py_, px_ = _as_float(p[0]), _as_float(p[1])
            else:
                continue
            if py_ is not None and px_ is not None:
                verts.append((py_, px_))
        if len(verts) < 3:
            raise _bad(
                "polygon region needs at least 3 vertices",
                "多折框区域需要至少 3 个顶点",
            )
        vy = np.array([v[0] for v in verts], dtype=np.float64)
        vx = np.array([v[1] for v in verts], dtype=np.float64)
        ya = max(0, int(math.floor(vy.min())))
        yb = min(h, int(math.ceil(vy.max())))
        xa = max(0, int(math.floor(vx.min())))
        xb = min(w, int(math.ceil(vx.max())))
        mask = _polygon_mask(
            np.column_stack([vy, vx]), ya, yb, xa, xb,
        )
    else:
        raise _bad(
            f"Unknown region kind {kind!r}: expected 'rect' or 'poly'",
            f"未知区域类型 {kind!r}：应为 'rect' 或 'poly'",
        )

    if (yb - ya) < 2 or (xb - xa) < 2:
        raise _bad(
            "Region is too small (need ≥2×2 pixels inside the image)",
            "区域过小（图像内需 ≥2×2 像素）",
        )

    roi = np.asarray(data[ya:yb, xa:xb], dtype=np.float64)
    roi = np.nan_to_num(roi, nan=0.0, posinf=0.0, neginf=0.0)
    # Hot-pixel suppression BEFORE any statistics. / 统计前先抑制热像素。
    roi = ndimage.median_filter(roi, size=3, mode="nearest")

    # Background from the region's boundary pixels (perimeter ring for a rect;
    # the polygon's mask edge for a poly) — the dimmest, spot-free population.
    # 背景取区域边界像素（矩形取边框；多折框取掩膜边缘）——最暗、无光斑的群体。
    if kind == "rect":
        border = np.zeros_like(mask)
        b = min(_COM_BORDER_PX, (mask.shape[0] - 1) // 2, (mask.shape[1] - 1) // 2)
        b = max(1, b)
        border[:b, :] = True
        border[-b:, :] = True
        border[:, :b] = True
        border[:, -b:] = True
    else:
        eroded = ndimage.binary_erosion(mask, iterations=1)
        border = mask & ~eroded
    border_vals = roi[border]
    if border_vals.size == 0:
        raise _bad(
            "Region boundary is empty — cannot estimate the background",
            "区域边界为空——无法估计背景",
        )
    bg = float(np.median(border_vals))

    weights = np.clip(roi - bg, 0.0, None)
    weights[~mask] = 0.0
    wmax = float(weights.max())
    if not math.isfinite(wmax) or wmax <= 0.0:
        raise _bad(
            "No positive signal above the background inside the region",
            "区域内没有高于背景的有效信号",
        )
    weights[weights < threshold_frac * wmax] = 0.0

    total = float(weights.sum())
    if not math.isfinite(total) or total <= 0.0:
        raise _bad(
            "All pixels fell below the intensity threshold — lower it or re-select",
            "所有像素都低于强度阈值——请调低阈值或重新框选",
        )
    yy, xx = np.mgrid[ya:yb, xa:xb]
    cy = float((weights * yy).sum() / total)
    cx = float((weights * xx).sum() / total)
    var = float((weights * ((yy - cy) ** 2 + (xx - cx) ** 2)).sum() / total)
    return {
        "cy": cy,
        "cx": cx,
        "pixel_count": int(np.count_nonzero(weights)),
        "total_weight": total,
        "bg_level": bg,
        "sigma_px": math.sqrt(max(var, 0.0)),
        "kind": kind,
    }


async def _action_beam_center_com(session: Dict[str, Any], payload: dict) -> dict:
    """Direct-beam centre from a region's centre of mass (2026-10-21 feature).

    The user boxes the direct-beam spot with a RECTANGLE or POLYGON on the
    canvas; the intensity-weighted centroid (background-subtracted,
    thresholded — see ``_region_center_of_mass``) becomes the beam-centre seed
    through EXACTLY ``set_center``'s application path (center0 seed, live
    poni1/poni2 override, ring re-assignment for auto-assigned peaks), so the
    internal-standard wizard can then fix the centre and calibrate distance
    from one known ring. Same-pixel convention as canvas clicks — sub-pixel by
    construction.
    直通光质心定心（2026-10-21）：用户用方形框/多折框框出直通光斑，强度加权
    质心（扣背景 + 阈值，见 ``_region_center_of_mass``）经 ``set_center`` 的
    同一落地路径成为光束中心（center0 种子、poni1/poni2 覆写、自动环号重排），
    供内标定标固定中心后由已知环标定距离。坐标约定与画布点击一致，天然亚像素。

    Payload keys / 载荷键：
      sessionId (str, required)
      region    ({kind:'rect',y0,y1,x0,x1} | {kind:'poly',points:[{y,x}...]},
                required) in image pixel coordinates / 图像像素坐标
      threshold (float, optional, 0 ≤ t < 0.9; default 0.05) relative
                intensity tail cut / 相对强度尾部截断阈值
    """
    region = payload.get("region")
    if not isinstance(region, dict):
        return _err(
            "region (rect or polygon) is required / 需要 region（方形框或多折框）",
        )
    threshold = _as_float(payload.get("threshold"))
    if threshold is None:
        threshold = _COM_DEFAULT_THRESHOLD
    if not (math.isfinite(threshold) and 0.0 <= threshold < 0.9):
        return _err(
            "threshold must be in [0, 0.9) / 阈值必须在 [0, 0.9) 内",
        )
    try:
        com = await _run_blocking(
            _region_center_of_mass, session["data"], region, threshold,
        )
    except ValueError as exc:
        return _err(str(exc))
    cy, cx = com.pop("cy"), com.pop("cx")

    # Apply through set_center's exact path (center0 + poni + ring refresh).
    # 经 set_center 的同一路径落地（center0 + poni + 环号重排）。
    result = await _apply_center_seed(session, cy, cx)
    if result.get("status") != "ok":
        return result
    session["com_center"] = {
        "y": cy, "x": cx, "threshold": threshold, **com,
    }
    result["centerY"] = cy
    result["centerX"] = cx
    result["com"] = com
    return result


async def _action_ring_standard(
    session: Dict[str, Any], payload: dict, send_progress, cancel_event,
) -> dict:
    """Internal-standard calibration: one KNOWN ring → full geometry.

    No calibrant / no pyFAI peak picking: the user clicks ≥3 points on ONE
    diffraction ring whose value is known; the Kåsa circle fit gives the beam
    centre (and the ring radius in px), the value's unit converts to the ring's
    2θ, and the sample-detector distance follows from the ring radius.
    内标定标：用户在一个已知数值的衍射环上点 ≥3 点，Kåsa 圆拟合给出束流中心
    （及环半径，像素）；数值按单位换算为该环 2θ，样品-探测器距离由环半径反算。

    Payload keys / 载荷键：
      sessionId (str, required)
      points    (list of {'y','x'}, required, ≥3) clicked on ONE ring /
                在同一环上点选的点（≥3）
      value     (float, OPTIONAL, > 0 when present) the ring's known value.
                OMITTED → the distance defaults to the session's initial guess
                ``dist0`` (internal-standard mode: 200 mm) and ONLY the beam
                centre is ring-calibrated; the response flags it via
                ``distDefaulted`` and the exported .poni carries a
                ``Dist-default`` comment so the default stays traceable.
                Present → a finite number > 0, and ``unit`` is mandatory.
                / 该环已知数值，可省略。不提供时距离取会话初始猜测 ``dist0``
                （内标模式即 200 mm），仅束流中心经圆环标定；响应以
                ``distDefaulted`` 标记，导出的 .poni 附 ``Dist-default`` 注释
                以便追溯默认距离。提供时必须是大于 0 的有限数字，且 unit 必填。
      unit      ('q_A' | 'q_nm' | 'tth_deg' | 'd_A' | 'd_nm' | 'dist_mm',
                required iff value is present)
                q_A/q_nm  — scattering vector q in Å⁻¹ / nm⁻¹
                d_A/d_nm  — d-spacing in Å / nm
                tth_deg   — the ring's full scattering angle 2θ in degrees
                dist_mm   — the sample-detector distance itself in mm
                / q Å⁻¹、q nm⁻¹、d Å、d nm、2θ（度）、SD（mm）；仅当提供
                value 时必填（无 value 时下拉残留单位无意义，跳过校验）。

    Unit → 2θ conversion (λ = session wavelength) / 单位 → 2θ 换算：
      q  = 4π·sinθ/λ  →  tth = 2·asin(q·λ/(4π)); sinθ must stay ≤ 1 and
      2θ < 90° so the tan(2θ) denominator below is positive.
    Sample-detector distance / 样品-探测器距离（平方像素假设，见下）：
      dist = radius_px · ½(pixel1+pixel2) / tan(2θ)
    The SQUARE-PIXEL ASSUMPTION (one mean pixel size for both axes) mirrors the
    wizard's own q→SD back-calculation; with non-square pixels the distance
    would need the per-axis radius decomposition, which a single ring cannot
    provide. / 平方像素假设（两轴取同一平均像素尺寸）与向导自身的 q→SD 反算
    一致；像素非方形时距离需要按轴分解半径，单环无法提供。

    The resulting AzimuthalIntegrator is stored as ``session["gr"]`` — the same
    slot refine writes — so export_poni / integrate_preview / the ring overlay
    machinery consume it unchanged (PoniFile export and _geometry_summary are
    duck-typed on dist/poni1/poni2/rot1-3/wavelength; verified).
    生成的 AzimuthalIntegrator 存入 ``session["gr"]``（与精修同一位置），
    export_poni / integrate_preview / 环叠加机制无需改动即可消费它（PoniFile
    导出与 _geometry_summary 仅鸭子类型依赖 dist/poni1/poni2/rot1-3/wavelength，
    已实测验证）。
    """
    await _progress(send_progress, 0.0, "Fitting standard ring / 正在拟合内标环")
    _check_cancel(cancel_event)

    raw_pts = payload.get("points") or []
    pts: List[tuple] = []
    for p in raw_pts:
        if isinstance(p, dict):
            py_, px_ = _as_float(p.get("y")), _as_float(p.get("x"))
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            py_, px_ = _as_float(p[0]), _as_float(p[1])
        else:
            continue
        if py_ is not None and px_ is not None:
            pts.append((py_, px_))

    # OPTIONAL fixed centre (2026-10-21 direct-beam feature): when the beam
    # centre was already determined from the direct beam's centre of mass
    # (``beam_center_com``), it OVERRIDES the circle fit — the points then only
    # fix the ring radius (mean distance to the given centre, ≥2 points), which
    # is far more robust than a 3-point Kåsa fit on a sparsely picked ring.
    # 可选固定中心（2026-10-21 直通光功能）：光束中心已由直通光质心
    # （beam_center_com）确定时以它为准，点选仅定环半径（到固定中心的平均
    # 距离，≥2 点）——比稀疏点选上的 3 点 Kåsa 拟合稳健得多。
    center_raw = payload.get("center")
    fixed_cy: Optional[float] = None
    fixed_cx: Optional[float] = None
    if isinstance(center_raw, dict):
        fixed_cy = _as_float(center_raw.get("y"))
        fixed_cx = _as_float(center_raw.get("x"))
    have_fixed_center = fixed_cy is not None and fixed_cx is not None
    if isinstance(center_raw, dict) and not have_fixed_center:
        return _err(
            "center needs both finite y and x / center 需要同时提供有限的 y 与 x",
        )
    # Fixed-centre SESSION (direct-beam mode): reuse the session's center0 seed
    # as the fixed centre when the payload carries none — the wizard's second
    # setup already transferred the direct-beam centroid here. Done BEFORE the
    # point-count checks so the ≥2-point rule applies.
    # 固定中心会话（直通光模式）：载荷未带中心时直接采用会话 center0 种子——
    # 向导第二次 setup 已把直通光质心写入该会话。必须在点数据校验之前完成，
    # 使 ≥2 点规则生效。
    if not have_fixed_center and session.get("fixed_center") and session.get("center0") is not None:
        c0 = session["center0"]
        fixed_cy = float(c0[0]) / float(session["pixel1"])
        fixed_cx = float(c0[1]) / float(session["pixel2"])
        have_fixed_center = True

    if have_fixed_center and len(pts) < 2:
        return _err(
            "Ring standard with a fixed centre needs at least 2 points on "
            "the ring",
            "固定中心的内标定标需要环上至少 2 个有效点",
        )
    if not have_fixed_center and len(pts) < 3:
        return _err(
            "Ring standard needs at least 3 finite points on the ring",
            "内标定标需要环上至少 3 个有效点",
        )

    # value is OPTIONAL (user request): None → the distance falls back to the
    # session's initial guess and only the beam centre is ring-calibrated;
    # present but ≤ 0 → the existing refusal stands. A unit left in the
    # dropdown is meaningless without a value, so unit validation is skipped
    # on the default branch.
    # value 可选（用户要求）：为 None → 距离回退会话初始猜测，仅束流中心经
    # 圆环标定；提供但 ≤ 0 → 维持原拒绝。无 value 时下拉残留的单位无意义，
    # 默认分支跳过单位校验。
    value = _as_float(payload.get("value"))
    if value is not None and value <= 0.0:
        return _err(
            "value must be a finite number > 0 / 数值必须是大于 0 的有限数字",
        )
    dist_defaulted = value is None
    unit: Optional[str] = None
    if not dist_defaulted:
        unit = str(payload.get("unit") or "")
        if unit not in _RING_STANDARD_UNITS:
            return _err(
                f"Unknown unit {unit!r}: expected one of "
                f"{', '.join(_RING_STANDARD_UNITS)}",
                f"未知单位 {unit!r}：应为 {', '.join(_RING_STANDARD_UNITS)} 之一",
            )

    wavelength_m = float(session["wavelength"])
    pixel1 = float(session["pixel1"])
    pixel2 = float(session["pixel2"])


    ys = np.array([p[0] for p in pts], dtype=np.float64)
    xs = np.array([p[1] for p in pts], dtype=np.float64)
    if have_fixed_center:
        # Fixed centre: radius = mean distance of the points to the centre.
        # 固定中心：半径 = 各点到中心的平均距离。
        cy, cx = float(fixed_cy), float(fixed_cx)
        radius = float(np.mean(np.hypot(ys - cy, xs - cx)))
    else:
        try:
            cy, cx, radius = await _run_blocking(_fit_circle, ys, xs)
        except Exception as exc:  # noqa: BLE001 — surfaced to the frontend
            return _err(f"Circle fit failed: {exc}", f"圆拟合失败：{exc}")
    _check_cancel(cancel_event)
    if not (math.isfinite(cy) and math.isfinite(cx)
            and math.isfinite(radius) and radius > 0.0):
        return _err(
            "Circle fit is degenerate — check the picked points",
            "圆拟合退化——请检查所点选的点",
        )
    rms_px = _circle_rms_px(ys, xs, cy, cx, radius)

    tth: Optional[float] = None
    dist_m: Optional[float] = None
    if value is None:
        # No ring value provided: the centre still comes from the circle fit,
        # while the distance falls back to the session's initial guess. Setup
        # enforces dist0 > 0; the physical-range rails below still apply.
        # 未提供环数值：中心仍由圆拟合得出，距离回退会话初始猜测。setup 保证
        # dist0 > 0；下方的物理范围护栏仍然生效。
        dist_m = float(session["dist0"])
    elif unit == "dist_mm":
        # The distance is given directly — no 2θ needed (tthDeg stays null).
        # 距离直给——无需 2θ（tthDeg 返回 null）。
        dist_m = value * 1e-3
    else:
        if unit == "tth_deg":
            tth = math.radians(value)
        else:
            if unit == "q_A":
                q_m = value * 1e10
            elif unit == "q_nm":
                q_m = value * 1e9
            elif unit == "d_A":
                q_m = 2.0 * math.pi / (value * 1e-10)
            else:  # d_nm — d[nm] → q[m⁻¹] = 2π/(d·1e-9)
                q_m = 2.0 * math.pi / (value * 1e-9)
            # q = 4π·sinθ/λ → sinθ = q·λ/(4π); the ring must be physically
            # reachable (sinθ ≤ 1) or asin() below would raise.
            # q = 4π·sinθ/λ → sinθ = q·λ/(4π)；环必须物理可达（sinθ ≤ 1），
            # 否则下方 asin() 会抛错。
            sin_theta = q_m * wavelength_m / (4.0 * math.pi)
            if not (math.isfinite(sin_theta) and sin_theta <= 1.0):
                return _err(
                    "The value puts the ring beyond the reachable range "
                    "(sinθ > 1) — check the value and the wavelength",
                    "该数值使环超出可达范围（sinθ > 1）——请检查数值与波长",
                )
            tth = 2.0 * math.asin(sin_theta)
        # 2θ must stay under 90° so tan(2θ) > 0 in the distance formula.
        # 2θ 必须小于 90°，使距离公式中的 tan(2θ) > 0。
        if not (0.0 < tth < 0.5 * math.pi):
            return _err(
                "The value puts the ring at 2θ ≥ 90° (or ≤ 0°) — check the "
                "value and the wavelength",
                "该数值对应 2θ ≥ 90°（或 ≤ 0°）——请检查数值与波长",
            )
        dist_m = radius * 0.5 * (pixel1 + pixel2) / math.tan(tth)
    if dist_m is None or not math.isfinite(dist_m) or dist_m <= _MIN_STANDARD_DIST_M:
        return _err(
            "Computed sample-detector distance is not physical (≤ 0.01 mm) — "
            "check the ring value and unit",
            "计算出的样品-探测器距离不合理（≤ 0.01 mm）——请检查环数值与单位",
        )
    if dist_m > _MAX_STANDARD_DIST_M:
        return _err(
            "Computed sample-detector distance is not physical (> 50 m) — "
            "check the ring value and unit",
            "计算出的样品-探测器距离不合理（> 50 m）——请检查环数值与单位",
        )

    from pyFAI.integrator.azimuthal import AzimuthalIntegrator

    # rot1=rot2=rot3=0: a single ring plus one known value fixes the centre
    # and the distance but carries no tilt information — the same rot=0
    # convention the export pins un-engaged rotations to.
    # rot1=rot2=rot3=0：单环 + 单个已知数值只能定出中心与距离，不含倾角信息
    # ——与导出时把未启用旋转角钉为 0 的约定一致。
    gr = AzimuthalIntegrator(
        dist=dist_m,
        poni1=cy * pixel1,
        poni2=cx * pixel2,
        rot1=0.0,
        rot2=0.0,
        rot3=0.0,
        pixel1=pixel1,
        pixel2=pixel2,
        wavelength=wavelength_m,
        detector=session.get("detector"),
    )
    session["gr"] = gr
    session["ring_standard"] = {
        "center_x_px": float(cx),
        "center_y_px": float(cy),
        "radius_px": float(radius),
        "unit": unit,
        "value": float(value) if value is not None else None,
        # True when the distance came from dist0 (no ring value) — read by
        # _write_poni_sync to annotate the exported .poni.
        # 距离取自 dist0（未提供环数值）时为 True——_write_poni_sync 据此在
        # 导出的 .poni 中写标注。
        "dist_defaulted": dist_defaulted,
        # Where the centre came from: 'com' (direct-beam centroid, fixed) or
        # 'circle_fit' (Kåsa on the picked points). / 中心来源：'com'（直通光
        # 质心，固定）或 'circle_fit'（点选 Kåsa 拟合）。
        "center_source": "com" if have_fixed_center else "circle_fit",
    }

    await _progress(send_progress, 1.0, "Standard ring fitted / 内标环拟合完成")
    return {
        "status": "ok",
        "centerXPx": float(cx),
        "centerYPx": float(cy),
        "radiusPx": float(radius),
        "rmsPx": rms_px,
        # 'com' = the centre was FIXED from the direct-beam centroid payload;
        # 'circle_fit' = Kåsa on the picked points. / 'com' = 中心由直通光质心
        # 载荷固定；'circle_fit' = 点选 Kåsa 拟合。
        "centerSource": "com" if have_fixed_center else "circle_fit",
        # unit/value are None on the default-distance branch (no ring value
        # was provided). / 默认距离分支下 unit/value 为 None（未提供环数值）。
        "unit": unit,
        "value": float(value) if value is not None else None,
        # 2θ of the picked ring (degrees) — null when no ring value was given
        # (default distance) or for the dist_mm variant, where the distance
        # was given instead of a ring value.
        # 所点环的 2θ（度）——未提供环数值（默认距离）或 dist_mm 变体直给
        # 距离时返回 null。
        "tthDeg": float(math.degrees(tth)) if tth is not None else None,
        "distMm": float(dist_m * 1e3),
        # True when the distance was defaulted to dist0 (no ring value).
        # 距离为默认值 dist0（未提供环数值）时为 True。
        "distDefaulted": dist_defaulted,
        "geometry": _geometry_summary(gr, pixel1, pixel2),
        "internalStandard": bool(session.get("internal_standard")),
    }


async def handle_calibration(payload: dict, send_progress, cancel_event) -> dict:
    """Single entry point of the calibration service.

    标定服务的唯一入口。

    Parameters
    ----------
    payload : dict
        Must contain ``action`` plus the action-specific keys documented on
        each handler above. / 必含 ``action`` 及各处理函数说明的载荷键。
    send_progress : async (fraction: float, message: str) -> None
        Coarse progress reporter. / 粗粒度进度回调。
    cancel_event : asyncio.Event
        Checked before/after heavy steps; raising asyncio.CancelledError.
        在重计算前后检查；置位则抛出 asyncio.CancelledError。

    Returns
    -------
    dict
        ``{'status': 'ok', ...}`` on success, ``{'status': 'error',
        'message': str}`` on failure (bilingual message). / 成功返回
        ``{'status':'ok', ...}``，失败返回 ``{'status':'error','message':...}``（双语）。
    """
    action = payload.get("action")

    if action == "list_calibrants":
        return await _action_list_calibrants(payload)

    if action == "list_detectors":
        return await _action_list_detectors(payload)

    if action == "probe_image":
        return await _action_probe_image(payload)

    if action == "seed_from_poni":
        return await _action_seed_from_poni(payload, send_progress)

    # Every remaining action needs a session / 其余 action 均需要会话
    session = _get_session(payload.get("sessionId"))
    if action not in {
        "setup", "detect_peaks", "update_peaks", "refine", "set_center",
        "ring_overlay", "export_poni", "pick_peak", "ring_pick",
        "ring_standard", "integrate_preview", "beam_center_com",
    }:
        return _err(f"Unknown action: {action!r}", f"未知操作：{action!r}")
    if session is None and action != "setup":
        return _err(
            f"sessionId not found or expired: {payload.get('sessionId')!r}",
            f"会话不存在或已过期：{payload.get('sessionId')!r}",
        )

    if action == "setup":
        return await _action_setup(payload, send_progress, cancel_event)
    if action == "detect_peaks":
        return await _action_detect_peaks(session, payload, send_progress, cancel_event)
    if action == "pick_peak":
        return await _action_pick_peak(payload, session)
    if action == "ring_pick":
        return await _action_ring_pick(payload, session)
    if action == "ring_standard":
        return await _action_ring_standard(session, payload, send_progress, cancel_event)
    if action == "update_peaks":
        return await _action_update_peaks(session, payload, send_progress, cancel_event)
    if action == "refine":
        return await _action_refine(session, payload, send_progress, cancel_event)
    if action == "set_center":
        return await _action_set_center(session, payload)
    if action == "beam_center_com":
        return await _action_beam_center_com(session, payload)
    if action == "ring_overlay":
        return await _action_ring_overlay(session, payload, send_progress, cancel_event)
    if action == "integrate_preview":
        return await _action_integrate_preview(session, payload, send_progress, cancel_event)
    if action == "export_poni":
        return await _action_export_poni(session, payload, send_progress, cancel_event)
    return _err(f"Unhandled action: {action!r}", f"未处理的操作：{action!r}")
