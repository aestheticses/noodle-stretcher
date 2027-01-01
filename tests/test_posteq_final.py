"""veryslow 最终多倍率后EQ表的资源、选表与默认路径测试。"""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
import unittest
from unittest import mock

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v2_frac, v19, v20, v21, v21_tiled


class FinalPostEqTableTest(unittest.TestCase):
    def test_resource_hash_and_shape(self):
        with open(v20.V20_POSTEQ_FINAL_PATH, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        self.assertEqual(sha, v20.V20_POSTEQ_FINAL_SHA256)
        self.assertEqual(v20.V20_POSTEQ_FINAL_FREQ.shape, (32769,))
        self.assertEqual(v20.V20_POSTEQ_FINAL_GAINS_DB.shape, (7, 32769))
        self.assertEqual(float(v20.V20_POSTEQ_FINAL_FREQ[0]), 0.0)
        self.assertEqual(float(v20.V20_POSTEQ_FINAL_FREQ[-1]), 22050.0)
        self.assertEqual(v20.V20_POSTEQ_FINAL_RATIOS.tolist(),
                         [0.5, 0.8, 1.0, 1.038, 1.1, 1.25, 2.0])

    def test_adopted_125_row_is_half_strength_and_other_rows_unchanged(self):
        row_125 = v20.V20_POSTEQ_FINAL_GAINS_DB[5]
        self.assertAlmostEqual(float(row_125.min()), -1.4527101012971406,
                               places=12)
        self.assertAlmostEqual(float(row_125.max()), 5.388120532260866,
                               places=12)
        notes = v20.V20_POSTEQ_FINAL_NOTES["adopted_125_half_20270101"]
        self.assertEqual(float(notes["gain_scale"]), 0.5)
        self.assertAlmostEqual(
            float(notes["new_1_25_max_abs_gain_db"]),
            0.5 * float(notes["previous_1_25_max_abs_gain_db"]), places=12)
        self.assertTrue(np.all(v20.V20_POSTEQ_FINAL_GAINS_DB[2] == 0.0))

    def test_selection_endpoints_interpolation_and_bypass(self):
        table = v20.v20_posteq_table_for_ratio
        gains = v20.V20_POSTEQ_FINAL_GAINS_DB
        rows = v20.V20_POSTEQ_FINAL_ROW
        self.assertTrue(np.array_equal(table(0.25)[:, 1], gains[rows[0.5]]))
        self.assertTrue(np.array_equal(table(0.5)[:, 1], gains[rows[0.5]]))
        self.assertTrue(np.array_equal(table(0.8)[:, 1], gains[rows[0.8]]))
        self.assertTrue(np.all(table(1.0)[:, 1] == 0.0))
        # 1x 以上旁路立刻结束：大于 1.0 的最小端直接用 1.038 行。
        self.assertTrue(np.array_equal(table(1.0 + 1e-12)[:, 1],
                                       gains[rows[1.038]]))
        self.assertTrue(np.array_equal(table(1.038)[:, 1], gains[rows[1.038]]))
        self.assertTrue(np.array_equal(table(2.0)[:, 1], gains[rows[2.0]]))
        self.assertTrue(np.array_equal(table(4.0)[:, 1], gains[rows[2.0]]))

        def expect(r0, r1, r):
            w = math.log2(r / r0) / math.log2(r1 / r0)
            return ((1.0 - w) * gains[rows[r0]] + w * gains[rows[r1]])

        for r, r0, r1 in ((0.6, 0.5, 0.8), (0.9, 0.8, 1.0),
                          (1.0381, 1.038, 1.1), (1.15, 1.1, 1.25),
                          (1.6, 1.25, 2.0)):
            np.testing.assert_allclose(table(r)[:, 1], expect(r0, r1, r),
                                       rtol=0.0, atol=1e-12)

    def test_invalid_core_ratio_rejected(self):
        for r in (0.0, -1.0, float("nan"), float("inf")):
            with self.assertRaises(ValueError):
                v20.v20_posteq_table_for_ratio(r)

    def test_veryslow_components_use_table_for_actual_core_ratio(self):
        dummy = (np.zeros((125, 1), dtype=np.float32),
                 np.zeros((125, 1), dtype=np.float32))
        with mock.patch.object(v19, "stretch_signal_v19_components",
                               return_value=dummy) as run:
            v20.stretch_signal_v20_components(
                np.zeros((100, 1), dtype=np.float32), 44100, 125,
                verbose=False, workers=1, profile="veryslow")
        sent = run.call_args.kwargs["posteq_table"]
        expected = v20.v20_posteq_table_for_ratio(125.0 / 100.0)
        np.testing.assert_array_equal(sent, expected)

    def test_v21_and_tiled_use_final_table_only_for_veryslow(self):
        expected = v20.v20_posteq_table_for_ratio(1.25)
        _edges, _fs, _gains, table = v21_tiled._profile_tables(
            "veryslow", 1.25)
        np.testing.assert_array_equal(table, expected)
        _e2, _f2, _g2, fast_table = v21_tiled._profile_tables("fast", 1.25)
        self.assertIs(fast_table, v20.V20_FAST_POSTEQ_TABLE)

        dummy = (np.zeros((125, 1), dtype=np.float32),
                 np.zeros((125, 1), dtype=np.float32))
        with mock.patch.object(v19, "stretch_signal_v19_components",
                               return_value=dummy) as run:
            v21.stretch_signal_v21_components(
                np.zeros((100, 1), dtype=np.float32), 44100, 125,
                verbose=False, workers=1, profile="veryslow")
        np.testing.assert_array_equal(
            run.call_args.kwargs["posteq_table"], expected)

    def test_default_process_wav_records_and_uses_final_table(self):
        fs = 44100
        n = 4410
        t = np.arange(n, dtype=np.float64) / fs
        x = np.stack([0.1 * np.sin(2 * np.pi * 440.0 * t),
                      0.1 * np.sin(2 * np.pi * 440.0 * t + 0.2)], axis=1)
        orig = v20.v20_posteq_table_for_ratio
        seen = []

        def wrap(ratio):
            seen.append(float(ratio))
            return orig(ratio)

        with tempfile.TemporaryDirectory() as td:
            inp = os.path.join(td, "in.wav")
            out = os.path.join(td, "out.flac")
            sf.write(inp, x, fs, subtype="PCM_24")
            with mock.patch.object(v20, "v20_posteq_table_for_ratio",
                                   side_effect=wrap):
                info = v2_frac.process_wav(
                    inp, out, ratio=1.25, pitch_semitones=0.0, verbose=False,
                    output_format="flac", profile="veryslow")
            self.assertTrue(os.path.isfile(out))
        self.assertTrue(seen)
        # 实际核心倍率由取整后的核心帧数决定，可能略偏离名义时长比。
        self.assertAlmostEqual(seen[0], float(info["core_ratio"]), places=12)
        self.assertLess(abs(seen[0] - 1.25), 1e-3)
        for ratio in seen:
            self.assertAlmostEqual(ratio, float(info["core_ratio"]), places=12)
        self.assertEqual(info["posteq_table"], "posteq5_tables_final.npz")
        self.assertEqual(info["posteq_table_sha256"],
                         v20.V20_POSTEQ_FINAL_SHA256)
        self.assertEqual(info["profile"], "veryslow")


if __name__ == "__main__":
    unittest.main()
