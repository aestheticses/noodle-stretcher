# -*- coding: utf-8 -*-
"""#3 回归 smoke（WP-D1）：v19 的整段 FFT 频域滤波不得把窗口末尾绕回开头。

背景：`core/v19.py` 的频带分解（parallel / sequential）与后 EQ `_apply_posteq_table`
原先都是全长 FFT 圆周卷积。窗口末尾是响音时，滤波器后振铃会绕到 sample 0；
V1 对每个频带独立做整周期插删、破坏带间抵消后，开头 0-0.3s 的静音里出现
rms≈0.02 / 峰值≈0.09 的衰减杂音（《幽蘭操 1》#3）。修法：rfft 前在末尾补 0.5s 零。

这里用 2s 合成信号（前 0.3s 为 −68dBFS 底噪，随后 300–610Hz 响音直到结尾）；
补零后开头应回到输入底噪量级：0-20ms rms ≈ 4e-4 / 峰值 ≈ 1.3e-3，而不是 ≈0.02 / 0.09。
"""
from __future__ import annotations

import unittest

import numpy as np

from noodle_stretcher.core import v1, v19, v20

FS = 44100
LEAD = int(0.3 * FS)   # 0.3s 底噪
N = int(2.0 * FS)      # 2s 合成信号


def _synthetic(seed=20261227):
    """前 0.3s 低电平底噪 + 之后 300/420/610Hz 响音（末尾突然截断，制造圆周绕回）。"""
    rng = np.random.Generator(np.random.PCG64(seed))
    x = np.zeros((N, 2), dtype=np.float64)
    x[:LEAD] = rng.standard_normal((LEAD, 2)) * 4e-4
    t = np.arange(N - LEAD) / float(FS)
    loud = (0.10 * np.sin(2 * np.pi * 300.0 * t)
            + 0.08 * np.sin(2 * np.pi * 420.0 * t + 0.3)
            + 0.05 * np.sin(2 * np.pi * 610.0 * t + 1.1))
    x[LEAD:] = loud[:, None] * np.minimum(1.0, t / 0.05)[:, None]
    return x


def _rms(a):
    a = np.asarray(a, dtype=np.float64)
    return float(np.sqrt(np.mean(a * a)))


class V19BoundarySmokeTest(unittest.TestCase):
    def test_posteq_table_no_circular_wraparound(self):
        """后 EQ 单独跑：补零后开头 0-20ms 应与输入底噪同量级（修前 rms≈1.9e-3 / 峰≈5.4e-3）。"""
        x = _synthetic()
        out = v19._apply_posteq_table(x[:, 0].copy(), FS, v20.V20_POSTEQ_TABLE)
        self.assertEqual(out.shape, (N,))
        lead_out = out[:882]
        self.assertLess(_rms(lead_out), 2.0 * _rms(x[:882, 0]))
        self.assertLess(float(np.max(np.abs(lead_out))),
                        2.0 * float(np.max(np.abs(x[:882, 0]))))

    def test_v1_meticulous_leading_stays_at_noise_floor(self):
        """V1 meticulous 1.2x（parallel 路径，频带分解 + 后 EQ 一起走）：开头回到输入底噪。"""
        x = _synthetic()
        target = int(round(1.2 * N))
        hi, lo = v1.stretch_signal_v1_components(
            x.copy(), FS, target, workers=8, profile="meticulous")
        y = hi + lo
        self.assertEqual(y.shape, (target, 2))
        self.assertTrue(np.isfinite(y).all())
        # 修前：0-20ms rms≈0.0207、峰值≈0.0895；修后 ≈3.9e-4 / 1.4e-3。
        self.assertLess(_rms(y[:882, 0]), 2.0 * _rms(x[:882, 0]))
        self.assertLess(float(np.max(np.abs(y[:882, 0]))),
                        2.0 * float(np.max(np.abs(x[:882, 0]))))
        self.assertLess(_rms(y[:13230, 0]), 2.0 * _rms(x[:13230, 0]))
        # 中段不能为空（补零只影响边界，不把主体弄没了）；输出 ~0.6s 已是响音。
        self.assertGreater(_rms(y[2 * LEAD:2 * LEAD + 882, 0]), 1e-2)


if __name__ == "__main__":
    unittest.main()
