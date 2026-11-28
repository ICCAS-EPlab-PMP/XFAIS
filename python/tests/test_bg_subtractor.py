#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
test_bg_subtractor.py — Comprehensive tests for bg_subtractor service.

Covers:
    Group A: subtract_with_reference (formula correctness, edge cases)
    Group B: parse_ionchamber_file (utf-8, GBK fallback, invalid path)
    Group C: calc_transmission (median/mean/trimmed_mean, error paths)
    Group D: match_ionchamber (5 priority levels, fuzzy matching)
    Group E: subtract_h5_stack (2D/3D, transmission validation)
    Group F: find_h5_transmissions (root / nested / attribute)
    Group G: Golden-file comparison against BGsub reference formula
    Group H: Ionchamber end-to-end chain through the service handler
             (parse → match → transmission → table rows → execute)
"""

import asyncio
import logging
import os
from pathlib import Path

import h5py
import numpy as np
import pandas as pd
import pytest

from python.services.bg_subtractor import (
    calc_transmission,
    find_h5_transmissions,
    match_ionchamber,
    parse_ionchamber_file,
    subtract_h5_stack,
    subtract_with_reference,
)


# ---------------------------------------------------------------------------
# Group A: subtract_with_reference
# ---------------------------------------------------------------------------


class TestSubtractWithReference:
    def test_subtract_basic(self):
        """result = sample / T - background with known values."""
        sample = np.array(
            [[100.0, 200.0], [300.0, 400.0]], dtype=np.float32
        )
        bg = np.array(
            [[10.0, 20.0], [30.0, 40.0]], dtype=np.float32
        )
        result = subtract_with_reference(sample, bg, transmission=0.5)
        expected = np.array(
            [[190.0, 380.0], [570.0, 760.0]], dtype=np.float32
        )
        assert np.allclose(result, expected)

    def test_subtract_transmission_one(self):
        """T=1.0 should give sample - background."""
        sample = np.array(
            [[50.0, 60.0], [70.0, 80.0]], dtype=np.float32
        )
        bg = np.array(
            [[5.0, 6.0], [7.0, 8.0]], dtype=np.float32
        )
        result = subtract_with_reference(sample, bg, transmission=1.0)
        expected = sample - bg
        assert np.allclose(result, expected)

    def test_subtract_default_transmission(self):
        """Default transmission should be 1.0 → sample - background."""
        sample = np.array([[10.0, 20.0]], dtype=np.float32)
        bg = np.array([[1.0, 2.0]], dtype=np.float32)
        result = subtract_with_reference(sample, bg)
        assert np.allclose(result, [[9.0, 18.0]])

    def test_subtract_shape_mismatch(self):
        """Different shapes should crop to intersection (sample shape wins)."""
        sample = np.ones((4, 5), dtype=np.float32) * 100
        bg = np.ones((3, 6), dtype=np.float32) * 10
        result = subtract_with_reference(sample, bg, transmission=1.0)
        # Output shape follows sample.
        assert result.shape == (4, 5)
        # Cropped area (3x5 intersection) computed correctly.
        assert np.allclose(result[:3, :5], 90.0)
        # Extra area in sample (last row) stays at fill value of 0.
        assert np.allclose(result[3:, :], 0.0)

    def test_subtract_3d_batch(self):
        """3D input (batch) — last two dims treated as image."""
        sample = np.ones((2, 4, 4), dtype=np.float32) * 200
        bg = np.ones((3, 3), dtype=np.float32) * 20
        result = subtract_with_reference(sample, bg, transmission=0.5)
        assert result.shape == (2, 4, 4)
        # Each frame: 200/0.5 - 20 = 380
        assert np.allclose(result[:, :3, :3], 380.0)
        # Right column and bottom row untouched
        assert np.allclose(result[:, :, 3:], 0.0)
        assert np.allclose(result[:, 3:, :], 0.0)

    def test_zero_transmission_raises(self):
        """T=0 should raise ValueError."""
        sample = np.ones((2, 2), dtype=np.float32)
        bg = np.ones((2, 2), dtype=np.float32)
        with pytest.raises(ValueError, match="Transmission must be > 0"):
            subtract_with_reference(sample, bg, transmission=0.0)

    def test_negative_transmission_raises(self):
        """T<0 should raise ValueError."""
        sample = np.ones((2, 2), dtype=np.float32)
        bg = np.ones((2, 2), dtype=np.float32)
        with pytest.raises(ValueError, match="Transmission must be > 0"):
            subtract_with_reference(sample, bg, transmission=-0.1)

    def test_nan_propagation(self):
        """NaN in input should propagate to output (warning logged)."""
        sample = np.array([[10.0, np.nan], [30.0, 40.0]], dtype=np.float32)
        bg = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
        result = subtract_with_reference(sample, bg, transmission=1.0)
        assert np.isnan(result[0, 1])
        # Other cells remain finite
        assert np.isfinite(result[0, 0])
        assert np.isfinite(result[1, :]).all()

    def test_inf_propagation(self):
        """Inf in input should propagate to output (warning logged)."""
        sample = np.array([[np.inf, 20.0], [30.0, 40.0]], dtype=np.float32)
        bg = np.array([[1.0, 2.0], [3.0, 4.0]], dtype=np.float32)
        result = subtract_with_reference(sample, bg, transmission=1.0)
        assert np.isinf(result[0, 0])
        assert result[0, 0] > 0  # positive infinity preserved

    def test_output_dtype_float32(self):
        """Output should always be float32, regardless of input dtype."""
        sample_f32 = np.ones((3, 3), dtype=np.float32) * 100
        bg_f32 = np.ones((3, 3), dtype=np.float32) * 10
        result = subtract_with_reference(sample_f32, bg_f32, transmission=0.5)
        assert result.dtype == np.float32

        sample_f64 = np.ones((3, 3), dtype=np.float64) * 100
        bg_f64 = np.ones((3, 3), dtype=np.float64) * 10
        result = subtract_with_reference(sample_f64, bg_f64, transmission=0.5)
        assert result.dtype == np.float32

    def test_warning_on_nan(self, caplog):
        """Non-finite values should trigger a warning."""
        sample = np.array([[np.nan, 20.0]], dtype=np.float32)
        bg = np.array([[1.0, 2.0]], dtype=np.float32)
        with caplog.at_level(logging.WARNING):
            subtract_with_reference(sample, bg, transmission=1.0)
        assert any(
            "non-finite values" in record.message
            for record in caplog.records
        )


# ---------------------------------------------------------------------------
# Group B: parse_ionchamber_file
# ---------------------------------------------------------------------------


class TestParseIonchamberFile:
    def test_parse_ionchamber_basic(self, tmp_path):
        """Parse a valid .Ionchamber file."""
        ion_file = tmp_path / "test.Ionchamber"
        ion_file.write_text(
            "# Time  Ionchamber0  Ionchamber1  Ionchamber2\n"
            "2026-01-19 12:34:34.130671238  2.807135e-7  2.388761e-8  9.71103e-10\n"
            "2026-01-19 12:34:35.130671238  2.907135e-7  2.488761e-8  1.071103e-9\n",
            encoding="utf-8",
        )
        df = parse_ionchamber_file(str(ion_file))
        assert df is not None
        assert len(df) == 2
        # Expected column names
        assert "Ionchamber0" in df.columns
        assert "Ionchamber1" in df.columns
        assert "Ionchamber2" in df.columns
        assert "Time" in df.columns
        # First row intensity values
        assert df["Ionchamber0"].iloc[0] == pytest.approx(2.807135e-7)
        assert df["Ionchamber2"].iloc[1] == pytest.approx(1.071103e-9)
        # Time column should be the joined date+time string
        assert df["Time"].iloc[0].startswith("2026-01-19 12:34:34")

    def test_parse_ionchamber_gbk_encoding(self, tmp_path):
        """GBK encoded file should parse via fallback encoding."""
        ion_file = tmp_path / "test_gbk.Ionchamber"
        content = (
            "# Time  Ionchamber0  Ionchamber1  Ionchamber2\n"
            "2026-01-19 12:34:34.130671238  2.807135e-7  2.388761e-8  9.71103e-10\n"
        )
        # Write raw GBK bytes so utf-8 decode fails.
        ion_file.write_bytes(content.encode("gbk"))
        df = parse_ionchamber_file(str(ion_file))
        assert df is not None
        assert len(df) == 1
        assert df["Ionchamber0"].iloc[0] == pytest.approx(2.807135e-7)

    def test_parse_ionchamber_invalid_path(self):
        """Non-existent file should return None."""
        result = parse_ionchamber_file("/nonexistent/path/to/file.Ionchamber")
        assert result is None

    def test_parse_ionchamber_empty_file(self, tmp_path):
        """Empty file should return None (no data rows)."""
        ion_file = tmp_path / "empty.Ionchamber"
        ion_file.write_text("", encoding="utf-8")
        result = parse_ionchamber_file(str(ion_file))
        assert result is None

    def test_parse_ionchamber_utf8_bom(self, tmp_path):
        """A UTF-8 BOM must not make the file unparsable (Windows exports)."""
        ion_file = tmp_path / "bom.Ionchamber"
        ion_file.write_bytes(
            (
                "\ufeff# Time  Ionchamber0  Ionchamber1  Ionchamber2\n"
                "2026-01-19 12:34:34.130671238  2.807135e-7  2.388761e-8  9.71103e-10\n"
            ).encode("utf-8")
        )
        df = parse_ionchamber_file(str(ion_file))
        assert df is not None
        assert len(df) == 1
        assert df["Ionchamber0"].iloc[0] == pytest.approx(2.807135e-7)

    def test_parse_ionchamber_skips_comments_and_blanks(self, tmp_path):
        """Lines starting with # and blank lines should be ignored."""
        ion_file = tmp_path / "commented.Ionchamber"
        ion_file.write_text(
            "# Header comment\n"
            "\n"
            "# Another comment\n"
            "2026-01-19 12:34:34.000000000  1.0e-7  2.0e-8  3.0e-10\n",
            encoding="utf-8",
        )
        df = parse_ionchamber_file(str(ion_file))
        assert df is not None
        assert len(df) == 1
        assert df["Ionchamber0"].iloc[0] == pytest.approx(1.0e-7)


