#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# This Source Code Form is subject to the terms of the Mozilla Public
# License, v. 2.0. If a copy of the MPL was not distributed with this
# file, You can obtain one at https://mozilla.org/MPL/2.0/.

"""运行一次GPU转换并全程采样CPU/内存/GPU/显存；写CSV/JSON/原始日志。

用法：python monitor_gpu_conversion.py --out-dir DIR --output OUT.flac INPUT.flac
资源采样用psutil（系统/转换进程树）与NVML（整卡GPU/显存）。
"""
from __future__ import annotations
import argparse, csv, glob, json, os, re, statistics, subprocess, sys, threading, time
from datetime import datetime
from pathlib import Path

import psutil

try:
    import warnings
    warnings.filterwarnings("ignore", category=FutureWarning)
    import pynvml
except Exception as exc:
    pynvml = None
    print("[monitor] no pynvml: %r" % (exc,), file=sys.stderr, flush=True)


def pct(vals, q):
    if not vals:
        return None
    a = sorted(vals)
    k = (len(a) - 1) * q
    f = int(k); c = min(f + 1, len(a) - 1)
    return a[f] + (a[c] - a[f]) * (k - f)


def stats(vals):
    v = [float(x) for x in vals if x is not None]
    if not v:
        return None
    return {"avg": round(statistics.mean(v), 3), "p50": round(pct(v, .5), 3),
            "p95": round(pct(v, .95), 3), "min": round(min(v), 3),
            "max": round(max(v), 3), "n": len(v)}


