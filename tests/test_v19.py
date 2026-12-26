"""V19（累计误差整周期 + 立体声共用时间映射）冒烟测试。"""
from __future__ import annotations

import unittest

import numpy as np

from noodle_stretcher.core import v19


class V19SmokeTest(unittest.TestCase):
    def test_mono_lengths(self):
        fs = 44100
        n = 22050
        t = np.arange(n) / fs
        x = np.sin(2 * np.pi * 500.0 * t)
        for lam in (0.3, 0.7, 0.9, 1.03, 1.1, 1.2, 3.0):
            target = int(np.floor(n * lam + 0.5))
            y = v19.stretch_band_v19(x, fs, target, 450.0, 550.0)
            self.assertEqual(y.size, target)
            self.assertTrue(np.isfinite(y).all())

    def test_pitch_preserved(self):
        fs = 44100
        n = 22050
        x = np.sin(2 * np.pi * 500.0 * np.arange(n) / fs)
        for lam in (0.9, 1.1, 1.2):
            target = int(np.floor(n * lam + 0.5))
            y = v19.stretch_band_v19(x, fs, target, 450.0, 550.0)
            sp = np.abs(np.fft.rfft(y * np.hanning(y.size)))
            fr = np.fft.rfftfreq(y.size, 1.0 / fs)
            self.assertAlmostEqual(float(fr[1 + int(np.argmax(sp[1:]))]), 500.0, delta=0.5)

    def test_stereo_phase_offset_preserved(self):
        fs = 44100
        n = 22050
        t = np.arange(n) / fs
        x = np.column_stack([
            np.sin(2 * np.pi * 500.0 * t),
            np.sin(2 * np.pi * 500.0 * t + np.pi / 2.0),
        ])
        target = int(np.floor(n * 1.1 + 0.5))
        y = v19.stretch_band_v19_joint(x, fs, target, 450.0, 550.0)
        self.assertEqual(y.shape, (target, 2))
        # 用主峰处的复数投影量测左右相位差。
        sp = np.abs(np.fft.rfft(y[:, 0] * np.hanning(target)))
        fr = np.fft.rfftfreq(target, 1.0 / fs)
        f0 = float(fr[1 + int(np.argmax(sp[1:]))])
        m = np.arange(target)
        z0 = np.sum(y[:, 0] * np.exp(-2j * np.pi * f0 * m / fs))
        z1 = np.sum(y[:, 1] * np.exp(-2j * np.pi * f0 * m / fs))
        d = np.angle(z1 / z0)
        self.assertAlmostEqual(d, np.pi / 2.0, delta=np.deg2rad(5.0))


if __name__ == "__main__":
    unittest.main()
