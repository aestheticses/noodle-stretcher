"""V21 第二阶段：低响度剪口外层分段 + V19 tile spool 的单元/端到端回归。"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import long_cuts, v18, v21, v21_tiled


def _tone_stereo(fs, n):
    t = np.arange(n, dtype=np.float64) / fs
    return np.stack([
        0.2 * np.sin(2 * np.pi * 440.0 * t) + 0.02 * np.sin(2 * np.pi * 12100.0 * t),
        0.2 * np.sin(2 * np.pi * 440.0 * t + 0.4) + 0.02 * np.sin(2 * np.pi * 12700.0 * t + 0.2),
    ], axis=1)


class V21TiledTest(unittest.TestCase):
    def test_stream_resample_poly_matches_v18(self):
        rng = np.random.default_rng(123)
        for n, target in ((1000, 1200), (1000, 1001), (1000, 999), (4096, 4931)):
            x = rng.standard_normal((n, 2)) * 0.1
            ref = v18._v18_resample_bandlimited_cached(x, target)
            par = v21_tiled._polyphase_params(n, target)
            self.assertIsNotNone(par, (n, target))
            got = np.empty((target, 2), dtype=np.float64)
            for n0 in range(0, target, 137):
                nb = min(137, target - n0)
                got[n0:n0 + nb] = v21_tiled._polyphase_block(x, 0, n0, nb, par)
            self.assertEqual(ref.shape, got.shape)
            self.assertLess(float(np.max(np.abs(ref - got))), 1e-12,
                            (n, target))

    def test_tiled_core_matches_stage1_reference(self):
        fs = 48000
        n = 12000  # 0.25 s：快速但覆盖全部87/44带与多个tile
        rng = np.random.default_rng(11)
        x = _tone_stereo(fs, n) + 0.015 * rng.standard_normal((n, 2))
        target = int(round(1.2 * n))
        for profile in ("fast", "meticulous"):
            ref_hi, ref_lo = v21.stretch_signal_v21_components(
                x, fs, target, verbose=False, workers=2, profile=profile)
            st = {}
            hi, lo = v21_tiled.stretch_signal_v21_tiled_components(
                x, fs, target, verbose=False, workers=2, profile=profile,
                tile_seconds=0.02, full_cleanup_max_rate=16000, stats_out=st)
            self.assertEqual(hi.shape, ref_hi.shape)
            self.assertEqual(lo.shape, ref_lo.shape)
            self.assertTrue(np.isfinite(hi).all())
            self.assertTrue(np.isfinite(lo).all())
            # 低频支路走相同线性插值，应逐样本相同。
            self.assertTrue(np.array_equal(lo, ref_lo), profile)
            d = hi - ref_hi
            rel = float(np.sqrt(np.mean(d * d)) /
                        max(1e-30, float(np.sqrt(np.mean(ref_hi * ref_hi)))))
            self.assertLess(rel, 1e-5, (profile, rel))
            self.assertLess(float(np.max(np.abs(d))), 1e-5, profile)
            self.assertGreater(st.get("render_chunks", 0), 1, profile)
            self.assertGreater(st.get("cleanup_stateful_bands", 0), 0, profile)
            self.assertGreater(st.get("cleanup_full_bands", 0), 0, profile)
            self.assertEqual(st.get("workers"), 2)
            self.assertAlmostEqual(st.get("tile_seconds"), 0.02)

    def test_outer_low_loudness_cuts_inherited_end_to_end(self):
        fs = 48000
        dur = 1.6
        n = int(round(fs * dur))
        x = _tone_stereo(fs, n)
        # 两个低音量缺口，配合缩短的剪口参数强制产生真实剪口。
        env = np.ones(n)
        for a, b in ((0.48, 0.56), (1.10, 1.18)):
            i0, i1 = int(a * fs), int(b * fs)
            ramp = min(200, (i1 - i0) // 4)
            env[i0:i1] = 0.03
            env[i0:i0 + ramp] = np.linspace(1.0, 0.03, ramp)
            env[i1 - ramp:i1] = np.linspace(0.03, 1.0, ramp)
        x *= env[:, None]
        params = dict(interval_s=0.5, search_s=0.2, hop_s=0.01,
                      coarse_window_s=0.04, fine_window_s=0.01,
                      coarse_threshold_db=-18.0, fine_threshold_db=-30.0,
                      head_guard_s=0.05, tail_guard_s=0.1,
                      min_spacing_s=0.2, xfade_ms=20.0)
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "cut_in.wav")
            out = os.path.join(td, "cut_out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            cp = long_cuts.plan_long_cuts(inp, **params)
            expected = [int(c["zero_cross_sample"]) for c in cp["cuts"]
                        if c.get("zero_cross_ok")]
            self.assertGreaterEqual(len(expected), 1)
            info = v21_tiled.process_wav(
                inp, out, ratio=1.2, pitch_semitones=0.0, verbose=False,
                output_format="flac", profile="fast", workers=2,
                tile_seconds=0.05, full_cleanup_max_rate=16000,
                outer_cut_params=params)
            self.assertEqual(info["outer_cuts"], expected)
            self.assertEqual(info["outer_segment_count"], len(expected) + 1)
            self.assertEqual(info["outer_cut_plan"]["params"]["interval_s"], 0.5)
            self.assertTrue(info["merge_method"].startswith("equal_power_sin_cos"))
            self.assertEqual(info["tile_stats"].get("workers"), 2)
            self.assertAlmostEqual(info["tile_stats"].get("tile_seconds"), 0.05)
            self.assertGreater(info["tile_stats"].get("render_chunks", 0), 1)
            y, sr = sf.read(out, dtype="float64", always_2d=True)
            self.assertEqual(sr, fs)
            self.assertEqual(y.shape, (int(round(1.2 * n)), 2))
            self.assertTrue(np.isfinite(y).all())
            self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
            self.assertGreater(max(info["overlap_output_frames"]), 0)
            # 外层输入段按剪口两侧各扩半窗；相邻输出区间确实重叠。
            for i in range(len(expected)):
                c = expected[i]
                self.assertLess(info["segments"][i]["input_end"], c + 1000)
                self.assertGreater(info["segments"][i]["input_end"], c)
                self.assertGreater(info["segments"][i + 1]["out_start"],
                                   info["segments"][i]["out_start"])
                self.assertLess(info["segments"][i + 1]["out_start"],
                                info["segments"][i]["out_end"])


if __name__ == "__main__":
    unittest.main()
