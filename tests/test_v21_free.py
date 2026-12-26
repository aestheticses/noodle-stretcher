"""V21-free：左右声道独立事件、整自然周期零缩放插入/删除、时间误差定位。"""
from __future__ import annotations

import os
import tempfile
import unittest

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v18, v19, v20, v21_free


class V21FreeTest(unittest.TestCase):
    def test_independent_channels_insert_exact_natural_periods(self):
        fs = 48000
        n = 24000
        t = np.arange(n) / fs
        # 两个声道的频率/相位不同：必须得到不同的 anchors/counts。
        L = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1) + 0.01 * np.sin(2 * np.pi * 1234 * t)
        R = 0.18 * np.sin(2 * np.pi * 587.3 * t + 0.7) + 0.01 * np.sin(2 * np.pi * 987 * t)
        T = int(round(1.2 * n))
        pL = v21_free.plan_events_v21_free(L, T)
        pR = v21_free.plan_events_v21_free(R, T)
        self.assertEqual(pL["kind"], "insert")
        self.assertEqual(pR["kind"], "insert")
        # 当前默认：时间误差超过当前自然周期的一半才触发（整数比较2*err>N*c）。
        self.assertEqual(pL["trigger_rule"], "half_period")
        self.assertEqual(pL["tolerance"], "period/2")
        self.assertEqual(pL["tolerance_rule"], "half_current_natural_period")
        self.assertEqual(pR["tolerance_rule"], "half_current_natural_period")
        # 旧零阈值规则仍可经开关切回，且确实使用另一套判据。
        old_rule = v21_free.V21_FREE_TRIGGER_RULE
        v21_free.V21_FREE_TRIGGER_RULE = "zero_sign"
        try:
            pz = v21_free.plan_events_v21_free(L, T)
        finally:
            v21_free.V21_FREE_TRIGGER_RULE = old_rule
        self.assertEqual(pz["trigger_rule"], "zero_sign")
        self.assertEqual(pz["tolerance"], 0.0)
        self.assertEqual(pz["tolerance_rule"], "sign_of_exact_integer_time_error")
        self.assertNotEqual(int(pz["counts"].sum()), 0)
        self.assertFalse(np.array_equal(pL["anchors"], pR["anchors"]))
        self.assertEqual(len(pL["anchors"]), pL["counts"].size)
        self.assertEqual(len(pR["anchors"]), pR["counts"].size)
        # 所有上升/下降过零点都是候选锚点；相邻候选方向相反。
        for p in (pL, pR):
            self.assertTrue(np.any(p["rising_anchor"]) and np.any(~p["rising_anchor"]))
            self.assertTrue(np.all(p["rising_anchor"][1:] != p["rising_anchor"][:-1]))
            # 真正被选中的事件也同时有正向(上升起)和反向(下降起)，且相邻事件可切换方向。
            ev = np.flatnonzero(p["counts"] > 0)
            dirs = p["rising_anchor"][ev]
            self.assertTrue(np.any(dirs) and np.any(~dirs))
            self.assertTrue(np.any(dirs[1:] != dirs[:-1]))
        # 单带核心绝不调用 v18 带限重采样（插入副本没有缩放，也没有末端整带微重采样）。
        orig = v18._v18_resample_bandlimited_cached
        def boom(*a, **k):
            raise AssertionError("v21_free band core must not resample")
        v18._v18_resample_bandlimited_cached = boom
        try:
            y = v21_free.stretch_band_v21_free(L, T)
            self.assertEqual(y.shape, (T,))
            self.assertTrue(np.isfinite(y).all())
            # 每个 inserted copy 与源自然周期逐样本相同，且位于按插入位移推得的位置。
            inserted_before = 0
            for i in range(len(pL["anchors"])):
                k = int(pL["counts"][i])
                if k <= 0:
                    continue
                a = int(pL["anchors"][i])
                c = int(pL["periods"][i])
                pos = a + inserted_before
                src = L[a:a + c]
                for _ in range(k):
                    self.assertTrue(np.array_equal(y[pos:pos + c], src))
                    pos += c
                inserted_before += k * c
            self.assertEqual(inserted_before, pL["inserted"])
            # 同一立体声输入按声道独立输出，等于各声道单独跑核心。
            x2 = np.stack([L, R], axis=1)[:6000]
            T2 = int(round(1.2 * len(x2)))
            joint = v21_free.stretch_band_v21_free_joint(x2, fs, T2, 300.0, 6000.0)
            self.assertTrue(np.array_equal(joint[:, 0],
                                           v21_free.stretch_band_v21_free(
                                               x2[:, 0], T2,
                                               dither_seed=v21_free.V21_FREE_DITHER_SEED)))
            self.assertTrue(np.array_equal(joint[:, 1],
                                           v21_free.stretch_band_v21_free(
                                               x2[:, 1], T2,
                                               dither_seed=v21_free.V21_FREE_DITHER_SEED + 1)))
        finally:
            v18._v18_resample_bandlimited_cached = orig

    def test_delete_skips_exact_cycles_without_resampling_neighbors(self):
        fs = 48000
        n = 24000
        t = np.arange(n) / fs
        x = 0.2 * np.sin(2 * np.pi * 440 * t + 0.1) + 0.01 * np.sin(2 * np.pi * 1234 * t)
        T = int(round(0.8 * n))
        p = v21_free.plan_events_v21_free(x, T)
        self.assertEqual(p["kind"], "delete")
        self.assertGreater(int(p["skip"].sum()), 0)
        skipped_s = p["anchors"][p["skip"]]
        skipped_e = p["ends"][p["skip"]]
        # 删除反向候选不能与已删正周期重叠：每个被删区间必须从前一个删除终点之后开始。
        self.assertTrue(np.all(skipped_s[1:] >= skipped_e[:-1]))
        orig = v18._v18_resample_bandlimited_cached
        def boom(*a, **k):
            raise AssertionError("delete path must not resample")
        v18._v18_resample_bandlimited_cached = boom
        try:
            y, st = v21_free.stretch_band_v21_free(x, T, return_stats=True)
        finally:
            v18._v18_resample_bandlimited_cached = orig
        # 手写预期：仅整周期原样跳过，末端只裁/补；不做任何重采样。
        parts = []
        src = 0
        for i in range(len(p["anchors"])):
            if bool(p["skip"][i]):
                z, e = int(p["anchors"][i]), int(p["ends"][i])
                if e <= src:
                    continue
                if z > src:
                    parts.append(x[src:z])
                src = e
        parts.append(x[src:])
        exp = np.concatenate(parts)
        if len(exp) > T:
            exp = exp[:T]
        elif len(exp) < T:
            exp = np.pad(exp, (0, T - len(exp)))
        self.assertTrue(np.array_equal(y, exp))
        self.assertEqual(y.shape, (T,))
        self.assertGreater(st["endpoint_trim"] + st["endpoint_pad"], 0)
        self.assertEqual(st["endpoint_trim"], 0)
        self.assertEqual(st["endpoint_pad"], T - p["natural_len"])
        self.assertLess(st["endpoint_pad"], np.max(p["periods"]))

    def test_monkeypatch_restored_and_process_smoke(self):
        fs = 48000
        n = 6000  # 0.125 s
        t = np.arange(n) / fs
        x = np.stack([0.2 * np.sin(2 * np.pi * 440 * t + 0.1),
                      0.18 * np.sin(2 * np.pi * 587.3 * t + 0.7)], axis=1)
        T = int(round(1.2 * n))
        orig = v19.stretch_band_v19_joint
        orig_std_targets = v20.V20_CORE_BAND_TARGET_FS
        orig_fast_targets = v20.V20_FAST_BAND_TARGET_FS
        self.assertAlmostEqual(v21_free.V21_FREE_CORE_ADMISSION_RATIO, 0.11)
        # 第55带（3419.8–3623.1Hz）由24k逐出，升到44.1k原生档。
        self.assertEqual(int(v21_free.V21_FREE_STD_TARGET_FS[54]), 48000)
        hi, lo = v21_free.stretch_signal_v21_free_components(
            x, fs, T, verbose=False, workers=2, profile="fast")
        self.assertEqual(hi.shape, (T, 2))
        self.assertEqual(lo.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all())
        self.assertTrue(np.isfinite(lo).all())
        self.assertIs(v19.stretch_band_v19_joint, orig)
        self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std_targets)
        self.assertIs(v20.V20_FAST_BAND_TARGET_FS, orig_fast_targets)
        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "v21free_in.wav")
            out = os.path.join(td, "v21free_out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            info = v21_free.process_wav(inp, out, ratio=1.2, pitch_semitones=0.0,
                                        verbose=False, output_format="flac",
                                        profile="fast")
            y, sr = sf.read(out, dtype="float64", always_2d=True)
            self.assertEqual(sr, fs)
            self.assertEqual(y.shape, (T, 2))
            self.assertTrue(np.isfinite(y).all())
            self.assertGreater(float(np.sqrt(np.mean(y * y))), 0.01)
            self.assertEqual(info.get("device"), "cpu_v21_free_perchannel_no_scale")
            self.assertFalse(info.get("stereo_linked"))
            self.assertFalse(info.get("inserted_cycle_scaled"))
            self.assertIs(v19.stretch_band_v19_joint, orig)
            self.assertIs(v20.V20_CORE_BAND_TARGET_FS, orig_std_targets)
            self.assertEqual(info.get("core_admission_ratio"), 0.11)
            self.assertEqual(info.get("trigger_rule"), "half_period")
            self.assertEqual(info.get("anchor_mode"),
                             "all_rising_and_falling_zero_crossings")
            self.assertEqual(info.get("dither_mode"), "uniform")
            self.assertEqual(info.get("dither_seed"), 20261227)
            self.assertEqual(info.get("dither_amplitude_frames"), 0.1)

    def test_dither_deterministic_per_seed_and_can_disable(self):
        fs = 48000
        n = 24000
        t = np.arange(n) / fs
        x = 0.2 * np.sin(2 * np.pi * 440.0 * t + 0.1) + 0.01 * np.sin(2 * np.pi * 1234 * t)
        T = int(round(1.2 * n))
        p1 = v21_free.plan_events_v21_free(x, T, dither_seed=12345)
        p2 = v21_free.plan_events_v21_free(x, T, dither_seed=12345)
        p3 = v21_free.plan_events_v21_free(x, T, dither_seed=12346)
        self.assertTrue(np.array_equal(p1["counts"], p2["counts"]))
        self.assertTrue(np.array_equal(p1["dither_frames"], p2["dither_frames"]))
        self.assertFalse(np.array_equal(p1["dither_frames"], p3["dither_frames"]))
        self.assertEqual(len(p1["dither_frames"]), len(p1["anchors"]))
        self.assertTrue(np.all(p1["dither_frames"] > -1.0))
        self.assertTrue(np.all(p1["dither_frames"] < 1.0))
        self.assertLessEqual(np.max(np.abs(p1["dither_frames"])), 0.1)
        self.assertFalse(np.array_equal(p1["counts"], p3["counts"]))
        old_mode = v21_free.V21_FREE_DITHER_MODE
        v21_free.V21_FREE_DITHER_MODE = "off"
        try:
            p0 = v21_free.plan_events_v21_free(x, T)
        finally:
            v21_free.V21_FREE_DITHER_MODE = old_mode
        self.assertTrue(np.all(p0["dither_frames"] == 0.0))
        self.assertFalse(np.array_equal(p1["counts"], p0["counts"]))

    def test_long_silent_plateau_uses_raw_zero_fallback(self):
        """长静音平台不得被当成跨静音的巨大自然周期复制/删除。"""
        fs = 48000
        n = 48000
        t = np.arange(n) / fs
        tone = 0.2 * np.sin(2 * np.pi * 440 * t)
        x = np.zeros(n)
        x[:14400] = tone[:14400]
        x[33600:] = tone[33600:]
        quiet_gap = (14400, 33600)
        for ratio in (1.2, 0.8):
            T = int(round(ratio * n))
            p = v21_free.plan_events_v21_free(x, T)
            self.assertEqual(p["silence_gap_count"], 1)
            self.assertGreaterEqual(p["silence_gap_min_samples"], 4)
            self.assertGreaterEqual(p["gap_starts"][0], quiet_gap[0])
            self.assertLessEqual(p["gap_ends"][0], quiet_gap[1] + 1)
            # 静音前后两个活动岛各自成周期，没有一个周期跨过0.4 s静音平台。
            self.assertLess(int(p["periods"].max()), 2 * p["typical_period"])
            y, st = v21_free.stretch_band_v21_free(x, T, return_stats=True)
            self.assertEqual(y.shape, (T,))
            self.assertTrue(np.isfinite(y).all())
            self.assertEqual(st["silence_gap_count"], 1)
            if ratio > 1:
                # 静音平台只补零：有零插入预算，周期插入数不因静音而爆增。
                self.assertGreater(int(p["raw_zero_inserted"]), 0)
                self.assertGreater(int(p["gap_zero_insert"][0]), 0)
                self.assertLess(int(p["counts"].max()), 3)
                # 找到平台；输出中补零段必须确实是零。
                zlen = int(p["gap_zero_insert"][0])
                # 平台开始前可能已有周期副本；从输出中定位一段连续 >=zlen 的零。
                zero = np.abs(y) == 0.0
                runs = np.flatnonzero(np.diff(np.r_[False, zero, False].astype(np.int8)))
                run_starts, run_ends = runs[0::2], runs[1::2]
                self.assertTrue(np.any(run_ends - run_starts >= zlen))
            else:
                # 压缩时只删平台内部静音样本；所有有声样本原样、按序保留。
                self.assertGreater(int(p["raw_deleted"]), 0)
                d0 = int(p["gap_delete_start"][0])
                dlen = int(p["gap_delete_len"][0])
                self.assertGreater(d0, p["gap_starts"][0])
                self.assertLessEqual(d0 + dlen, p["gap_ends"][0])
                self.assertTrue(np.all(np.abs(x[d0:d0 + dlen]) <=
                                       np.max(np.abs(x)) * v21_free.V21_FREE_SILENCE_REL))


if __name__ == "__main__":
    unittest.main()
