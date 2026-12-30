"""独立命令行版入口：参数解析、帮助/版本；默认路由 V2-frac，旧 V1 仍可显式选择。"""
from __future__ import annotations

import io
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from noodle_stretcher import __version__, cli, cli_v1
from noodle_stretcher.core import v1, v2_frac


class V1CliTest(unittest.TestCase):
    def test_direct_entry_forwards_to_v1_core(self):
        with mock.patch("noodle_stretcher.core.v1.main", return_value=0) as m:
            rc = cli_v1.main(["in.wav", "out.flac", "--profile", "fast"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(["in.wav", "out.flac", "--profile", "fast"])

    def test_help_and_version(self):
        self.assertEqual(__version__, "1.5.1")
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            v1.main(["--help"])
        self.assertEqual(cm.exception.code, 0)
        help_text = out.getvalue()
        for word in ("usage:", "--ratio", "--pitch", "--output-format", "--profile"):
            self.assertIn(word, help_text)
        self.assertIn("OPUS", help_text)
        out = io.StringIO()
        with redirect_stdout(out), self.assertRaises(SystemExit) as cm:
            v1.main(["--version"])
        self.assertEqual(cm.exception.code, 0)
        self.assertIn(__version__, out.getvalue())

    def test_defaults_and_option_values_reach_process_wav(self):
        with mock.patch.object(v2_frac, "process_wav") as m:
            rc = v1.main(["in.wav", "out.flac", "--ratio", "0.8",
                          "--pitch", "-2.5", "--output-format", "aac",
                          "--profile", "fast"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with("in.wav", "out.flac", ratio=0.8,
                                  pitch_semitones=-2.5, verbose=True,
                                  output_format="aac", profile="fast")
        with mock.patch.object(v1, "process_wav") as old:
            rc = v1.main(["in.wav", "out.flac", "--stereo-mode", "v1"])
        self.assertEqual(rc, 0)
        old.assert_called_once_with("in.wav", "out.flac", ratio=1.2,
                                    pitch_semitones=0.0, verbose=True,
                                    output_format="flac", profile="veryslow")

    def test_legacy_aliases_are_accepted_and_normalized(self):
        with mock.patch.object(v2_frac, "process_wav") as m:
            rc = v1.main(["in.wav", "out.flac", "--profile", "standard"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with("in.wav", "out.flac", ratio=1.2,
                                  pitch_semitones=0.0, verbose=True,
                                  output_format="flac", profile="veryslow")
        with mock.patch.object(v1, "process_wav") as old:
            rc = v1.main(["in.wav", "out.flac", "--stereo-mode", "v1",
                          "--profile", "standard"])
        self.assertEqual(rc, 0)
        old.assert_called_once_with("in.wav", "out.flac", ratio=1.2,
                                    pitch_semitones=0.0, verbose=True,
                                    output_format="flac", profile="veryslow")
        with mock.patch.object(v2_frac, "process_wav") as m2:
            rc = v1.main(["in.wav", "out.flac", "--profile", "meticulous"])
        self.assertEqual(rc, 0)
        m2.assert_called_once_with("in.wav", "out.flac", ratio=1.2,
                                   pitch_semitones=0.0, verbose=True,
                                   output_format="flac", profile="veryslow")
        # 旧名不再是隐藏的新档名：错误拼写仍应返回参数错误 2。
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            v1.main(["in.wav", "out.flac", "--profile", "slow"])
        self.assertEqual(cm.exception.code, 2)

    def test_unified_entry_help_and_version(self):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["noodle", "--help"])
        self.assertEqual(rc, 0)
        self.assertIn("--profile", out.getvalue())
        out = io.StringIO()
        with redirect_stdout(out):
            rc = cli.main(["noodle", "--version"])
        self.assertEqual(rc, 0)
        self.assertIn(__version__, out.getvalue())


if __name__ == "__main__":
    unittest.main()
