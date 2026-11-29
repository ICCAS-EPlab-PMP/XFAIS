#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_method_parity.py — splitpixel vs csr numerical parity guard (v0.3.0)
积分算法数值对拍测试（v0.3.0）

Guards against silent spectral drift when pyFAI is upgraded or the runtime is
rebuilt: on a synthetic Poisson image, integrate1d with splitpixel and csr must
agree within tolerance on well-populated bins. csr is only an OPT-IN speed
option (default stays splitpixel) — this test pins the contract that opting in
does not change results materially.
防止 pyFAI 升级或运行时重建带来的静默谱漂移：在合成泊松图像上，
splitpixel 与 csr 的 integrate1d 在计数充足的 bin 上必须落在容差内。
csr 仅为可选提速项（默认仍是 splitpixel）——本测试钉住"切换不实质性
改变结果"这一契约。
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pytest

pyFAI = pytest.importorskip("pyFAI")
from pyFAI.integrator.azimuthal import AzimuthalIntegrator  # noqa: E402


def _make_integrator() -> AzimuthalIntegrator:
    return AzimuthalIntegrator(
        dist=0.2,
        poni1=0.09,
        poni2=0.09,
        pixel1=172e-6,
        pixel2=172e-6,
        wavelength=1.5418e-10,
    )


def _synthetic_image(rng: np.random.Generator, shape=(1043, 981)) -> np.ndarray:
    """Poisson background + a smooth ring — realistic counting statistics.
    泊松背景 + 一条平滑环——贴近真实计数统计。"""
    yy, xx = np.mgrid[0:shape[0], 0:shape[1]]
    r = np.hypot(yy - shape[0] / 2, xx - shape[1] / 2)
    ring = 800.0 * np.exp(-((r - 260.0) ** 2) / (2 * 30.0 ** 2))
    lam = 50.0 + ring
    return rng.poisson(lam).astype(np.float64)


def test_splitpixel_vs_csr_parity():
    ai = _make_integrator()
    img = _synthetic_image(np.random.default_rng(42))
    npt = 800

    r_split = ai.integrate1d(img, npt, method="splitpixel", unit="q_nm^-1")
    r_csr = ai.integrate1d(img, npt, method="csr", unit="q_nm^-1")

    # NOTE (measured 2026-09-22): the two splitting schemes produce slightly
    # DIFFERENT bin-center positions (splitpixel = full pixel split, csr = bbox
    # split; at low q the pixel size is comparable to the bin width), so the
    # x-axes cannot be compared bin-by-bin — interpolate csr onto the splitpixel
    # axis and compare intensities there.
    # 实测（2026-09-22）：两种分裂方式的 bin 中心位置本身略有不同
    # （splitpixel=完全分裂，csr=bbox 分裂；低 q 处像素尺寸与 bin 宽同量级），
    # 横轴不能逐 bin 比较——把 csr 插值到 splitpixel 轴上再比强度。
    csr_on_split_axis = np.interp(r_split.radial, r_csr.radial, r_csr.intensity)

    # Intensity: compare only well-populated bins (the ring region carries
    # most counts; both methods average identically there).
    # 强度：只比较计数充足的 bin（环区计数高，两法平均应一致）。
    strong = r_split.intensity > 60.0
    assert strong.sum() > 50, "synthetic image lost its ring — fixture broken"
    rel = np.abs(
        r_split.intensity[strong] - csr_on_split_axis[strong]
    ) / r_split.intensity[strong]
    # Pixel-splitting (splitpixel = full split, csr = bbox split) legitimately
    # differs at bin edges; the median must stay far below 1%.
    # splitpixel 为完全分裂、csr 为 bbox 分裂，bin 边缘本就存在合法差异；
    # 中位相对误差须远低于 1%。
    assert float(np.median(rel)) < 1e-2, f"median rel diff too large: {np.median(rel):.3e}"
    assert float(np.percentile(rel, 95)) < 5e-2, f"p95 rel diff too large: {np.percentile(rel, 95):.3e}"


def test_azimuthal_consistency_csr():
    """Same method twice → bit-identical (engine cache sanity). / 同法两次应逐位一致。"""
    ai = _make_integrator()
    img = _synthetic_image(np.random.default_rng(7))
    a = ai.integrate1d(img, 300, method="csr")
    b = ai.integrate1d(img, 300, method="csr")
    np.testing.assert_array_equal(a.intensity, b.intensity)


# ---------------------------------------------------------------------------
# Method-spelling regression: every spelling X-FAIS can pass must still parse
# and integrate (pyFAI 2026.9.0 hardened Method into a validating NamedTuple).
# method 字符串回归：X-FAIS 可能传入的全部拼写在 pyFAI 2026.9.0 收紧的
# Method（强校验 NamedTuple）下必须仍可解析且能完成积分。
# ---------------------------------------------------------------------------

