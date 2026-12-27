"""V2/V3 的 CLI 实验开关最小烟测：默认仍调 V1，显式 v2/v3 调新模块。"""
from __future__ import annotations

import unittest
from unittest import mock

from noodle_stretcher.core import v1, v2, v3


class StereoModeCliSmokeTest(unittest.TestCase):
    def test_v2_and_v3_dispatch_and_default_stays_v1(self):
        args = ["in.wav", "out.flac", "--ratio", "0.86", "--pitch", "-1",
                "--output-format", "aac", "--profile", "fast"]
        with mock.patch.object(v1, "process_wav") as p1:
            self.assertEqual(v1.main(args), 0)
            p1.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")

        with mock.patch.object(v1, "process_wav") as p1, \
                mock.patch.object(v2, "process_wav") as p2:
            self.assertEqual(v1.main(args + ["--stereo-mode", "v2"]), 0)
            p1.assert_not_called()
            p2.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")

        with mock.patch.object(v1, "process_wav") as p1, \
                mock.patch.object(v3, "process_wav") as p3:
            self.assertEqual(v1.main(args + ["--stereo-mode", "v3"]), 0)
            p1.assert_not_called()
            p3.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")


if __name__ == "__main__":
    unittest.main()