# ---------------------------------------------------------------------------
# Group C: calc_transmission
# ---------------------------------------------------------------------------


def _make_ion_df(values):
    """Helper: build a DataFrame matching the parse_ionchamber_file schema."""
    return pd.DataFrame({
        "Time": ["2026-01-19 12:34:34"] * len(values),
        "Ionchamber0": values,
        "Ionchamber1": [v * 0.1 for v in values],
        "Ionchamber2": [v * 0.01 for v in values],
    })


class TestCalcTransmission:
    def test_calc_transmission_basic(self):
        """Basic transmission = sample / background ratio."""
        sample_df = _make_ion_df([2.0, 4.0, 6.0])
        bg_df = _make_ion_df([10.0, 10.0, 10.0])
        # median sample = 4.0, median bg = 10.0, T = 0.4
        t = calc_transmission(sample_df, bg_df, channel="Ionchamber0")
        assert t == pytest.approx(0.4)

    def test_calc_transmission_zero_bg_raises(self):
        """Zero background intensity should raise ValueError."""
        sample_df = _make_ion_df([1.0, 2.0, 3.0])
        bg_df = _make_ion_df([0.0, 0.0, 0.0])
        with pytest.raises(ValueError, match="zero or unavailable"):
            calc_transmission(sample_df, bg_df, channel="Ionchamber0")

    def test_calc_transmission_methods(self):
        """median, mean, trimmed_mean should all work."""
        sample_df = _make_ion_df([1.0, 2.0, 3.0, 4.0, 5.0])
        bg_df = _make_ion_df([10.0, 10.0, 10.0, 10.0, 10.0])

        t_median = calc_transmission(
            sample_df, bg_df, channel="Ionchamber0", method="median"
        )
        assert t_median == pytest.approx(0.3)  # median(1..5) / 10

        t_mean = calc_transmission(
            sample_df, bg_df, channel="Ionchamber0", method="mean"
        )
        assert t_mean == pytest.approx(0.3)  # mean(1..5) / 10

        # trimmed_mean: sort [1,2,3,4,5], drop first and last → [2,3,4] mean = 3
        t_trimmed = calc_transmission(
            sample_df, bg_df, channel="Ionchamber0", method="trimmed_mean"
        )
        assert t_trimmed == pytest.approx(0.3)

    def test_calc_transmission_invalid_channel(self):
        """Missing channel should raise ValueError."""
        sample_df = _make_ion_df([1.0, 2.0])
        bg_df = _make_ion_df([10.0, 10.0])
        with pytest.raises(ValueError, match="Cannot compute sample intensity"):
            calc_transmission(
                sample_df, bg_df, channel="NonexistentChannel"
            )

    def test_calc_transmission_trimmed_short_fallback(self):
        """trimmed_mean with <=2 values should fall back to plain mean."""
        sample_df = _make_ion_df([2.0, 4.0])
        bg_df = _make_ion_df([10.0, 10.0])
        # mean(2,4) / 10 = 0.3
        t = calc_transmission(
            sample_df, bg_df, channel="Ionchamber0", method="trimmed_mean"
        )
        assert t == pytest.approx(0.3)


# ---------------------------------------------------------------------------
# Group D: match_ionchamber
# ---------------------------------------------------------------------------


class TestMatchIonchamber:
    def test_match_exact(self):
        """Exact filename match (base + state + number all equal)."""
        tiffs = ["sample_001.tif", "bg_001.tif"]
        ions = ["sample_001.Ionchamber", "bg_001.Ionchamber"]
        matches = match_ionchamber(tiffs, ions)
        assert len(matches) == 2
        # Both should have high scores
        assert all(m["score"] >= 0.9 for m in matches)
        # Method should be 'exact' or 'base_state'
        assert all(
            m["method"] in ("exact", "base_state") for m in matches
        )

    def test_match_fuzzy(self):
        """Fuzzy matching for similar names."""
        tiffs = ["data_Q_001.tif"]
        ions = ["data-Q-001.Ionchamber"]  # underscores → dashes
        matches = match_ionchamber(tiffs, ions)
        assert len(matches) == 1
        # High score from priority 1/2
        assert matches[0]["score"] >= 0.9

    def test_match_no_match(self):
        """Completely different names should have low scores / no match."""
        tiffs = ["alpha_sample_001.tif"]
        ions = ["zzz_completely_different.Ionchamber"]
        matches = match_ionchamber(tiffs, ions)
        assert len(matches) == 1
        # No match or very low score
        assert (
            matches[0]["matched_ion"] is None
            or matches[0]["score"] < 0.5
        )
        assert matches[0]["method"] in ("none", "fuzzy")

    def test_match_empty_lists(self):
        """Empty input should return empty output."""
        assert match_ionchamber([], []) == []
        # Empty tiffs with non-empty ions
        assert match_ionchamber([], ["x.Ionchamber"]) == []
        # Non-empty tiffs with empty ions
        result = match_ionchamber(["a.tif"], [])
        assert len(result) == 1
        assert result[0]["matched_ion"] is None
        assert result[0]["method"] == "none"

    def test_match_priority_base_only(self):
        """Same base, different state — should still match via base_only."""
        tiffs = ["wkf-G1-Q-30-2-waxs-11.9s_00001.tif"]
        ions = ["wkf-G1-W-30-1-BG-waxs_00099.Ionchamber"]
        matches = match_ionchamber(tiffs, ions)
        assert len(matches) == 1
        # Method should not be 'none'
        assert matches[0]["method"] != "none"
        # Same base 'wkf' → matches
        assert matches[0]["matched_ion"] is not None

    def test_match_result_keys(self):
        """Each result dict should contain the documented keys."""
        tiffs = ["a_001.tif"]
        ions = ["a_001.Ionchamber"]
        result = match_ionchamber(tiffs, ions)
        assert len(result) == 1
        m = result[0]
        assert set(m.keys()) == {
            "data_file", "matched_ion", "score", "method"
        }
        assert m["data_file"] == "a_001.tif"


# ---------------------------------------------------------------------------
# Group E: subtract_h5_stack
# ---------------------------------------------------------------------------


