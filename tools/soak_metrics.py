"""Process-local Windows measurements and constant-space online summaries."""
import ctypes
from functools import lru_cache
import math
import os
import time
from ctypes import wintypes as w

METRICS = ("cpu_percent", "working_set_bytes", "private_bytes", "handles",
           "threads", "dispatcher_delay_ms", "gpu_percent", "vram_bytes")


class Trend:
    """Stable online least-squares slope, without retaining samples."""
    def __init__(self):
        self.n = 0
        self.mx = self.my = self.xx = self.xy = 0.0
        self.first = self.last = self.peak = self.minimum = None

    def add(self, t, v):
        if v is None or not math.isfinite(v) or v < 0:
            return
        self.n += 1
        dx, dy = t - self.mx, v - self.my
        self.mx += dx / self.n
        self.my += dy / self.n
        self.xx += dx * (t - self.mx)
        self.xy += dx * (v - self.my)
        self.first = v if self.first is None else self.first
        self.last = v
        self.peak = v if self.peak is None else max(self.peak, v)
        self.minimum = v if self.minimum is None else min(self.minimum, v)

    def report(self):
        return dict(count=self.n, first=self.first, last=self.last,
                    min=self.minimum, peak=self.peak,
                    recovery_from_peak=(self.peak-self.last if self.n else None),
                    slope_per_hour=(3600*self.xy/self.xx if self.n > 1 and self.xx > 0 else None))


class ProcessSampler:
    """Only this harness process; not the YongLink app or remote inference."""
    def __init__(self):
        self.previous = None
        self.cpu_count = os.cpu_count() or 1

    def __call__(self):
        t, cpu = time.monotonic(), time.process_time()
        result = dict.fromkeys(METRICS)
        if self.previous:
            old_t, old_cpu = self.previous
            if t > old_t:
                result["cpu_percent"] = 100*(cpu-old_cpu)/(t-old_t)/self.cpu_count
        self.previous = t, cpu
        if os.name == "nt":
            result.update(windows_counters())
        return result


@lru_cache(maxsize=1)
def _windows_api():
    class Memory(ctypes.Structure):
        _fields_ = [("cb", w.DWORD), ("faults", w.DWORD)] + [
            (name, ctypes.c_size_t) for name in
            ("peak_ws", "ws", "quota_peak_paged", "quota_paged",
             "quota_peak_nonpaged", "quota_nonpaged", "pagefile",
             "peak_pagefile", "private")]
    class Thread(ctypes.Structure):
        _fields_ = [(n, w.DWORD) for n in
                    ("size", "usage", "tid", "pid")] + [
                    ("base", w.LONG), ("delta", w.LONG), ("flags", w.DWORD)]
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    p = ctypes.WinDLL("psapi", use_last_error=True)
    k.GetCurrentProcess.restype = w.HANDLE
    p.GetProcessMemoryInfo.argtypes = [w.HANDLE, ctypes.POINTER(Memory), w.DWORD]
    k.GetProcessHandleCount.argtypes = [w.HANDLE, ctypes.POINTER(w.DWORD)]
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Thread32First.argtypes = k.Thread32Next.argtypes = [w.HANDLE, ctypes.POINTER(Thread)]
    k.CloseHandle.argtypes = [w.HANDLE]
    return Memory, Thread, k, p


def windows_counters():
    # Reuse immutable ABI declarations and DLL bindings, not snapshot handles.
    Memory, Thread, k, p = _windows_api()
    h = k.GetCurrentProcess()
    mem = Memory()
    mem.cb = ctypes.sizeof(mem)
    out = {}
    if p.GetProcessMemoryInfo(h, ctypes.byref(mem), mem.cb):
        out.update(working_set_bytes=mem.ws, private_bytes=mem.private)
    handles = w.DWORD()
    if k.GetProcessHandleCount(h, ctypes.byref(handles)):
        out["handles"] = handles.value
    snap = k.CreateToolhelp32Snapshot(4, 0)
    if snap not in (None, ctypes.c_void_p(-1).value):
        try:
            entry = Thread()
            entry.size = ctypes.sizeof(entry)
            if k.Thread32First(snap, ctypes.byref(entry)):
                count = 0
                pid = os.getpid()
                while True:
                    count += entry.pid == pid
                    entry.size = ctypes.sizeof(entry)
                    if not k.Thread32Next(snap, ctypes.byref(entry)):
                        if ctypes.get_last_error() == 18:  # ERROR_NO_MORE_FILES
                            out["threads"] = count
                        break
        finally:
            k.CloseHandle(snap)
    return out
