"""ultrafast 档烟测：U32 带表 / 0.24 准入+2/3 大区 / FP16 数据链。"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v18, v19, v20, v2_frac as vf


class UltraFastSmokeTest(unittest.TestCase):
    def test_u32_band_table_and_seven_zones(self):
        e = v20.V20_ULTRA_BAND_EDGES
        self.assertEqual(len(e), 34)
        self.assertEqual(len(e) - 2, 32)
        self.assertEqual(e[0], 0.0)
        self.assertEqual(e[-1], float("inf"))
        self.assertEqual(e[1], 20.0)
        self.assertLess(e[-2], 22050.0)  # 44.1k 下顶带也非空
        r48 = v20.V20_ULTRA_BAND_TARGET_FS
        self.assertEqual(r48.size, 32)
        exp48 = {8000: 15, 9600: 1, 12000: 1, 16000: 2,
                 24000: 2, 32000: 2, 48000: 9}
        for rate, cnt in exp48.items():
            self.assertEqual(int(np.sum(r48 == rate)), cnt)
        r44 = v20._make_ultra_band_target_fs(fs=44100)
        exp44 = {7350: 14, 8820: 1, 11025: 2, 14700: 1,
                 22050: 3, 29400: 2, 44100: 9}
        for rate, cnt in exp44.items():
            self.assertEqual(int(np.sum(r44 == rate)), cnt)
        # 2/3×fs 大区确实存在，且所有带都被准入规则覆盖。
        self.assertIn(32000, set(r48.tolist()))
        self.assertIn(29400, set(r44.tolist()))
        for rr, fs in ((r48, 48000), (r44, 44100)):
            for k in range(1, len(e) - 1):
                rate = int(rr[k - 1])
                if rate < fs:
                    self.assertLessEqual(float(e[k + 1]),
                                         0.24 * rate + 1e-6)

    def test_components_fp16_chain(self):
        fs = 48000
        n = 12000
        t = np.arange(n, dtype=np.float64) / fs
        rng = np.random.default_rng(20261228)
        common = (0.12 * np.sin(2 * np.pi * 440.0 * t + 0.1)
                  + 0.08 * np.sin(2 * np.pi * 7300.0 * t + 0.4)
                  + 0.04 * np.sin(2 * np.pi * 16000.0 * t)
                  + 0.02 * rng.standard_normal(n))
        x = np.stack([common, 0.7 * common + 0.02 * rng.standard_normal(n)],
                     axis=1).astype(np.float32)
        T = int(round(1.2 * n))
        seen = {}
        orig = v18._fft_cleanup_cpu_cached

        def rec(xc, lo, hi, fsu, cache, order=4):
            seen.setdefault("cleanup_in", set()).add(str(np.asarray(xc).dtype))
            out = orig(xc, lo, hi, fsu, cache, order=order)
            seen.setdefault("cleanup_out", set()).add(str(np.asarray(out[0]).dtype))
            return out

        v18._fft_cleanup_cpu_cached = rec
        st = {}
        try:
            hi, lo = vf.stretch_signal_v2_frac_components(
                x, fs, T, verbose=False, workers=2, profile="ultrafast",
                stats_out=st)
        finally:
            v18._fft_cleanup_cpu_cached = orig
        self.assertEqual(hi.dtype, np.float16)
        self.assertEqual(lo.dtype, np.float16)
        self.assertEqual(hi.shape, (T, 2))
        self.assertEqual(lo.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertEqual(seen.get("cleanup_in"), {"float16"})
        self.assertEqual(seen.get("cleanup_out"), {"float16"})
        self.assertGreater(st["bands_total"], 0)
        self.assertLessEqual(st["bands_total"], 32)
        self.assertGreater(st["bands_frac_insert"], 0)

    def test_process_wav_ultrafast_metadata_and_chain(self):
        fs = 48000
        n = 12000
        t = np.arange(n, dtype=np.float64) / fs
        rng = np.random.default_rng(7)
        L = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.1)
             + 0.06 * np.sin(2 * np.pi * 9000.0 * t + 0.3)
             + 0.02 * rng.standard_normal(n))
        R = 0.8 * L + 0.02 * np.sin(2 * np.pi * 330.0 * t)
        x = np.stack([L, R], axis=1)
        T = int(round(1.2 * n))
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "in.wav")
            out = os.path.join(td, "out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            info = vf.process_wav(inp, out, ratio=1.2, verbose=False,
                                  output_format="flac", profile="ultrafast")
            y, sr = sf.read(out, always_2d=True, dtype="float64")
            self.assertEqual(sr, fs)
            self.assertEqual(info["profile"], "ultrafast")
            self.assertEqual(info["core_admission_ratio"], 0.24)
            self.assertEqual(info["audio_dtype"], "float16_chain")
            self.assertEqual(info["input_decode_dtype"], "float16")
            self.assertEqual(info["interpolation_taps"], 16)
            self.assertEqual(info["phase_count"], 4)
            self.assertEqual(info["period_denom"], 4)
            self.assertEqual(info["coordinate_mode"], "q4_int_shift_mask")
            self.assertEqual(info["fade_mode"], "off")
            u = info["v2_frac_ultra"]
            self.assertEqual(u["bands"], "32_U32_low0.40_high0.45")
            self.assertEqual(u["admission_ratio"], 0.24)
            self.assertEqual(u["zones"], 7)
            self.assertEqual(u["extra_zone"], "2/3_fs")
            self.assertEqual(u["cleanup_order"], 4)
            self.assertEqual(u["audio_dtype"], "float16_chain")
            self.assertGreater(info["v2_frac_stats"]["bands_total"], 0)
            self.assertLessEqual(info["v2_frac_stats"]["bands_total"], 32)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())

    def test_ultrafast_chunked_stream_uses_fp16_spool(self):
        fs = 16000
        n = fs * 3
        t = np.arange(n, dtype=np.float64) / fs
        rng = np.random.default_rng(9)
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t) + 0.03 * rng.standard_normal(n)
        R = 0.15 * np.sin(2 * np.pi * 440.0 * t + 0.4) + 0.02 * rng.standard_normal(n)
        x = np.stack([L, R], axis=1)
        old = (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
               v18.V18_CHUNK_WORK_FRAMES)
        v18.V18_CHUNK_SECONDS = 1.0
        v18.V18_CHUNK_OVERLAP_SECONDS = 0.2
        v18.V18_CHUNK_WORK_FRAMES = 100_000_000
        try:
            with tempfile.TemporaryDirectory() as td:
                inp = os.path.join(td, "in.wav")
                out = os.path.join(td, "out.flac")
                sf.write(inp, x, fs, subtype="PCM_24")
                info = vf.process_wav(inp, out, ratio=1.2, verbose=False,
                                      output_format="flac",
                                      profile="ultrafast")
                y, sr = sf.read(out, always_2d=True, dtype="float64")
        finally:
            (v18.V18_CHUNK_SECONDS, v18.V18_CHUNK_OVERLAP_SECONDS,
             v18.V18_CHUNK_WORK_FRAMES) = old
        self.assertTrue(info.get("long_file_chunked"))
        self.assertGreaterEqual(int(info.get("chunk_count", 0)), 2)
        self.assertEqual(sr, fs)
        self.assertEqual(y.shape, (int(round(1.2 * n)), 2))
        self.assertTrue(np.isfinite(y).all())
        self.assertEqual(info["audio_dtype"], "float16_chain")
        self.assertEqual(info["spool_codec"], "zstd")

    def test_ultrafast_delete_path_fp16_chain(self):
        fs = 48000
        n = 12000
        t = np.arange(n, dtype=np.float64) / fs
        rng = np.random.default_rng(11)
        L = 0.15 * np.sin(2 * np.pi * 440.0 * t + 0.2) + 0.03 * rng.standard_normal(n)
        R = 0.12 * np.sin(2 * np.pi * 660.0 * t + 0.5) + 0.02 * rng.standard_normal(n)
        x = np.stack([L, R], axis=1)
        T = int(round(0.8 * n))
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "in.wav")
            out = os.path.join(td, "out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            info = vf.process_wav(inp, out, ratio=0.8, verbose=False,
                                  output_format="flac", profile="ultrafast")
            y, sr = sf.read(out, always_2d=True, dtype="float64")
        self.assertEqual(sr, fs)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        self.assertEqual(info["audio_dtype"], "float16_chain")
        self.assertGreater(info["v2_frac_stats"]["bands_frac_delete"], 0)
        self.assertEqual(info["v2_frac_stats"]["bands_frac_insert"], 0)


if __name__ == "__main__":
    unittest.main()
