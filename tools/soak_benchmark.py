"""W07 offline synthetic soak. No accounts, production app, network or AI.

Real timing requires an Integrator-approved exclusive slot. All artifacts are
create-only. A missing terminal record means interrupted/incomplete, never PASS.
"""
import argparse
import hashlib
import json
import math
import os
import platform
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from tools.soak_metrics import METRICS, ProcessSampler, Trend

EXIT = {"completed": 0, "cancelled": 2, "timeout": 3, "failed": 4, "log_limit": 5}
RESERVE = 8192


class LogLimit(Exception):
    pass


class Journal:
    def __init__(self, path, cap):
        if cap < 2*RESERVE:
            raise ValueError("cap too small")
        self.file = Path(path).open("xb")
        self.cap, self.size = cap, 0

    def write(self, record, terminal=False):
        data = (json.dumps(record, allow_nan=False, separators=(",", ":"))+"\n").encode()
        if self.size + len(data) > self.cap - (0 if terminal else RESERVE):
            raise LogLimit()
        self.file.write(data)
        self.file.flush()
        os.fsync(self.file.fileno())
        self.size += len(data)

    def close(self):
        self.file.close()


class Fixture:
    """Deterministic state machine; models, not actual WPF or provider events."""
    states = ("visible", "mini", "hidden", "stream", "complete",
              "cancel", "disconnect", "recover", "idle")

    def __init__(self):
        self.counts = dict.fromkeys(self.states, 0)
        self.index = 0
        self.pending = 0
        self.connected = True
        self.chunks = []
        self.completed = self.cancelled = self.recovered = 0

    def tick(self):
        state = self.states[self.index % len(self.states)]
        self.index += 1
        self.counts[state] += 1
        if state == "stream":
            if not self.connected or self.pending:
                raise RuntimeError("invalid synthetic stream state")
            self.chunks = [f"fixture-{i:02d}" for i in range(32)]
            self.pending = len(self.chunks)
        elif state == "complete":
            expected = "".join(f"fixture-{i:02d}" for i in range(32))
            if self.pending != 32 or "".join(self.chunks) != expected:
                raise RuntimeError("synthetic stream mismatch")
            self.chunks.clear()
            self.pending = 0
            self.completed += 1
        elif state == "cancel":
            # Separate synthetic job; cancellation must discard its pending data.
            self.chunks = ["cancelled-fixture"]
            self.pending = 1
            self.chunks.clear()
            self.pending = 0
            self.cancelled += 1
        elif state == "disconnect":
            self.connected = False
        elif state == "recover":
            if self.connected:
                raise RuntimeError("invalid synthetic recovery")
            self.connected = True
            self.recovered += 1
        return state


