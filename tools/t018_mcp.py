"""Bounded MCP 2025-11-25 client. Only bundled synthetic stdio fixture may launch.

No external executable, credentials, HTTP, sampling, roots or task augmentation.
Transport injection is a trusted in-process test seam, not an IPC capability.
"""
import json
import math
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time

from .process_guard import WindowsJob

VERSION = "2025-11-25"
MAX_FRAME = 65536
MAX_TOOLS = 128
MAX_PAGES = 8


class ProtocolError(RuntimeError):
    pass


class RpcError(RuntimeError):
    def __init__(self, code):
        super().__init__("MCP request failed")
        self.code = code


class Cancelled(RuntimeError):
    pass


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ProtocolError("duplicate JSON key")
        result[key] = value
    return result


def _invalid(_):
    raise ProtocolError("invalid JSON number")


def encode(message):
    try:
        raw = json.dumps(message, ensure_ascii=True, allow_nan=False,
                         separators=(",", ":")).encode("ascii") + b"\n"
    except (TypeError, ValueError, RecursionError, UnicodeError):
        raise ProtocolError("invalid outgoing message") from None
    if len(raw) > MAX_FRAME:
        raise ProtocolError("outgoing frame too large")
    return raw


def decode(raw):
    if not isinstance(raw, bytes) or len(raw) > MAX_FRAME or not raw.endswith(b"\n") or b"\n" in raw[:-1]:
        raise ProtocolError("invalid frame size or delimiter")
    try:
        value = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                           parse_constant=_invalid)
        # Python accepts 1e999 as infinity; reject it and excessive nesting.
        encode(value)
    except (ValueError, UnicodeError, RecursionError):
        raise ProtocolError("invalid JSON frame") from None
    if type(value) is not dict or value.get("jsonrpc") != "2.0":
        raise ProtocolError("invalid JSON-RPC envelope")
    return value


def _remaining(deadline, cancel=None):
    if cancel is not None and cancel.is_set():
        raise Cancelled("MCP request cancelled")
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError("MCP deadline exceeded")
    return min(left, .05)


# Constant source: no filesystem reads, networking, subprocesses or dynamic eval.
_FIXTURE = r'''
import json, sys
for line in sys.stdin:
    m = json.loads(line)
    if "id" not in m:
        continue
    method = m.get("method")
    if method == "initialize":
        r = {"protocolVersion":"2025-11-25","capabilities":{"tools":{}},
             "serverInfo":{"name":"YongLink fixture","version":"1"}}
    elif method == "tools/list":
        r = {"tools":[{"name":"read","inputSchema":{"type":"object",
             "properties":{"path":{"type":"string"}},"required":["path"]}}]}
    elif method == "tools/call" and m.get("params",{}).get("name") == "read":
        r = {"content":[{"type":"text","text":"synthetic fixture only"}]}
    elif method == "ping":
        r = {}
    else:
        print(json.dumps({"jsonrpc":"2.0","id":m["id"],
                          "error":{"code":-32601,"message":"unsupported"}}),flush=True)
        continue
    print(json.dumps({"jsonrpc":"2.0","id":m["id"],"result":r}),flush=True)
'''


