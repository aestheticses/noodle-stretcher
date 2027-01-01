"""V19 过渡带宽度随拉伸倍率联动的单元测试。"""
from __future__ import annotations

import math
import unittest
from unittest import mock

import numpy as np

from noodle_stretcher.core import v19


class V19TransitionRatioTest(unittest.TestCase):
    def test_compression_and_unity_keep_base(self):
        self.assertEqual(v19._v19_transition_ratio(0.5), 0.02)
        self.assertEqual(v19._v19_transition_ratio(0.8), 0.02)
        self.assertEqual(v19._v19_transition_ratio(1.0), 0.02)

    def test_stretch_curve_endpoints(self):
        base = v19.V19_TRANSITION_WIDTH_RATIO
        at2 = v19.V19_TRANSITION_WIDTH_RATIO_AT_2
        self.assertAlmostEqual(v19._v19_transition_ratio(1.038), 0.02025, places=5)
        self.assertAlmostEqual(v19._v19_transition_ratio(1.1), 0.02172, places=5)
        self.assertAlmostEqual(v19._v19_transition_ratio(1.25), 0.03, places=9)
        self.assertAlmostEqual(v19._v19_transition_ratio(1.5), 0.05160, places=5)
        self.assertAlmostEqual(v19._v19_transition_ratio(2.0), at2, places=9)
        self.assertAlmostEqual(v19._v19_transition_ratio(4.0), 0.08430, places=4)
        self.assertAlmostEqual(v19._v19_transition_ratio(1.25),
                               v19.V19_TRANSITION_WIDTH_RATIO_AT_1_25, places=12)
        self.assertLess(v19._v19_transition_ratio(1.25), at2)
        self.assertGreater(v19._v19_transition_ratio(1.1), base)

    def test_widths_default_matches_unity_and_grows_with_stretch(self):
        edges = [0.0, 100.0, 300.0, 700.0, 1500.0, 3100.0, 7000.0]
        df = 2.7
        legacy = v19._v19_transition_widths(edges, df)
        at_unity = v19._v19_transition_widths(edges, df, ratio=1.0)
        at_compress = v19._v19_transition_widths(edges, df, ratio=0.7)
        at_stretch = v19._v19_transition_widths(edges, df, ratio=2.0)
        self.assertEqual(legacy, at_unity)
        self.assertEqual(at_compress, at_unity)
        for old, new in zip(at_unity[1:-1], at_stretch[1:-1]):
            self.assertGreaterEqual(new, old)
            self.assertTrue(math.isfinite(new))
            self.assertGreaterEqual(new, 4.0 * df)
        self.assertGreater(at_stretch[2], at_unity[2])

    def test_stretch_curve_monotonic_and_endpoint_slopes(self):
        ratios = sorted({1.0, 1.01, 1.038, 1.1, 1.25, 1.5, 1.75, 1.999, 2.0, 2.001, 4.0})
        values = [v19._v19_transition_ratio(r) for r in ratios]
        for left, right in zip(values, values[1:]):
            self.assertGreaterEqual(right, left)
        h = 1e-6
        slope_at_1 = (v19._v19_transition_ratio(1.0 + h) - v19._v19_transition_ratio(1.0)) / h
        slope_at_2 = (v19._v19_transition_ratio(2.0) - v19._v19_transition_ratio(2.0 - h)) / h
        self.assertLess(abs(slope_at_1), 1e-4)
        self.assertGreater(slope_at_2, 1e-3)

    def test_sequential_and_parallel_core_pass_actual_target_ratio(self):
        rng = np.random.default_rng(7)
        data = rng.standard_normal((4096, 2)).astype(np.float32) * 0.05
        captured = []
        original = v19._v19_transition_widths

        def wrap(edges, df, ratio=1.0):
            captured.append(float(ratio))
            return original(edges, df, ratio)

        with mock.patch.object(v19, "_v19_transition_widths",
                               side_effect=wrap):
            v19.stretch_signal_v19_components(
                data, 44100, 5120, verbose=False, workers=1,
                apply_posteq=False)
            v19.stretch_signal_v19_components(
                data, 44100, 5120, verbose=False, workers=2,
                apply_posteq=False)
        self.assertEqual(len(captured), 2)
        for ratio in captured:
            self.assertAlmostEqual(ratio, 5120.0 / 4096.0, places=12)


if __name__ == "__main__":
    unittest.main()