def digest(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def run(path, *, duration, interval, warmup, timeout, cap, sampler,
        cancel=lambda: False, clock=time.monotonic, sleep=time.sleep,
        fixture=None, metadata=None):
    if not all(math.isfinite(x) for x in (duration, interval, warmup, timeout)):
        raise ValueError("nonfinite timing")
    if not (0 < interval <= duration <= 43200 and 0 <= warmup < duration and timeout > 0):
        raise ValueError("invalid timing")
    journal = Journal(path, cap)
    trends = {key: Trend() for key in METRICS}
    fixture = fixture or Fixture()
    start = clock()
    status, missing, samples, skipped = "failed", dict.fromkeys(METRICS, 0), 0, 0
    error = None
    try:
        journal.write(dict(type="header", schema=1, scope="synthetic_harness_process",
                           utc=datetime.now(timezone.utc).isoformat(), duration_s=duration,
                           interval_s=interval, warmup_s=warmup, timeout_s=timeout,
                           metadata=metadata or {}))
        index = 0
        while True:
            elapsed = clock()-start
            if cancel():
                status = "cancelled"
                break
            if elapsed >= timeout:
                status = "timeout"
                break
            if elapsed >= duration:
                status = "completed"
                break
            due = index*interval
            if elapsed < due:
                sleep(min(due-elapsed, duration-elapsed, timeout-elapsed, 0.25))
                continue
            missed = int((elapsed-due)//interval)
            index += missed+1
            skipped += missed
            state = fixture.tick()
            raw = sampler()
            if clock()-start >= timeout:
                status = "timeout"
                break
            if cancel():
                status = "cancelled"
                break
            values = {}
            for key in METRICS:
                v = raw.get(key)
                values[key] = v if isinstance(v, (int,float)) and not isinstance(v,bool) and math.isfinite(v) and v >= 0 else None
            journal.write(dict(type="sample", seq=samples, elapsed_s=elapsed,
                               state=state, metrics=values,
                               synthetic_schedule_delay_ms=1000*(elapsed-due-missed*interval)))
            samples += 1
            for key, value in values.items():
                missing[key] += value is None
                if elapsed >= warmup:
                    trends[key].add(elapsed, value)
    except KeyboardInterrupt:
        status = "cancelled"
    except LogLimit:
        status = "log_limit"
    except Exception as exc:
        # Exception class only: no paths, prompts, command lines or secrets.
        status, error = "failed", type(exc).__name__
    finally:
        try:
            journal.write(dict(type="terminal", status=status, exit_code=EXIT[status],
                               elapsed_s=clock()-start, samples=samples, skipped=skipped,
                               missing=missing, error=error, fixture_counts=fixture.counts,
                               trends={k:v.report() for k,v in trends.items()}), terminal=True)
        finally:
            journal.close()
    return EXIT[status]


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--duration", type=float, default=60)
    p.add_argument("--interval", type=float, default=5)
    p.add_argument("--warmup", type=float, default=10)
    p.add_argument("--timeout", type=float)
    p.add_argument("--cap-bytes", type=int, default=32*1024*1024)
    p.add_argument("--cancel-file", type=Path, required=True)
    p.add_argument("--slot-lock", type=Path, required=True)
    p.add_argument("--slot-approved", action="store_true")
    p.add_argument("--long-approved", action="store_true")
    a = p.parse_args(argv)
    if not math.isfinite(a.duration) or not math.isfinite(a.interval) or not math.isfinite(a.warmup) or (a.timeout is not None and not math.isfinite(a.timeout)):
        p.error("nonfinite timing")
    if not 0 <= a.warmup < a.duration or (a.timeout is not None and a.timeout <= 0) or a.cap_bytes < 2*RESERVE:
        p.error("invalid warmup, timeout or log cap")
    if not a.slot_approved or (a.duration > 300 and not a.long_approved):
        p.error("Integrator slot approval and separate long-run approval required")
    if not 60 <= a.duration <= 43200 or not 5 <= a.interval <= 30:
        p.error("real fixture: duration 60..43200, interval 5..30 seconds")
    paths = [x.resolve() for x in (a.output,a.cancel_file,a.slot_lock)]
    if len(set(paths)) != 3 or a.output.exists() or a.cancel_file.exists():
        p.error("distinct new output/cancel paths required")
    # Exclusive cooperative lock: other workers MUST honor the same lock.
    # Never remove a pre-existing lock; abrupt death requires Integrator review.
    try:
        fd = os.open(a.slot_lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        p.error("measurement lock already exists")
    try:
        with os.fdopen(fd, "w") as f:
            f.write(str(os.getpid()))
        metadata = dict(python=platform.python_version(), os=platform.system(),
                        os_release=platform.release(), logical_cpus=os.cpu_count(),
                        harness_sha256=digest(__file__),
                        metrics_sha256=digest(Path(__file__).with_name("soak_metrics.py")))
        return run(a.output, duration=a.duration, interval=a.interval, warmup=a.warmup,
                   timeout=a.timeout if a.timeout is not None else a.duration+30,
                   cap=a.cap_bytes, sampler=ProcessSampler(),
                   cancel=a.cancel_file.exists, metadata=metadata)
    finally:
        a.slot_lock.unlink()


if __name__ == "__main__":
    sys.exit(main())
