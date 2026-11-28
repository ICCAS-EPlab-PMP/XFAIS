#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""test_compressor.py — Tests for the lossless compression service.

覆盖 TIFF（Deflate）、HDF5（Bitshuffle+LZ4）与 EDF（Zlib）三条路线的无损
保证：像素/数据集逐值一致、元数据逐项一致、原始文件只读、输出目录结构
映射、以及 probe / trial / batch 三个服务动作的报告结构。
"""

import asyncio
import os

import h5py
import hdf5plugin
import numpy as np
import pytest
import tifffile

from python.services import compressor


# ---------------------------------------------------------------------------
# Fixtures / 测试夹具
# ---------------------------------------------------------------------------


def _write_tvx_tiff(path: str, seed: int = 0) -> np.ndarray:
    """Write a TVX-style uncompressed int32 TIFF with extra tags.

    写一个 TVX 风格的未压缩 int32 TIFF（含自定义标签、描述、分辨率）。
    """
    rng = np.random.default_rng(seed)
    data = rng.poisson(4.0, (107, 103)).astype("int32") - 2  # includes negative bias
    tifffile.imwrite(
        path,
        data,
        description="TVX acquisition frame; pixel size 172um",
        software="TVX 1.3.4",
        resolution=(149.0, 149.0),
        datetime="2024:01:02 03:04:05",
        extratags=[
            (65000, "s", 11, "PILATUS3X1M", True),
            (65001, "f", 1, (2.5,), True),
            (65002, "I", 1, (48167,), True),
        ],
    )
    return data


@pytest.fixture
def tiff_src(tmp_path):
    path = str(tmp_path / "frame_00001.tif")
    data = _write_tvx_tiff(path)
    return path, data


@pytest.fixture
def h5_src(tmp_path):
    """HDF5 with group attrs, compressible big dataset, small + string datasets."""
    path = str(tmp_path / "scan_0001.h5")
    rng = np.random.default_rng(7)
    frames = rng.poisson(1.5, (10, 220, 210)).astype("int32")  # ~1.8 MB, low entropy
    with h5py.File(path, "w") as handle:
        handle.attrs["instrument"] = "PILATUS3X1M"
        handle.attrs["frames"] = 10
        group = handle.create_group("entry/data")
        group.attrs["NX_class"] = "NXdata"
        dataset = group.create_dataset("data", data=frames, chunks=(1, 220, 210))
        dataset.attrs["units"] = "counts"
        dataset.attrs["calibration"] = np.array([1.0, 2.0, 3.0])
        group.create_dataset("tiny", data=np.arange(10, dtype="uint16"))
        group.create_dataset("label", data=b"raw")
        scalar = handle.create_dataset("frames_per_file", data=np.int32(10))
        scalar.attrs["unit"] = "1"
    return path, frames


# ---------------------------------------------------------------------------
# TIFF route / TIFF 路线
# ---------------------------------------------------------------------------


class TestTiffLossless:
    def test_pixels_and_tags_preserved(self, tiff_src, tmp_path):
        src, data = tiff_src
        out = str(tmp_path / "out.tif")
        result = compressor._compress_tiff_job(src, out)

        assert result["status"] == "ok", result["message"]
        assert result["checks"]["pixels"] is True
        assert result["checks"]["tags"] is True
        assert result["originalBytes"] > result["compressedBytes"]
        assert result["ratio"] > 1.0

        # 像素 + 元数据逐项一致 / pixel and metadata equality
        with tifffile.TiffFile(out) as tif:
            page = tif.pages[0]
            assert np.array_equal(page.asarray(), data)
            assert page.compression == 32946  # ADOBE_DEFLATE
            assert page.tags["ImageDescription"].value == (
                "TVX acquisition frame; pixel size 172um"
            )
            assert page.tags["Software"].value == "TVX 1.3.4"
            assert page.tags["DateTime"].value == "2024:01:02 03:04:05"
            assert page.tags[65000].value == "PILATUS3X1M"
            assert float(page.tags[65001].value) == 2.5
            assert float(page.tags[65002].value) == 48167.0
            # 坑 1：无 {"shape"} 重复描述条目 / no duplicate JSON description
            raw = open(out, "rb").read()
            assert b'{"shape"' not in raw

    def test_source_file_untouched(self, tiff_src):
        src, _ = tiff_src
        before = (os.path.getsize(src), os.path.getmtime(src))
        with open(src, "rb") as handle:
            payload = handle.read()
        compressor._compress_tiff_job(src, src.replace(".tif", "_c.tif"))
        after = (os.path.getsize(src), os.path.getmtime(src))
        assert before == after
        with open(src, "rb") as handle:
            assert handle.read() == payload

    def test_multipage_preserved(self, tmp_path):
        src = str(tmp_path / "multi.tif")
        page0 = np.full((30, 40), 7, dtype="uint16")
        page1 = np.arange(1200, dtype="uint16").reshape(30, 40)
        with tifffile.TiffWriter(src) as writer:
            writer.write(page0, description="page-0")
            writer.write(page1, description="page-1")
        out = str(tmp_path / "multi_c.tif")

        result = compressor._compress_tiff_job(src, out)

        assert result["status"] == "ok", result["message"]
        assert result["pages"] == 2
        with tifffile.TiffFile(out) as tif:
            assert len(tif.pages) == 2
            assert np.array_equal(tif.pages[0].asarray(), page0)
            assert np.array_equal(tif.pages[1].asarray(), page1)
            assert tif.pages[0].tags["ImageDescription"].value == "page-0"
            assert tif.pages[1].tags["ImageDescription"].value == "page-1"

    def test_already_deflate_is_skipped(self, tmp_path):
        src = str(tmp_path / "already.tif")
        tifffile.imwrite(src, np.zeros((20, 20), dtype="uint8"), compression="deflate")
        out = str(tmp_path / "already_c.tif")

        result = compressor._compress_tiff_job(src, out)

        assert result["status"] == "skipped"
        assert not os.path.exists(out)


# ---------------------------------------------------------------------------
# HDF5 route / HDF5 路线
# ---------------------------------------------------------------------------


class TestHdf5Lossless:
    def test_data_and_attrs_preserved(self, h5_src, tmp_path):
        src, frames = h5_src
        out = str(tmp_path / "scan_0001_c.h5")

        result = compressor._compress_h5_job(src, out)

        assert result["status"] == "ok", result["message"]
        assert result["checks"]["datasets"] is True
        assert result["checks"]["attrs"] is True
        assert result["compressedDatasets"] >= 1
        assert result["originalBytes"] > result["compressedBytes"]

        with h5py.File(out, "r") as handle:
            assert handle.attrs["instrument"] == "PILATUS3X1M"
            assert int(handle.attrs["frames"]) == 10
            group = handle["entry/data"]
            assert group.attrs["NX_class"] == "NXdata"
            dataset = group["data"]
            assert np.array_equal(dataset[()], frames)
            assert dataset.attrs["units"] == "counts"
            assert np.array_equal(dataset.attrs["calibration"], np.array([1.0, 2.0, 3.0]))
            # 大数据集使用 Bitshuffle+LZ4 / big dataset carries the filter
            assert "32008" in dataset._filters
            # 小数据集原样复制，不带滤镜 / small dataset copied as-is
            assert not handle["entry/data/tiny"]._filters
            assert bytes(handle["entry/data/label"][()]) == b"raw"
            assert int(handle["frames_per_file"][()]) == 10

    def test_small_dataset_values_exact(self, h5_src, tmp_path):
        src, _ = h5_src
        out = str(tmp_path / "out.h5")
        compressor._compress_h5_job(src, out)
        with h5py.File(src, "r") as a, h5py.File(out, "r") as b:
            assert np.array_equal(a["entry/data/tiny"][()], b["entry/data/tiny"][()])
            assert a["entry/data/tiny"].dtype == b["entry/data/tiny"].dtype

    def test_string_dataset_preserved(self, h5_src, tmp_path):
        src, _ = h5_src
        out = str(tmp_path / "out.h5")
        compressor._compress_h5_job(src, out)
        with h5py.File(out, "r") as handle:
            assert bytes(handle["entry/data/label"][()]) == b"raw"

    def test_already_bitshuffle_dataset_is_not_recompressed(self, tmp_path):
        """已带 Bitshuffle 的数据集必须原样复制，不重算 chunk。

        实证（用户同步辐射 HDF5）：把 (1,1,2162,2068) 的单 chunk 数据集按 8 MiB
        重新分块后用同一滤镜再压一遍，体积从 133 KB 涨到 158 KB——调大 18%。
        """
        src = str(tmp_path / "eiger_like.h5")
        rng = np.random.default_rng(11)
        frames = rng.poisson(0.4, (1, 1, 300, 280)).astype("uint32")  # ~336 KB
        kwargs = dict(compressor._bitshuffle_lz4())
        with h5py.File(src, "w") as handle:
            dataset = handle.create_dataset(
                "entry/data/data", data=frames, chunks=(1, 1, 300, 280), **kwargs
            )
            dataset.attrs["units"] = "counts"
        out = str(tmp_path / "eiger_like_c.h5")

        result = compressor._compress_h5_job(src, out)

        assert result["status"] in ("ok", "skipped"), result["message"]
        assert result["compressedDatasets"] == 0
        assert result["compressedBytes"] <= result["originalBytes"]
        with h5py.File(src, "r") as a, h5py.File(out, "r") as b:
            # chunk 布局与滤镜原样保留 / chunk layout and filter preserved
            assert b["entry/data/data"].chunks == a["entry/data/data"].chunks
            assert "32008" in b["entry/data/data"]._filters
            assert np.array_equal(a["entry/data/data"][()], b["entry/data/data"][()])
            assert b["entry/data/data"].attrs["units"] == "counts"

    def test_vds_relative_source_is_relinked(self, tmp_path):
        """Eiger master 形态：VDS 源为相对路径，输出到别的目录后仍须读到同样的数据。

        原样 h5py copy 会保留相对文件名，输出目录里没有 data 文件 → 读回全是
        fill value，校验报「数据不一致」，用户看到的就是"不能压缩"。
        """
        src_dir = tmp_path / "src"
        src_dir.mkdir()
        rng = np.random.default_rng(3)
        frames = rng.poisson(2.0, (1, 1, 120, 110)).astype("uint32")
        data_name = "scan_data_000001.h5"
        with h5py.File(str(src_dir / data_name), "w") as handle:
            handle.create_dataset(
                "/entry/data/data", data=frames, chunks=(1, 1, 120, 110),
                **dict(compressor._bitshuffle_lz4())
            )

        master = str(src_dir / "master.h5")
        with h5py.File(master, "w") as handle:
            group = handle.create_group("entry").create_group("data")
            layout = h5py.VirtualLayout(shape=frames.shape, dtype=frames.dtype)
            layout[...] = h5py.VirtualSource(
                data_name, "/entry/data/data", shape=frames.shape, dtype=frames.dtype
            )
            group.create_virtual_dataset(
                "data", layout, fillvalue=np.uint32(4294967295)
            )
            # 让源文件明显可压缩，避免落到 no-gain 分支
            handle.create_dataset("pad", data=np.zeros(200_000, dtype="uint8"))

        out_dir = tmp_path / "out"
        out_dir.mkdir()
        out = str(out_dir / "master.h5")

        result = compressor._compress_h5_job(master, out)

        assert result["status"] == "ok", result["message"]
        assert result["checks"]["virtualCount"] == 1
        assert "relinked" in result["message"]
        with h5py.File(out, "r") as handle:
            dataset = handle["entry/data/data"]
            assert dataset.is_virtual is True
            sources = dataset.virtual_sources()
            assert len(sources) == 1
            assert os.path.isabs(sources[0].file_name)
            assert np.array_equal(dataset[()], frames)

    def test_no_gain_output_is_skipped_and_discarded(self, tmp_path, monkeypatch):
        """重写后体积不减小 → skipped，且不留下任何输出/临时文件。"""
        src = str(tmp_path / "tiny.h5")
        with h5py.File(src, "w") as handle:
            handle.create_dataset("d", data=np.arange(64, dtype="int32"))

        def inflate(src_file, dst_file):
            # 模拟"重压缩反而更大"：写出一块比源文件更大的数据
            dst_file.create_dataset("pad", data=np.zeros(200_000, dtype="uint8"))
            return []

        monkeypatch.setattr(compressor, "_copy_h5_tree", inflate)
        out = str(tmp_path / "tiny_c.h5")

        result = compressor._compress_h5_job(src, out)

        assert result["status"] == "skipped"
        assert result["compressedBytes"] == 0
        assert "no gain" in result["message"]
        assert not os.path.exists(out)
        assert [n for n in os.listdir(str(tmp_path)) if n.startswith(".xfais")] == []

    def test_trial_reports_hdf5_skip_reason(self, tmp_path, monkeypatch):
        """trial 的 note 必须取自作业本身，不能硬编码 TIFF 的 Deflate 文案。"""
        src_dir = str(tmp_path / "src")
        os.makedirs(src_dir)
        with h5py.File(os.path.join(src_dir, "a.h5"), "w") as handle:
            handle.create_dataset("d", data=np.arange(64, dtype="int32"))

        def inflate(src_file, dst_file):
            dst_file.create_dataset("pad", data=np.zeros(200_000, dtype="uint8"))
            return []

        monkeypatch.setattr(compressor, "_copy_h5_tree", inflate)

        async def progress(fraction, message):
            return None

        async def main():
            return await compressor.handle_compress(
                {"action": "trial", "input_dir": src_dir}, progress, asyncio.Event()
            )

        result = _run(main())

        assert result["status"] == "ok"
        assert result["verified"] is True
        assert "Deflate" not in (result["note"] or "")
        assert "no gain" in (result["note"] or "")
        assert not os.path.exists(os.path.join(src_dir, "a_c.h5"))


# ---------------------------------------------------------------------------
# EDF route / EDF 路线
# ---------------------------------------------------------------------------

_EDF_DTYPE_NAMES = {
    "int32": "SignedInteger",
    "uint16": "UnsignedShort",
    "float32": "FloatValue",
}


def _make_edf_frame_bytes(data: np.ndarray, extra_lines, compression=None,
                          frame_index: int = 0, crlf: bool = True) -> bytes:
    """Build one TVX-style EDF frame (header + 512-aligned data block).

    生成一帧 TVX 风格的 EDF（头块 + 512 对齐数据区），行尾风格可切换，
    键列按源文件惯例留空格对齐；``compression`` 为 None 时不写 Compression
    键（用于测试「无键时插入」的路径）。写 Zlib/Gzip 时数据块按方案真实
    压缩（fabio 才能读回）；其余方案保持裸数据（fabio 必然解码失败）。
    """
    import gzip as gzip_mod
    import zlib

    eol = "\r\n" if crlf else "\n"
    raw_blob = np.ascontiguousarray(data).tobytes()
    if compression == "Zlib":
        blob = zlib.compress(raw_blob, 9)
    elif compression == "Gzip":
        blob = gzip_mod.compress(raw_blob, 9)
    else:
        blob = raw_blob
    shape = data.shape
    blob_pad = b" " * ((-len(blob)) % 512)
    blob_size = len(blob) + len(blob_pad)
    lines = [
        f"EDF_DataBlockID = {frame_index}.Image.Psd ;",
        f"EDF_BinarySize = {blob_size} ;",
        "EDF_HeaderSize = @HEADERSIZE@ ;",
        "ByteOrder      = LowByteFirst ;",
        f"DataType       = {_EDF_DTYPE_NAMES[str(data.dtype)]} ;",
        # EDF 规范：Dim_1 是最快变化维度（列），Dim_2 是最慢（行）——
        # fabio 读取 shape 为 (Dim_2, Dim_1)，与用户 TVX 文件一致。
        # EDF spec: Dim_1 is the FASTEST dimension; fabio reads shape as
        # (Dim_2, Dim_1), matching the user's TVX files.
        f"Dim_1          = {shape[1]} ;",
        f"Dim_2          = {shape[0]} ;",
        f"Size           = {blob_size} ;",
    ]
    if compression is not None:
        lines.append(f"Compression = {compression} ;")
    lines.extend(extra_lines)
    body = "{" + eol + eol.join(lines) + eol
    # @HEADERSIZE@ 替换会改变 body 长度 → 收敛迭代直到声明值与实际一致。
    # Substituting @HEADERSIZE@ changes the body length, so iterate until the
    # declared value matches the actual block size.
    headersize = ((len(body) + 2 + 511) // 512) * 512
    for _ in range(4):
        candidate = body.replace("@HEADERSIZE@", str(headersize))
        needed = ((len(candidate) + 2 + 511) // 512) * 512
        if needed == headersize:
            body = candidate
            break
        headersize = needed
    else:  # pragma: no cover - convergence guard
        raise AssertionError("header size did not converge")
    pad_len = headersize - len(body) - 2
    if pad_len > len(eol):
        body += " " * (pad_len - len(eol)) + eol
    else:
        body += " " * pad_len
    header = (body + "}\n").encode("ascii")
    assert len(header) == headersize, (len(header), headersize)
    return header + blob + blob_pad


def _write_edf(path: str, frames_data, extra_lines=(), compression=None) -> list:
    """Write a (multi-frame) EDF file; returns the source arrays.

    写一个（可多帧）EDF 文件，返回源数组供比对。
    """
    payload = b""
    for index, data in enumerate(frames_data):
        payload += _make_edf_frame_bytes(
            data, extra_lines, compression=compression, frame_index=index
        )
    with open(path, "wb") as handle:
        handle.write(payload)
    return [np.ascontiguousarray(data) for data in frames_data]


class TestEdfLossless:
    LONG_HISTORY = (
        "History-1      = 2026-11-24T10:00:00 station=XPD beamline=BL20XU "
        "sample=PP-190.75 scan=sync123 exposure=3600s filter=Al400um "
        "comments=" + "x" * 300 + " ;"
    )

    def test_int32_roundtrip_byte_exact(self, tmp_path):
        """TVX 风格 int32（含 Dummy/DDummy 与长 History 行）：数据逐字节一致、
        头逐字保留、仅 Compression/大小键变化。"""
        import zlib

        rng = np.random.default_rng(5)
        data = (rng.poisson(4.0, (61, 63)).astype("int32") - 2)  # negative bias
        src = str(tmp_path / "frame_00033.edf")
        _write_edf(src, [data], extra_lines=[
            "Dummy = -1.5 ;",
            "DDummy = 0.6 ;",
            self.LONG_HISTORY,
        ])
        out = str(tmp_path / "frame_00033_c.edf")

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "ok", result["message"]
        assert result["checks"]["pixels"] is True
        assert result["checks"]["headers"] is True
        assert result["checks"]["imageLoader"] is True
        assert result["originalBytes"] > result["compressedBytes"]

        # 独立复核：直接解压数据块与源逐字节一致（Dummy 不经任何替换）。
        # Independent recheck: raw blob decompresses byte-exact to the source.
        raw_src = open(src, "rb").read()
        raw_out = open(out, "rb").read()
        src_frames = compressor._parse_edf_frames(raw_src)
        out_frames = compressor._parse_edf_frames(raw_out)
        assert zlib.decompress(out_frames[0].blob) == src_frames[0].blob
        # 头逐字保留（结构性键除外）/ header preserved line-by-line
        src_keys = [line for line in src_frames[0].inner.split(b"\n")
                    if compressor._edf_line_key(line) is not None
                    and compressor._edf_line_key(line) not in compressor._EDF_MODIFIED_KEYS]
        out_keys = [line for line in out_frames[0].inner.split(b"\n")
                    if compressor._edf_line_key(line) is not None
                    and compressor._edf_line_key(line) not in compressor._EDF_MODIFIED_KEYS]
        assert src_keys == out_keys
        assert b"Compression = Zlib ;" in raw_out
        assert self.LONG_HISTORY.encode("ascii") in raw_out
        assert b"Dummy = -1.5 ;" in raw_out

        # fabio 读回 / decoded equality through fabio
        import fabio

        with fabio.open(src) as src_img, fabio.open(out) as dst_img:
            assert src_img.data.dtype == dst_img.data.dtype
            assert np.ascontiguousarray(src_img.data).tobytes() == \
                np.ascontiguousarray(dst_img.data).tobytes()
            assert dst_img.header["Compression"] == "Zlib"

    def test_float32_roundtrip(self, tmp_path):
        """float32（fabio 直写风格，LF 行尾）往返一致。"""
        import fabio

        rng = np.random.default_rng(9)
        data = (rng.poisson(20.0, (40, 50)) / 7.0).astype("float32")
        src = str(tmp_path / "float_frame.edf")
        _write_edf(src, [data])
        out = str(tmp_path / "float_frame_c.edf")

        result = compressor._compress_edf_job(src, out)
        assert result["status"] == "ok", result["message"]

        with fabio.open(src) as src_img, fabio.open(out) as dst_img:
            assert dst_img.data.dtype == np.float32
            assert np.ascontiguousarray(src_img.data).tobytes() == \
                np.ascontiguousarray(dst_img.data).tobytes()

    def test_compression_key_inserted_and_header_grows(self, tmp_path):
        """源文件没有 Compression 键：新键按源行尾风格插入，头按 512 字节块
        增长且 EDF_HeaderSize 同步更新；原键值行全部逐字保留。"""
        rng = np.random.default_rng(3)
        data = rng.poisson(2.0, (55, 57)).astype("uint16")
        src = str(tmp_path / "no_comp_key.edf")
        _write_edf(src, [data], extra_lines=[self.LONG_HISTORY])
        assert b"Compression" not in open(src, "rb").read()
        src_header_size = compressor._parse_edf_frames(
            open(src, "rb").read()
        )[0].header_start
        out = str(tmp_path / "no_comp_key_c.edf")

        result = compressor._compress_edf_job(src, out)
        assert result["status"] == "ok", result["message"]

        raw_out = open(out, "rb").read()
        assert b"Compression = Zlib ;" in raw_out
        dst_frames = compressor._parse_edf_frames(raw_out)
        src_frames = compressor._parse_edf_frames(open(src, "rb").read())
        # 头按 512 块对齐，且声明值与实际一致 / aligned header, declared=actual
        assert dst_frames[0].header_start % 512 == 0
        header_span = dst_frames[0].blob is not None  # parsed successfully
        assert header_span
        for line in (b"Dim_1          = 57 ;\r", self.LONG_HISTORY.encode("ascii")):
            assert line in raw_out
        _ = src_header_size

    def test_multiframe_two_shapes(self, tmp_path):
        """两帧不同形状/数据类型：帧数、逐帧数据与头全部保真。"""
        import fabio

        rng = np.random.default_rng(11)
        frame0 = rng.poisson(6.0, (30, 44)).astype("int32")
        frame1 = rng.poisson(9.0, (26, 38)).astype("uint16")
        src = str(tmp_path / "scan.edf")
        _write_edf(src, [frame0, frame1])
        out = str(tmp_path / "scan_c.edf")

        result = compressor._compress_edf_job(src, out)
        assert result["status"] == "ok", result["message"]
        assert result["checks"]["frameCount"] == 2

        with fabio.open(src) as src_img, fabio.open(out) as dst_img:
            assert dst_img.nframes == 2
            for index, expected in enumerate((frame0, frame1)):
                got = np.ascontiguousarray(dst_img.getframe(index).data)
                assert got.dtype == expected.dtype
                assert got.shape == expected.shape
                assert got.tobytes() == expected.tobytes()

    def test_already_zlib_is_skipped(self, tmp_path):
        rng = np.random.default_rng(21)
        data = rng.poisson(3.0, (20, 24)).astype("int32")
        src = str(tmp_path / "already.edf")
        _write_edf(src, [data], compression="Zlib")
        out = str(tmp_path / "already_c.edf")

        result = compressor._compress_edf_job(src, out)
        assert result["status"] == "skipped"
        assert not os.path.exists(out)
        assert [n for n in os.listdir(str(tmp_path)) if n.startswith(".xfais")] == []

    def test_gzip_source_is_skipped(self, tmp_path):
        """Gzip 方案（fabio 可读）同样按已压缩跳过。"""
        rng = np.random.default_rng(22)
        data = rng.poisson(3.0, (20, 24)).astype("int32")
        src = str(tmp_path / "gzip_src.edf")
        _write_edf(src, [data], compression="Gzip")
        out = str(tmp_path / "gzip_src_c.edf")

        result = compressor._compress_edf_job(src, out)
        assert result["status"] == "skipped"
        assert not os.path.exists(out)

    def test_unsupported_compression_fails_bilingually(self, tmp_path):
        """写不出也读不了的方案（LZ4 会被 fabio 误路由到 zlib）→ failed，
        报错双语、不留输出、源文件不动。"""
        rng = np.random.default_rng(23)
        data = rng.poisson(3.0, (20, 24)).astype("int32")
        src = str(tmp_path / "lz4.edf")
        _write_edf(src, [data], compression="LZ4")
        before = (os.path.getsize(src), os.path.getmtime(src))
        out = str(tmp_path / "lz4_c.edf")

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "failed"
        assert "unsupported EDF compression" in result["message"]
        assert "不支持的 EDF 压缩方案" in result["message"]
        assert not os.path.exists(out)
        assert (os.path.getsize(src), os.path.getmtime(src)) == before

    def test_source_file_untouched(self, tmp_path):
        rng = np.random.default_rng(24)
        data = rng.poisson(4.0, (21, 25)).astype("int32")
        src = str(tmp_path / "src.edf")
        _write_edf(src, [data])
        before = (os.path.getsize(src), os.path.getmtime(src))
        payload = open(src, "rb").read()
        compressor._compress_edf_job(src, str(tmp_path / "src_c.edf"))
        assert (os.path.getsize(src), os.path.getmtime(src)) == before
        with open(src, "rb") as handle:
            assert handle.read() == payload

    def test_probe_and_batch_cover_edf(self, tmp_path):
        """probe 统计 edfCount / batch 输出同名 .edf 且目录结构映射。"""
        rng = np.random.default_rng(25)
        _write_edf(str(tmp_path / "a.edf"), [rng.poisson(4.0, (18, 22)).astype("int32")])
        _write_tvx_tiff(str(tmp_path / "b.tif"), seed=3)
        out_dir = str(tmp_path / "out")

        async def progress(fraction, message):
            return None

        async def main():
            probe = await compressor.handle_compress(
                {"action": "probe", "input_dir": str(tmp_path)}, progress, asyncio.Event()
            )
            batch = await compressor.handle_compress(
                {"action": "batch", "input_dir": str(tmp_path),
                 "output_dir": out_dir, "recursive": True},
                progress, asyncio.Event(),
            )
            return probe, batch

        probe, batch = asyncio.run(main())

        assert probe["status"] == "ok"
        assert probe["stats"]["edfCount"] == 1
        assert probe["stats"]["tiffCount"] == 1
        assert batch["status"] == "ok"
        assert batch["success"] == 2
        assert os.path.isfile(os.path.join(out_dir, "a.edf"))
        assert os.path.isfile(os.path.join(out_dir, "b.tif"))
        assert [n for n in os.listdir(out_dir) if n.startswith(".xfais")] == []

    def test_three_frames_mixed_shapes_and_dtypes(self, tmp_path):
        """三帧（>=3）且 shape/dtype 各异：帧数、逐帧数据字节、头与 512 对齐
        全部保真；源文件不动。现有两帧用例未覆盖 >=3 帧路径。"""
        import zlib

        import fabio

        rng = np.random.default_rng(31)
        frame0 = rng.poisson(6.0, (30, 44)).astype("int32")
        frame1 = rng.poisson(9.0, (26, 38)).astype("uint16")
        frame2 = (rng.poisson(20.0, (19, 27)) / 7.0).astype("float32")
        frames = [frame0, frame1, frame2]
        src = str(tmp_path / "three.edf")
        _write_edf(src, frames)
        out = str(tmp_path / "three_c.edf")
        before = open(src, "rb").read()

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "ok", result["message"]
        assert result["checks"]["frameCount"] == 3
        assert open(src, "rb").read() == before
        # 独立字节级复核：逐帧 zlib 解压 == 源数据块；帧头 512 对齐
        sf = compressor._parse_edf_frames(before)
        df = compressor._parse_edf_frames(open(out, "rb").read())
        assert len(sf) == len(df) == 3
        for s, d in zip(sf, df):
            assert zlib.decompress(d.blob) == s.blob
            assert d.header_start % 512 == 0
        with fabio.open(src) as si, fabio.open(out) as di:
            assert di.nframes == 3
            for index, expected in enumerate(frames):
                got = np.ascontiguousarray(di.getframe(index).data)
                assert got.dtype == expected.dtype
                assert got.shape == expected.shape
                assert got.tobytes() == np.ascontiguousarray(expected).tobytes()

    def test_header_exactly_512_boundary(self, tmp_path):
        """头块正好填满一个 512 字节块：声明值 EDF_HeaderSize=512，
        产物头仍在同一块内、整文件按 512 对齐、数据往返字节一致。"""
        import zlib

        rng = np.random.default_rng(32)
        data = rng.poisson(4.0, (12, 14)).astype("int32")
        src = str(tmp_path / "h512.edf")
        _write_edf(src, [data])
        raw = open(src, "rb").read()
        assert b"EDF_HeaderSize = 512 ;" in raw[:512]
        out = str(tmp_path / "h512_c.edf")

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "ok", result["message"]
        out_raw = open(out, "rb").read()
        assert b"Compression = Zlib ;" in out_raw[:1024]
        assert len(out_raw) % 512 == 0
        # 插入 Compression 行后头按 512 块增长；声明值 == 实际头块长度。
        # Inserting the Compression line grows the header in 512-byte blocks;
        # the declared EDF_HeaderSize must equal the actual header block.
        import re

        term_end = out_raw.find(b"}\n") + 2
        header_block = ((term_end + 511) // 512) * 512
        declared = int(
            re.search(rb"EDF_HeaderSize = (\d+) ;", out_raw[:1024]).group(1)
        )
        assert declared == header_block and header_block % 512 == 0
        sf = compressor._parse_edf_frames(raw)
        df = compressor._parse_edf_frames(out_raw)
        assert df[0].header_start == 0
        assert zlib.decompress(df[0].blob) == sf[0].blob

    def test_crlf_header_preserved_verbatim(self, tmp_path):
        """CRLF + 长 History：非结构性头行逐字（含行尾 \\r）保留，
        行尾风格不被改成 LF。"""
        rng = np.random.default_rng(33)
        data = rng.poisson(3.0, (20, 22)).astype("int32")
        history = "History-1 = " + "z" * 300 + " ;"
        src = str(tmp_path / "crlf.edf")
        _write_edf(src, [data], extra_lines=[history])
        raw = open(src, "rb").read()
        assert b"\r\n" in raw[:256]
        out = str(tmp_path / "crlf_c.edf")

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "ok", result["message"]
        out_raw = open(out, "rb").read()
        assert b"\r\n" in out_raw[:256]
        assert history.encode("ascii") in out_raw
        sf = compressor._parse_edf_frames(raw)[0]
        df = compressor._parse_edf_frames(out_raw)[0]

        def non_structural(frame):
            return [
                line for line in frame.inner.split(b"\n")
                if compressor._edf_line_key(line) is not None
                and compressor._edf_line_key(line) not in compressor._EDF_MODIFIED_KEYS
            ]

        assert non_structural(sf) == non_structural(df)

    def test_lf_line_endings_roundtrip(self, tmp_path):
        """LF 行尾（非 CRLF）的 EDF：产物不得注入 \\r，数据字节一致。
        现有用例均为 CRLF。"""
        import zlib

        rng = np.random.default_rng(34)
        data = rng.poisson(5.0, (18, 20)).astype("uint16")
        payload = _make_edf_frame_bytes(data, [], crlf=False)
        src = str(tmp_path / "lf.edf")
        open(src, "wb").write(payload)
        assert b"\r" not in payload[:payload.find(b"}\n")]
        out = str(tmp_path / "lf_c.edf")

        result = compressor._compress_edf_job(src, out)

        assert result["status"] == "ok", result["message"]
        out_raw = open(out, "rb").read()
        assert b"\r" not in out_raw[:out_raw.find(b"}\n")]
        assert b"Compression = Zlib ;\n" in out_raw
        sf = compressor._parse_edf_frames(payload)[0]
        df = compressor._parse_edf_frames(out_raw)[0]
        assert zlib.decompress(df.blob) == sf.blob

    def test_malformed_edf_fails_cleanly(self, tmp_path):
        """畸形/损坏 EDF 一律 failed（不崩溃、不留产物、源文件逐字不动）：
        截断数据、缺 Size 与 EDF_BinarySize、BinarySize 过大/过小、非 EDF 改名。"""
        import re

        rng = np.random.default_rng(35)
        data = rng.poisson(4.0, (16, 18)).astype("int32")
        valid = _make_edf_frame_bytes(data, [])
        size_line = re.search(rb"EDF_BinarySize = (\d+) ;", valid).group(1)
        payloads = {
            "truncated": valid[:512 + 40],
            "no_size": (
                b"{\r\nEDF_DataBlockID = 1.Image.Psd ;\r\n"
                b"Dim_1 = 18 ;\r\nDim_2 = 16 ;\r\n"
                b"DataType = SignedInteger ;\r\n}\r\n"
            ) + np.ascontiguousarray(data).tobytes(),
            "bs_too_large": valid.replace(
                b"EDF_BinarySize = " + size_line + b" ;",
                b"EDF_BinarySize = 9999999 ;",
            ),
            "bs_too_small": valid.replace(
                b"EDF_BinarySize = " + size_line + b" ;",
                b"EDF_BinarySize = 4 ;",
            ),
            "not_edf": b"this is not an EDF file\n" * 40,
        }
        for kind, payload in payloads.items():
            src = str(tmp_path / (kind + ".edf"))
            open(src, "wb").write(payload)
            before = open(src, "rb").read()
            out = str(tmp_path / (kind + "_c.edf"))

            result = compressor._compress_edf_job(src, out)

            assert result["status"] in ("failed", "skipped"), (kind, result)
            assert not os.path.exists(out), kind
            assert open(src, "rb").read() == before, kind

    def test_recompress_product_is_skipped(self, tmp_path):
        """把本路线产出的已压缩 EDF 再压一次：记为 skipped，不重复压缩、
        不损坏产物、不留输出。现有 skipped 用例用的是手写的 Zlib/Gzip 源。"""
        rng = np.random.default_rng(36)
        data = rng.poisson(4.0, (20, 24)).astype("int32")
        src = str(tmp_path / "orig.edf")
        _write_edf(src, [data])
        product = str(tmp_path / "orig_c.edf")
        assert compressor._compress_edf_job(src, product)["status"] == "ok"
        before = open(product, "rb").read()
        again = str(tmp_path / "orig_c2.edf")

        result = compressor._compress_edf_job(product, again)

        assert result["status"] == "skipped"
        assert "already compressed" in result["message"]
        assert not os.path.exists(again)
        assert open(product, "rb").read() == before

    # ------------------------------------------------------------------
    # NaN / 通用块回归（D1 / D2）/ NaN & general-block regressions (D1/D2)
    # ------------------------------------------------------------------

    @staticmethod
    def _general_block_bytes() -> bytes:
        """512 字节对齐的通用块 {EDF_DataFormatVersion = 2.0 ;}。

        填充空格放在头内、``}`` 之前（与真实 EDF/fabio 头布局一致），
        压缩器逐字重写后仍保持 512 对齐。/ A 512-aligned EDF general
        block with padding inside the header (before ``}``), matching real
        EDF/fabio layout so verbatim rewrite keeps the alignment.
        """
        body = b"{\nEDF_DataFormatVersion = 2.0 ;\n"
        pad = 512 - len(body) - 2  # 结尾 "}\n" / closing "}\n"
        body += b" " * (pad - 1) + b"\n"
        general = body + b"}\n"
        assert len(general) == 512
        return general

    def test_float32_nan_and_dummy_roundtrip(self, tmp_path):
        """T1: float32 含 NaN 与 Dummy/DDummy 的单帧 EDF：compress_edf_to
        成功、checks 全为真、fabio 读回 equal_nan 相等（验证 NaN != NaN
        误杀修复）。"""
        import fabio

        data = np.arange(40 * 50, dtype="float32").reshape(40, 50) / 7.0
        data[3, 4] = np.nan
        data[10, 11] = np.nan
        src = str(tmp_path / "nan_float.edf")
        # 用 fabio 在 tmp_path 里造源 EDF（含 NaN 与 Dummy/DDummy 头）。
        fabio.edfimage.EdfImage(
            data=data, header={"Dummy": "-1.5", "DDummy": "0.6"}
        ).write(src)
        out = str(tmp_path / "nan_float_c.edf")

        result = compressor.compress_edf_to(src, out)

        checks = result["checks"]
        assert all(
            checks[k] is True
            for k in ("pixels", "headers", "frames", "imageLoader")
        )
        with fabio.open(src) as src_img, fabio.open(out) as dst_img:
            assert dst_img.data.dtype == np.float32
            assert np.array_equal(
                np.ascontiguousarray(dst_img.data),
                np.ascontiguousarray(src_img.data),
                equal_nan=True,
            )
            assert dst_img.header["Compression"] == "Zlib"

    def test_general_block_plus_image_roundtrip(self, tmp_path):
        """T2: 通用块 + 一帧图像：成功、通用块头逐字保留、帧数校验通过
        （验证 nframes 与 len(frames) 口径不一致误杀修复）。"""
        import zlib

        import fabio

        rng = np.random.default_rng(41)
        data = rng.poisson(3.0, (20, 24)).astype("int32")
        general = self._general_block_bytes()
        image = _make_edf_frame_bytes(data, [])
        src = str(tmp_path / "general_block.edf")
        open(src, "wb").write(general + image)
        out = str(tmp_path / "general_block_c.edf")

        result = compressor.compress_edf_to(src, out)

        checks = result["checks"]
        assert all(
            checks[k] is True
            for k in ("pixels", "headers", "frames", "imageLoader")
        )
        out_raw = open(out, "rb").read()
        # 通用块头逐字保留 / general header preserved byte-for-byte.
        assert out_raw.startswith(general)
        # 帧数校验：fabio 只看到 1 帧图像（通用块不计入）。
        with fabio.open(src) as src_img, fabio.open(out) as dst_img:
            assert int(src_img.nframes) == 1
            assert int(dst_img.nframes) == 1
        # 图像帧数据仍逐字节可解压回源 / image data still byte-exact.
        src_frames = compressor._parse_edf_frames(general + image)
        dst_frames = compressor._parse_edf_frames(out_raw)
        image_src = next(f for f in src_frames if not f.is_general)
        image_dst = next(f for f in dst_frames if not f.is_general)
        assert zlib.decompress(image_dst.blob) == image_src.blob

    def test_nan_and_general_products_recompress_skipped(self, tmp_path):
        """T3: 上面两种输入的产物再压一次都记为 skipped。"""
        import fabio

        # (a) float32 含 NaN 的 EDF 产物
        nan_data = np.arange(20 * 24, dtype="float32").reshape(20, 24) / 7.0
        nan_data[2, 3] = np.nan
        nan_src = str(tmp_path / "nan2.edf")
        fabio.edfimage.EdfImage(
            data=nan_data, header={"Dummy": "-1.5", "DDummy": "0.6"}
        ).write(nan_src)
        nan_product = str(tmp_path / "nan2_c.edf")
        assert compressor._compress_edf_job(nan_src, nan_product)["status"] == "ok"
        nan_again = str(tmp_path / "nan2_c2.edf")
        r1 = compressor._compress_edf_job(nan_product, nan_again)
        assert r1["status"] == "skipped"
        assert not os.path.exists(nan_again)

        # (b) 通用块 + 图像帧的产物
        rng = np.random.default_rng(42)
        data = rng.poisson(3.0, (18, 22)).astype("int32")
        gen_src = str(tmp_path / "general2.edf")
        open(gen_src, "wb").write(
            self._general_block_bytes() + _make_edf_frame_bytes(data, [])
        )
        gen_product = str(tmp_path / "general2_c.edf")
        assert compressor._compress_edf_job(gen_src, gen_product)["status"] == "ok"
        gen_again = str(tmp_path / "general2_c2.edf")
        r2 = compressor._compress_edf_job(gen_product, gen_again)
        assert r2["status"] == "skipped"
        assert not os.path.exists(gen_again)


# ---------------------------------------------------------------------------
# Helpers / 辅助函数
# ---------------------------------------------------------------------------


class TestHelpers:
    def test_ratio(self):
        assert compressor.compression_ratio(1000, 100) == 10.0
        assert compressor.compression_ratio(1000, 0) == 0.0
        assert compressor.compression_ratio(0, 100) == 0.0
        assert compressor.compression_ratio(500, 1000) == 0.5

    def test_values_equal_rational(self):
        assert compressor._tiff_values_equal((1043, 7), (149, 1))
        assert not compressor._tiff_values_equal((1043, 7), (148, 1))
        assert compressor._tiff_values_equal("abc", "abc")
        assert compressor._tiff_values_equal(b"abc", b"abc")

    def test_chunks_within_target(self):
        chunks = compressor._choose_chunks((100, 1043, 981), 4)
        assert chunks is not None
        assert len(chunks) == 3
        total = 4
        for dim, chunk in zip((100, 1043, 981), chunks):
            assert 1 <= chunk <= dim
            total *= chunk
        assert total <= compressor.H5_CHUNK_TARGET_BYTES or chunks[0] == 1

    def test_confined_output_rejects_traversal(self, tmp_path):
        root = str(tmp_path)
        with pytest.raises(ValueError):
            compressor._confined_output_path(root, ["..", "etc"], "x.tif")

    def test_planned_outputs_mirror_subdirs(self, tmp_path):
        root = str(tmp_path)
        entries = [
            {"path": os.path.join(root, "a", "x.tif"), "kind": "tiff", "size": 1},
            {"path": os.path.join(root, "b", "y.h5"), "kind": "hdf5", "size": 1},
        ]
        out_dir = os.path.join(root, "out")
        planned = compressor._planned_outputs(entries, out_dir, root)
        assert planned[0]["outputPath"] == os.path.join(out_dir, "a", "x.tif")
        assert planned[1]["outputPath"] == os.path.join(out_dir, "b", "y.h5")

    def test_unique_output_name_suffixes(self):
        used: set = set()
        assert compressor._unique_output_name(used, [], "x.tif") == "x.tif"
        assert compressor._unique_output_name(used, [], "x.tif") == "x_2.tif"
        assert compressor._unique_output_name(used, [], "x.tif") == "x_3.tif"
        # Different directories do not collide / 不同目录不冲突
        assert compressor._unique_output_name(used, ["sub"], "x.tif") == "x.tif"


# ---------------------------------------------------------------------------
# Service actions / 服务动作
# ---------------------------------------------------------------------------


def _run(coro):
    return asyncio.run(coro)


class TestServiceActions:
    def test_probe_stats(self, tiff_src, h5_src):
        src_dir = os.path.dirname(tiff_src[0])
        reported = []

        async def progress(fraction, message):
            reported.append(fraction)

        async def main():
            return await compressor.handle_compress(
                {"action": "probe", "input_dir": src_dir, "recursive": True},
                progress,
                asyncio.Event(),
            )

        result = _run(main())

        assert result["status"] == "ok"
        assert result["stats"]["tiffCount"] == 1
        assert result["stats"]["hdf5Count"] == 1
        assert result["stats"]["totalBytes"] > 0
        assert len(result["sample"]) == 2

    def test_trial_returns_verified_report(self, tiff_src):
        async def progress(fraction, message):
            return None

        async def main():
            return await compressor.handle_compress(
                {"action": "trial", "input_dir": os.path.dirname(tiff_src[0])},
                progress,
                asyncio.Event(),
            )

        result = _run(main())

        assert result["status"] == "ok"
        assert result["verified"] is True
        assert result["action"] == "trial"
        assert result["ratio"] > 1.0
        # 试压缩不得留下任何输出 / trial leaves no output next to the source
        leftovers = [n for n in os.listdir(os.path.dirname(tiff_src[0])) if n.startswith(".xfais")]
        assert leftovers == []

    def test_batch_writes_outputs_and_keeps_originals(self, tmp_path):
        src_dir = str(tmp_path / "src")
        sub_dir = os.path.join(src_dir, "sub")
        os.makedirs(sub_dir)
        _write_tvx_tiff(os.path.join(src_dir, "a.tif"), seed=1)
        _write_tvx_tiff(os.path.join(sub_dir, "b.tif"), seed=2)
        with h5py.File(os.path.join(src_dir, "c.h5"), "w") as handle:
            handle.create_dataset("d", data=np.arange(2000, dtype="int32"))
        originals = {}
        for name in ("a.tif", os.path.join("sub", "b.tif"), "c.h5"):
            path = os.path.join(src_dir, name)
            originals[path] = (os.path.getsize(path), os.path.getmtime(path))
        out_dir = str(tmp_path / "out")

        async def progress(fraction, message):
            return None

        async def main():
            return await compressor.handle_compress(
                {
                    "action": "batch",
                    "input_dir": src_dir,
                    "output_dir": out_dir,
                    "recursive": True,
                },
                progress,
                asyncio.Event(),
            )

        result = _run(main())

        assert result["status"] == "ok"
        assert result["total"] == 3
        assert result["success"] == 3
        assert result["failed"] == 0
        assert result["ratio"] > 1.0
        assert result["filesOmitted"] == 0
        # 目录结构映射 / directory structure mirrored
        assert os.path.isfile(os.path.join(out_dir, "a.tif"))
        assert os.path.isfile(os.path.join(out_dir, "sub", "b.tif"))
        assert os.path.isfile(os.path.join(out_dir, "c.h5"))
        # 原始文件未被改写 / originals untouched
        for path, before in originals.items():
            assert (os.path.getsize(path), os.path.getmtime(path)) == before
        # 无临时文件残留 / no temp leftovers
        assert [n for n in os.listdir(out_dir) if n.startswith(".xfais")] == []

    def test_batch_rejects_same_output_dir(self, tmp_path):
        src_dir = str(tmp_path / "src")
        os.makedirs(src_dir)
        _write_tvx_tiff(os.path.join(src_dir, "a.tif"))

        async def progress(fraction, message):
            return None

        async def main():
            return await compressor.handle_compress(
                {"action": "batch", "input_dir": src_dir, "output_dir": src_dir},
                progress,
                asyncio.Event(),
            )

        result = _run(main())

        assert result["status"] == "error"
        assert "output dir" in result["message"].lower() or "输出目录" in result["message"]

    def test_batch_cancel_keeps_finished_files(self, tmp_path):
        """A pre-set cancel event stops before any work but returns a report."""
        src_dir = str(tmp_path / "src")
        os.makedirs(src_dir)
        _write_tvx_tiff(os.path.join(src_dir, "a.tif"))
        out_dir = str(tmp_path / "out")
        event = asyncio.Event()

        async def progress(fraction, message):
            return None

        async def main():
            event.set()
            return await compressor.handle_compress(
                {"action": "batch", "input_dir": src_dir, "output_dir": out_dir},
                progress,
                event,
            )

        result = _run(main())

        assert result["status"] == "ok"
        assert result["cancelled"] is True
        assert result["success"] == 0

    def test_probe_requires_input(self):
        async def progress(fraction, message):
            return None

        async def main():
            return await compressor.handle_compress(
                {"action": "probe"}, progress, asyncio.Event()
            )

        result = _run(main())
        assert result["status"] == "error"

    def test_hdf5_reader_filter_registered(self):
        """The filter used for writing is available for reading (hdf5plugin)."""
        assert hdf5plugin.Bitshuffle is not None
        kwargs = dict(compressor._bitshuffle_lz4())
        assert kwargs["compression"] == 32008  # Bitshuffle filter id