# The exact vocabulary the frontend can send:
# src/views/workspace/IntegrateAzimuthView.vue  → 'splitpixel'|'csr'|'lut'|'bbox'|'numpy'
# src/views/workspace/IntegrateFiberView.vue    → 'auto' + the same five
# 前端可发出的全部取值（IntegrateAzimuthView / IntegrateFiberView）。
METHOD_SPELLINGS = ("splitpixel", "csr", "lut", "bbox", "numpy", "auto")


def test_xfais_method_spellings_integrate():
    """Every method spelling X-FAIS sends must parse AND integrate on every
    call shape service_launcher.py actually uses: integrate1d_ng (the
    ``integrator=ng`` default path), legacy integrate1d, integrate_radial
    (chi_rad cake: its ``unit`` is the AZIMUTHAL unit) and the fiber
    integrate2d_grazing_incidence. / X-FAIS 传入的每个 method 拼写都必须在
    service_launcher.py 实际用到的全部调用形态（integrate1d_ng、旧版
    integrate1d、integrate_radial（其 unit 为方位角单位）、纤维
    integrate2d_grazing_incidence）下可解析且能积分。"""
    ai = _make_integrator()
    img = _synthetic_image(np.random.default_rng(2026), shape=(240, 260))
    mask = np.zeros(img.shape, dtype=np.uint8)
    for method in METHOD_SPELLINGS:
        r_ng = ai.integrate1d_ng(
            data=img, npt=200, unit="q_nm^-1", mask=mask, method=method
        )
        r_legacy = ai.integrate1d(
            data=img, npt=200, unit="q_nm^-1", mask=mask, method=method
        )
        r_cake = ai.integrate_radial(
            data=img, npt=36, npt_rad=100, unit="chi_deg",
            radial_unit="2th_deg", mask=mask, method=method,
        )
        r_2d = ai.integrate2d_ng(
            data=img, npt_rad=100, npt_azim=36, unit="q_nm^-1",
            mask=mask, method=method,
        )
        for label, result in (
            ("integrate1d_ng", r_ng),
            ("integrate1d", r_legacy),
            ("integrate_radial", r_cake),
            ("integrate2d_ng", r_2d),
        ):
            intensity = np.asarray(result.intensity, dtype=np.float64)
            assert np.isfinite(intensity).all(), f"{method}/{label}: non-finite bins"
            assert float(np.nansum(intensity)) > 0, f"{method}/{label}: all-empty result"


def test_fiber_method_spellings_integrate():
    """The fiber view's ``auto`` + five spellings must still work through
    FiberIntegrator.integrate2d_grazing_incidence (the 2026.9 release notes
    flag fiber/grazing units as WIP — pin the call contract, not the values).
    纤维视图的 auto 与五种拼写必须仍经
    FiberIntegrator.integrate2d_grazing_incidence 工作（2026.9 发布说明把
    纤维/掠入射单位列为 WIP——钉住调用契约而非数值）。"""
    pytest.importorskip("pyFAI")
    from pyFAI.integrator.fiber import FiberIntegrator

    fi = FiberIntegrator(
        dist=0.2, poni1=0.09, poni2=0.09, wavelength=1.5418e-10,
        detector=pyFAI.detectors.Detector(pixel1=172e-6, pixel2=172e-6),
    )
    img = _synthetic_image(np.random.default_rng(11), shape=(240, 260))
    mask = np.zeros(img.shape, dtype=np.uint8)
    for method in METHOD_SPELLINGS:
        result = fi.integrate2d_grazing_incidence(
            data=img, npt_ip=120, npt_oop=60,
            unit_ip="qip_nm^-1", unit_oop="qoop_nm^-1",
            sample_orientation=1, incident_angle=0.0, tilt_angle=0.0,
            angle_unit="rad", correctSolidAngle=True, mask=mask, method=method,
        )
        intensity = np.asarray(result.intensity, dtype=np.float64)
        assert np.isfinite(intensity).all(), f"{method}: non-finite fiber bins"
        assert float(np.nansum(intensity)) > 0, f"{method}: all-empty fiber result"


# ---------------------------------------------------------------------------
# Orientation truth parity / orientation 真值对拍 (pyFAI 2026.9.0)
#
# Pins two contracts on a flat, untilted detector with the PONI at the centre:
#   (1) ``array_from_unit(typ="center")`` for q_A^-1 / 2th_deg / chi_deg /
#       r_mm equals an INDEPENDENT hand-computed truth derived from
#       ``calc_pos_zyx`` (z, y, x) — for every detector orientation 0..4.
#   (2) the chi AZIMUTH CONVENTION itself via version-independent golden values
#       at five well-separated pixels. pyFAI 2026.3.0 -> 2026.9.0 changed the
#       ``calc_pos_zyx`` orientation handling (chi flips / offsets by 180 deg
#       for orientations 1, 2, 4); a truth built from calc_pos_zyx alone would
#       move WITH that change and miss it, so the golden anchors are needed.
#
# 在 PONI 置于中心的无倾角平面探测器上钉住两条契约：(1) 四个单位的
# array_from_unit 与由 calc_pos_zyx 手算的独立真值逐像素一致；(2) 用与版本
# 无关的 chi 黄金锚点钉住方位角约定本身——2026.3.0→2026.9.0 改过
# calc_pos_zyx 的 orientation 处理（orientation 1/2/4 的 chi 变号/偏移 180°），
# 仅用 calc_pos_zyx 派生的真值会随之一起变，抓不住这类回归。
# ---------------------------------------------------------------------------