class TestSubtractH5Stack:
    def test_h5_stack_3d(self, tmp_path):
        """3D HDF5 stack subtraction with per-frame transmissions."""
        h5_file = tmp_path / "sample.h5"
        bg_file = tmp_path / "bg.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data",
                data=np.ones((3, 10, 10), dtype=np.float32) * 100,
            )
        with h5py.File(str(bg_file), "w") as f:
            f.create_dataset(
                "data",
                data=np.ones((3, 10, 10), dtype=np.float32) * 10,
            )
        # Read the bg as 2D and pass it in (broadcastable).
        with h5py.File(str(bg_file), "r") as f:
            bg_2d = np.asarray(f["data"][0], dtype=np.float32)
        transmissions = np.array([0.9, 0.95, 0.85], dtype=np.float32)
        result = subtract_h5_stack(
            str(h5_file), "data", bg_2d, transmissions=transmissions
        )
        assert result.shape == (3, 10, 10)
        # Verify formula: 100/0.9 - 10 ≈ 101.111
        assert np.allclose(result[0], 100 / 0.9 - 10, atol=0.1)
        assert np.allclose(result[1], 100 / 0.95 - 10, atol=0.1)
        assert np.allclose(result[2], 100 / 0.85 - 10, atol=0.1)

    def test_h5_stack_2d(self, tmp_path):
        """2D HDF5 should be treated as a single frame (N=1)."""
        h5_file = tmp_path / "sample_2d.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data", data=np.ones((8, 8), dtype=np.float32) * 50
            )
        bg_2d = np.ones((8, 8), dtype=np.float32) * 5
        result = subtract_h5_stack(
            str(h5_file), "data", bg_2d, transmissions=None
        )
        # 2D input is wrapped to (1, H, W) — output is 3D.
        assert result.ndim == 3
        assert result.shape[0] == 1
        assert np.allclose(result[0], 45.0)  # 50 - 5 with T=1.0

    def test_h5_stack_transmission_mismatch(self, tmp_path):
        """Transmission length != frame count should raise ValueError."""
        h5_file = tmp_path / "mismatch.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data", data=np.ones((3, 5, 5), dtype=np.float32)
            )
        bg = np.ones((5, 5), dtype=np.float32)
        # 2 transmissions for 3 frames
        with pytest.raises(ValueError, match="transmissions length"):
            subtract_h5_stack(
                str(h5_file),
                "data",
                bg,
                transmissions=np.array([0.9, 0.8], dtype=np.float32),
            )

    def test_h5_stack_no_transmission(self, tmp_path):
        """No transmission should use default T=1.0 (simple subtraction)."""
        h5_file = tmp_path / "no_trans.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data",
                data=np.full((2, 4, 4), 100.0, dtype=np.float32),
            )
        bg = np.full((4, 4), 20.0, dtype=np.float32)
        result = subtract_h5_stack(str(h5_file), "data", bg, transmissions=None)
        assert result.shape == (2, 4, 4)
        # T=1.0 → 100 - 20 = 80
        assert np.allclose(result, 80.0)

    def test_h5_stack_missing_file(self):
        """Missing file should raise FileNotFoundError."""
        with pytest.raises(FileNotFoundError):
            subtract_h5_stack(
                "/nonexistent/file.h5", "data", np.zeros((2, 2))
            )

    def test_h5_stack_missing_dataset(self, tmp_path):
        """Missing dataset path should raise KeyError."""
        h5_file = tmp_path / "no_ds.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset("other", data=np.ones((3, 3), dtype=np.float32))
        with pytest.raises(KeyError, match="not found"):
            subtract_h5_stack(
                str(h5_file), "data", np.zeros((3, 3))
            )

    def test_h5_stack_dtype_float32(self, tmp_path):
        """Output should always be float32."""
        h5_file = tmp_path / "dtype_test.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data",
                data=np.ones((2, 4, 4), dtype=np.float64) * 50,
            )
        bg = np.ones((4, 4), dtype=np.float64) * 5
        result = subtract_h5_stack(str(h5_file), "data", bg, transmissions=None)
        assert result.dtype == np.float32

    def test_h5_stack_4d(self, tmp_path):
        """4D HDF5 (N, C, H, W) subtraction across all channels."""
        h5_file = tmp_path / "stack_4d.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset(
                "data",
                data=np.ones((2, 2, 4, 4), dtype=np.float32) * 100,
            )
        bg = np.ones((4, 4), dtype=np.float32) * 10
        result = subtract_h5_stack(
            str(h5_file),
            "data",
            bg,
            transmissions=np.array([0.5, 0.5], dtype=np.float32),
        )
        # 4D shape preserved: 100/0.5 - 10 = 190
        assert result.shape == (2, 2, 4, 4)
        assert np.allclose(result, 190.0)


# ---------------------------------------------------------------------------
# Group F: find_h5_transmissions
# ---------------------------------------------------------------------------


class TestFindH5Transmissions:
    def test_find_transmissions_found(self, tmp_path):
        """Should find a transmission dataset at root level."""
        h5_file = tmp_path / "with_trans.h5"
        trans_values = np.array([0.9, 0.85, 0.95], dtype=np.float32)
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset("data", data=np.ones((3, 4, 4), dtype=np.float32))
            f.create_dataset("transmission", data=trans_values)
        result = find_h5_transmissions(str(h5_file))
        assert result is not None
        assert np.allclose(result, trans_values)

    def test_find_transmissions_not_found(self, tmp_path):
        """Should return None when no transmission dataset exists."""
        h5_file = tmp_path / "no_trans.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset("data", data=np.ones((3, 4, 4), dtype=np.float32))
            f.create_dataset("intensity", data=np.ones((3,), dtype=np.float32))
        result = find_h5_transmissions(str(h5_file))
        assert result is None

    def test_find_transmissions_missing_file(self):
        """Should return None for a non-existent file."""
        result = find_h5_transmissions("/nonexistent/file.h5")
        assert result is None

    def test_find_transmissions_nested(self, tmp_path):
        """Should find transmission dataset nested inside a group."""
        h5_file = tmp_path / "nested_trans.h5"
        trans_values = np.array([0.7, 0.8], dtype=np.float32)
        with h5py.File(str(h5_file), "w") as f:
            entry = f.create_group("entry")
            entry.create_dataset("data", data=np.ones((2, 4, 4)))
            entry.create_dataset("transmission", data=trans_values)
        result = find_h5_transmissions(str(h5_file))
        assert result is not None
        assert np.allclose(result, trans_values)

    def test_find_transmissions_root_attr(self, tmp_path):
        """Should find transmission stored as a root attribute."""
        h5_file = tmp_path / "attr_trans.h5"
        with h5py.File(str(h5_file), "w") as f:
            f.create_dataset("data", data=np.ones((2, 4, 4)))
            f.attrs["transmission"] = np.array([0.6, 0.5], dtype=np.float32)
        result = find_h5_transmissions(str(h5_file))
        assert result is not None
        assert np.allclose(result, [0.6, 0.5])


# ---------------------------------------------------------------------------
# Group G: Golden-file comparison against BGsub reference
# ---------------------------------------------------------------------------


