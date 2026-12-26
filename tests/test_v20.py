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


if __name__ == "__main__":
    unittest.main()
