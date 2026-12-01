"""Manual offline benchmark; NOT executed by unittest discovery.

Requires integrator-approved exclusive slot and shared lock coordination.
No provider, credentials, operating app, or external services are used.
"""
import argparse
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import hashlib
import io
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

ROOT = Path(__file__).resolve().parents[1]
BASE = "47468ac809b2efa500df93e76d02c01ea5ebe615"
SHARED = Path("F:/YongLink-Benchmarks/T016")
SOURCE_FILES = ("execution_manager.py", "process_guard.py", "process_telemetry.py")
SHORT = "sum(i*i for i in range(250000))"
LONG = "import time; x=bytearray(8*1024*1024); time.sleep(.9)"
WORKLOAD = (
    "import subprocess,sys,time;time.sleep(.35);"
    "subprocess.run([sys.executable,'-c'," + repr(SHORT) + "],check=True);"
    "p=subprocess.Popen([sys.executable,'-c'," + repr(LONG) + "]);p.wait();"
    "print('{\"type\":\"turn.completed\"}',flush=True)"
)


def fingerprint(root):
    return {name: hashlib.sha256((root / "tools" / name).read_bytes()).hexdigest()
            for name in SOURCE_FILES if (root / "tools" / name).exists()}


def memory():
    class Counters(c.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [
            (name, c.c_size_t) for name in ("peak_ws", "ws", "peak_paged",
                "paged", "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile", "private")]
    k = c.WinDLL("kernel32", use_last_error=True)
    k.GetCurrentProcess.restype = w.HANDLE
    f = k.K32GetProcessMemoryInfo
    f.argtypes = [w.HANDLE, c.c_void_p, w.DWORD]
    f.restype = w.BOOL
    m = Counters()
    m.cb = c.sizeof(m)
    if not f(k.GetCurrentProcess(), c.byref(m), m.cb):
        raise OSError("worker memory unavailable")
    return {"worker_peak_ws_bytes": int(m.peak_ws),
            "worker_private_bytes": int(m.private)}


def worker(source, mode):
    sys.path.insert(0, str(source))
    from tools.execution_manager import EventParser, run_process
    parser = EventParser("codex", None)
    before = memory()
    cpu = time.process_time_ns()
    wall = time.perf_counter_ns()
    with tempfile.TemporaryDirectory() as cwd:
        args = {"collect_resources": True} if mode == "on" else {}
        status = run_process([sys.executable, "-c", WORKLOAD], None, cwd, 10,
                             threading.Event(), parser, lambda _: None, **args)
    wall_ms = (time.perf_counter_ns() - wall) / 1e6
    cpu_ms = (time.process_time_ns() - cpu) / 1e6
    after = memory()
    return dict(status=status, wall_ms=wall_ms, worker_cpu_ms=cpu_ms,
                worker_private_start_bytes=before["worker_private_bytes"],
                worker_private_end_bytes=after["worker_private_bytes"],
                worker_peak_ws_bytes=after["worker_peak_ws_bytes"],
                resources=getattr(parser, "resource_report", None))


def describe(values):
    ordered = sorted(values)
    return dict(n=len(ordered), min=ordered[0], median=statistics.median(ordered),
                p95=ordered[math.ceil(.95*len(ordered))-1], max=ordered[-1]) if ordered else None


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--worker", choices=["base", "off", "on"])
    p.add_argument("--source", type=Path)
    p.add_argument("--slot-approved", action="store_true")
    p.add_argument("--output", type=Path)
    p.add_argument("--runs", type=int, default=10)
    a = p.parse_args()
    if a.worker:
        print(json.dumps(worker(a.source, a.worker)))
        return
    if os.name != "nt" or not a.slot_approved or not a.output or not 10 <= a.runs <= 30:
        p.error("Windows, exclusive integrator-approved slot, output, 10–30 runs required")
    output = a.output.resolve()
    if not output.is_relative_to((SHARED / "W01").resolve()) or output.exists():
        p.error("new output must be inside T016/W01")
    # This lock only protects against other participants using the same lock.
    # Integrator must independently confirm no other active measurements.
    lock = SHARED / ".measurement-lock"
    SHARED.mkdir(parents=True, exist_ok=True)
    lock.mkdir()  # atomic; fail if occupied
    try:
        (lock / "owner.txt").write_text("W01\n", encoding="utf-8")
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
            base = Path(tmp)
            archive = subprocess.check_output(["git", "archive", "--format=zip", BASE, "tools"],
                                              cwd=ROOT, stdin=subprocess.DEVNULL,
                                              stderr=subprocess.PIPE)
            with zipfile.ZipFile(io.BytesIO(archive)) as z:
                z.extractall(base)
            hashes = {"base": fingerprint(base), "candidate": fingerprint(ROOT)}
            rows = []
            modes = ["base", "off", "on"]
            for i in range(a.runs):
                for mode in modes[i%3:] + modes[:i%3]:
                    source = base if mode == "base" else ROOT
                    try:
                        proc = subprocess.run([sys.executable, str(Path(__file__).resolve()),
                            "--worker", mode, "--source", str(source)], cwd=source,
                            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=20)
                        if proc.returncode:
                            raise RuntimeError("fixture worker failed")
                        row = json.loads(proc.stdout)
                    except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as exc:
                        row = {"status": "error", "error_type": type(exc).__name__}
                    rows.append(dict(row, mode=mode, round=i))
            unchanged = hashes == {"base": fingerprint(base), "candidate": fingerprint(ROOT)}
            metrics = ("wall_ms", "worker_cpu_ms", "worker_private_start_bytes",
                       "worker_private_end_bytes", "worker_peak_ws_bytes")
            summary = {}
            for mode in modes:
                ok = [r for r in rows if r["mode"] == mode and r["status"] == "completed"]
                summary[mode] = {metric: describe([r[metric] for r in ok]) for metric in metrics}
                summary[mode]["failures"] = a.runs - len(ok)
                reports = [r["resources"] for r in ok if r.get("resources")]
                summary[mode]["resource_reports"] = len(reports)
                summary[mode]["assigned_count_matches"] = (
                    sum(r["assigned_process_count"] == 3 for r in reports) if reports else None)
                summary[mode]["memory_missing_fraction"] = describe([
                    r["memory_unobserved_process_count"] / r["assigned_process_count"]
                    for r in reports if r["memory_unobserved_process_count"] is not None
                    and r["assigned_process_count"]])
                summary[mode]["owned_cpu_ms"] = describe([
                    r["cpu_time_ms"] for r in reports if r["cpu_time_ms"] is not None])
                summary[mode]["owned_peak_private_bytes"] = describe([
                    r["peak_private_bytes"] for r in reports if r["peak_private_bytes"] is not None])
                summary[mode]["owned_peak_ws_bytes"] = describe([
                    r["peak_working_set_bytes"] for r in reports if r["peak_working_set_bytes"] is not None])
            with output.open("x", encoding="utf-8") as f:
                json.dump(dict(base=BASE, fingerprints=hashes, unchanged=unchanged,
                    python=sys.version, os=platform.platform(), logical_cpus=os.cpu_count(),
                    measured_at=datetime.now(timezone.utc).isoformat(), runs=a.runs,
                    expected_assigned_processes=3, sample_interval_seconds=1,
                    workload_sha256=hashlib.sha256(WORKLOAD.encode()).hexdigest(),
                    notes=["CPU is worker process time, not host normalized CPU",
                           "baseline owned-job resources unavailable",
                           "working set can share pages; private bytes start/end only",
                           "integrator must record external load, power and thermal conditions"],
                    summary=summary, samples=rows), f, indent=2)
            if not unchanged or any(v["failures"] for v in summary.values()):
                raise SystemExit(1)
    finally:
        (lock / "owner.txt").unlink(missing_ok=True)
        lock.rmdir()


if __name__ == "__main__":
    main()
