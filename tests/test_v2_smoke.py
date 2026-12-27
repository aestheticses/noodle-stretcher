"""V2 跑通烟测（不是全面回归/听感/性能）。

覆盖：每带左声道 plan 被右声道共享（R=-L 时 outR==-outL）、右声道不闭合走
F=round(p/4) 互补升余弦同窗淡化且总帧数不变、多份连续插入、删除、共同 quiet
mask、左全静音右有声时的 V1 逐声道 fallback、阈值可参数化、V20 管线/保存
入口、以及默认 V1 调用路径不经过 V2 且结果前后一致。
"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v19, v20, v2


def _quiet(x):
    scale = float(np.max(np.abs(x)))
    if scale <= 0.0:
        return np.ones(x.size, dtype=bool)
    return np.abs(x) <= scale * v1.V1_SILENCE_REL


class V2SmokeTest(unittest.TestCase):
    def setUp(self):
        v2.reset_stats()

    # ---- 插入：右声道不闭合 -> 淡化；R=-L -> 完全共享左计划 ----
    def test_insert_right_nonclosing_fades_and_shared_plan(self):
        # 本用例专门测 V2 的右声道不闭合淡化路径；默认 dither 已关闭，这里
        # 显式启用旧的 uniform 抖动，使触发锚点错开右声道的闭合相位。
        old_mode, old_amp = v1.V1_DITHER_MODE, v1.V1_DITHER_AMPLITUDE
        self.addCleanup(setattr, v1, "V1_DITHER_MODE", old_mode)
        self.addCleanup(setattr, v1, "V1_DITHER_AMPLITUDE", old_amp)
        v1.V1_DITHER_MODE = "uniform"
        v1.V1_DITHER_AMPLITUDE = 0.1
        fs = 8000
        n = 8000
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 500.0 * t + 0.1)
        # 500 Hz 整数周期(16 样点)之外再叠 375 Hz：对 p=16 不闭合。
        R = (0.15 * np.sin(2 * np.pi * 500.0 * t + 0.5)
             + 0.08 * np.sin(2 * np.pi * 375.0 * t + 0.2))
        T = int(round(1.25 * n))
        q = _quiet(L) & _quiet(R)
        plan = v1.plan_events_v1(L, T, quiet_mask=q)
        self.assertEqual(plan["kind"], "insert")
        self.assertGreater(int(plan["counts"].sum()), 0)

        y = v2.stretch_band_v2_joint(np.stack([L, R], axis=1), fs, T, 300, 700)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        st = v2.get_stats()
        self.assertEqual(st["plan_insert_bands"], 1)
        self.assertEqual(st["inserted_cycles"], int(plan["inserted"]))
        self.assertGreater(st["seams_checked"], 0)
        self.assertGreater(st["seams_faded"], 0)
        self.assertGreater(st["right_seam_failures"], 0)
        # 右声道不是自己的过零计划：右=-左 时同一窗同一权重 -> outR == -outL。
        v2.reset_stats()
        ym = v2.stretch_band_v2_joint(np.stack([L, -L], axis=1), fs, T, 300, 700)
        self.assertEqual(ym.shape, (T, 2))
        self.assertTrue(np.array_equal(ym[:, 1], -ym[:, 0]))
        # 阈值可参数化：极大阈值下所有接缝都闭合 -> 不做任何淡化。
        v2.reset_stats()
        yd = v2.stretch_band_v2_joint(
            np.stack([L, R], axis=1), fs, T, 300, 700,
            value_threshold=1e9, slope_threshold=1e9)
        self.assertEqual(yd.shape, (T, 2))
        self.assertTrue(np.isfinite(yd).all())
        st = v2.get_stats()
        self.assertEqual(st["seams_faded"], 0)
        self.assertEqual(st["seams_direct"], st["seams_checked"])

    # ---- 多份连续插入（每个副本接缝都检查）----
    def test_multicopy_insert_all_seams_processed(self):
        fs = 8000
        n = 8000
        k = n // 2
        t = np.arange(n) / fs
        L = np.empty(n)
        L[:k] = 0.2 * np.sin(2 * np.pi * 100.0 * t[:k] + 0.1)
        L[k:] = 0.2 * np.sin(2 * np.pi * 1000.0 * (t[k:] - t[k]) + 0.2)
        R = (0.15 * np.sin(2 * np.pi * 100.0 * t + 0.5)
             + 0.05 * np.sin(2 * np.pi * 333.0 * t + 0.1))
        T = int(round(1.5 * n))
        plan = v1.plan_events_v1(L, T)
        self.assertEqual(plan["kind"], "insert")
        self.assertGreater(int(plan["counts"].max()), 1)  # 确有 counts>1 的多份复制
        y = v2.stretch_band_v2_joint(np.stack([L, R], axis=1), fs, T, 50, 2000)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        st = v2.get_stats()
        self.assertEqual(st["inserted_cycles"], int(plan["inserted"]))
        self.assertGreater(st["seams_checked"], int(np.count_nonzero(plan["counts"])))
        self.assertGreater(st["seams_faded"], 0)
        self.assertGreater(st["fade_frames_total"], 0)

    # ---- 删除 ----
    def test_delete_path(self):
        fs = 8000
        n = 8000
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 500.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 500.0 * t + 0.4)
             + 0.08 * np.sin(2 * np.pi * 375.0 * t + 0.2))
        T = int(round(0.8 * n))
        plan = v1.plan_events_v1(L, T)
        self.assertEqual(plan["kind"], "delete")
        self.assertGreater(int(plan["skip"].sum()), 0)
        y = v2.stretch_band_v2_joint(np.stack([L, R], axis=1), fs, T, 300, 700)
        self.assertEqual(y.shape, (T, 2))
        self.assertTrue(np.isfinite(y).all())
        st = v2.get_stats()
        self.assertEqual(st["plan_delete_bands"], 1)
        self.assertEqual(st["deleted_cycles"], int(plan["removed"]))
        self.assertGreater(st["seams_checked"], 0)
        self.assertGreater(st["seams_faded"], 0)

    # ---- 共同 quiet mask / 单边静音回退 ----
    def test_quiet_mask_intersection_and_left_silent_fallback(self):
        fs = 8000
        n = 8000
        t = np.arange(n) / fs
        tone = 0.2 * np.sin(2 * np.pi * 500.0 * t)

        # L 中段静音、R 一直有声：共同 quiet 不产生 gap（否则会把 R 剪坏）。
        L = tone.copy()
        R = tone.copy()
        L[2000:6000] = 0.0
        q = _quiet(L) & _quiet(R)
        self.assertEqual(int(v1.plan_events_v1(L, int(round(1.2 * n)))
                               ["silence_gap_count"]), 1)
        p_shared = v1.plan_events_v1(L, int(round(1.2 * n)), quiet_mask=q)
        self.assertEqual(int(p_shared["silence_gap_count"]), 0)
        y = v2.stretch_band_v2_joint(
            np.stack([L, R], axis=1), fs, int(round(1.2 * n)), 300, 700)
        self.assertEqual(y.shape, (int(round(1.2 * n)), 2))
        self.assertTrue(np.isfinite(y).all())
        self.assertEqual(v2.get_stats()["zero_insert_frames"], 0)

        # 左右都静音的公共区间才走 gap 补零（ratio>1）/删零（ratio<1）。
        R2 = tone.copy()
        R2[2500:6000] = 0.0
        q2 = _quiet(L) & _quiet(R2)
        for ratio in (1.2, 0.8):
            T = int(round(ratio * n))
            p = v1.plan_events_v1(L, T, quiet_mask=q2)
            self.assertGreaterEqual(int(p["silence_gap_count"]), 1)
            v2.reset_stats()
            yg = v2.stretch_band_v2_joint(
                np.stack([L, R2], axis=1), fs, T, 300, 700)
            self.assertEqual(yg.shape, (T, 2))
            self.assertTrue(np.isfinite(yg).all())
            st = v2.get_stats()
            if ratio > 1:
                self.assertGreater(st["zero_insert_frames"], 0)
            else:
                self.assertGreater(st["zero_deleted_frames"], 0)

        # 左声道整段数字 0、右声道有声：回退 V1 逐声道并记录未锁定。
        v2.reset_stats()
        ym = v2.stretch_band_v2_joint(
            np.stack([np.zeros(n), tone], axis=1), fs, int(round(1.2 * n)),
            300, 700)
        self.assertEqual(ym.shape, (int(round(1.2 * n)), 2))
        self.assertTrue(np.isfinite(ym).all())
        self.assertTrue(np.all(ym[:, 0] == 0.0))
        self.assertEqual(v2.get_stats()["bands_silence_all_fallback"], 1)
        expect_r = v1.stretch_band_v1(
            tone, int(round(1.2 * n)), dither_seed=v1.V1_DITHER_SEED + 1)
        self.assertTrue(np.array_equal(ym[:, 1], expect_r))

        # 单声道入口仍与 V1 单声道一致。
        ms = v2.stretch_band_v2_joint(tone, fs, int(round(1.2 * n)), 300, 700)
        self.assertEqual(ms.shape, (int(round(1.2 * n)), 1))
        self.assertTrue(np.array_equal(
            ms[:, 0], v1.stretch_band_v1(
                tone, int(round(1.2 * n)), dither_seed=v1.V1_DITHER_SEED)))

    # ---- V20 管线 + process_wav + 默认 V1 不受影响 ----
    def test_components_process_wav_and_v1_default_untouched(self):
        fs = 48000
        n = 4800  # 0.1 s
        t = np.arange(n) / fs
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1)
        R = (0.15 * np.sin(2 * np.pi * 440.0 * t + 0.6)
             + 0.05 * np.sin(2 * np.pi * 330.0 * t))
        x = np.stack([L, R], axis=1).astype(np.float64)
        T = int(round(1.2 * n))
        orig_joint = v19.stretch_band_v19_joint
        orig_std = v20.V20_CORE_BAND_TARGET_FS
        orig_fast = v20.V20_FAST_BAND_TARGET_FS

        st = {}
        hi, lo = v2.stretch_signal_v2_components(
            x, fs, T, verbose=False, workers=2, profile="fast", stats_out=st)
        self.assertEqual(hi.shape, (T, 2))
        self.assertEqual(lo.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all() and np.isfinite(lo).all())
        self.assertGreater(st["bands_total"], 0)
        self.assertGreater(st["bands_planned"], 0)
        self.assertIs(v19.stretch_band_v19_joint, orig_joint)
        self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
        self.assertIs(v20.V20_FAST_BAND_TARGET_FS, orig_fast)

        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "v2_in.wav")
            out = os.path.join(td, "v2_out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            # 先跑一次默认 V1，再跑 V2，再跑一次 V1：V1 不应被 V2 污染。
            calls = {"n": 0}
            real_v2_joint = v2.stretch_band_v2_joint

            def counting_v2_joint(*a, **k):
                calls["n"] += 1
                return real_v2_joint(*a, **k)

            out_v1a = os.path.join(td, "v1a.flac")
            out_v1b = os.path.join(td, "v1b.flac")
            v2.stretch_band_v2_joint = counting_v2_joint
            try:
                i1 = v1.process_wav(inp, out_v1a, ratio=1.2, verbose=False,
                                    output_format="flac")
                self.assertEqual(calls["n"], 0)
                # 默认 profile=meticulous 的 V2 整文件路径也跑通。
                info = v2.process_wav(inp, out, ratio=1.2, verbose=False,
                                      output_format="flac")
                self.assertGreater(calls["n"], 0)
                i1b = v1.process_wav(inp, out_v1b, ratio=1.2, verbose=False,
                                     output_format="flac")
            finally:
                v2.stretch_band_v2_joint = real_v2_joint
            y, sr = sf.read(out, dtype="float64", always_2d=True)
            self.assertEqual(sr, fs)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
            self.assertEqual(info["version"], "V2")
            self.assertEqual(info["algorithm_label"], "V2")
            self.assertEqual(info["device"], "cpu_v2")
            self.assertTrue(info["stereo_linked"])
            self.assertEqual(info["profile"], "meticulous")
            self.assertEqual(info["frames"], T)
            self.assertEqual(info["quiet_mask_mode"], "quietL_and_quietR")
            self.assertIn("v2_stats", info)
            self.assertGreater(info["v2_stats"]["bands_total"], 0)
            # V1 默认路径：不调用 V2，且两次输出逐样本相同，info 仍为 V1。
            self.assertEqual(i1["version"], "V1")
            self.assertEqual(i1b["version"], "V1")
            self.assertFalse(i1["stereo_linked"])
            y1a, _ = sf.read(out_v1a, dtype="float64", always_2d=True)
            y1b, _ = sf.read(out_v1b, dtype="float64", always_2d=True)
            # FP32 实验：shared_zone_acc 的 float32 加法顺序导致重复运行出现
            # 若干 PCM24 LSB 的差异（观测 max 2.38e-7 = 2 LSB）；不是算法/路由变化。
            self.assertLessEqual(float(np.max(np.abs(y1a - y1b))), 1e-6)
            self.assertTrue(np.allclose(y1a, y1b, rtol=1e-5, atol=3e-6))
            self.assertIs(v19.stretch_band_v19_joint, orig_joint)
            self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std)
            self.assertIs(v20.V20_FAST_BAND_TARGET_FS, orig_fast)

    def test_fade_weights_complementary_raised_cosine(self):
        w_in, w_out = v2._fade_weights(9)
        self.assertEqual(float(w_in[0]), 0.0)
        self.assertAlmostEqual(float(w_in[-1]), 1.0)
        self.assertTrue(np.all(np.diff(w_in) >= 0.0))
        self.assertTrue(np.allclose(w_in + w_out, 1.0))


if __name__ == "__main__":
    unittest.main()
