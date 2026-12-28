"""WP-C / issue #2：V1 长文件 spool 固定块 zstd 的跑通 smoke。

只验证「强制小分块阈值后真的走压缩 spool、输出可读/帧数正确、与未压缩回退
逐字节一致、临时文件清理」；不做性能基准，也不跑全量回归。
"""
from __future__ import annotations

import hashlib
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v18, zstd_spool


def _short_stereo_wav(path, fs=8000, seconds=0.5):
    n = int(fs * seconds)
    t = np.arange(n) / fs
    x = np.stack([0.2 * np.sin(2 * np.pi * 440 * t),
                  0.2 * np.sin(2 * np.pi * 440 * t + 0.4)], axis=1)
    sf.write(path, x, fs, subtype="PCM_24")
    return fs, n


def _sha256(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


class ZstdSpoolUnitTest(unittest.TestCase):
    def test_defaults_are_within_design_range(self):
        # 生产默认必须落在 1–4 MiB 块 / 1–3 级 zstd。
        self.assertGreaterEqual(zstd_spool.MIN_BLOCK_BYTES, 1 << 20)
        self.assertLessEqual(zstd_spool.MAX_BLOCK_BYTES, 4 << 20)
        self.assertGreaterEqual(v18.ZSTD_SPOOL_BLOCK_BYTES, 1 << 20)
        self.assertLessEqual(v18.ZSTD_SPOOL_BLOCK_BYTES, 4 << 20)
        self.assertIn(v18.ZSTD_SPOOL_LEVEL, (1, 2, 3))

    def test_offset_overwrite_across_blocks_and_compaction(self):
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "spool.zst")
            sp = zstd_spool.ChunkedZstdSpool(path, block_bytes=1024, level=2)
            try:
                pattern = bytes(range(256))
                data = (pattern * 200)[:39 * 1024]   # 39 个满逻辑块
                sp.write_at(0, data)
                model = bytearray(data)
                # 反复按偏移回写（每次跨块），触发追加垃圾与原地压实。
                for k in range(30):
                    off = k * 337
                    patch = (("block-%02d-" % k).encode() * 200)[:1500]
                    sp.write_at(off, patch)
                    model[off:off + len(patch)] = patch
                self.assertEqual(sp.size, len(model))
                self.assertEqual(sp.read_at(0, len(model)), bytes(model))
                for off, n in ((0, 10), (1020, 20), (1024, 1024),
                               (12345, 4321), (len(model) - 5, 100)):
                    self.assertEqual(sp.read_at(off, n),
                                     bytes(model[off:off + n]))
                st = sp.stats()
                self.assertEqual(st["codec"], "zstd")
                self.assertGreater(st["zstd_blocks"], 0)
                self.assertEqual(st["block_count"], 39)
                self.assertLess(st["stored_bytes"], st["uncompressed_bytes"])
                self.assertLessEqual(st["peak_disk_bytes"],
                                     st["uncompressed_bytes"])
                # 稀疏写：越过末尾写时中间补零（普通文件语义）。
                tail_off = len(model) + 50
                sp.write_at(tail_off, b"tail")
                got = sp.read_at(len(model), 60)
                self.assertEqual(got, bytes(50) + b"tail")
            finally:
                sp.close()

    def test_byte_shuffle_roundtrip_and_raw_fallback(self):
        fs = 8000
        t = np.arange(5000, dtype=np.float32) / np.float32(fs)
        frames = np.stack([
            0.2 * np.sin(2 * np.pi * 440.0 * t),
            0.18 * np.sin(2 * np.pi * 660.0 * t + 0.3),
        ], axis=1).astype("<f4")
        data = frames.tobytes() + b"\x11\x22\x33"   # 尾部不足一个 8 字节帧
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "shuffled.zst")
            sp = zstd_spool.ChunkedZstdSpool(
                path, block_bytes=4096, level=2, shuffle_lanes=8)
            try:
                sp.write_at(0, data)
                # 跨块回写 + 不足一帧的尾部，确保 shuffle 的边界可逆。
                patch = (b"\x01\x02\x03" * 700)[:1500]
                sp.write_at(1025, patch)
                model = bytearray(data)
                model[1025:1025 + len(patch)] = patch
                self.assertEqual(sp.size, len(model))
                self.assertEqual(sp.read_at(0, len(model)), bytes(model))
                st = sp.stats()
                self.assertEqual(st["shuffle_lanes"], 8)
                self.assertGreater(st["zstd_blocks"], 0)
            finally:
                sp.close()
            # 无 zstd 时的未压缩回退必须仍是原始字节语义（不 shuffle）。
            path2 = os.path.join(td, "raw.zst")
            with mock.patch.object(zstd_spool, "_make_codec",
                                   return_value=(None, None)):
                sp2 = zstd_spool.ChunkedZstdSpool(
                    path2, block_bytes=4096, level=2, shuffle_lanes=8)
                try:
                    sp2.write_at(0, data)
                    self.assertEqual(sp2.read_at(0, len(data)), data)
                    self.assertEqual(sp2.stats()["codec"], "raw")
                finally:
                    sp2.close()

    def test_zstd_unavailable_falls_back_to_uncompressed_records(self):
        rng = np.random.default_rng(7)
        payload = rng.integers(0, 256, 6000, dtype=np.uint8).tobytes()
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "spool.zst")
            with mock.patch.object(zstd_spool, "_make_codec",
                                   return_value=(None, None)):
                sp = zstd_spool.ChunkedZstdSpool(path, block_bytes=1024, level=2)
                try:
                    sp.write_at(0, payload)
                    sp.write_at(500, b"overwrite")
                    expected = bytearray(payload)
                    expected[500:509] = b"overwrite"
                    self.assertEqual(sp.read_at(0, len(expected)),
                                     bytes(expected))
                    st = sp.stats()
                    self.assertEqual(st["codec"], "raw")
                    self.assertEqual(st["zstd_blocks"], 0)
                    self.assertGreater(st["raw_blocks"], 0)
                    self.assertEqual(st["compress_failures"], 0)
                finally:
                    sp.close()

    def test_runtime_compress_failure_falls_back_per_block(self):
        import zstandard

        class _FlakyCompressor:
            def __init__(self):
                self.calls = 0

            def compress(self, data):
                self.calls += 1
                if self.calls >= 2:
                    raise RuntimeError("simulated zstd failure")
                return zstandard.ZstdCompressor(level=2).compress(data)

        payload = (bytes(range(256)) * 24)[:6000]
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "spool.zst")
            with mock.patch.object(
                    zstd_spool, "_make_codec",
                    return_value=(_FlakyCompressor(),
                                  zstandard.ZstdDecompressor())):
                sp = zstd_spool.ChunkedZstdSpool(path, block_bytes=1024, level=2)
                try:
                    sp.write_at(0, payload)
                    self.assertEqual(sp.read_at(0, len(payload)), payload)
                    st = sp.stats()
                    self.assertEqual(st["codec"], "mixed")
                    self.assertGreater(st["zstd_blocks"], 0)
                    self.assertGreater(st["raw_blocks"], 0)
                    self.assertGreaterEqual(st["compress_failures"], 1)
                finally:
                    sp.close()


