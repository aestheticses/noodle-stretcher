"""V2-frac 可选 GPU 速度原型测试（CUDA 不可用则跳过 GPU 用例）。

覆盖：分数延迟 sinc 渲染 + fade 与 CPU 同构、GPU cleanup FFT 数值对照、
单带 insert/delete、左右共享 q 的端到端 process_wav、元数据/统计不变量与
fast/GPU 的不支持拒绝。只验证本轮可选原型，不改 CPU 默认路径。
"""
from __future__ import annotations

import os
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import nullcontext
from contextlib import redirect_stderr
from io import StringIO
from unittest import mock

import numpy as np
import soundfile as sf

from noodle_stretcher.core import v1, v18, v2_frac as vf


def _cuda_available():
    try:
        import torch
        return bool(torch.cuda.is_available())
    except Exception:
        return False


def _band_signal(n=88200, fs=44100):
    rng = np.random.default_rng(20261228)
    t = np.arange(n, dtype=np.float64) / fs
    left = (0.35 * np.sin(2 * np.pi * 520 * t)
            + 0.20 * np.sin(2 * np.pi * 880 * t)
            + 0.08 * np.sin(2 * np.pi * 1234 * t + 0.3)
            + 0.02 * rng.standard_normal(n))
    right = (0.30 * np.sin(2 * np.pi * 520 * t + 0.4)
             + 0.15 * np.sin(2 * np.pi * 880 * t + 0.7)
             + 0.07 * np.sin(2 * np.pi * 1234 * t + 1.1)
             + 0.02 * rng.standard_normal(n))
    return np.stack([left, right], axis=1).astype(np.float16)