ORIENTATION_UNITS = ("q_A^-1", "2th_deg", "chi_deg", "r_mm")
_ORIENTATION_PIXEL_M = 172e-6
_ORIENTATION_WAVELENGTH_M = 1.5418e-10

#: chi_deg at five pixels, measured on pyFAI 2026.9.0 (tolerance 1e-6).
#: 2026.9.0 上实测的五个像素 chi_deg 值（容差 1e-6）。
_CHI_ANCHORS_2026_9 = {
    0: {(0, 0): -146.592175, (0, 47): -33.407825,
        (31, 0): 146.592175, (31, 47): 33.407825, (8, 12): -146.888658},
    1: {(0, 0): 33.407825, (0, 47): 146.592175,
        (31, 0): -33.407825, (31, 47): -146.592175, (8, 12): 33.111342},
    2: {(0, 0): 146.592175, (0, 47): 33.407825,
        (31, 0): -146.592175, (31, 47): -33.407825, (8, 12): 146.888658},
    3: {(0, 0): -146.592175, (0, 47): -33.407825,
        (31, 0): 146.592175, (31, 47): 33.407825, (8, 12): -146.888658},
    4: {(0, 0): -33.407825, (0, 47): -146.592175,
        (31, 0): 33.407825, (31, 47): 146.592175, (8, 12): -33.111342},
}


def _orientation_integrator(orientation: int, shape=(32, 48)):
    """Flat detector with PONI at the pixel centre, given orientation 0..4."""
    from pyFAI.detectors import Detector

    n1, n2 = shape
    px = _ORIENTATION_PIXEL_M
    det = Detector(pixel1=px, pixel2=px, max_shape=shape, orientation=orientation)
    ai = AzimuthalIntegrator(
        dist=0.2,
        poni1=n1 / 2 * px,
        poni2=n2 / 2 * px,
        wavelength=_ORIENTATION_WAVELENGTH_M,
        detector=det,
    )
    return ai


def _orientation_truth(ai, shape):
    """Independent truth from calc_pos_zyx + the closed-form unit equations.

    由 calc_pos_zyx 的 (z, y, x) 手工计算四个单位，不经过 array_from_unit。
    array_from_unit indexes pixels with INTEGER d1/d2, so feed the same here.
    """
    n1, n2 = shape
    yy, xx = np.mgrid[0:n1, 0:n2]
    z, y, x = ai.calc_pos_zyx(d1=yy.astype(np.float64), d2=xx.astype(np.float64))
    r = np.hypot(y, x)
    tth = np.arctan2(r, z)
    lam_a = _ORIENTATION_WAVELENGTH_M * 1e10  # metres -> Angstrom
    return {
        "q_A^-1": 4.0 * np.pi / lam_a * np.sin(tth / 2.0),
        "2th_deg": np.degrees(tth),
        "chi_deg": np.degrees(np.arctan2(y, x)),
        "r_mm": r * 1000.0,
    }, r


def test_orientation_truth_parity():
    """array_from_unit must equal the calc_pos_zyx truth (all orientations /
    units), and chi must keep the pinned 2026.9 azimuth convention.

    PONI-near centre pixels are excluded: chi is numerically undefined there.
    Breaking either the truth formula or the golden anchors makes this fail,
    so a chi sign/offset convention change is caught.
    中心 PONI 附近像素 chi 数值不定，予以排除；改坏真值公式或黄金锚点
    都会让本用例失败，因此能抓住 chi 变号/偏移类约定回归。
    """
    shape = (32, 48)
    px = _ORIENTATION_PIXEL_M
    for orientation in range(5):
        ai = _orientation_integrator(orientation, shape)
        truth, r = _orientation_truth(ai, shape)
        keep = r >= 3 * px  # exclude PONI-near pixels / 排除中心附近像素
        assert keep.sum() > 0
        for unit in ORIENTATION_UNITS:
            arr = np.asarray(
                ai.array_from_unit(typ="center", unit=unit), dtype=np.float64
            )
            assert arr.shape == shape, f"orientation {orientation} {unit}: shape"
            diff = np.abs(arr - truth[unit])[keep]
            assert float(diff.max()) <= 1e-6, (
                f"orientation {orientation} unit {unit}: "
                f"max|array_from_unit - truth| = {diff.max():.3e}"
            )
        chi = ai.array_from_unit(typ="center", unit="chi_deg")
        for (i, j), expected in _CHI_ANCHORS_2026_9[orientation].items():
            assert abs(float(chi[i, j]) - expected) <= 1e-6, (
                f"orientation {orientation} chi convention changed at "
                f"pixel ({i},{j}): {float(chi[i, j]):.6f} != {expected}"
            )
