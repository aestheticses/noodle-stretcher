# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""不依赖 GPU/桌面的轻量回归测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import math
import unittest
from pathlib import Path

from noodle_stretcher.core import v17
from noodle_stretcher.export.audio import OUTPUT_FORMAT_SPECS, opus_input_rate_allowed
from noodle_stretcher.gpu import gpu2pipe


class PackageSmokeTest(unittest.TestCase):
    def test_eq_table_is_packaged_next_to_core(self):
        self.assertTrue(Path(v17.__file__).with_name("eq_v17_insduration_notch_gain.csv").is_file())

    def test_frames_plan(self):
        plan = v17.plan_controls(1323000, 44100, 1.1034, 1.0)
        self.assertEqual(plan.frames_out, 1459798)

    def test_opus_rate_gate(self):
        self.assertTrue(opus_input_rate_allowed(44100))
        self.assertTrue(opus_input_rate_allowed(48000))
        self.assertFalse(opus_input_rate_allowed(88200))
        self.assertFalse(opus_input_rate_allowed(96000))

    def test_encoder_specs(self):
        self.assertEqual(OUTPUT_FORMAT_SPECS["opus"]["bitrate"], 220000)
        self.assertEqual(OUTPUT_FORMAT_SPECS["opus"]["complexity"], 9)
        self.assertEqual(OUTPUT_FORMAT_SPECS["aac"]["quality"], 3)
        self.assertIsNone(OUTPUT_FORMAT_SPECS["aac"]["bitrate"])

    def test_cpu_uses_same_merged_h46_band_table_as_gpu(self):
        edges = gpu2pipe._fixed_band_edges()
        self.assertEqual(len(edges), 46)          # 45段 = 44活动带 + 1低频支路
        self.assertEqual(len(edges) - 2, 44)
        self.assertEqual(edges[0], 0.0)
        self.assertAlmostEqual(edges[1], 28.284271247461902, places=12)
        self.assertAlmostEqual(edges[2], 56.568542494923804, places=12)
        self.assertNotIn(20.0, edges)
        self.assertNotIn(40.0, edges)
        self.assertTrue(math.isinf(edges[-1]))


if __name__ == "__main__":
    unittest.main()