@unittest.skipUnless(_cuda_available(), "CUDA/PyTorch 不可用，跳过 GPU 原型测试")
class V2FracGpuTest(unittest.TestCase):
    def setUp(self):
        vf.reset_stats()
        from noodle_stretcher.gpu import v2frac_gpu
        v2frac_gpu.reset_counters()

    def test_single_band_insert_and_delete_match_cpu(self):
        x = _band_signal()
        fs = 44100
        for target in (int(round(1.2 * x.shape[0])), int(round(0.8 * x.shape[0]))):
            cpu = vf.stretch_band_v2_frac_joint(
                x, fs, target, 300.0, 2000.0, profile="veryslow", device="cpu")
            gpu = vf.stretch_band_v2_frac_joint(
                x, fs, target, 300.0, 2000.0, profile="veryslow", device="gpu")
            self.assertEqual(cpu.shape, gpu.shape)
            self.assertEqual(gpu.dtype, np.float16)
            self.assertTrue(np.isfinite(gpu).all())
            diff = gpu.astype(np.float32) - cpu.astype(np.float32)
            self.assertLess(float(np.max(np.abs(diff))), 2e-3)
            self.assertLess(float(np.sqrt(np.mean(diff.astype(np.float64) ** 2))),
                            1e-4)

    def test_render_channels_fades_nan_and_overlapping_order(self):
        from noodle_stretcher.gpu import v2frac_gpu
        n = 7000
        q = (np.arange(6000, dtype=np.float32) * np.float32(0.75)
             + np.float32(3.0))
        q[100:150] = np.float32(60.0) + np.arange(50, dtype=np.float32) * np.float32(0.5)
        q[130:170] = np.float32(130.0) + np.arange(40, dtype=np.float32) * np.float32(0.5)
        q[1000:1010] = np.nan
        q[2000] = np.float32(n + 10)
        q[3000] = np.float32(-5.0)
        fades = [
            (100, 50, 13.5, 160.0),      # 与下一段在输出上部分重叠
            (130, 40, 5.0, 300.0),
            (990, 40, 10.0, 2000.0),     # 含 NaN，应按前缀有效长度截断
            (5990, 30, 4.0, 7000.0),     # 越过输出末尾，应截断
        ]
        x = _band_signal(n=6000)[:6000]
        x = np.ascontiguousarray(x, dtype=np.float16)
        channels = [x[:, 0], x[:, 1]]
        cpu_ys, cpu_stats = vf._render_channels(
            channels, q, fades, taps=32, phases=16, beta=8.6)
        gpu_ys, gpu_stats = v2frac_gpu.render_channels_fractional_gpu(
            channels, q, fades, taps=32, phases=16, beta=8.6)
        self.assertEqual(cpu_stats, gpu_stats)
        for cpu, gpu in zip(cpu_ys, gpu_ys):
            self.assertEqual(cpu.shape, gpu.shape)
            self.assertEqual(gpu.dtype, np.float16)
            self.assertTrue(np.isfinite(gpu).all())
            d = gpu.astype(np.float32) - cpu.astype(np.float32)
            self.assertLess(float(np.max(np.abs(d))), 5e-4)
        self.assertGreater(gpu_stats["fades_applied"], 0)

    def test_render_channels_skips_tail_fade_starting_at_output_end(self):
        from noodle_stretcher.gpu import v2frac_gpu
        n = 6000
        T = 3000
        q = (np.arange(T, dtype=np.float32) * np.float32(0.75)
             + np.float32(3.0))
        x = np.ascontiguousarray(_band_signal(n=n), dtype=np.float16)
        channels = [x[:, 0], x[:, 1]]
        # 最后一条记录 n0 == T：长度为 0，CPU 会跳过；
        # 回归用例保证 GPU 的 cs_prev[starts] 不越界。
        fades = [
            (100, 50, 13.5, 2000.0),
            (T, 3, -13.0, float(n)),
        ]
        cpu_ys, cpu_stats = vf._render_channels(
            channels, q, fades, taps=32, phases=16, beta=8.6)
        gpu_ys, gpu_stats = v2frac_gpu.render_channels_fractional_gpu(
            channels, q, fades, taps=32, phases=16, beta=8.6)
        self.assertEqual(cpu_stats, gpu_stats)
        self.assertEqual(gpu_stats["fades_applied"], 1)
        self.assertEqual(gpu_stats["fades_skipped"], 1)
        for cpu, gpu in zip(cpu_ys, gpu_ys):
            self.assertTrue(np.isfinite(gpu).all())
            d = gpu.astype(np.float32) - cpu.astype(np.float32)
            self.assertLess(float(np.max(np.abs(d))), 5e-4)

    def test_cleanup_gpu_matches_cpu(self):
        from noodle_stretcher.gpu import v2frac_gpu
        rng = np.random.default_rng(7)
        x = (rng.standard_normal(100000) * 0.05).astype(np.float16)
        cpu, ci = v18._fft_cleanup_cpu_cached(x, 300.0, 2000.0, 44100.0, {})
        gpu, gi = v2frac_gpu.fft_cleanup_gpu(x, 300.0, 2000.0, 44100.0)
        self.assertEqual(cpu.dtype, gpu.dtype)
        self.assertEqual(cpu.shape, gpu.shape)
        self.assertTrue(np.isfinite(gpu).all())
        self.assertEqual(ci["filtered"], gi["filtered"])
        self.assertEqual(ci["fft_len"], gi["fft_len"])
        self.assertEqual(ci["pad"], gi["pad"])
        d = gpu.astype(np.float32) - cpu.astype(np.float32)
        self.assertLess(float(np.max(np.abs(d))), 1e-4)
        self.assertLess(float(np.sqrt(np.mean(d.astype(np.float64) ** 2))), 1e-5)
        # 过短输入走与 CPU 相同的 filtered=False 返回。
        short = x[:32]
        cpu_s, ci_s = v18._fft_cleanup_cpu_cached(short, 300.0, 2000.0, 44100.0, {})
        gpu_s, gi_s = v2frac_gpu.fft_cleanup_gpu(short, 300.0, 2000.0, 44100.0)
        self.assertTrue(np.array_equal(cpu_s, gpu_s))
        self.assertFalse(ci_s["filtered"])
        self.assertFalse(gi_s["filtered"])

    def test_insert_mapping_gpu_matches_cpu_q_and_fades(self):
        from noodle_stretcher.gpu import v2frac_gpu
        import torch
        x = _band_signal().astype(np.float64)
        N = x.shape[0]
        # 制造静音 gap，并按多个倍率覆盖 count>1 的副本事件。
        for pos in ((N // 5, N // 5 + N // 20),
                    (N // 2, N // 2 + N // 15)):
            x[pos[0]:pos[1], :] = 0.0
        L = x[:, 0]
        for ratio in (1.2, 2.35):
            T = int(round(ratio * N))
            plan = vf.plan_events_frac_v2(
                L, T, profile="veryslow", period_denom=16,
                quiet_mask=vf._quiet_mask(x[:, 0]) & vf._quiet_mask(x[:, 1]))
            self.assertEqual(plan["kind"], "insert")
            q_cpu, fades_cpu = vf._build_mapping(plan, fade_enabled=True)
            segs = v2frac_gpu._insert_mapping_arrays(plan, True)
            q_gpu = v2frac_gpu._build_insert_q_gpu(
                *segs[:4], T, torch, torch.device("cuda")).cpu().numpy()
            self.assertTrue(np.array_equal(q_cpu, q_gpu, equal_nan=True))
            fn0, fF, fdelta, fnext = segs[4]
            self.assertEqual(fn0.size, len(fades_cpu))
            if len(fades_cpu):
                arr = np.asarray(fades_cpu, dtype=np.float64)
                self.assertTrue(np.array_equal(fn0, arr[:, 0].astype(np.int64)))
                self.assertTrue(np.array_equal(fF, arr[:, 1].astype(np.int64)))
                self.assertTrue(np.array_equal(
                    fdelta, arr[:, 2].astype(np.float32)))
                self.assertTrue(np.array_equal(
                    fnext, arr[:, 3].astype(np.float32)))

    def test_end_to_end_shared_mapping_and_stats(self):
        import soundfile as sf
        fs = 44100
        x = _band_signal(n=fs, fs=fs)
        with tempfile.TemporaryDirectory() as td:
            inp = td + r"\in.wav"
            out_cpu = td + r"\cpu.flac"
            out_gpu = td + r"\gpu.flac"
            sf.write(inp, x.astype(np.float32), fs, subtype="PCM_24")
            ic = vf.process_wav(inp, out_cpu, ratio=1.2, pitch_semitones=0.0,
                                verbose=False, output_format="flac",
                                profile="veryslow", device="cpu")
            ig = vf.process_wav(inp, out_gpu, ratio=1.2, pitch_semitones=0.0,
                                verbose=False, output_format="flac",
                                profile="veryslow", device="gpu")
            bc, fsc = sf.read(out_cpu, always_2d=True, dtype="float32")
            bg, fsg = sf.read(out_gpu, always_2d=True, dtype="float32")
            self.assertEqual(bc.shape, bg.shape)
            self.assertEqual(fsc, fsg)
            self.assertTrue(np.isfinite(bg).all())
            self.assertEqual(ic["v2_frac_stats"], ig["v2_frac_stats"])
            self.assertEqual(ic["stereo_mode"], ig["stereo_mode"])
            self.assertEqual(ig["stereo_mode"],
                             "per_band_left_fractional_plan_shared_by_right")
            self.assertTrue(ig["stereo_linked"])
            self.assertTrue(ig["gpu_accelerated"])
            self.assertEqual(ig["device"], "gpu_cuda_v2_frac")
            self.assertGreater(ig["gpu_render_calls"], 0)
            self.assertGreater(ig["gpu_cleanup_calls"], 0)
            self.assertEqual(ig["gpu_render_fallbacks"], 0)
            self.assertEqual(ic["device"], "cpu_v2_frac")
            d = bg.astype(np.float64) - bc.astype(np.float64)
            self.assertLess(float(np.max(np.abs(d))), 2e-3)
            self.assertLess(float(np.sqrt(np.mean(d ** 2))), 2e-4)

    def test_fast_and_non_v2frac_are_rejected_for_gpu(self):
        from noodle_stretcher.gpu import v2frac_gpu
        x = _band_signal(n=4096)
        with self.assertRaises(ValueError):
            vf.stretch_band_v2_frac_joint(
                x, 44100, 4915, 300.0, 2000.0, profile="fast", device="gpu")
        with self.assertRaises(ValueError):
            vf.process_wav("in.wav", "out.flac", profile="fast", device="gpu")
        with mock.patch.object(vf, "process_wav") as m:
            rc = v1.main(["in.wav", "out.flac", "--device", "gpu"])
        self.assertEqual(rc, 0)
        m.assert_called_once_with(
            "in.wav", "out.flac", ratio=1.2, pitch_semitones=0.0,
            verbose=True, output_format="flac", profile="veryslow",
            device="gpu")
        with redirect_stderr(StringIO()), self.assertRaises(SystemExit) as cm:
            v1.main(["in.wav", "out.flac", "--device", "gpu",
                     "--profile", "fast"])
        self.assertEqual(cm.exception.code, 2)
        with mock.patch.object(v1, "process_wav") as old:
            rc = v1.main(["in.wav", "out.flac", "--stereo-mode", "v1"])
        self.assertEqual(rc, 0)
        old.assert_called_once_with(
            "in.wav", "out.flac", ratio=1.2, pitch_semitones=0.0,
            verbose=True, output_format="flac", profile="veryslow")


class V2FracGpuDisciplineTest(unittest.TestCase):
    def test_chunk_process_env_default_and_cap(self):
        # 未设置/空白/非法时走自动公式（此处置 8 块 → 8）；
        # 显式设置时以环境变量为准并封顶 8。
        cases = [(None, 8), ("", 8), ("abc", 8), ("0", 1), ("1", 1),
                 ("2", 2), ("3", 3), ("5", 5), ("6", 6), ("7", 7),
                 ("8", 8), ("9", 8), ("10", 8), ("12", 8), ("13", 8),
                 ("16", 8)]
        for raw, expected in cases:
            with mock.patch.dict(
                    os.environ,
                    {"NOODLE_STRETCHER_GPU_CHUNK_AUTO": "1"},
                    clear=False):
                if raw is None:
                    os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
                else:
                    os.environ["NOODLE_CHUNK_PROCESSES"] = raw
                self.assertEqual(
                    v18._chunk_process_count(8), expected, raw)
        for processes, expected in [(1, 4), (2, 4), (3, 3), (4, 3),
                                    (5, 2), (6, 2), (7, 2),
                                    (8, 2), (9, 1), (12, 1)]:
                self.assertEqual(
                    v18._chunk_inner_worker_count(processes), expected,
                    processes)
        for raw, expected in [(None, 2.0), ("", 2.0), ("abc", 2.0),
                              ("-1", 0.0), ("0", 0.0), ("0.5", 0.5),
                              ("2", 2.0), ("2.5", 2.5)]:
            with mock.patch.dict(os.environ, {}, clear=False):
                if raw is None:
                    os.environ.pop("NOODLE_CHUNK_STAGGER_S", None)
                else:
                    os.environ["NOODLE_CHUNK_STAGGER_S"] = raw
                self.assertEqual(
                    v18._chunk_start_stagger_seconds(), expected, raw)
        with mock.patch.object(v18.sys, "frozen", True, create=True):
            self.assertEqual(
                v18._chunk_worker_command("job.json"),
                [sys.executable, "--chunk-worker", "job.json"])
        with mock.patch.object(v18.sys, "frozen", False, create=True):
            self.assertEqual(
                v18._chunk_worker_command("job.json"),
                [sys.executable, "-m", "noodle_stretcher",
                 "--chunk-worker", "job.json"])
        for raw, expected in [(None, "dynamic"), ("", "dynamic"),
                              ("dynamic", "dynamic"), ("claim", "dynamic"),
                              ("static", "static"), ("STATIC", "static"),
                              ("round_robin", "static"),
                              ("bogus", "dynamic")]:
            with mock.patch.dict(os.environ, {}, clear=False):
                if raw is None:
                    os.environ.pop("NOODLE_CHUNK_DISPATCH", None)
                else:
                    os.environ["NOODLE_CHUNK_DISPATCH"] = raw
                self.assertEqual(
                    v18._chunk_dispatch_mode(), expected, raw)

    def test_chunk_process_auto_balanced_batches(self):
        from noodle_stretcher.core import v18

        # 1.5.1 自动公式（未设置 NOODLE_CHUNK_PROCESSES）：
        # B = ceil(N/8)，P = ceil(N/B)，W = min(4, ceil(9/P))。
        cases = [(1, 1), (2, 2), (3, 3), (4, 4), (5, 5), (6, 6), (7, 7),
                 (8, 8), (9, 5), (10, 5), (11, 6), (12, 6), (13, 7),
                 (14, 7), (15, 8), (16, 8), (17, 6), (18, 6), (19, 7),
                 (20, 7), (21, 7), (22, 8), (23, 8), (24, 8), (25, 7),
                 (26, 7), (27, 7), (28, 7), (29, 8), (30, 8)]
        with mock.patch.dict(
                os.environ, {"NOODLE_STRETCHER_GPU_CHUNK_AUTO": "1"},
                clear=False):
            os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
            for chunks, expected in cases:
                self.assertEqual(
                    v18._chunk_process_count(chunks), expected, chunks)
                workers = min(4, (9 + expected - 1) // expected)
                self.assertEqual(
                    v18._chunk_inner_worker_count(expected), workers,
                    (chunks, expected))
            # 无块数信息时保持单进程，不擅自启用多进程。
            self.assertEqual(v18._chunk_process_count(), 1)
            self.assertEqual(v18._chunk_process_count(0), 1)
        # 没有 GPU veryslow 标记时（CPU 直连 v18/v20）保持单进程默认。
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
            os.environ.pop("NOODLE_STRETCHER_GPU_CHUNK_AUTO", None)
            for chunks in (8, 23, 30):
                self.assertEqual(v18._chunk_process_count(chunks), 1)

    def test_chunk_worker_dynamic_claim_skips_already_claimed_chunk(self):
        from noodle_stretcher.gpu import v2frac_gpu

        with tempfile.TemporaryDirectory() as td:
            raw = np.arange(64, dtype=np.float32).reshape(32, 2)
            raw_path = os.path.join(td, "input.raw")
            raw.tofile(raw_path)
            out_dir = os.path.join(td, "out")
            os.makedirs(out_dir)
            specs = [{"i": 2, "start": 0, "end": 16, "m": 8},
                     {"i": 0, "start": 16, "end": 32, "m": 8}]
            with open(os.path.join(out_dir, "claim_0002.lock"),
                      "w", encoding="ascii") as fh:
                fh.write("other")
            job_path = os.path.join(td, "job.json")
            with open(job_path, "w", encoding="utf-8") as fh:
                json.dump({"input_raw": raw_path, "shape": [32, 2],
                           "fs": 44100, "pitch": 0.0, "out_dir": out_dir,
                           "n_chunks": 2, "chunks": specs,
                           "dispatch": "dynamic"}, fh)
            seen = []

            def fake_render(data, fs_, ratio, pitch, verbose=False,
                            out_dtype=None):
                seen.append((len(data), ratio))
                m = int(round(len(data) * ratio))
                return np.zeros((m, 2), dtype=np.float32), None

            with mock.patch.object(
                    vf, "_frac_core", lambda *a, **k: nullcontext()), \
                    mock.patch.object(vf.v1, "_profile_settings"), \
                    mock.patch.object(v2frac_gpu, "reset_counters"), \
                    mock.patch.object(v2frac_gpu, "fft_cleanup_gpu"), \
                    mock.patch.object(
                        v18, "_render_full_array",
                        side_effect=fake_render):
                rc = vf.run_chunk_worker(job_path)
            self.assertEqual(rc, 0)
            self.assertEqual(seen, [(16, 0.5)])
            self.assertTrue(os.path.exists(
                os.path.join(out_dir, "chunk_0000.raw")))
            self.assertFalse(os.path.exists(
                os.path.join(out_dir, "chunk_0002.raw")))

    def test_chunk_process_disabled_outside_gpu_veryslow(self):
        from noodle_stretcher.core import v1
        seen = []

        def fake_process(**kwargs):
            seen.append(os.environ.get("NOODLE_CHUNK_PROCESSES"))
            return {"chunk_processes": 1}

        # 显式设置（3）与未设置（自动默认）两种情况都必须强制单进程，
        # 并在调用结束后恢复原环境。
        for raw in ("3", None):
            with mock.patch.dict(os.environ, {}, clear=False):
                if raw is None:
                    os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
                else:
                    os.environ["NOODLE_CHUNK_PROCESSES"] = raw
                with mock.patch.object(
                        v1, "_input_working_fs", return_value=44100), \
                        mock.patch.object(
                            vf, "_frac_core",
                            lambda *args, **kwargs: nullcontext()), \
                        mock.patch.object(vf, "_collect_stats", nullcontext), \
                        mock.patch.object(
                            v1, "_profile_settings",
                            return_value=v1._profile_settings("fast")), \
                        mock.patch.object(
                            vf.v20, "process_wav", side_effect=fake_process):
                    info = vf.process_wav(
                        "in.wav", "out.flac", profile="fast", device="cpu",
                        verbose=False)
                self.assertEqual(seen[-1], "1", raw)
                self.assertEqual(
                    os.environ.get("NOODLE_CHUNK_PROCESSES"), raw)
                self.assertEqual(info["device"], "cpu_v2_frac")
                self.assertFalse(info["gpu_accelerated"])
        self.assertEqual(seen, ["1", "1"])

    def test_chunk_auto_marker_enabled_only_for_gpu_veryslow(self):
        from noodle_stretcher.core import v1
        seen = []

        def fake_process(**kwargs):
            seen.append((os.environ.get("NOODLE_STRETCHER_GPU_CHUNK_AUTO"),
                         os.environ.get("NOODLE_CHUNK_PROCESSES")))
            return {"chunk_processes": 1}

        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("NOODLE_CHUNK_PROCESSES", None)
            os.environ.pop("NOODLE_STRETCHER_GPU_CHUNK_AUTO", None)
            with mock.patch.object(
                    v1, "_input_working_fs", return_value=44100), \
                    mock.patch.object(
                        vf, "_frac_core",
                        lambda *args, **kwargs: nullcontext()), \
                    mock.patch.object(vf, "_collect_stats", nullcontext), \
                    mock.patch.object(
                        vf.v20, "process_wav", side_effect=fake_process):
                info = vf.process_wav(
                    "in.wav", "out.flac", profile="veryslow", device="gpu",
                    verbose=False)
            self.assertEqual(seen, [("1", None)])
            self.assertEqual(info["version"], "V2-frac")
            self.assertIsNone(os.environ.get("NOODLE_CHUNK_PROCESSES"))
            self.assertIsNone(
                os.environ.get("NOODLE_STRETCHER_GPU_CHUNK_AUTO"))

    def test_chunk_worker_failure_propagates_and_cleans_workdir(self):
        with tempfile.TemporaryDirectory() as td:
            data = np.zeros((128, 2), dtype=np.float32)
            spans = [(0, 64), (64, 128)]
            failing = [sys.executable, "-c",
                       "import sys; print('simulated worker failure', "
                       "flush=True); sys.exit(7)"]
            with mock.patch.object(
                    v18, "_chunk_worker_command", return_value=failing):
                with self.assertRaises(RuntimeError) as caught:
                    v18._render_chunks_in_processes(
                        data, 44100, 1.0, 0.0, spans,
                        os.path.join(td, "out.wav"), 2, False)
            message = str(caught.exception)
            self.assertIn("chunk worker failed", message)
            self.assertIn("rc=7", message)
            self.assertIn("simulated worker failure", message)
            self.assertEqual(
                [x for x in os.listdir(td)
                 if x.startswith(".noodle_chunks_")], [])

    def test_cpu_default_import_does_not_load_torch(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        env = os.environ.copy()
        env["PYTHONPATH"] = (os.path.join(root, "src") + os.pathsep
                             + env.get("PYTHONPATH", ""))
        code = (
            "import sys; import noodle_stretcher.core.v2_frac as vf; "
            "assert 'torch' not in sys.modules, 'CPU default imported torch'; "
            "print(vf._frac_params('veryslow')['taps'])"
        )
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "32")

    def test_gpu_chunk_default_and_env_override(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        code = (
            "from noodle_stretcher.gpu import v2frac_gpu as g; "
            "print(g.GPU_INTERP_CHUNK)"
        )
        env = os.environ.copy()
        env["PYTHONPATH"] = (os.path.join(root, "src") + os.pathsep
                             + env.get("PYTHONPATH", ""))
        env.pop("V2_FRAC_GPU_CHUNK", None)
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "65536")
        env["V2_FRAC_GPU_CHUNK"] = "32768"
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "32768")
        env["V2_FRAC_GPU_CHUNK"] = "0"
        r = subprocess.run([sys.executable, "-c", code], env=env,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("V2_FRAC_GPU_CHUNK must be positive", r.stderr)


if __name__ == "__main__":
    unittest.main()
