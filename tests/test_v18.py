# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""V18 单线程参考实现的轻量单测。"""
from __future__ import annotations

import math
import unittest

import numpy as np

from noodle_stretcher.core import v18


class V18SmokeTest(unittest.TestCase):
    def test_event_lengths_cumulative_rounding(self):
        ds = v18.event_lengths(1226, 441.0)
        self.assertEqual(ds.tolist(), [441, 441, 344])
        self.assertEqual(int(ds.sum()), 1226)

    def test_zero_crossing_directions(self):
        n = np.arange(4410)
        x = np.sin(2 * np.pi * n / 441.0)
        idx, up = v18.zero_crossings(x)
        self.assertGreater(len(idx), 5)
        self.assertTrue(bool(up[1]))
        self.assertFalse(bool(up[0]))
        self.assertEqual(int(idx[1] - idx[0]), 221)
        self.assertEqual(int(idx[2] - idx[1]), 220)

    def test_pure_tone_length_and_frequency(self):
        fs = 44100
        n = 44100
        x = np.sin(2 * np.pi * 100.0 * np.arange(n) / fs)
        for lam in (1.2, 0.9, 0.9721905305):
            target = v18._round_half_up(n * lam)
            y = v18.stretch_band_v18(x, fs, target, 80.0, 125.0)
            self.assertEqual(y.size, target)
            self.assertTrue(np.isfinite(y).all())
            spec = np.abs(np.fft.rfft(y * np.hanning(y.size)))
            freqs = np.fft.rfftfreq(y.size, 1.0 / fs)
            dom = freqs[1 + int(np.argmax(spec[1:]))]
            self.assertAlmostEqual(dom, 100.0, delta=0.5)

    def test_stereo_relative_phase_preserved_for_tones(self):
        fs = 44100
        n = 44100
        lam = 0.9721905305
        target = v18._round_half_up(n * lam)
        for phi in (0.0, math.pi / 4.0, math.pi / 2.0, math.pi):
            t = np.arange(n) / fs
            l = np.sin(2 * np.pi * 100.0 * t)
            r = np.sin(2 * np.pi * 100.0 * t + phi)
            yl = v18.stretch_band_v18(l, fs, target, 80.0, 125.0)
            yr = v18.stretch_band_v18(r, fs, target, 80.0, 125.0)
            a, b = target // 4, target * 3 // 4
            tt = np.arange(a, b) / fs
            C = np.cos(2 * np.pi * 100.0 * tt)
            S = np.sin(2 * np.pi * 100.0 * tt)
            mat = np.array([[C @ C, C @ S], [C @ S, S @ S]])
            cl = np.linalg.solve(mat, [C @ yl[a:b], S @ yl[a:b]])
            cr = np.linalg.solve(mat, [C @ yr[a:b], S @ yr[a:b]])
            pl = math.atan2(-cl[1], cl[0])
            pr = math.atan2(-cr[1], cr[0])
            err = (pr - pl - phi + math.pi) % (2 * math.pi) - math.pi
            self.assertLess(abs(err), 2e-3)

    def test_silence_fallback_length(self):
        fs = 44100
        x = np.zeros(8820, dtype=np.float64)
        target = 9000
        y = v18.stretch_band_v18(x, fs, target, 100.0, 200.0)
        self.assertEqual(y.size, target)
        self.assertTrue(np.all(y == 0.0))

    def test_near_zero_float_residue_counts_as_silence(self):
        # FFT 带滤波在数字静音尾部会留下 ~1e-15 的浮点残留；必须按同一相对
        # 阈值当作静音兜底，否则连续事件会抓到同一个旧零点而重叠。
        x = np.sin(2 * np.pi * 0.01 * np.arange(2000))
        tail = np.concatenate((x, np.full(300, 1e-15)))
        self.assertTrue(v18._window_all_zero(tail, 2100.0, 2120.0))

    def test_new_window_rules_cover_extreme_ratios(self):
        fs = 44100
        n = 44100
        t = np.arange(n) / fs
        x = (np.sin(2 * np.pi * 440.0 * t)
             + 0.2 * np.sin(2 * np.pi * 660.0 * t + 0.3))
        for lam in (0.3, 0.5, 0.68, 0.7, 0.9721905305, 1.03, 1.2, 1.42, 1.43, 3.0):
            target = v18._round_half_up(n * lam)
            y = v18.stretch_band_v18(x, fs, target, 300.0, 900.0)
            self.assertEqual(y.size, target)
            self.assertTrue(np.isfinite(y).all())

    def test_large_stretch_uses_multi_copy_not_group_window(self):
        fs = 44100
        n = 44100
        t = np.arange(n) / fs
        x = np.sin(2 * np.pi * 440.0 * t)
        target = 3 * n
        p = v18.plan_band_v18_fast(x, fs, target, 300.0, 900.0)
        self.assertFalse(np.any(p["kind"] == v18.K_INS_GROUP))
        self.assertTrue(np.any(p["kind"] == v18.K_INS_MULTI))
        y = v18.stretch_band_v18(x, fs, target, 300.0, 900.0)
        self.assertEqual(y.size, target)

    def test_deep_shrink_clusters_deletions(self):
        fs = 44100
        n = 44100
        t = np.arange(n) / fs
        x = np.sin(2 * np.pi * 100.0 * t) + 0.1 * np.sin(2 * np.pi * 117.0 * t + 0.4)
        target = v18._round_half_up(n * 0.3)
        y = v18.stretch_band_v18(x, fs, target, 80.0, 140.0)
        self.assertEqual(y.size, target)
        self.assertTrue(np.isfinite(y).all())

    def test_vectorized_lobe_extrema_matches_bruteforce(self):
        rng = np.random.default_rng(3)
        x = np.cumsum(rng.standard_normal(3000))
        x -= np.linspace(x[0], x[-1], x.size)
        cz, up = v18.zero_crossings(x)
        pos = v18._lobe_extrema_positions(x, cz, up)
        self.assertEqual(pos.size, cz.size - 1)
        for r in range(cz.size - 1):
            seg = x[int(cz[r]):int(cz[r + 1])]
            expect = int(cz[r]) + (int(np.argmax(seg)) if bool(up[r]) else int(np.argmin(seg)))
            self.assertEqual(int(pos[r]), expect)


if __name__ == "__main__":
    unittest.main()