class TestGoldenFileFormula:
    def test_golden_file_formula(self):
        """Verify X-FAIS formula matches BGsub reference exactly.

        The reference (ref/BGsub/WORKSPACE/BGsub/core/bg_fitter.py
        fit_with_reference) computes:
            result = sample / T - reference   (overlap region, float64)

        Our subtract_with_reference does the same in float32.
        This test confirms bit-for-bit equivalence (modulo dtype precision).
        """
        np.random.seed(42)
        sample = np.random.rand(100, 100).astype(np.float32) * 1000
        bg = np.random.rand(100, 100).astype(np.float32) * 50
        T = 0.85

        # X-FAIS result (float32)
        xfais_result = subtract_with_reference(sample, bg, transmission=T)

        # Reference implementation (replicated inline from bg_fitter.py)
        sr, sc = sample.shape
        rr, rc = bg.shape
        cr, cc = min(sr, rr), min(sc, rc)
        ref_result = np.zeros_like(sample, dtype=np.float64)
        ref_result[:cr, :cc] = (
            sample[:cr, :cc] / T - bg[:cr, :cc]
        )

        # Compare: reference is float64; X-FAIS is float32.
        max_diff = np.max(np.abs(xfais_result - ref_result.astype(np.float32)))
        assert max_diff < 1e-3, (
            f"Max diff: {max_diff} exceeds float32 precision tolerance"
        )
        # Tighter assertion: ratio of values should be near 1.0
        assert np.allclose(
            xfais_result, ref_result.astype(np.float32), rtol=1e-5
        ), f"Max diff: {np.max(np.abs(xfais_result - ref_result.astype(np.float32)))}"

    def test_golden_file_formula_mismatched_shapes(self):
        """Formula equivalence with mismatched sample/bg shapes."""
        np.random.seed(7)
        sample = np.random.rand(50, 80).astype(np.float32) * 500
        bg = np.random.rand(40, 100).astype(np.float32) * 25
        T = 0.92

        xfais_result = subtract_with_reference(sample, bg, transmission=T)

        # Reference: crop to intersection, output shape = sample.shape
        sr, sc = sample.shape
        rr, rc = bg.shape
        cr, cc = min(sr, rr), min(sc, rc)
        ref_result = np.zeros_like(sample, dtype=np.float64)
        ref_result[:cr, :cc] = sample[:cr, :cc] / T - bg[:cr, :cc]

        assert xfais_result.shape == ref_result.shape
        # Float32 precision: a few counts at most
        diff = np.abs(xfais_result - ref_result.astype(np.float32))
        assert np.max(diff) < 0.5, f"Max diff: {np.max(diff)}"

    def test_golden_file_formula_various_transmissions(self):
        """Formula holds for a range of transmission values."""
        np.random.seed(123)
        sample = np.random.rand(20, 20).astype(np.float32) * 100
        bg = np.random.rand(20, 20).astype(np.float32) * 5

        for T in [0.1, 0.5, 0.85, 0.99, 1.0]:
            xfais = subtract_with_reference(sample, bg, transmission=T)
            ref = sample / T - bg
            # Allow float32 vs implicit float64 round-off
            assert np.allclose(xfais, ref.astype(np.float32), rtol=1e-4), (
                f"T={T}: max diff = {np.max(np.abs(xfais - ref.astype(np.float32)))}"
            )


# ---------------------------------------------------------------------------
# Group H: Ionchamber end-to-end chain (service handler)
# 电离室端到端链路：解析 → 匹配 → 透射率 → 落表 → 执行扣除
# ---------------------------------------------------------------------------


