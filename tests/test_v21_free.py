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
        # 事件触发只用精确时间误差的符号，不用当前周期/平均值当容差。
        self.assertEqual(pL["tolerance"], 0.0)
        self.assertEqual(pL["tolerance_rule"], "sign_of_exact_integer_time_error")
        self.assertEqual(pR["tolerance_rule"], "sign_of_exact_integer_time_error")
        self.assertFalse(np.array_equal(pL["anchors"], pR["anchors"]))
        self.assertEqual(len(pL["anchors"]), pL["counts"].size)
        self.assertEqual(len(pR["anchors"]), pR["counts"].size)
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
                                           v21_free.stretch_band_v21_free(x2[:, 0], T2)))
            self.assertTrue(np.array_equal(joint[:, 1],
                                           v21_free.stretch_band_v21_free(x2[:, 1], T2)))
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
        hi, lo = v21_free.stretch_signal_v21_free_components(
            x, fs, T, verbose=False, workers=2, profile="fast")
        self.assertEqual(hi.shape, (T, 2))
        self.assertEqual(lo.shape, (T, 2))
        self.assertTrue(np.isfinite(hi).all())
        self.assertTrue(np.isfinite(lo).all())
        self.assertIs(v19.stretch_band_v19_joint, orig)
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


if __name__ == "__main__":
    unittest.main()