def main():
    global pynvml
    ap = argparse.ArgumentParser()
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--input", required=True)
    ap.add_argument("--output", required=True)
    ap.add_argument("--ratio", default="1.1034")
    ap.add_argument("--pitch", default="1.0")
    ap.add_argument("--interval", type=float, default=0.25)
    ap.add_argument("--long-mode", default="auto", choices=("auto", "segmented", "full"))
    ap.add_argument("--gpu-reset", default="process", choices=("process", "cache", "none"))
    ap.add_argument("--lab-module", default="noodle_stretcher.gpu.gpu2pipe",
                    help="要监控的GPU后端模块（默认新包gpu2pipe）")
    ap.add_argument("--lab-script", default=None,
                    help="调试覆盖：直接指定另一个实验室.py脚本（与--lab-module二选一）")
    a = ap.parse_args()
    out_dir = Path(a.out_dir); out_dir.mkdir(parents=True, exist_ok=True)
    work = out_dir / "work"; work.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / "telemetry_samples.csv"; json_path = out_dir / "telemetry_summary.json"
    log_path = out_dir / "conversion.log"
    if a.lab_script:
        cmd = [sys.executable, "-u", a.lab_script, a.input, a.output,
               "--ratio", a.ratio, "--pitch", a.pitch,
               "--decomp-mode", "gpu2pipe", "--long-mode", a.long_mode, "--gpu-reset", a.gpu_reset,
               "--workdir", str(work), "--keep-work"]
    else:
        cmd = [sys.executable, "-u", "-m", a.lab_module, a.input, a.output,
           "--ratio", a.ratio, "--pitch", a.pitch,
           "--decomp-mode", "gpu2pipe", "--long-mode", a.long_mode, "--gpu-reset", a.gpu_reset,
           "--workdir", str(work), "--keep-work"]
    base_vm = psutil.virtual_memory()
    nv = None
    gpu_name = None
    if pynvml is not None:
        try:
            pynvml.nvmlInit()
            nv = pynvml.nvmlDeviceGetHandleByIndex(0)
            base_nv = pynvml.nvmlDeviceGetMemoryInfo(nv)
            gpu_name = pynvml.nvmlDeviceGetName(nv)
            if isinstance(gpu_name, bytes):
                gpu_name = gpu_name.decode()
        except Exception:
            pynvml = None; nv = None; base_nv = None
    else:
        base_nv = None
    psutil.cpu_percent(interval=None)
    t0 = time.monotonic()
    start_wall = datetime.now().astimezone().isoformat(timespec="seconds")
    env = os.environ.copy(); env["PYTHONIOENCODING"] = "utf-8"
    if not a.lab_script:
        # 让源码仓库无需先pip install也能用 -m 启动被测模块。
        src_dir = str(Path(__file__).resolve().parents[1] / "src")
        env["PYTHONPATH"] = src_dir + os.pathsep + env.get("PYTHONPATH", "")
    logf = open(log_path, "w", encoding="utf-8", buffering=1)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            bufsize=1, env=env)
    events = []
    def reader():
        for line in proc.stdout:
            now = time.monotonic()
            events.append({"elapsed_s": round(now - t0, 3), "line": line.rstrip("\r\n")})
            logf.write(line); logf.flush()
    th = threading.Thread(target=reader, daemon=True); th.start()
    fields = ["t","iso","cpu_sys_pct","cpu_tree_pct","cpu_tree_cores","parent_rss_mib",
              "children_rss_mib","tree_rss_mib","child_count","sys_used_mib","sys_avail_mib",
              "sys_avail_pct","gpu_util_pct","gpu_mem_util_pct","gpu_used_mib","gpu_free_mib",
              "gpu_temp_c","gpu_power_w","disk_e_used_mib","disk_e_free_mib","disk_e_used_pct",
              "disk_f_used_mib","disk_f_free_mib","disk_f_used_pct","tree_write_mib","tree_read_mib"]
    samples = []
    prev_cpu = {}; last_cpu_t = t0
    io_prev = {}; io_total_write = 0; io_total_read = 0
    f = open(csv_path, "w", newline="", encoding="utf-8")
    wr = csv.DictWriter(f, fieldnames=fields); wr.writeheader()
    next_print = 10.0
    while True:
        now = time.monotonic(); t = now - t0
        try:
            parent = psutil.Process(proc.pid)
            ps = [parent] + parent.children(recursive=True)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            ps = []
        prss = 0.0; crss = 0.0; nchild = 0; curcpu = {}
        for p in ps:
            try:
                if p.pid == proc.pid:
                    prss = p.memory_info().rss / 1048576.0
                else:
                    crss += p.memory_info().rss / 1048576.0; nchild += 1
                ct = p.cpu_times(); curcpu[p.pid] = ct.user + ct.system
                try:
                    io = p.io_counters(); cur_r, cur_w = io.read_bytes, io.write_bytes
                    pr, pw = io_prev.get(p.pid, (0, 0))
                    io_total_read += max(0, cur_r - pr); io_total_write += max(0, cur_w - pw)
                    io_prev[p.pid] = (cur_r, cur_w)
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess, AttributeError):
                    pass
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                continue
        dt = max(now - last_cpu_t, 1e-6)
        dcpu = sum(max(0.0, v - prev_cpu.get(pid, v)) for pid, v in curcpu.items())
        tree_pct = dcpu / dt * 100.0
        prev_cpu = curcpu; last_cpu_t = now
        syspct = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        de = psutil.disk_usage("E:\\"); df = psutil.disk_usage("F:\\")
        row = {"t": round(t, 3), "iso": datetime.now().astimezone().isoformat(timespec="milliseconds"),
               "cpu_sys_pct": round(syspct, 2), "cpu_tree_pct": round(tree_pct, 2),
               "cpu_tree_cores": round(tree_pct / 100.0, 3),
               "parent_rss_mib": round(prss, 2), "children_rss_mib": round(crss, 2),
               "tree_rss_mib": round(prss + crss, 2), "child_count": nchild,
               "sys_used_mib": round((vm.total - vm.available) / 1048576.0, 1),
               "sys_avail_mib": round(vm.available / 1048576.0, 1),
               "sys_avail_pct": round(vm.available / vm.total * 100.0, 2),
               "disk_e_used_mib": round(de.used / 1048576.0, 1), "disk_e_free_mib": round(de.free / 1048576.0, 1),
               "disk_e_used_pct": round(de.used / de.total * 100.0, 2),
               "disk_f_used_mib": round(df.used / 1048576.0, 1), "disk_f_free_mib": round(df.free / 1048576.0, 1),
               "disk_f_used_pct": round(df.used / df.total * 100.0, 2),
               "tree_write_mib": round(io_total_write / 1048576.0, 3),
               "tree_read_mib": round(io_total_read / 1048576.0, 3)}
        if nv is not None:
            try:
                ut = pynvml.nvmlDeviceGetUtilizationRates(nv)
                mi = pynvml.nvmlDeviceGetMemoryInfo(nv)
                row.update({"gpu_util_pct": int(ut.gpu), "gpu_mem_util_pct": int(ut.memory),
                            "gpu_used_mib": round(mi.used / 1048576.0, 1),
                            "gpu_free_mib": round(mi.free / 1048576.0, 1),
                            "gpu_temp_c": int(pynvml.nvmlDeviceGetTemperature(nv, pynvml.NVML_TEMPERATURE_GPU)),
                            "gpu_power_w": round(pynvml.nvmlDeviceGetPowerUsage(nv) / 1000.0, 2)})
            except Exception:
                pass
        for k in fields:
            row.setdefault(k, "")
        wr.writerow(row); f.flush(); samples.append(row)
        if t >= next_print:
            print("[monitor] t=%.1fs cpu=%.1f%% cores=%.2f treeRSS=%.1fGiB sysUsed=%.1fGiB gpu=%s%% vram=%sMiB power=%sW" %
                  (t, row["cpu_sys_pct"], row["cpu_tree_cores"], row["tree_rss_mib"]/1024,
                   row["sys_used_mib"]/1024, row.get("gpu_util_pct",""), row.get("gpu_used_mib",""),
                   row.get("gpu_power_w","")), flush=True)
            next_print += 10.0
        rc = proc.poll()
        if rc is not None:
            # 再采一个收尾样本，捕捉退出前最后状态。
            break
        time.sleep(max(0.0, a.interval - (time.monotonic() - now)))
    rc = proc.wait(); th.join(timeout=5); f.close(); logf.close()
    end_wall = datetime.now().astimezone().isoformat(timespec="seconds")
    wall = time.monotonic() - t0
    if pynvml is not None:
        try: pynvml.nvmlShutdown()
        except Exception: pass
    info = None
    infos = sorted(glob.glob(str(work / "longrun_*" / "long_mode_info.json")), key=os.path.getmtime)
    if infos:
        try: info = json.load(open(infos[-1], encoding="utf-8"))
        except Exception: pass
    def _tree_bytes(rootp):
        tot = 0
        try:
            for ff in Path(rootp).rglob("*"):
                if ff.is_file():
                    try: tot += ff.stat().st_size
                    except OSError: pass
        except Exception:
            pass
        return tot
    try: output_bytes = os.path.getsize(a.output) if os.path.exists(a.output) else 0
    except OSError: output_bytes = 0
    try: input_bytes = os.path.getsize(a.input)
    except OSError: input_bytes = 0
    work_bytes = _tree_bytes(work); outdir_bytes = _tree_bytes(out_dir)
    # 将资源采样对齐到每个父进程分段区间。
    starts = []
    for ev in events:
        m = re.search(r"\[long\] seg (\d+)/(\d+) input", ev["line"])
        if m:
            starts.append((int(m.group(1)), ev["elapsed_s"]))
    done_t = None
    for ev in events:
        if "[long] done segments=" in ev["line"]:
            done_t = ev["elapsed_s"]
    per_seg_tele = []
    if starts:
        for i, (segno, t) in enumerate(starts):
            t_end = starts[i+1][1] if i+1 < len(starts) else (done_t if done_t is not None else wall)
            ss = [s for s in samples if t <= s["t"] < t_end]
            if not ss and samples:
                ss = [min(samples, key=lambda s: abs(s["t"] - t))]
            def sc(key, q=1):
                vv = [s[key] for s in ss if isinstance(s.get(key), (int, float))]
                return stats(vv) if vv else None
            per_seg_tele.append({"index": segno, "start_s": t, "end_s": t_end,
                                 "window_s": round(t_end - t, 3),
                                 "gpu_util_pct": sc("gpu_util_pct"),
                                 "gpu_mem_util_pct": sc("gpu_mem_util_pct"),
                                 "gpu_used_mib": sc("gpu_used_mib"),
                                 "gpu_power_w": sc("gpu_power_w"),
                                 "cpu_tree_cores": sc("cpu_tree_cores"),
                                 "tree_rss_mib": sc("tree_rss_mib"),
                                 "sys_used_mib": sc("sys_used_mib")})
    def col(k): return [s.get(k) for s in samples if isinstance(s.get(k), (int, float))]
    summary = {"command": cmd, "input": a.input, "output": a.output,
               "start_wall": start_wall, "end_wall": end_wall, "wall_seconds": round(wall, 3),
               "interval_s_requested": a.interval, "samples": len(samples),
               "returncode": rc, "baseline": {"sys_used_mib": round((base_vm.total-base_vm.available)/1048576.0,1),
                    "sys_avail_mib": round(base_vm.available/1048576.0,1),
                    "gpu_used_mib": round(base_nv.used/1048576.0,1) if base_nv else None,
                    "gpu_total_mib": round(base_nv.total/1048576.0,1) if base_nv else None,
                    "gpu_name": gpu_name},
               "stats": {"cpu_sys_pct": stats(col("cpu_sys_pct")), "cpu_tree_pct": stats(col("cpu_tree_pct")),
                    "cpu_tree_cores": stats(col("cpu_tree_cores")), "parent_rss_mib": stats(col("parent_rss_mib")),
                    "children_rss_mib": stats(col("children_rss_mib")), "tree_rss_mib": stats(col("tree_rss_mib")),
                    "sys_used_mib": stats(col("sys_used_mib")), "sys_avail_mib": stats(col("sys_avail_mib")),
                    "gpu_util_pct": stats(col("gpu_util_pct")), "gpu_mem_util_pct": stats(col("gpu_mem_util_pct")),
                    "gpu_used_mib": stats(col("gpu_used_mib")), "gpu_temp_c": stats(col("gpu_temp_c")),
                    "gpu_power_w": stats(col("gpu_power_w")),
                    "disk_e_used_mib": stats(col("disk_e_used_mib")), "disk_e_free_mib": stats(col("disk_e_free_mib")),
                    "disk_e_used_pct": stats(col("disk_e_used_pct")), "disk_f_used_mib": stats(col("disk_f_used_mib")),
                    "disk_f_free_mib": stats(col("disk_f_free_mib")), "disk_f_used_pct": stats(col("disk_f_used_pct")),
                    "tree_write_mib": stats(col("tree_write_mib")), "tree_read_mib": stats(col("tree_read_mib"))},
               "artifact_bytes": {"input": input_bytes, "output": output_bytes, "work_dir": work_bytes,
                                  "telemetry_dir_total": outdir_bytes},
               "segment_info_from_converter": info.get("segment_info") if info else None,
               "converter_wall_seconds": info.get("wall_seconds") if info else None,
               "frames": info.get("frames") if info else None,
               "per_segment_telemetry": per_seg_tele, "events": events}
    json_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("[monitor] DONE rc=%d wall=%.3fs samples=%d events=%d" % (rc, wall, len(samples), len(events)), flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