class FixtureStdio:
    """Private fixed-profile subprocess. WindowsJob is cleanup, not a sandbox."""
    def __init__(self, *, approved=False):
        if approved is not True or os.name != "nt":
            raise PermissionError("approved Windows fixture only")
        exe = Path(sys.executable).resolve(strict=True)
        if not exe.is_file() or exe.name.lower() != "python.exe":
            raise PermissionError("trusted Python runtime required")
        env = {k: os.environ[k] for k in ("SystemRoot", "WINDIR") if k in os.environ}
        if "SystemRoot" not in env:
            raise PermissionError("missing runtime system root")
        self._closed = threading.Event()
        self._close_lock = threading.Lock()
        self._incoming = queue.Queue(maxsize=16)
        self._outgoing = queue.Queue(maxsize=1)
        self._job_cleanup = None
        self.cleanup_verified = False
        self._p = subprocess.Popen([str(exe), "-I", "-S", "-B", "-u", "-c", _FIXTURE],
                                   executable=str(exe), shell=False, cwd=str(exe.parent),
                                   env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, bufsize=0,
                                   creationflags=subprocess.CREATE_NO_WINDOW)
        try:
            self._job = WindowsJob(self._p)
        except BaseException:
            self._p.kill()
            try:
                self._p.wait(timeout=3)
            finally:
                self._p.stdin.close()
                self._p.stdout.close()
            raise
        self._threads = [threading.Thread(target=fn, daemon=True)
                         for fn in (self._reader, self._writer)]
        for thread in self._threads:
            thread.start()

    def _reader(self):
        try:
            # BufferedReader bounds line allocation while avoiding per-byte syscalls.
            import io
            reader = io.BufferedReader(self._p.stdout)
            try:
                while not self._closed.is_set():
                    raw = reader.readline(MAX_FRAME + 1)
                    if not raw or len(raw) > MAX_FRAME or not raw.endswith(b"\n") or b"\n" in raw[:-1]:
                        break
                    self._incoming.put_nowait(raw)
            finally:
                reader.close()
        except (OSError, ValueError, queue.Full):
            pass
        finally:
            self._closed.set()

    def _writer(self):
        try:
            while not self._closed.is_set():
                try:
                    data, done = self._outgoing.get(timeout=.05)
                except queue.Empty:
                    continue
                view = memoryview(data)
                while view:
                    count = self._p.stdin.write(view)
                    if not count:
                        raise OSError("pipe closed")
                    view = view[count:]
                done.set()
        except (OSError, ValueError):
            self._closed.set()
        finally:
            self._p.stdin.close()

    def send(self, raw, deadline, cancel=None):
        done = threading.Event()
        if self._closed.is_set():
            raise ProtocolError("transport closed")
        try:
            self._outgoing.put_nowait((raw, done))
        except queue.Full:
            raise ProtocolError("writer busy") from None
        while not done.wait(_remaining(deadline, cancel)):
            if self._closed.is_set():
                raise ProtocolError("transport closed")

    def receive(self, deadline, cancel=None):
        while True:
            delay = _remaining(deadline, cancel)
            try:
                return self._incoming.get(timeout=delay)
            except queue.Empty:
                if self._closed.is_set():
                    raise ProtocolError("transport closed")

    def close(self):
        with self._close_lock:
            if self.cleanup_verified:
                return
            self._closed.set()
            try:
                if self._job_cleanup is None:
                    self._job_cleanup = False
                    try:
                        self._job_cleanup = self._job.terminate_and_wait(timeout=3)
                    except Exception:
                        self._job.close()
                if self._p.poll() is None:
                    self._p.kill()
                self._p.wait(timeout=3)
                for thread in self._threads:
                    thread.join(timeout=.5)
                self.cleanup_verified = self._job_cleanup is True and not any(t.is_alive() for t in self._threads)
            except (OSError, subprocess.TimeoutExpired):
                self.cleanup_verified = False
            if not self.cleanup_verified:
                raise RuntimeError("fixture cleanup unverified")


