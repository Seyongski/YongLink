"""Read a bounded journal without assuming a hard-killed run passed."""
import json
import math
from pathlib import Path


def inspect(path, max_line_bytes=16384):
    """Streaming validation; partial final line/missing terminal = incomplete."""
    samples = 0
    header = terminal = None
    previous_elapsed = -1
    with Path(path).open("rb") as f:
        while True:
            line = f.readline(max_line_bytes+1)
            if not line:
                break
            if len(line) > max_line_bytes:
                return dict(status="invalid", samples=samples)
            if not line.endswith(b"\n"):
                return dict(status="incomplete", samples=samples)
            try:
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError()
                kind = record["type"]
                if terminal is not None:
                    raise ValueError()
                if header is None:
                    if kind != "header" or record["schema"] != 1:
                        raise ValueError()
                    header = record
                elif kind == "sample":
                    elapsed = record["elapsed_s"]
                    if (type(record["seq"]) is not int or record["seq"] != samples
                            or type(elapsed) not in (int, float) or not math.isfinite(elapsed)
                            or elapsed < 0 or elapsed < previous_elapsed):
                        raise ValueError()
                    previous_elapsed = elapsed
                    samples += 1
                elif kind == "terminal":
                    expected = {"completed":0,"cancelled":2,"timeout":3,"failed":4,"log_limit":5}
                    if record["samples"] != samples or expected[record["status"]] != record["exit_code"]:
                        raise ValueError()
                    if "duration_s" in header and record["status"] == "completed":
                        if record["elapsed_s"] < header["duration_s"] or samples == 0:
                            raise ValueError()
                    terminal = record
                else:
                    raise ValueError()
            except (ValueError, KeyError, TypeError, UnicodeError):
                return dict(status="invalid", samples=samples)
    return dict(status=terminal["status"] if terminal else "incomplete",
                samples=samples, exit_code=terminal["exit_code"] if terminal else None)
