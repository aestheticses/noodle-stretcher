#!/usr/bin/env python3
"""Build the optional AOT insert-planner DLL with the Zig C compiler.

Build-time only: runtime needs neither Zig nor a Python compiler package.
Example (Windows, Zig wheel installed in the active Python environment):

    python tools/build_planner_native.py

This writes ``src/noodle_stretcher/gpu/planner_kernel.dll`` (ignored by git).
The GPU path automatically uses it when present; otherwise it falls back to
the pure-Python reference planner.
"""
import argparse
import hashlib
import os
import subprocess
import sys


def main():
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    suffix = {"win32": ".dll", "darwin": ".dylib"}.get(
        sys.platform, ".so")
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--source",
        default=os.path.join(root, "src", "noodle_stretcher", "gpu",
                             "planner_kernel.c"))
    ap.add_argument(
        "--output",
        default=os.path.join(root, "src", "noodle_stretcher", "gpu",
                             "planner_kernel" + suffix))
    ap.add_argument(
        "--zig-pythonpath", default=os.environ.get("ZIGLANG_PYTHONPATH"),
        help="directory containing an installed ziglang Python package "
             "(build-time only)")
    a = ap.parse_args()
    src = os.path.abspath(a.source)
    out = os.path.abspath(a.output)
    if not os.path.isfile(src):
        raise SystemExit("missing C source: %s" % src)
    build_root = os.path.join(root, "build", "planner_native_zig")
    cache = os.path.join(build_root, "cache")
    tmp = os.path.join(build_root, "tmp")
    os.makedirs(cache, exist_ok=True)
    os.makedirs(tmp, exist_ok=True)
    env = os.environ.copy()
    env["ZIG_GLOBAL_CACHE_DIR"] = os.path.join(cache, "global")
    env["ZIG_LOCAL_CACHE_DIR"] = os.path.join(cache, "local")
    env["TMP"] = tmp
    env["TEMP"] = tmp
    if a.zig_pythonpath:
        old = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            a.zig_pythonpath + (os.pathsep + old if old else ""))
    cmd = [
        sys.executable, "-m", "ziglang", "cc",
        "-O3", "-shared", "-ffp-contract=off", "-fno-fast-math",
        "-o", out, src,
    ]
    print(" ".join(cmd))
    rc = subprocess.call(cmd, env=env)
    if rc != 0:
        raise SystemExit(
            "ziglang build failed (rc=%d). Install it at build time with "
            "`pip install ziglang`, or pass --zig-pythonpath." % rc)
    # Zig emits an import library / debug database next to a Windows DLL;
    # they are not needed for ctypes loading and should not pollute the tree.
    stem = os.path.splitext(out)[0]
    for extra in (stem + ".lib", stem + ".pdb"):
        if os.path.isfile(extra):
            os.remove(extra)
    digest = hashlib.sha256(open(out, "rb").read()).hexdigest()
    print("built", out, os.path.getsize(out), "bytes sha256", digest)


if __name__ == "__main__":
    main()
