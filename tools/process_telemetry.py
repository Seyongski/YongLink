"""Bounded, best-effort Windows Job Object telemetry; no machine-wide scans.

CPU includes exited assigned members; sampled memory is a lower bound, not
unique physical RAM. The spawn-to-assignment interval is outside coverage.
"""
import ctypes as c
from ctypes import wintypes as w
from datetime import datetime, timezone
import os
import time

MAX_MEMBERS = 1024
MAX_IDENTITIES = 4096
SAMPLE_INTERVAL = 1.0


class PidList(c.Structure):
    _fields_ = [("assigned", w.DWORD), ("listed", w.DWORD),
                ("pids", c.c_size_t * MAX_MEMBERS)]


class MemoryCounters(c.Structure):
    _fields_ = [("cb", w.DWORD), ("PageFaultCount", w.DWORD)] + [
        (name, c.c_size_t) for name in (
            "PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
            "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
            "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage",
            "PrivateUsage")]


def _bind(dll, name, args, result):
    fn = getattr(dll, name)
    fn.argtypes, fn.restype = args, result
    return fn


class WindowsMemberReader:
    def __init__(self, job):
        self.job = job
        kernel = job.kernel
        self.open = _bind(kernel, "OpenProcess", [w.DWORD, w.BOOL, w.DWORD], w.HANDLE)
        self.member = _bind(kernel, "IsProcessInJob", [w.HANDLE, w.HANDLE,
                                                      c.POINTER(w.BOOL)], w.BOOL)
        self.times = _bind(kernel, "GetProcessTimes", [w.HANDLE] +
                           [c.POINTER(w.FILETIME)] * 4, w.BOOL)
        self.memory = _bind(kernel, "K32GetProcessMemoryInfo",
                            [w.HANDLE, c.c_void_p, w.DWORD], w.BOOL)

    def pids(self):
        data = PidList()
        if not self.job.kernel.QueryInformationJobObject(
                self.job.handle, 3, c.byref(data), c.sizeof(data), None):
            return None
        if data.listed != data.assigned or data.listed > MAX_MEMBERS:
            return None
        return set(data.pids[:data.listed])

    def read(self, pid):
        # The handle identifies the actual process, even if its PID was reused.
        # Verify membership on that very handle before reading any counters.
        handle = self.open(0x1000, False, pid)
        if not handle:
            return None
        try:
            belongs = w.BOOL()
            if not self.member(handle, self.job.handle, c.byref(belongs)) or not belongs.value:
                return None
            created, exited, kernel, user = (w.FILETIME() for _ in range(4))
            if not self.times(handle, c.byref(created), c.byref(exited),
                              c.byref(kernel), c.byref(user)):
                return None
            memory = MemoryCounters()
            memory.cb = c.sizeof(memory)
            if not self.memory(handle, c.byref(memory), memory.cb):
                return None
            identity = (pid, (created.dwHighDateTime << 32) | created.dwLowDateTime)
            return identity, int(memory.PrivateUsage), int(memory.WorkingSetSize)
        finally:
            self.job.kernel.CloseHandle(handle)


class ProcessTelemetry:
    """One collector per job; only immutable aggregate reports leave the worker."""

    def __init__(self, job, reader=None):
        self.job = job
        self.reader = reader if reader is not None else (
            WindowsMemberReader(job) if os.name == "nt" and job.handle else None)
        self.identities = set()
        self.samples = self.sample_errors = 0
        self.identity_overflow = False
        self.peak_private = self.peak_ws = None
        self.next_sample = 0.0
        self.last_accounting = None
        self.last_commit_peak = None

    def sample(self, *, force=False):
        if self.reader is None:
            return
        now = time.monotonic()
        if not force and now < self.next_sample:
            return
        self.next_sample = now + SAMPLE_INTERVAL
        try:
            pids = self.reader.pids()
            if pids is None:
                self.sample_errors += 1
                return
            if not pids:
                return
            private = ws = 0
            seen = set()
            for pid in pids:
                item = self.reader.read(pid)
                if item is None:
                    continue
                identity, private_bytes, working_set = item
                if identity in seen:
                    continue
                seen.add(identity)
                private += private_bytes
                ws += working_set
                if len(self.identities) < MAX_IDENTITIES:
                    self.identities.add(identity)
                elif identity not in self.identities:
                    self.identity_overflow = True
            if len(seen) != len(pids):
                self.sample_errors += 1
            if seen:
                self.samples += 1
                self.peak_private = max(self.peak_private or 0, private)
                self.peak_ws = max(self.peak_ws or 0, ws)
        except Exception:
            self.sample_errors += 1

    def capture_accounting(self):
        """Call before closing the job handle, including after termination."""
        if self.reader is None:
            return
        try:
            data = self.job.accounting_snapshot()
            if data is not None:
                self.last_accounting = data
            peak = self.job.peak_commit_bytes()
            if peak is not None:
                self.last_commit_peak = peak
        except Exception:
            self.sample_errors += 1

    def report(self, drained):
        data = self.last_accounting
        count = data[1] if data else None
        observed = len(self.identities) if self.reader is not None else None
        return {
            "resource_scope": "owned_windows_job" if self.reader is not None else "unavailable",
            "measured_at": datetime.now(timezone.utc).isoformat(),
            "cpu_time_ms": data[0] / 10000 if data else None,
            "peak_private_bytes": self.peak_private,
            "peak_working_set_bytes": self.peak_ws,
            "peak_job_commit_bytes": self.last_commit_peak,
            "assigned_process_count": count,
            "memory_observed_process_count": observed,
            "memory_unobserved_process_count": (
                max(0, count - observed) if count is not None and observed is not None
                and not self.identity_overflow else None),
            "memory_samples": self.samples,
            "memory_sample_errors": self.sample_errors,
            "identity_limit_reached": self.identity_overflow,
            "cleanup_confirmed": bool(drained),
            "cpu_final": bool(drained and data is not None and data[2] == 0),
            "completeness": "partial" if data is not None else "unavailable",
            "limitations": ["pre_assignment_gap", "sampled_memory_lower_bound",
                            "working_set_shared_pages", "gpu_unmeasured"],
            "gpu_utilization": None,
            "gpu_vram_bytes": None,
        }