def _write_ionchamber(path: Path, intensity: float, rows: int = 4) -> None:
    """Write a synthetic SSRF-style .Ionchamber file."""
    lines = [
        "#       Time: 2026-01-19 12:33:25.121156492",
        "#   Beamline: BL16B1",
        "#Time      Ionchamber0      Ionchamber1      Ionchamber2",
    ]
    for i in range(rows):
        lines.append(
            f"2026-01-19 12:33:{25 + i:02d}.121156492      "
            f"{intensity:.6e}      {intensity * 1e-1:.6e}      {intensity * 1e-2:.6e}"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _write_h5_image(path: Path, value: float, shape=(16, 16)) -> None:
    """Write a minimal single-dataset HDF5 image readable by ImageLoader."""
    with h5py.File(path, "w") as fh:
        fh.create_dataset("data", data=np.full(shape, value, dtype=np.float32))


async def _noop_progress(_progress: float, _message: str) -> None:
    """Progress callback stub."""


def _run_handler(payload: dict) -> dict:
    """Invoke the real background-subtraction handler (no image monkeypatching
    — the synthetic .h5 images go through ImageLoader for real)."""
    from python.service_launcher import handle_bg_subtract

    return asyncio.run(
        handle_bg_subtract(payload, _noop_progress, asyncio.Event())
    )


def _read_h5_image(path: Path) -> np.ndarray:
    with h5py.File(path, "r") as fh:
        return np.asarray(fh["data"])


def _build_dataset(tmp_path: Path) -> dict:
    """Synthetic dataset: 2 samples (T=0.4 / 0.8), 1 background image.

    Naming mirrors real SSRF exports: data ``..._00001.h5`` vs ionchamber
    ``..._001.Ionchamber`` (zero-padding differs, the matcher must still hit
    the exact-number priority).
    """
    samples = tmp_path / "samples"
    ions = tmp_path / "ions"
    out = tmp_path / "out"
    samples.mkdir()
    ions.mkdir()
    out.mkdir()

    names = {
        "wkf-G1-Q-30-2-waxs-11.9s_00001": 4.0e-7,   # T = 0.4
        "wkf-G1-Q-30-2-waxs-11.9s_00002": 8.0e-7,   # T = 0.8
    }
    data_files: list[str] = []
    ion_files: list[str] = []
    for name, intensity in names.items():
        data_path = samples / f"{name}.h5"
        _write_h5_image(data_path, 100.0)
        data_files.append(str(data_path))
        ion_path = ions / f"{name.replace('_0000', '_000')}.Ionchamber"
        _write_ionchamber(ion_path, intensity)
        ion_files.append(str(ion_path))

    bg_ion = ions / "wkf-G1-W-30-1-BG-waxs_001.Ionchamber"
    _write_ionchamber(bg_ion, 1.0e-6)
    bg_image = tmp_path / "bg.h5"
    _write_h5_image(bg_image, 10.0)

    return {
        "samples_dir": samples,
        "ions_dir": ions,
        "out": out,
        "data_files": data_files,
        "ion_files": ion_files,
        "bg_ion": str(bg_ion),
        "bg_image": str(bg_image),
    }


class TestIonchamberEndToEndChain:
    """Full chain through ``handle_bg_subtract`` with synthetic fixtures.

    These are the regression tests for the 2026-10-29 report "ionchamber
    matching lists files but the transmission column stays empty and the
    subtraction step is unreachable". Each test fails when its corresponding
    production guarantee is removed (mutation-checked).
    """

    def test_match_returns_transmission_for_every_row(self, tmp_path):
        """Match action must compute transmission per row (the table values).

        Mutation: dropping the bg-ionchamber load / calc makes every
        ``transmission`` None → fails.
        """
        ds = _build_dataset(tmp_path)
        result = _run_handler({
            "action": "ionchamber_match",
            "data_files": ds["data_files"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "bg_ionchamber_path": ds["bg_ion"],
            "ionchamber_channel": "Ionchamber0",
            "ionchamber_method": "median",
            "min_score": 0.4,
        })

        assert result["status"] == "ok", result
        assert result["count"] == 2
        assert result["computed_count"] == 2
        assert result["bg_ionchamber_loaded"] is True

        by_file = {m["data_file"]: m for m in result["matches"]}
        assert set(by_file) == set(ds["data_files"])
        # Table rows: every matched file carries a real transmission.
        for path, expected_t in zip(ds["data_files"], (0.4, 0.8)):
            row = by_file[path]
            assert row["matched_ion"] is not None
            assert row["transmission_computed"] is True
            assert row["transmission"] == pytest.approx(expected_t, rel=1e-6)

    def test_match_without_background_ionchamber_is_explicit_error(self, tmp_path):
        """Missing background ionchamber must be an explicit error, not a
        table full of '—' with a silent note.

        Mutation: restoring the old "return matches with transmission=None"
        behaviour turns this test red.
        """
        ds = _build_dataset(tmp_path)
        result = _run_handler({
            "action": "ionchamber_match",
            "data_files": ds["data_files"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "min_score": 0.4,
        })

        assert result["status"] == "error"
        assert "bg_ionchamber_path" in result["message"]
        assert "matches" not in result

    def test_match_with_unparsable_background_is_explicit_error(self, tmp_path):
        """A background file that cannot be parsed must be reported with the
        file name instead of being swallowed.

        Mutation: reverting to the silent ``print`` + continue makes this
        test red.
        """
        ds = _build_dataset(tmp_path)
        bad_bg = tmp_path / "broken.Ionchamber"
        bad_bg.write_text(
            "this is not an ionchamber file\nnor is this\n", encoding="utf-8"
        )

        result = _run_handler({
            "action": "ionchamber_match",
            "data_files": ds["data_files"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "bg_ionchamber_path": str(bad_bg),
        })

        assert result["status"] == "error"
        assert "broken.Ionchamber" in result["message"]
        assert "parse" in result["message"].lower() or "解析" in result["message"]

    def test_batch_applies_matched_per_file_transmissions(self, tmp_path):
        """Execute step consumes the per-file map backfilled from matching
        (mirrors the transmission-file import flow).

        Mutation: dropping ``_merge_payload_transmissions`` makes the run
        fall back to T=1.0 (90/90 instead of 240/115) → red.
        """
        ds = _build_dataset(tmp_path)
        match = _run_handler({
            "action": "ionchamber_match",
            "data_files": ds["data_files"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "bg_ionchamber_path": ds["bg_ion"],
            "min_score": 0.4,
        })
        assert match["status"] == "ok"
        per_file = {
            m["data_file"]: m["transmission"] for m in match["matches"]
        }

        result = _run_handler({
            "action": "batch",
            "data_files": ds["data_files"],
            "bg_path": ds["bg_image"],
            # The frontend switches to per-file after a match, so only the
            # map is sent — no ionchamber folder is rescanned here.
            "transmissions": per_file,
            "transmission": per_file[ds["data_files"][0]],
            "output_dir": str(ds["out"]),
            "output_format": "h5",
        })

        assert result["status"] == "ok", result
        assert result["success_count"] == 2
        # 100 / 0.4 - 10 = 240 ; 100 / 0.8 - 10 = 115
        first = _read_h5_image(ds["out"] / (
            Path(ds["data_files"][0]).stem + "_subtracted.h5"
        ))
        second = _read_h5_image(ds["out"] / (
            Path(ds["data_files"][1]).stem + "_subtracted.h5"
        ))
        np.testing.assert_allclose(first, 240.0)
        np.testing.assert_allclose(second, 115.0)

    def test_batch_recomputes_from_ionchamber_folder(self, tmp_path):
        """When the ionchamber folder is sent, per-file values are recomputed
        at execute time (over-limit path / direct ionchamber run).

        Mutation: removing the ionchamber block from the batch handler makes
        both files use the scalar T=1.0 → red.
        """
        ds = _build_dataset(tmp_path)
        result = _run_handler({
            "action": "batch",
            "data_files": ds["data_files"],
            "bg_path": ds["bg_image"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "bg_ionchamber_path": ds["bg_ion"],
            "ionchamber_channel": "Ionchamber0",
            "ionchamber_method": "median",
            "transmission": 1.0,
            "output_dir": str(ds["out"]),
            "output_format": "h5",
        })

        assert result["status"] == "ok", result
        assert result["success_count"] == 2
        first = _read_h5_image(ds["out"] / (
            Path(ds["data_files"][0]).stem + "_subtracted.h5"
        ))
        second = _read_h5_image(ds["out"] / (
            Path(ds["data_files"][1]).stem + "_subtracted.h5"
        ))
        np.testing.assert_allclose(first, 240.0)
        np.testing.assert_allclose(second, 115.0)

    def test_batch_ionchamber_without_background_is_explicit_error(self, tmp_path):
        """Batch ionchamber mode without a background file must abort before
        producing any output (no silent T=1).

        Mutation: restoring the old ``if ... isdir(...)`` silent skip makes
        the run "succeed" with T=1.0 → red.
        """
        ds = _build_dataset(tmp_path)
        result = _run_handler({
            "action": "batch",
            "data_files": ds["data_files"],
            "bg_path": ds["bg_image"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "output_dir": str(ds["out"]),
            "output_format": "h5",
        })

        assert result["status"] == "error"
        assert "bg_ionchamber_path" in result["message"]
        assert not list(ds["out"].glob("*.h5"))

    def test_batch_ionchamber_partial_failure_is_explicit_error(self, tmp_path):
        """If one file's transmission cannot be computed, the whole run must
        abort with the offending file listed (never mix T=1 silently).

        Mutation: downgrading per-file failures to a ``print`` makes the run
        succeed with a wrong value for the broken file → red.
        """
        ds = _build_dataset(tmp_path)
        # Corrupt the second ionchamber file.
        Path(ds["ion_files"][1]).write_text("garbage\n", encoding="utf-8")

        result = _run_handler({
            "action": "batch",
            "data_files": ds["data_files"],
            "bg_path": ds["bg_image"],
            "ionchamber_folder": str(ds["ions_dir"]),
            "bg_ionchamber_path": ds["bg_ion"],
            "output_dir": str(ds["out"]),
            "output_format": "h5",
        })

        assert result["status"] == "error"
        assert result["transmission_errors"]
        assert any(
            Path(ds["data_files"][1]).name in e["data_file"]
            for e in result["transmission_errors"]
        )
        assert not list(ds["out"].glob("*.h5"))


# ===========================================================================
# Group I: Position-numbered transmission log parsing / 按位置编号的透过率日志解析
# ---------------------------------------------------------------------------
# 纯逻辑（TEXT ONLY，零文件 IO）：解析 + 透过率映射 + service action 信封。
# 所有日志文本均为内联字符串，按真实样例结构构造，不依赖 D:\project 真实文件。
# ===========================================================================

from python.services.bg_subtractor import (  # noqa: E402
    compute_transmission_map as _compute_map,
    parse_transmission_log as _parse_log,
)

# 格式 A：采集原始日志（带 CRLF，2 个位置）/ format A raw log (CRLF, 2 positions)
_A_LOG = (
    "20 Position 1:<Pilatus (det-0)> Saving data to file: /data/images/inhouse/tmp/diode_0.edf\r\n"
    "<Pilatus (det-0)> Processing headers in file: /data0/images/inhouse/tmp/diode_0.edf\r\n"
    "\r\n"
    "Wed Nov 25 14:31:41 2026\r\n"
    "\r\n"
    "     Seconds = 2.002\r\n"
    "     Monitor = 0 (0/s)\r\n"
    "     Pil Ct0 = 1.11807e+07 (5.58476e+06/s)\r\n"
    "     Pil Ct1 = 0 (0/s)\r\n"
    "X-RAY SHUTTER CLOSED\r\n"
    "21 Position 2:<Pilatus (det-0)> Saving data to file: /data/images/inhouse/tmp/diode_0.edf\r\n"
    "\r\n"
    "Thu Nov 26 02:38:13 2026\r\n"
    "     Pil Ct0 = 2.34919e+07 (1.17167e+07/s)\r\n"
    "X-RAY SHUTTER CLOSED\r\n"
)

# 格式 B：提取结果表（含参考注释 + 透过率列）/ format B result table
_B_LOG = (
    " \n"
    "# 参考: 位置 3  Pil Ct0 = 200\n"
    "# Pil Ct0 提取结果  生成时间: 2026/11/26 上午9:33:27\n"
    "位置\tPil Ct0\t透过率(%)\n"
    "1\t100\t50\n"
    "2\t150\t75\n"
    "3\t200\t100\n"
)

# 格式 B 无透过率列（须按参考计算）/ format B without transmission column
_B_NO_T = (
    "# 参考: 位置 2  Pil Ct0 = 200\n"
    "位置\tPil Ct0\n"
    "1\t100\n"
    "2\t200\n"
    "3\t50\n"
)

# 格式 B 两个计数列（换列重算）/ format B with two counter columns
_B_TWO = (
    "位置\tPil Ct0\tPil Ct1\n"
    "1\t100\t5\n"
    "2\t200\t40\n"
)

# 参考优先级：注释参考=1，计数最大=2（两者不同）
_B_PRIORITY = (
    "# 参考: 位置 1  Pil Ct0 = 100\n"
    "位置\tPil Ct0\n"
    "1\t100\n"
    "2\t200\n"
    "3\t50\n"
)
# 无参考注释 → 取计数最大位置
_B_NO_REF = (
    "位置\tPil Ct0\n"
    "1\t100\n"
    "2\t200\n"
    "3\t50\n"
)
# 参考计数全为 0
_B_ZERO = (
    "位置\tPil Ct0\n"
    "1\t0\n"
    "2\t0\n"
)

# 格式 A 位置号重复 / duplicate positions
_A_DUP = (
    "20 Position 1: x\n     Pil Ct0 = 100 (0/s)\nX-RAY SHUTTER CLOSED\n"
    "21 Position 1: x\n     Pil Ct0 = 200 (0/s)\nX-RAY SHUTTER CLOSED\n"
)
# 格式 A 残缺段（第一段无计数器行）/ a malformed segment (no counters)
_A_MALFORMED = (
    "20 Position 1: x\nX-RAY SHUTTER CLOSED\n"
    "21 Position 2: x\n     Pil Ct0 = 100 (0/s)\nX-RAY SHUTTER CLOSED\n"
)


class TestTransmissionLogParse:
    def test_format_a_parse(self):
        """格式 A：位置号、计数器值、时间、data_file、raw、行号。"""
        r = _parse_log(_A_LOG)
        assert r["format"] == "A"
        assert r["counter"] == "Pil Ct0"
        assert "Pil Ct0" in r["counters"]
        assert len(r["positions"]) == 2
        p1 = r["positions"][0]
        assert p1["position"] == 1
        assert p1["counter_value"] == pytest.approx(1.11807e7)
        assert p1["data_file"] == "/data/images/inhouse/tmp/diode_0.edf"
        assert p1["timestamp_parsed"] == "2026-11-25T14:31:41"
        assert p1["timestamp_raw"] == "Wed Nov 25 14:31:41 2026"
        assert p1["timestamp"] == "2026-11-25T14:31:41"
        assert p1["raw"]["Pil Ct0"] == pytest.approx(1.11807e7)
        assert p1["raw"]["Seconds"] == pytest.approx(2.002)
        assert p1["line"] == 1
        assert p1["transmission_pct"] is None
        assert r["positions"][1]["line"] == 11

    def test_format_b_parse(self):
        """格式 B：参考位置、透过率列、逐行解析。"""
        r = _parse_log(_B_LOG)
        assert r["format"] == "B"
        assert r["reference_position"] == 3
        assert r["reference_counter_value"] == pytest.approx(200)
        assert r["counter"] == "Pil Ct0"
        assert r["counters"] == ["Pil Ct0"]
        assert len(r["positions"]) == 3
        p1 = r["positions"][0]
        assert p1["position"] == 1
        assert p1["counter_value"] == pytest.approx(100)
        assert p1["transmission_pct"] == pytest.approx(50)
        assert p1["raw"]["Pil Ct0"] == pytest.approx(100)
        assert p1["line"] == 5
        m = _compute_map(r)
        assert m["transmissions"]["1"] == pytest.approx(50)
        assert m["transmissions"]["3"] == pytest.approx(100)
        assert m["reference_position"] == 3

    def test_auto_detect(self):
        """自动识别：B 优先，否则 A。"""
        assert _parse_log(_A_LOG)["format"] == "A"
        assert _parse_log(_B_LOG)["format"] == "B"

    def test_forced_format(self):
        """强制指定格式覆盖自动识别。"""
        r = _parse_log(_B_LOG, log_format="A")
        assert r["format"] == "A"
        assert r["positions"] == []
        r2 = _parse_log(_A_LOG, log_format="B")
        assert r2["format"] == "B"
        assert r2["positions"] == []

    def test_switch_counter(self):
        """换计数器列：counters 全列出 + compute 不重新解析即可重算。"""
        r = _parse_log(_B_TWO)
        assert r["counters"] == ["Pil Ct0", "Pil Ct1"]
        assert r["counter"] == "Pil Ct0"
        assert r["positions"][0]["counter_value"] == pytest.approx(100)
        m0 = _compute_map(r, counter="Pil Ct0")
        m1 = _compute_map(r, counter="Pil Ct1")
        assert m0["transmissions"]["1"] == pytest.approx(50)     # 100/200*100
        assert m1["transmissions"]["1"] == pytest.approx(12.5)   # 5/40*100
        assert m1["counter"] == "Pil Ct1"
        r1 = _parse_log(_B_TWO, counter="Pil Ct1")
        assert r1["counter"] == "Pil Ct1"
        assert r1["positions"][0]["counter_value"] == pytest.approx(5)

    def test_b_without_transmission_col_uses_reference(self):
        """格式 B 无透过率列时按参考位置计算 T(%)。"""
        r = _parse_log(_B_NO_T)
        assert all(p["transmission_pct"] is None for p in r["positions"])
        m = _compute_map(r)
        assert m["reference_position"] == 2
        assert m["transmissions"]["1"] == pytest.approx(50)
        assert m["transmissions"]["2"] == pytest.approx(100)
        assert m["transmissions"]["3"] == pytest.approx(25)

    def test_reference_priority(self):
        """参考优先级：显式 > 注释 > 计数最大。"""
        r = _parse_log(_B_PRIORITY)
        m = _compute_map(r)
        assert m["reference_position"] == 1            # 注释(1) 压过 最大(2)
        assert m["transmissions"]["2"] == pytest.approx(200)
        m2 = _compute_map(r, ref_position=3)
        assert m2["reference_position"] == 3          # 显式(3) 压过 注释(1)
        assert m2["transmissions"]["2"] == pytest.approx(400)
        r0 = _parse_log(_B_NO_REF)
        m3 = _compute_map(r0)
        assert m3["reference_position"] == 2          # 无注释 → 最大(2)
        assert m3["transmissions"]["1"] == pytest.approx(50)

    def test_reference_zero_or_missing_raises(self):
        """参考计数为 0 或位置不存在 → 双语 ValueError。"""
        with pytest.raises(ValueError) as e0:
            _compute_map(_parse_log(_B_ZERO))
        msg0 = str(e0.value)
        assert "0" in msg0 and ("透过率" in msg0 or "transmission" in msg0.lower())
        with pytest.raises(ValueError) as e1:
            _compute_map(_parse_log(_B_NO_T), ref_position=999)
        assert "999" in str(e1.value)

    def test_duplicate_position_warning(self):
        """位置号重复：保留首次出现并告警。"""
        r = _parse_log(_A_DUP)
        assert len(r["positions"]) == 1
        assert r["positions"][0]["counter_value"] == pytest.approx(100)
        assert any("Duplicate" in w or "重复" in w for w in r["warnings"])

    def test_malformed_segment_warning(self):
        """残缺/畸形段：仍能解析其余段并告警。"""
        r = _parse_log(_A_MALFORMED)
        assert len(r["positions"]) == 2
        assert r["positions"][0]["counter_value"] is None
        assert any("Unparseable" in w or "无法解析" in w for w in r["warnings"])

    def test_missing_selected_counter_warning(self):
        """所选计数器不存在：回退到第一列并告警。"""
        r = _parse_log("位置\tMonitor\n1\t123\n2\t456\n", counter="Pil Ct0")
        assert r["counter"] == "Monitor"
        assert any("not found" in w or "不存在" in w for w in r["warnings"])

    def test_bom_and_crlf(self):
        """容忍 BOM + CRLF。"""
        r = _parse_log("\ufeff" + _A_LOG)
        assert r["format"] == "A"
        assert r["positions"][0]["position"] == 1
        assert r["positions"][0]["timestamp_parsed"] == "2026-11-25T14:31:41"
        assert r["positions"][0]["data_file"].endswith("diode_0.edf")

    def test_empty_and_non_log_text_raise(self):
        """空文本与非日志文本报错（auto）。"""
        for text in ("", "   \n", "Just some random prose.\nNothing structured here at all.\n"):
            with pytest.raises(ValueError):
                _parse_log(text)

    def test_entry_cap(self):
        """条目数超过 5000 视为异常文件报错。"""
        big = "位置\tPil Ct0\n" + "\n".join(f"{i}\t{i}" for i in range(1, 5002))
        with pytest.raises(ValueError):
            _parse_log(big, log_format="B")
        ok = "位置\tPil Ct0\n" + "\n".join(f"{i}\t{i}" for i in range(1, 5001))
        assert len(_parse_log(ok, log_format="B")["positions"]) == 5000

    def test_action_envelope(self):
        """service action 返回扁平信封（payload.data 可读），错误返回 error。"""
        result = _run_handler({
            "action": "transmission_log_parse", "log_text": _B_LOG,
        })
        assert result["status"] == "ok"
        assert result["parse"]["format"] == "B"
        assert result["parse"]["reference_position"] == 3
        assert result["transmissions"]["1"] == pytest.approx(50)
        assert result["reference_position"] == 3
        assert result["counter"] == "Pil Ct0"
        assert result["count"] == 3
        assert _run_handler({"action": "transmission_log_parse"})["status"] == "error"
        assert _run_handler({"action": "transmission_log_parse", "log_text": ""})["status"] == "error"

    def test_b_multiple_whitespace_columns(self):
        """格式 B 也接受连续多个空白分隔（"Pil Ct0" 这类含单空格列名不被拆开）。"""
        text = "位置  Pil Ct0  透过率(%)\n1  100  50\n2  200  100\n"
        r = _parse_log(text)
        assert r["format"] == "B"
        assert r["counters"] == ["Pil Ct0"]
        assert [(p["position"], p["counter_value"], p["transmission_pct"])
                for p in r["positions"]] == [(1, 100.0, 50.0), (2, 200.0, 100.0)]
        assert _compute_map(r)["transmissions"]["1"] == pytest.approx(50)

    def test_legacy_log_blank_entry_and_reference(self):
        """① 旧版日志（Position blank: + Will save data to file）：解析 blank
        条目、data_file(basename) 与时间，且 blank 可作参考算出其它位置透过率。"""
        text = (
            "Position blank:<Pilatus (det-0)> Saving data to file: /data/images/inhouse/tmp/diode_0.edf\n"
            "Will save data to file: /data0/images/xxx/20261030_0_00099.edf\n"
            "Sat Oct 31 14:29:25 2026\n"
            "     Pil Ct0 = 2.3e+07 (1.1e+07/s)\n"
            "X-RAY SHUTTER CLOSED\n"
            "Position 14:<Pilatus (det-0)> Saving data to file: /data/images/inhouse/tmp/diode_1.edf\n"
            "Will save data to file: /data0/images/xxx/20261030_0_00100.edf\n"
            "Sat Oct 31 14:30:10 2026\n"
            "     Pil Ct0 = 1.15e+07 (5.7e+06/s)\n"
            "X-RAY SHUTTER CLOSED\n"
        )
        r = _parse_log(text)
        assert r["format"] == "A"
        assert len(r["positions"]) == 2
        blank, p14 = r["positions"]
        # 非数字标签：position=None、label 原文、key 为标签 / non-numeric label
        assert blank["key"] == "blank"
        assert blank["position"] is None
        assert blank["label"] == "blank"
        assert blank["data_file"] == "20261030_0_00099.edf"   # 旧版采集行 basename
        assert blank["timestamp_parsed"] == "2026-10-31T14:29:25"
        assert blank["counter_value"] == pytest.approx(2.3e7)
        assert p14["key"] == "14" and p14["position"] == 14
        assert p14["data_file"] == "20261030_0_00100.edf"
        # blank（开放光路，计数最大）作参考 → 其它位置透过率
        m = _compute_map(r)
        assert m["reference_key"] == "blank"
        assert m["reference_position"] is None
        assert m["transmissions"]["blank"] == pytest.approx(100)
        assert m["transmissions"]["14"] == pytest.approx(50)
        # 整包 action 可直接 json.dumps：blank 的 position=None 只是值，不作字典键
        import json
        res = _run_handler({"action": "transmission_log_parse", "log_text": text})
        assert res["status"] == "ok"
        assert all(isinstance(k, str) for k in res["transmissions"])
        json.dumps(res)

    def test_position_not_at_line_start_does_not_split(self):
        """② 行中出现 position 字样但不在行首，不触发分段。"""
        text = (
            "20 Position 1:<Pilatus (det-0)> Saving data to file: /data/diode_0.edf\n"
            "     Pil Ct0 = 100 (0/s)\n"
            "note lines mentioning position 99 in the middle of a line\n"
            "Wed Nov 25 14:31:41 2026\n"
            "X-RAY SHUTTER CLOSED\n"
            "21 Position 2:<Pilatus (det-0)> Saving data to file: /data/diode_1.edf\n"
            "     Pil Ct0 = 200 (0/s)\n"
            "X-RAY SHUTTER CLOSED\n"
        )
        r = _parse_log(text)
        assert r["format"] == "A"
        assert [p["position"] for p in r["positions"]] == [1, 2]
        assert [p["key"] for p in r["positions"]] == ["1", "2"]

    def test_comment_reference_not_in_table_warns_and_falls_back(self):
        """③ 注释参考位置存在但不在条目表：先追加双语告警，再回退到计数最大。"""
        text = (
            "# 参考: 位置 9  Pil Ct0 = 200\n"
            "位置\tPil Ct0\n"
            "1\t100\n"
            "2\t200\n"
            "3\t50\n"
        )
        r = _parse_log(text)
        assert r["reference_position"] == 9
        m = _compute_map(r)
        assert m["reference_key"] == "2"          # 回退到计数最大(2)
        assert m["reference_position"] == 2
        assert m["transmissions"]["1"] == pytest.approx(50)
        assert any(("不在" in w and "回退" in w) or "falling back" in w
                   for w in m["warnings"])

    def test_b_single_space_header_best_effort_with_warning(self):
        """④ 单空格分隔表头：按单空格尽力解析并带双语告警。"""
        text = (
            "位置 Monitor 透过率(%)\n"
            "1 100 50\n"
            "2 200 100\n"
        )
        r = _parse_log(text, counter="Monitor")
        assert r["format"] == "B"
        assert len(r["positions"]) == 2
        assert r["positions"][0]["position"] == 1
        assert r["positions"][0]["transmission_pct"] == pytest.approx(50)
        assert any("单空格" in w or "single-space" in w.lower()
                   for w in r["warnings"])

    def test_auto_rejects_loose_position_keyword_without_integer_data_row(self):
        """⑥ auto 模式：行首位置关键词但无冒号式 Position 段、松散表头后
        又无「首列为整数」的数据行时，必须回落到「无法识别」抛双语 ValueError，
        而非误判格式 B 返回 0 条 + 告警。/ Loose single-space header requires
        an integer data row; otherwise raise the bilingual "unrecognized" error."""
        cases = [
            "Position 3 xxx\n"
            "Pil Ct0 = 5\n",
            "Position of the sample holder was adjusted today...\n"
            "Pil Ct0 = 5\n",
            "Position 1 <Pilatus> Saving data to file: /a/diode_0.edf\n"
            "Pil Ct0 = 5\n"
            "X-RAY SHUTTER CLOSED\n",
        ]
        for text in cases:
            with pytest.raises(ValueError) as exc:
                _parse_log(text)
            msg = str(exc.value)
            assert "无法识别" in msg and "Unrecognized" in msg

    def test_contract_fields_and_json_serializable(self):
        """⑤ 契约字段：条目有 key/label，transmissions 以 key 为键，
        action 返回可直接 json.dumps（无 None 字典键）。"""
        import json
        r = _parse_log(_A_LOG)
        assert all(isinstance(p["key"], str) for p in r["positions"])
        assert all(isinstance(p["label"], str) for p in r["positions"])
        assert all(p["position"] is None or isinstance(p["position"], int)
                   for p in r["positions"])
        m = _compute_map(r)
        assert "reference_key" in m
        assert all(isinstance(k, str) for k in m["transmissions"])
        result = _run_handler({
            "action": "transmission_log_parse", "log_text": _A_LOG,
        })
        assert result["status"] == "ok"
        assert "reference_key" in result
        assert all(isinstance(k, str) for k in result["transmissions"])
        assert all(k is not None for k in result["transmissions"])
        json.dumps(result)

    # 真实旧版日志（照 python/tests/test_transmission.py 的 _LOG_SAMPLE 抄录）：
    # 采集块（Will save data to file / File saved as）在 Position 计数块【之前】，
    # Position 块内只有 diode 图的 "Saving data to file:" 行。
    # Real legacy log (copied from _LOG_SAMPLE): the acquisition block with the
    # real EDF name comes BEFORE each Position counter block; each block only
    # has the diode "Saving data to file:" line.
    _LEGACY_LOG = (
        "X-RAY SHUTTER OPEN\n"
        "<PILATUS EXP. Acq mode is: saxs / saxs>\n"
        " <Pilatus (det-0)> Will save data to file: "
        "/data/images/user/20261030/20261030_0_00101.edf\n"
        "Sleeping 3Sleeping 2Sleeping 1<Pilatus (det-0)> Processing headers "
        "in file: /data0/images/user/20261030/20261030_0_00101.edf\n"
        " End Acquisition. File saved as : "
        "/data0/images/user/20261030/20261030_0_00101.edf\n"
        "Complete acquisition took 30.19\n"
        "X-RAY SHUTTER CLOSED\n"
        "Position 14:<Pilatus (det-0)> Saving data to file: "
        "/data/images/inhouse/tmp/diode_0.edf\n"
        "<Pilatus (det-0)> Processing headers in file: "
        "/data0/images/inhouse/tmp/diode_0.edf\n"
        "Sat Oct 31 14:29:25 2026\n"
        "     Seconds = 2.003\n"
        "     Monitor = 0 (0/s)\n"
        "     shutter = 0 (0/s)\n"
        "     Pil Ct0 = 1.84213e+07 (9.19686e+06/s)\n"
        "     Pil Ct1 = 0 (0/s)\n"
        "    Pil Roi0 = 1.84213e+07 (9.19686e+06/s)\n"
        "X-RAY SHUTTER CLOSED\n"
        "X-RAY SHUTTER OPEN\n"
        " <Pilatus (det-0)> Will save data to file: "
        "/data/images/user/20261030/20261030_0_00102.edf\n"
        " End Acquisition. File saved as : "
        "/data0/images/user/20261030/20261030_0_00102.edf\n"
        "Complete acquisition took 60.43\n"
        "X-RAY SHUTTER CLOSED\n"
        "Position 15:<Pilatus (det-0)> Saving data to file: "
        "/data/images/inhouse/tmp/diode_0.edf\n"
        "Sat Oct 31 15:03:30 2026\n"
        "     Seconds = 2.004\n"
        "     Pil Ct0 = 7.89707e+06 (3.94065e+06/s)\n"
        "     Pil Ct1 = 0 (0/s)\n"
        "X-RAY SHUTTER CLOSED\n"
        "Position blank:<Pilatus (det-0)> Saving data to file: "
        "/data/images/inhouse/tmp/diode_0.edf\n"
        "Sat Oct 31 15:34:27 2026\n"
        "     Seconds = 2.004\n"
        "     Pil Ct0 = 2.21774e+07 (1.10666e+07/s)\n"
        "     Pil Ct1 = 0 (0/s)\n"
        "X-RAY SHUTTER CLOSED\n"
    )

    def test_legacy_acq_block_before_position_data_file(self):
        """⑥ 旧版日志：采集块在 Position 块之前时，待定 EDF 名被携带给下一个
        段（basename），覆盖块内 diode 的 "Saving data to file" 路径；blank 可作参考。"""
        r = _parse_log(self._LEGACY_LOG)
        assert r["format"] == "A"
        assert [p["label"] for p in r["positions"]] == ["14", "15", "blank"]
        p14, p15, blank = r["positions"]
        assert p14["data_file"] == "20261030_0_00101.edf"
        assert p15["data_file"] == "20261030_0_00102.edf"
        assert blank["key"] == "blank" and blank["position"] is None
        # Pil Ct0 值与文本一致 / counter values match the text verbatim
        assert [p["counter_value"] for p in r["positions"]] == pytest.approx(
            [1.84213e7, 7.89707e6, 2.21774e7]
        )
        # blank（开放光路，计数最大）可作参考 / blank can serve as reference
        m = _compute_map(r)
        assert m["reference_key"] == "blank"
        assert m["transmissions"]["blank"] == pytest.approx(100)
        assert m["transmissions"]["14"] == pytest.approx(
            1.84213e7 / 2.21774e7 * 100
        )

    def test_new_parser_matches_legacy_parse_pilatus_log(self, tmp_path):
        """⑦ 交叉核对：同一段文本写到文件后调旧 parse_pilatus_log，两套解析器
        给出的位置标签序列、Pil Ct0 数值序列完全一致（防各自漂移的回归保障）。"""
        from python.services.transmission import parse_pilatus_log
        path = tmp_path / "info.txt"
        path.write_text(self._LEGACY_LOG, encoding="utf-8")
        legacy = parse_pilatus_log(str(path))
        r = _parse_log(self._LEGACY_LOG)
        assert [p["label"] for p in r["positions"]] == [
            e["position"] for e in legacy["entries"]
        ]
        assert [p["counter_value"] for p in r["positions"]] == pytest.approx(
            [e["ct0"] for e in legacy["entries"]]
        )

    def test_legacy_missing_optional_counter_column_no_warning(self):
        """⑧ 段内缺 Pil Roi0 等可选列：raw 只是没有该键，不报错、不产生告警。"""
        r = _parse_log(self._LEGACY_LOG)
        p14, p15 = r["positions"][0], r["positions"][1]
        assert "Pil Roi0" in p14["raw"]
        assert "Pil Roi0" not in p15["raw"]
        assert r["warnings"] == []

    def test_mixed_legacy_and_new_style_data_file_attribution(self):
        """⑨ 混合形态：同一文件里旧式段（采集块在前）与新版段（仅块内
        "Saving data to file"）并存时，data_file 各自归属正确、待定 EDF 名
        不向后续段漂移；段内旧版采集行仍优先于段间待定名。"""
        text = (
            # 新版段：无采集块，仅块内 "Saving data to file"
            "20 Position 1:<Pilatus (det-0)> Saving data to file: "
            "/data/images/inhouse/tmp/diode_0.edf\n"
            "Wed Nov 25 14:31:41 2026\n"
            "     Pil Ct0 = 1.0e+07 (0/s)\n"
            "X-RAY SHUTTER CLOSED\n"
            # 旧版段：采集块在 Position 块之前
            "X-RAY SHUTTER OPEN\n"
            " <Pilatus (det-0)> Will save data to file: "
            "/data/images/user/20261030/20261030_0_00301.edf\n"
            " End Acquisition. File saved as : "
            "/data0/images/user/20261030/20261030_0_00301.edf\n"
            "X-RAY SHUTTER CLOSED\n"
            "Position 2:<Pilatus (det-0)> Saving data to file: "
            "/data/images/inhouse/tmp/diode_0.edf\n"
            "Sat Oct 31 16:00:00 2026\n"
            "     Pil Ct0 = 2.0e+07 (0/s)\n"
            "X-RAY SHUTTER CLOSED\n"
            # 新版段：待定名不得漂移到此段
            "21 Position 3:<Pilatus (det-0)> Saving data to file: "
            "/data/images/inhouse/tmp/diode_1.edf\n"
            "Thu Nov 26 02:38:13 2026\n"
            "     Pil Ct0 = 3.0e+07 (0/s)\n"
            "X-RAY SHUTTER CLOSED\n"
            # 段间待定名 + 段内旧版采集行：块内优先
            "X-RAY SHUTTER OPEN\n"
            " <Pilatus (det-0)> Will save data to file: "
            "/data/images/user/20261030/20261030_0_00400.edf\n"
            "X-RAY SHUTTER CLOSED\n"
            "Position 4:<Pilatus (det-0)> Saving data to file: "
            "/data/images/inhouse/tmp/diode_0.edf\n"
            "Will save data to file: "
            "/data0/images/user/20261030/20261030_0_00401.edf\n"
            "Sat Oct 31 16:30:00 2026\n"
            "     Pil Ct0 = 4.0e+07 (0/s)\n"
            "X-RAY SHUTTER CLOSED\n"
        )
        r = _parse_log(text)
        assert r["format"] == "A"
        assert [p["label"] for p in r["positions"]] == ["1", "2", "3", "4"]
        assert [p["data_file"] for p in r["positions"]] == [
            "/data/images/inhouse/tmp/diode_0.edf",
            "20261030_0_00301.edf",
            "/data/images/inhouse/tmp/diode_1.edf",
            "20261030_0_00401.edf",
        ]