class McpClient:
    """Single in-flight request; protocol faults invalidate the entire session."""
    def __init__(self, transport, timeout=5):
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError("timeout")
        self._transport = transport
        self._timeout = timeout
        self._lock = threading.RLock()
        self._closed = threading.Event()
        self._next = 0
        self._ready = False
        self._catalog = None
        self._close_lock = threading.Lock()
        self._cleaned = False

    def close(self):
        self._closed.set()
        with self._close_lock:
            if not self._cleaned:
                self._transport.close()
                self._cleaned = True

    def _send(self, msg, deadline, cancel=None):
        if self._closed.is_set():
            raise ProtocolError("session closed")
        self._transport.send(encode(dict(jsonrpc="2.0", **msg)), deadline, cancel)

    def _request(self, method, params, cancel=None):
        # The public operation owns the lock, including pagination.
        deadline = time.monotonic() + self._timeout
        self._next += 1
        rid = self._next
        sent = False
        try:
            _remaining(deadline, cancel)
            self._send(dict(id=rid, method=method, params=params), deadline, cancel)
            sent = True
            for _ in range(32):
                if self._closed.is_set():
                    raise ProtocolError("session closed")
                m = decode(self._transport.receive(deadline, cancel))
                _remaining(deadline, cancel)
                if "method" in m:
                    if not isinstance(m["method"], str) or "result" in m or "error" in m:
                        raise ProtocolError("invalid server message")
                    if "id" in m:
                        if type(m["id"]) not in (int, str):
                            raise ProtocolError("invalid server request id")
                        reply = (dict(result={}) if m["method"] == "ping" else
                                 dict(error={"code": -32601, "message": "unsupported"}))
                        self._send(dict(id=m["id"], **reply), deadline, cancel)
                    elif m["method"] == "notifications/tools/list_changed":
                        raise ProtocolError("tool catalog changed; reconnect required")
                    continue
                if type(m.get("id")) is not int or m["id"] != rid or ("result" in m) == ("error" in m):
                    raise ProtocolError("unexpected response")
                if "error" in m:
                    e = m["error"]
                    if type(e) is not dict or type(e.get("code")) is not int or not isinstance(e.get("message"), str):
                        raise ProtocolError("invalid RPC error")
                    raise RpcError(e["code"])
                if type(m["result"]) is not dict:
                    raise ProtocolError("invalid RPC result")
                return m["result"]
            raise ProtocolError("server message flood")
        except RpcError:
            raise
        except (Cancelled, TimeoutError):
            try:
                if sent and method != "initialize" and not self._closed.is_set():
                    self._send(dict(method="notifications/cancelled", params={"requestId": rid}),
                               time.monotonic() + .1)
            except (OSError, RuntimeError, TimeoutError):
                pass
            finally:
                self.close()
            raise
        except BaseException:
            self.close()
            raise

    def list_tools(self):
        with self._lock:
            if self._closed.is_set():
                raise ProtocolError("session closed")
            if self._catalog is not None:
                return list(self._catalog)
            try:
                result = self._request("initialize", {"protocolVersion": VERSION,
                    "capabilities": {}, "clientInfo": {"name": "YongLink", "version": "T018"}})
                info = result.get("serverInfo")
                caps = result.get("capabilities")
                if (result.get("protocolVersion") != VERSION or type(info) is not dict
                        or not isinstance(info.get("name"), str) or not isinstance(info.get("version"), str)
                        or type(caps) is not dict or type(caps.get("tools")) is not dict):
                    raise ProtocolError("unsupported negotiation")
                self._send(dict(method="notifications/initialized"), time.monotonic() + self._timeout)
                self._ready = True
                names, seen = [], set()
                params = {}
                for _ in range(MAX_PAGES):
                    page = self._request("tools/list", params)
                    tools = page.get("tools")
                    if type(tools) is not list or len(tools) + len(names) > MAX_TOOLS:
                        raise ProtocolError("invalid catalog")
                    for tool in tools:
                        if (type(tool) is not dict or not isinstance(tool.get("name"), str)
                                or not tool["name"] or len(tool["name"]) > 96
                                or type(tool.get("inputSchema")) is not dict
                                or tool["inputSchema"].get("type") != "object"
                                or tool["name"] in names):
                            raise ProtocolError("invalid tool descriptor")
                        names.append(tool["name"])
                    cursor = page.get("nextCursor")
                    if cursor is None:
                        self._catalog = tuple(names)
                        return names
                    if not isinstance(cursor, str) or not cursor or len(cursor) > 1024 or cursor in seen:
                        raise ProtocolError("invalid cursor")
                    seen.add(cursor)
                    params = {"cursor": cursor}
                raise ProtocolError("catalog page limit")
            except BaseException:
                self.close()
                raise

    def call_tool(self, tool, args):
        return self.call_tool_cancel(tool, args, None)

    def call_tool_cancel(self, tool, args, cancel):
        with self._lock:
            if not self._ready or self._closed.is_set() or self._catalog is None or tool not in self._catalog:
                raise PermissionError("tool unavailable")
            try:
                result = self._request("tools/call", {"name": tool, "arguments": args}, cancel)
                if (type(result.get("content")) is not list or len(result["content"]) > 128
                        or any(type(item) is not dict or not isinstance(item.get("type"), str)
                               for item in result["content"])
                        or ("isError" in result and type(result["isError"]) is not bool)
                        or ("structuredContent" in result and type(result["structuredContent"]) is not dict)):
                    raise ProtocolError("invalid tool result")
                return result
            except ProtocolError:
                self.close()
                raise
