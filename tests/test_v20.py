"""V20频带表测试。"""
from __future__ import annotations

import unittest

import numpy as np

from noodle_stretcher.core import v20


class V20BandsTest(unittest.TestCase):
    def test_band_layout(self):
        e = v20.V20_BAND_EDGES
        # 1 low branch + 87 active bands
        self.assertEqual(len(e), 89)
        finite = np.asarray(e[1:-1], dtype=float)
        self.assertEqual(finite.size, 87)
        midi = 69.0 + 12.0 * np.log2(finite / 440.0)
        # 全部有限边界都在半音中点
        self.assertTrue(np.allclose(midi - np.floor(midi), 0.5, atol=1e-10))
        # 第一个活动带宽4半音，接着26个2半音，59个1半音，最后一个顶带无上限
        w = np.diff(midi)
        self.assertAlmostEqual(w[0], 4.0)
        self.assertTrue(np.allclose(w[1:27], 2.0))
        self.assertTrue(np.allclose(w[27:], 1.0))
        self.assertTrue(np.isinf(e[-1]))

    def test_v19_restored_h46(self):
        # 拆出V20后，V19默认仍应是原H46合并表(46条边/45带)
        from noodle_stretcher.gpu import gpu2pipe
        # V19组件默认边为H46；直接验证固定表本身未被改
        self.assertEqual(len(gpu2pipe._fixed_band_edges()), 46)

    def test_multirate_zone_counts(self):
        r = v20.V20_BAND_TARGET_FS
        self.assertEqual(r.size, 87)
        self.assertEqual(int(np.sum(r == 6000)), 48)
        self.assertEqual(int(np.sum(r == 12000)), 12)
        self.assertEqual(int(np.sum(r == 24000)), 13)
        self.assertEqual(int(np.sum(r == 48000)), 14)

    def test_core_downsample_best_zone_counts(self):
        # 实验核心降采样最快6区：[8000,9600,12000,16000,24000,48000]。
        r = v20.V20_CORE_BAND_TARGET_FS
        self.assertEqual(r.size, 87)
        expected = {8000: 42, 9600: 3, 12000: 4, 16000: 5,
                    24000: 7, 48000: 26}
        for rate, cnt in expected.items():
            self.assertEqual(int(np.sum(r == rate)), cnt)
        # 每个带的上界都不超过目标采样率的0.22倍（除不降采样的最高区）。
        edges = v20.V20_BAND_EDGES
        for k in range(1, 88):
            rate = int(r[k - 1])
            if rate < 48000:
                self.assertLessEqual(float(edges[k + 1]), 0.22 * rate + 1e-6)

    def test_calibration_tables(self):
        self.assertEqual(v20.V20_FIXED_GAINS.shape, (87,))
        self.assertTrue(np.all(np.isfinite(v20.V20_FIXED_GAINS)))
        self.assertEqual(v20.V20_POSTEQ_TABLE.shape, (4097, 2))
        self.assertEqual(float(v20.V20_POSTEQ_FREQ[0]), 0.0)
        self.assertEqual(float(v20.V20_POSTEQ_FREQ[-1]), 24000.0)
        self.assertTrue(np.all(v20.V20_POSTEQ_GAIN_DB >= 0.0))

    def test_fast_profile_tables(self):
        # Fast=44活动带H46 merged + 同一组六区采样率。
        self.assertEqual(len(v20.V20_FAST_BAND_EDGES), 46)
        r = v20.V20_FAST_BAND_TARGET_FS
        self.assertEqual(r.size, 44)
        expected = {8000: 18, 9600: 1, 12000: 2, 16000: 2,
                    24000: 3, 48000: 18}
        for rate, cnt in expected.items():
            self.assertEqual(int(np.sum(r == rate)), cnt)
        self.assertEqual(v20.V20_FAST_FIXED_GAINS.shape, (44,))
        self.assertEqual(v20.V20_FAST_POSTEQ_TABLE.shape, (4097, 2))
        self.assertTrue(np.all(np.isfinite(v20.V20_FAST_FIXED_GAINS)))


if __name__ == "__main__":
    unittest.main()