class ZstdStreamSmokeTest(unittest.TestCase):
    def setUp(self):
        self._saved = (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
                       v18.ZSTD_SPOOL_BLOCK_BYTES, v18.ZSTD_SPOOL_LEVEL)
        v18.V18_CHUNK_SECONDS = 0.25
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.05
        v18.ZSTD_SPOOL_BLOCK_BYTES = 8192
        v18.ZSTD_SPOOL_LEVEL = 2
        self._td = tempfile.TemporaryDirectory()
        self.addCleanup(self._td.cleanup)
        self.td = self._td.name
        self.inp = os.path.join(self.td, "in.wav")
        self.fs, self.n = _short_stereo_wav(self.inp)

    def tearDown(self):
        (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
         v18.ZSTD_SPOOL_BLOCK_BYTES, v18.ZSTD_SPOOL_LEVEL) = self._saved

    def test_stream_output_uses_chunked_zstd_and_cleans_temp(self):
        out = os.path.join(self.td, "out.flac")
        created = []
        real_cls = zstd_spool.ChunkedZstdSpool

        def _rec(path, *a, **kw):
            created.append(path)
            self.assertTrue(os.path.exists(path))
            return real_cls(path, *a, **kw)

        with mock.patch.object(v18.zstd_spool, "ChunkedZstdSpool",
                               side_effect=_rec):
            info = v18.process_wav(
                self.inp, out, ratio=1.2, pitch_semitones=0.0,
                verbose=False, output_format="flac", stream_output=True)

        self.assertEqual(len(created), 1)
        base = os.path.basename(created[0])
        self.assertTrue(base.startswith(".noodle_v21_stream_"))
        self.assertTrue(base.endswith(".zst"))
        self.assertTrue(info.get("long_file_chunked"))
        self.assertTrue(info.get("streaming_output"))
        self.assertGreaterEqual(info.get("chunk_count", 0), 2)
        self.assertEqual(info.get("spool_codec"), "zstd")
        self.assertEqual(info.get("spool_block_bytes"), 8192)
        self.assertEqual(info.get("spool_zstd_level"), 2)
        self.assertGreaterEqual(info.get("spool_zstd_blocks", 0), 2)
        self.assertEqual(info.get("spool_raw_blocks"), 0)
        self.assertGreater(info.get("spool_block_count", 0), 1)
        expect_bytes = int(round(1.2 * self.n)) * 2 * 4
        self.assertEqual(info["spool_uncompressed_bytes"], expect_bytes)
        self.assertLess(info["spool_stored_bytes"], expect_bytes)
        self.assertLess(info["spool_peak_disk_bytes"], expect_bytes)

        y, sr = sf.read(out, always_2d=True)
        self.assertEqual(sr, self.fs)
        self.assertEqual(y.shape, (int(round(1.2 * self.n)), 2))
        self.assertTrue(np.isfinite(y).all())
        self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
        # 完成清理：只剩输入/输出，不留 spool。
        self.assertEqual(sorted(os.listdir(self.td)), ["in.wav", "out.flac"])

    def test_lossless_vs_uncompressed_fallback_and_default_v1_entry(self):
        out_zstd = os.path.join(self.td, "zstd.flac")
        info_z = v18.process_wav(
            self.inp, out_zstd, ratio=1.2, pitch_semitones=0.0,
            verbose=False, output_format="flac", stream_output=True)
        self.assertEqual(info_z["spool_codec"], "zstd")

        out_raw = os.path.join(self.td, "raw.flac")
        with mock.patch.object(zstd_spool, "_make_codec",
                               return_value=(None, None)):
            info_r = v18.process_wav(
                self.inp, out_raw, ratio=1.2, pitch_semitones=0.0,
                verbose=False, output_format="flac", stream_output=True)
        self.assertEqual(info_r["spool_codec"], "raw")
        self.assertGreater(info_r["spool_raw_blocks"], 0)
        # 无损：压缩 spool 与未压缩回退 spool 产出同一 FLAC 字节。
        self.assertEqual(_sha256(out_zstd), _sha256(out_raw))

        # 默认 V1 入口（v1.process_wav → v20 → v18 stream_output=True）也走 zstd spool。
        out_v1 = os.path.join(self.td, "v1.flac")
        info_v1 = v1.process_wav(
            self.inp, out_v1, ratio=1.2, pitch_semitones=0.0,
            verbose=False, profile="fast")
        self.assertEqual(info_v1.get("device"), "cpu_v1")
        self.assertTrue(info_v1.get("streaming_output"))
        # 低响度剪口让块边界的样本与旧固定分块不同，个别块可能判定为
        # “不压缩”（mixed）；默认 V1 入口仍走 zstd spool，不是 raw 回退。
        self.assertIn(info_v1.get("spool_codec"), ("zstd", "mixed"))
        self.assertNotEqual(info_v1.get("spool_codec"), "raw")
        self.assertGreaterEqual(info_v1.get("spool_zstd_blocks", 0), 2)
        # 同一 V1 fast 算法在未压缩回退下必须逐字节一致。
        out_v1_raw = os.path.join(self.td, "v1_raw.flac")
        with mock.patch.object(zstd_spool, "_make_codec",
                               return_value=(None, None)):
            info_v1_raw = v1.process_wav(
                self.inp, out_v1_raw, ratio=1.2, pitch_semitones=0.0,
                verbose=False, profile="fast")
        self.assertEqual(info_v1_raw.get("spool_codec"), "raw")
        # FP32 实验：shared_zone_acc 的 float32 加法顺序不固定，两次运行的
        # PCM24 输出可能有几个 LSB 差异；比较样本容差而不是 SHA256。
        yv_a, srv_a = sf.read(out_v1, always_2d=True, dtype="float64")
        yv_b, srv_b = sf.read(out_v1_raw, always_2d=True, dtype="float64")
        self.assertEqual(srv_a, srv_b)
        self.assertEqual(yv_a.shape, yv_b.shape)
        self.assertLessEqual(float(np.max(np.abs(yv_a - yv_b))), 1e-6)
        self.assertTrue(np.allclose(yv_a, yv_b, rtol=1e-5, atol=3e-6))
        y1, sr1 = sf.read(out_v1, always_2d=True)
        self.assertEqual(sr1, self.fs)
        self.assertEqual(y1.shape, (int(round(1.2 * self.n)), 2))

    def test_temp_spool_cleaned_when_render_fails(self):
        real = v18._render_full_array
        calls = {"n": 0}

        def _boom(*a, **kw):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise RuntimeError("simulated cancel/failure")
            return real(*a, **kw)

        out = os.path.join(self.td, "fail.flac")
        with mock.patch.object(v18, "_render_full_array", side_effect=_boom):
            with self.assertRaises(RuntimeError):
                v18.process_wav(
                    self.inp, out, ratio=1.2, pitch_semitones=0.0,
                    verbose=False, output_format="flac", stream_output=True)
        self.assertGreaterEqual(calls["n"], 2)
        self.assertEqual(os.listdir(self.td), ["in.wav"])

    @unittest.skipUnless(
        os.environ.get("NOODLE_ZSTD_REAL_SAMPLE"),
        "set NOODLE_ZSTD_REAL_SAMPLE=<mp3 path> to run the 12 s real-sample smoke")
    def test_real_sample_first_12s_optional(self):
        """可选：真实样本前 12 秒，按生产默认 2 MiB / zstd 2 级跑通（不跑全曲）。"""
        src = os.environ["NOODLE_ZSTD_REAL_SAMPLE"]
        if not os.path.exists(src):
            self.skipTest("real sample not found: %s" % src)
        with sf.SoundFile(src) as f:
            fs = f.samplerate
            x = f.read(frames=12 * fs, always_2d=True, dtype="float64")
        slice_path = os.path.join(self.td, "real12s.wav")
        sf.write(slice_path, x, fs, subtype="PCM_24")
        v18.V18_CHUNK_SECONDS = 4.0
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.5
        v18.ZSTD_SPOOL_BLOCK_BYTES = zstd_spool.DEFAULT_BLOCK_BYTES
        v18.ZSTD_SPOOL_LEVEL = zstd_spool.DEFAULT_LEVEL
        out = os.path.join(self.td, "real12s.flac")
        info = v1.process_wav(slice_path, out, ratio=1.2, pitch_semitones=0.0,
                              verbose=False, profile="fast")
        self.assertTrue(info.get("streaming_output"))
        self.assertGreaterEqual(info.get("chunk_count", 0), 2)
        self.assertEqual(info.get("spool_codec"), "zstd")
        self.assertEqual(info.get("spool_block_bytes"), 2 * 1024 * 1024)
        self.assertGreaterEqual(info.get("spool_block_count", 0), 2)
        self.assertGreater(info.get("spool_zstd_blocks", 0), 0)
        self.assertLessEqual(info["spool_peak_disk_bytes"],
                             info["spool_uncompressed_bytes"])
        y, sr = sf.read(out, always_2d=True)
        self.assertEqual(sr, fs)
        self.assertEqual(y.shape[0], int(round(1.2 * x.shape[0])))
        self.assertTrue(np.isfinite(y).all())
        self.assertFalse([n for n in os.listdir(self.td)
                          if n.startswith(".noodle_")])


if __name__ == "__main__":
    unittest.main()
