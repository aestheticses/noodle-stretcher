"""块级多进程可选 trace 的轻量测试（默认关闭，显式开启才写 JSONL）。"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
from contextlib import nullcontext
from unittest import mock

import numpy as np

from noodle_stretcher.core import chunk_trace, v18, v2_frac as vf


class ChunkTraceUnitTest(unittest.TestCase):
    def test_disabled_env_creates_no_file_or_dir(self):
        with tempfile.TemporaryDirectory() as td:
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop(chunk_trace.TRACE_ENV, None)
                self.assertIsNone(
                    chunk_trace.open_trace("parent_trace.jsonl"))
                os.environ[chunk_trace.TRACE_ENV] = "  "
                self.assertIsNone(
                    chunk_trace.open_worker_trace(12345))
            self.assertEqual(os.listdir(td), [])

    def test_writer_emits_parseable_jsonl_with_increasing_time(self):
        with tempfile.TemporaryDirectory() as td:
            env_dir = os.path.join(td, "trace")
            with mock.patch.dict(
                    os.environ, {chunk_trace.TRACE_ENV: env_dir}):
                writer = chunk_trace.open_worker_trace(12345)
                self.assertIsNotNone(writer)
                writer.emit("worker_start", pid=12345)
                writer.emit("render_done", chunk_i=0, frames=8)
                writer.close()
            path = os.path.join(env_dir, "worker_trace_12345.jsonl")
            self.assertTrue(os.path.exists(path))
            with open(path, "r", encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh if line.strip()]
            self.assertEqual([r["event"] for r in records],
                             ["worker_start", "render_done"])
            self.assertEqual([r["seq"] for r in records], [1, 2])
            self.assertLessEqual(records[0]["ts_ns"], records[1]["ts_ns"])
            self.assertLessEqual(records[0]["t_rel_s"],
                                 records[1]["t_rel_s"])
            self.assertEqual(records[1]["frames"], 8)

    def test_worker_trace_records_claim_render_and_counters(self):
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
            trace_dir = os.path.join(td, "trace")

            def fake_render(data, fs_, ratio, pitch, verbose=False,
                            out_dtype=None):
                m = int(round(len(data) * ratio))
                return np.zeros((m, 2), dtype=np.float32), None

            with mock.patch.dict(
                    os.environ, {chunk_trace.TRACE_ENV: trace_dir}), \
                    mock.patch.object(
                        vf, "_frac_core", lambda *a, **k: nullcontext()), \
                    mock.patch.object(vf.v1, "_profile_settings"), \
                    mock.patch.object(v2frac_gpu, "reset_counters"), \
                    mock.patch.object(v2frac_gpu, "fft_cleanup_gpu"), \
                    mock.patch.object(
                        v18, "_render_full_array",
                        side_effect=fake_render):
                rc = vf.run_chunk_worker(job_path)
            self.assertEqual(rc, 0)
            paths = [n for n in os.listdir(trace_dir)
                     if n.startswith("worker_trace_")]
            self.assertEqual(len(paths), 1)
            with open(os.path.join(trace_dir, paths[0]), "r",
                      encoding="utf-8") as fh:
                records = [json.loads(line) for line in fh if line.strip()]
            events = [r["event"] for r in records]
            self.assertEqual(events, [
                "worker_start", "chunk_claim", "render_start",
                "render_done", "worker_exit"])
            claim = records[1]
            self.assertEqual(claim["chunk_i"], 0)
            self.assertEqual(claim["done_count"], 1)
            done = records[3]
            self.assertEqual(done["chunk_i"], 0)
            self.assertEqual(done["frames"], 8)
            self.assertGreaterEqual(done["render_s"], 0.0)
            self.assertGreaterEqual(done["write_s"], 0.0)
            exit_record = records[4]
            self.assertEqual(exit_record["chunks_done"], 1)
            self.assertIsNone(exit_record["error"])
            counters = exit_record["planner_counters"]
            self.assertIn("native_delete_calls", counters)
            self.assertIn("native_delete_mapping_calls", counters)


if __name__ == "__main__":
    unittest.main()
