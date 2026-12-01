"""T018 trusted host authorization. No external server or OS sandbox claim."""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import threading
import time
import uuid

NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
EFFECTS = ("read_file", "write_file", "terminal", "network")
DEVICES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {
    prefix + str(i) for prefix in ("COM", "LPT") for i in range(1, 10)
} | {prefix + i for prefix in ("COM", "LPT") for i in "¹²³"}


def name(x):
    if not isinstance(x, str) or not NAME.fullmatch(x):
        raise ValueError("identifier")
    return x


def canonical(value):
    raw = json.dumps(value, ensure_ascii=True, sort_keys=True,
                     separators=(",", ":"), allow_nan=False)
    if len(raw) > 16384:
        raise ValueError("payload too large")
    return raw


def sha(value):
    return hashlib.sha256(canonical(value).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class ToolSpec:
    name: str
    effect: str


@dataclass
class _Connection:
    generation: str
    adapter: object
    policies: dict
    revoked: threading.Event = field(default_factory=threading.Event)
    gate: threading.Lock = field(default_factory=threading.Lock)
    ready: bool = False
    close_gate: threading.Lock = field(default_factory=threading.Lock)
    cleaned: bool = False


class _Cancel:
    def __init__(self, *events):
        self.events = events

    def is_set(self):
        return any(event is not None and event.is_set() for event in self.events)


class McpManager:
    """Trusted local registry. connect() is an internal fixture seam, not IPC."""
    def __init__(self):
        self._servers = {}
        self._lock = threading.RLock()

    @staticmethod
    def permissions():
        # Independent capability classes; no approval can override this gate.
        return {effect: ("trusted_fixture_only" if effect == "read_file"
                         else "blocked_os_isolation_unverified") for effect in EFFECTS}

    def connect_fixture(self, server, *, approved=False, timeout=5):
        from .t018_mcp import FixtureStdio, McpClient
        name(server)
        if approved is not True:
            raise PermissionError("server approval required")
        # Validate timeout before spawning a fixture.
        import math
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 30:
            raise ValueError("timeout")
        adapter = McpClient(FixtureStdio(approved=True), timeout=timeout)
        try:
            self.connect(server, adapter, [ToolSpec("read", "read_file")], approved=True)
        except BaseException:
            adapter.close()
            raise

    def connect(self, server, adapter, allowed, *, approved=False):
        if approved is not True:
            raise PermissionError("server approval required")
        name(server)
        allowed = tuple(allowed)
        if not allowed or len(allowed) > 64 or any(type(s) is not ToolSpec for s in allowed):
            raise ValueError("local policy required")
        policies = {name(s.name): s for s in allowed}
        if len(policies) != len(allowed) or any(s.effect != "read_file" for s in allowed):
            raise PermissionError("only read-only fixture policy enabled")
        entry = _Connection(uuid.uuid4().hex, adapter, policies)
        with self._lock:
            if server in self._servers or len(self._servers) >= 16:
                raise RuntimeError("server already registered or limit reached")
            self._servers[server] = entry
        try:
            advertised = adapter.list_tools()
            if (not isinstance(advertised, list) or len(advertised) > 128
                    or any(not isinstance(n, str) or not NAME.fullmatch(n) for n in advertised)
                    or len(set(advertised)) != len(advertised)):
                raise ValueError("invalid tool catalog")
            if not set(policies) <= set(advertised):
                raise ValueError("approved tool missing")
            with self._lock:
                if self._servers.get(server) is not entry or entry.revoked.is_set():
                    raise PermissionError("connection revoked")
                entry.ready = True
        except BaseException:
            self._retire(server, entry)
            raise

    def _retire(self, server, entry):
        with self._lock:
            entry.revoked.set()
            entry.ready = False
        # Keep failed cleanup registered (not usable) until explicit retry.
        with entry.close_gate:
            if not entry.cleaned:
                entry.adapter.close()
                entry.cleaned = True
        with self._lock:
            if self._servers.get(server) is entry:
                self._servers.pop(server)

    def disconnect(self, server):
        with self._lock:
            entry = self._servers.get(server)
            if entry:
                entry.revoked.set()
                entry.ready = False
        if entry:
            self._retire(server, entry)

    def catalog(self):
        with self._lock:
            return [{"server": server, "generation": entry.generation,
                     "state": "ready" if entry.ready else "unavailable",
                     "tools": [{"name": s.name, "effect": s.effect}
                               for s in entry.policies.values()] if entry.ready else []}
                    for server, entry in self._servers.items()]

    def policy(self, server, tool):
        with self._lock:
            entry = self._servers.get(server)
            if not entry or not entry.ready or entry.revoked.is_set() or tool not in entry.policies:
                raise PermissionError("tool not enabled")
            return entry.generation, entry.policies[tool]

    def call(self, server, tool, args, generation, *, cancel=None):
        from .t018_mcp import McpClient, RpcError
        with self._lock:
            current, _ = self.policy(server, tool)
            if current != generation:
                raise PermissionError("connection changed")
            entry = self._servers[server]
            if not entry.gate.acquire(blocking=False):
                raise RuntimeError("server busy")
        signal = _Cancel(entry.revoked, cancel)
        try:
            if signal.is_set():
                raise PermissionError("call revoked")
            try:
                if isinstance(entry.adapter, McpClient):
                    result = entry.adapter.call_tool_cancel(tool, args, signal)
                else:
                    # Historical trusted in-process fixture only; no cancellation
                    # or time bound can be imposed on arbitrary Python callbacks.
                    result = entry.adapter.call_tool(tool, args)
                bounded = json.loads(canonical(result))
            except RpcError:
                raise
            except BaseException:
                self._retire(server, entry)
                raise
            with self._lock:
                if signal.is_set() or self.policy(server, tool)[0] != generation:
                    raise PermissionError("call revoked")
                return bounded
        finally:
            entry.gate.release()


class ToolBroker:
    def __init__(self, manager):
        self.manager = manager
        self._grants = {}
        self._active = {}
        self._lock = threading.Lock()
        self._epoch = 0

    @staticmethod
    def _check_component(path):
        st = path.lstat()
        if path.is_symlink() or getattr(st, "st_file_attributes", 0) & 0x400:
            raise PermissionError("link/reparse point")
        return st

    @staticmethod
    def _scope(root, args):
        if type(args) is not dict or set(args) != {"path"}:
            raise ValueError("typed read_file arguments")
        rel = args["path"]
        if (not isinstance(rel, str) or not rel or len(rel) > 1024
                or any(ord(c) < 32 or c in ':\\<>|?*"' for c in rel)):
            raise PermissionError("invalid relative path")
        parts = rel.split("/")
        if any(p in ("", ".", "..") or p.rstrip(" .") != p or p.casefold() == ".git"
               or p.split(".")[0].rstrip(" ").upper() in DEVICES for p in parts):
            raise PermissionError("path outside allowed scope")
        root = Path(root).absolute()
        for item in (*reversed(root.parents), root):
            ToolBroker._check_component(item)
        root = root.resolve(strict=True)
        if not root.is_dir():
            raise ValueError("workspace")
        cur = root
        for part in parts:
            cur = cur / part
            st = ToolBroker._check_component(cur)
        actual = cur.resolve(strict=True)
        if not actual.is_relative_to(root) or not actual.is_file() or st.st_nlink != 1:
            raise PermissionError("path outside allowed scope or hardlink")
        # Not a security boundary: concurrent rename, alias and OS permissions
        # require a separate verified sandbox before external execution.
        return str(root), str(actual)

    def preview(self, job, server, tool, args, root):
        name(job)
        name(server)
        name(tool)
        generation, spec = self.manager.policy(server, tool)
        if spec.effect != "read_file":
            raise PermissionError("effect not enabled")
        workspace, path = self._scope(root, args)
        return dict(job=job, server=server, tool=tool, effect=spec.effect,
                    generation=generation, workspace=workspace, path=path,
                    args=json.loads(canonical(args)))

    def authorize(self, job, server, tool, args, root, *, expected_sha256, approved=False):
        if approved is not True:
            raise PermissionError("tool approval required")
        with self._lock:
            epoch = self._epoch
        p = self.preview(job, server, tool, args, root)
        if sha(p) != expected_sha256:
            raise PermissionError("preview changed")
        with self._lock:
            if epoch != self._epoch:
                raise PermissionError("approval revoked")
            t = time.monotonic()
            self._grants = {k: v for k, v in self._grants.items() if v[1] > t}
            if len(self._grants) >= 64:
                raise RuntimeError("too many pending grants")
            token = uuid.uuid4().hex
            self._grants[token] = (expected_sha256, t + 120, job, server)
        return token

    def revoke(self, *, job=None, server=None):
        if job is not None:
            name(job)
        if server is not None:
            name(server)
        def matches(j, s):
            return (job is None or j == job) and (server is None or s == server)
        with self._lock:
            self._epoch += 1
            self._grants = {k: v for k, v in self._grants.items() if not matches(v[2], v[3])}
            for j, s, event in self._active.values():
                if matches(j, s):
                    event.set()

    def invoke(self, token, job, server, tool, args, root, *, cancel=None):
        with self._lock:
            grant = self._grants.pop(token, None)
            if not grant or grant[1] <= time.monotonic():
                raise PermissionError("missing or expired single-use grant")
            if len(self._active) >= 16:
                raise RuntimeError("too many active calls")
            event = threading.Event()
            self._active[token] = (grant[2], grant[3], event)
        signal = _Cancel(event, cancel)
        try:
            p = self.preview(job, server, tool, args, root)
            if sha(p) != grant[0] or signal.is_set():
                raise PermissionError("approved call changed or revoked")
            result = self.manager.call(server, tool, {"path": p["path"]},
                                       p["generation"], cancel=signal)
            with self._lock:
                if signal.is_set():
                    raise PermissionError("call revoked")
                return {"trust": "untrusted_tool_data", "result": result}
        finally:
            with self._lock:
                self._active.pop(token, None)
