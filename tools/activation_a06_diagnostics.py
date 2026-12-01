"""Opt-in, thread-local timing evidence. Never contains SQL, prompts or secrets."""
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from time import perf_counter_ns

_sink = ContextVar("a06_timing_sink", default=None)

@contextmanager
def capture_timings(limit=10000):
    if type(limit) is not int or not 1 <= limit <= 100000:
        raise ValueError("timing limit")
    samples = []
    token = _sink.set((samples, limit))
    try:
        yield samples
    finally:
        _sink.reset(token)

@contextmanager
def _measure(sink, phase):
    start = perf_counter_ns()
    ok = False
    try:
        yield
        ok = True
    finally:
        samples, limit = sink
        if len(samples) < limit:
            samples.append({"phase": phase, "ns": perf_counter_ns() - start, "ok": ok})

def measured(phase):
    sink = _sink.get()
    return nullcontext() if sink is None else _measure(sink, phase)

def collecting():
    return _sink.get() is not None
