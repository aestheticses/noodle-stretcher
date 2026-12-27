"""立体声路径 CLI 烟测：默认标准路由 v2frac；v1/v2/v3 仍可用 --stereo-mode 选。"""
from __future__ import annotations

import unittest
from unittest import mock

from noodle_stretcher.core import v1, v2, v3, v2_frac


class StereoModeCliSmokeTest(unittest.TestCase):
    def test_default_v2frac_and_legacy_modes_dispatch(self):
        args = ["in.wav", "out.flac", "--ratio", "0.86", "--pitch", "-1",
                "--output-format", "aac", "--profile", "fast"]
        with mock.patch.object(v2_frac, "process_wav") as pf, \
                mock.patch.object(v1, "process_wav") as p1:
            self.assertEqual(v1.main(args), 0)
            p1.assert_not_called()
            pf.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")

        with mock.patch.object(v1, "process_wav") as p1:
            self.assertEqual(v1.main(args + ["--stereo-mode", "v1"]), 0)
            p1.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")

        with mock.patch.object(v2, "process_wav") as p2:
            self.assertEqual(v1.main(args + ["--stereo-mode", "v2"]), 0)
            p2.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")

        with mock.patch.object(v3, "process_wav") as p3:
            self.assertEqual(v1.main(args + ["--stereo-mode", "v3"]), 0)
            p3.assert_called_once_with(
                "in.wav", "out.flac", ratio=0.86, pitch_semitones=-1.0,
                verbose=True, output_format="aac", profile="fast")


if __name__ == "__main__":
    unittest.main()
