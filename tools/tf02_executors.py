"""TF02 native CLI metadata + existing A03/A06 composition.

Private Host API. No startup inference, credential-file reads, login, account
switch, paid fallback, user DB migration or implicit probe. A metadata refresh
is an explicit, authority-guarded read operation, not an execution grant.
The installed CLI contracts do not attest tool-free execution or actual per-turn
model/account, so native collaboration is deliberately ineligible.
"""
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
from pathlib import Path
import queue
import re
import subprocess
import threading
import time
import uuid

from .activation_a03_executors import Capability, ExecutorRegistry, ROUTES
from .execution_manager import spawn_guarded, drain_process, subscription_env, ProcessCleanupUncertain
from .provider_paths import resolve_codex, resolve_agy, windows_known_folders

NATIVE = {"codex": resolve_codex, "antigravity-cli": resolve_agy}
MODEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
MAX_LINE = 1024 * 1024
MAX_MODELS = 1000
MAX_PAGES = 10
TTL = 120
BLOCKERS = ("account_slot_identity_unverified", "subscription_entitlement_unverified",
            "no_paid_fallback_unverified", "tool_free_mode_unverified",
            "provider_deadline_unverified", "no_hidden_retry_unverified",
            "actual_model_terminal_schema_unverified")


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode("ascii")).hexdigest()


@dataclass(frozen=True)
class NativeProfile:
    provider: str
    profile_id: str
    binary: str
    binary_sha256: str


def profile(provider):
    """Same environment and resolver as ordinary chat; no alternate-user search.

    Profile ID distinguishes the active process's provider home and binary.
    It is not an authenticated account identity; neither paths nor env values
    are returned in the public projection. Explicit bridge override is honored.
    """
    if provider not in NATIVE:
        raise ValueError("unsupported provider")
    # Use the same dynamic resolver and subscription environment at refresh
    # and launch; no discovery from a different Windows user's credentials.
    path = NATIVE[provider]()
    if not path:
        return None
    binary = Path(path).resolve(strict=True)
    if not binary.is_file() or binary.suffix.lower() != ".exe":
        return None
    with binary.open("rb") as f:
        binary_sha = hashlib.file_digest(f, "sha256").hexdigest()
    env = subscription_env()
    # These are location metadata only, never secret env values.
    keys = ("USERPROFILE", "LOCALAPPDATA", "APPDATA", "HOME", "CODEX_HOME",
            "XDG_CONFIG_HOME", "XDG_DATA_HOME")
    fingerprint = _digest([provider, str(binary), binary_sha,
                           [(k, env.get(k)) for k in keys],
                           sorted(windows_known_folders().items())])
    return NativeProfile(provider, fingerprint, str(binary), binary_sha)


@dataclass(frozen=True)
class Metadata:
    provider: str
    account: str
    profile_id: str
    binary_sha256: str
    observation_id: str
    observed_at: float
    models: tuple
    auth_mode: str | None = None
    plan_type: str | None = None
    quota_source: str | None = None
    # Only stable, sanitized quota windows, not provider account/email/credits balance.
    quota_windows: tuple = ()


def _models(rows, *, codex):
    if not isinstance(rows, list):
        raise ValueError("invalid model catalog")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("invalid model item")
        if codex and row.get("hidden") is True:
            continue
        mid = row.get("model" if codex else "id")
        label = row.get("displayName" if codex else "name")
        if not isinstance(mid, str) or not MODEL.fullmatch(mid):
            raise ValueError("invalid exact model ID")
        if not isinstance(label, str) or not label or len(label) > 256:
            label = mid
        if mid in result and result[mid] != label:
            raise ValueError("conflicting model ID")
        result[mid] = label
        if len(result) > MAX_MODELS:
            raise ValueError("model catalog too large")
    return tuple(sorted(result.items()))


def _codex_account(result):
    """Official GetAccountResponse, no refreshToken and no raw email retained."""
    if not isinstance(result, dict):
        raise ValueError("invalid account response")
    account = result.get("account")
    if not isinstance(account, dict):
        return None, None
    if account.get("type") == "chatgpt":
        plan = account.get("planType")
        return "chatgpt_subscription", plan if isinstance(plan, str) and MODEL.fullmatch(plan) else None
    if account.get("type") == "apiKey":
        return "api_key", None
    return None, None


def _quota_windows(result):
    """Official percent windows only. No conversion to tokens or eligibility."""
    if not isinstance(result, dict):
        return ()
    windows = {}
    buckets = result.get("rateLimitsByLimitId") or {}
    if not isinstance(buckets, dict):
        raise ValueError("invalid quota bucket map")
    sources = list(buckets.items())
    primary = result.get("rateLimits")
    if isinstance(primary, dict):
        sources.append((primary.get("limitId") or "codex", primary))
    for key, bucket in sources:
        if not isinstance(bucket, dict):
            raise ValueError("invalid quota bucket")
        key = bucket.get("limitId") or key
        if not isinstance(key, str) or not MODEL.fullmatch(key):
            raise ValueError("invalid quota bucket ID")
        for kind in ("primary", "secondary"):
            w = bucket.get(kind)
            if not isinstance(w, dict):
                continue
            p, d, r = (w.get(k) for k in ("usedPercent", "windowDurationMins", "resetsAt"))
            if type(p) not in (int, float) or not 0 <= p <= 100:
                p = None
            if type(d) is not int or d <= 0:
                d = None
            if type(r) is not int or r <= 0:
                r = None
            value = (key, kind, p, d, r)
            if (key, kind) in windows and windows[key, kind] != value:
                raise ValueError("conflicting quota windows")
            windows[key, kind] = value
    return tuple(windows[k] for k in sorted(windows))



class MetadataRejected(RuntimeError):
    """Explicit official RPC rejection; transport uncertainty is separate."""


class _MetadataProcess:
    """Bounded official stdio read-only process, existing Windows Job guard.

    Never exposes raw account responses, stderr, prompt or arbitrary RPC.
    A failed cleanup is propagated, not converted into a successful probe.
    """
    def __init__(self, args, workspace, deadline, cancel, *, interactive):
        self.deadline, self.cancel = deadline, cancel
        self.events = queue.Queue(maxsize=64)
        self.stop = threading.Event()
        self.p, self.job = spawn_guarded(
            args, cwd=workspace, env=subscription_env(),
            stdin=subprocess.PIPE if interactive else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            encoding="utf-8", errors="strict")
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.writer = None

    def _put(self, value):
        while not self.stop.is_set():
            try:
                self.events.put(value, timeout=.05)
                return
            except queue.Full:
                pass

    def _read(self):
        try:
            while not self.stop.is_set():
                line = self.p.stdout.readline(MAX_LINE + 1)
                if not line:
                    break
                if len(line) > MAX_LINE:
                    self._put(ValueError("metadata line overflow"))
                    return
                self._put(line)
        except (OSError, ValueError, UnicodeError):
            self._put(ValueError("metadata pipe failed"))
        finally:
            self._put(None)

    def __enter__(self):
        try:
            self.reader.start()
        except BaseException:
            self.__exit__(None, None, None)
            raise
        return self

    def check(self):
        if self.cancel.is_set() or time.monotonic() >= self.deadline:
            raise TimeoutError("metadata cancelled or expired")

    def line(self):
        while True:
            self.check()
            try:
                value = self.events.get(timeout=.05)
            except queue.Empty:
                continue
            if isinstance(value, Exception):
                raise value
            return value

    def send(self, message):
        self.check()
        # Small fixed requests; no user text or credentials in stdio.
        done = threading.Event()
        errors = []
        def write():
            try:
                self.p.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
                self.p.stdin.flush()
            except (OSError, ValueError) as exc:
                errors.append(exc)
            finally:
                done.set()
        self.writer = threading.Thread(target=write, daemon=True)
        self.writer.start()
        while not done.wait(.05):
            self.check()
        self.writer.join(timeout=1)
        if self.writer.is_alive() or errors:
            raise RuntimeError("metadata write failed")
        self.check()

    def rpc(self, rid, method, params=None):
        msg = {"id": rid, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        for _ in range(256):
            line = self.line()
            if line is None:
                break
            obj = json.loads(line)
            if not isinstance(obj, dict):
                raise ValueError("invalid RPC envelope")
            if obj.get("id") == rid:
                if "error" in obj:
                    raise MetadataRejected("official metadata RPC rejected")
                if not isinstance(obj.get("result"), dict):
                    raise ValueError("invalid official metadata response")
                return obj["result"]
            if "id" in obj:
                raise RuntimeError("unexpected RPC request or response")
        raise RuntimeError("metadata response unavailable")

    def __exit__(self, *_):
        self.stop.set()
        drained = drain_process(self.p, self.job)
        if self.reader.ident is not None:
            self.reader.join(timeout=1)
        if self.writer is not None and self.writer.ident is not None:
            self.writer.join(timeout=1)
        if not drained or self.reader.is_alive() or (self.writer is not None and self.writer.is_alive()):
            raise ProcessCleanupUncertain("metadata process cleanup uncertain")
        for stream in (self.p.stdin, self.p.stdout, self.p.stderr):
            if stream is not None and not stream.closed:
                try:
                    stream.close()
                except (OSError, ValueError) as exc:
                    raise ProcessCleanupUncertain("metadata pipe close failed") from exc


def _codex_metadata(p, workspace, deadline, cancel):
    with _MetadataProcess([p.binary, "app-server", "--listen", "stdio://"],
                          workspace, deadline, cancel, interactive=True) as proc:
        proc.rpc(1, "initialize", {"clientInfo": {"name": "yonglink_metadata", "version": "0.1.0"}})
        proc.send({"method": "initialized"})
        rows, seen, cursor = [], set(), None
        for i in range(MAX_PAGES):
            params = {"limit": 100}
            if cursor is not None:
                params["cursor"] = cursor
            page = proc.rpc(2+i, "model/list", params)
            data = page.get("data")
            if not isinstance(data, list) or len(rows)+len(data) > MAX_MODELS:
                raise ValueError("invalid model page")
            rows.extend(data)
            cursor = page.get("nextCursor")
            if cursor is None:
                break
            if not isinstance(cursor, str) or not cursor or len(cursor)>512 or cursor in seen:
                raise ValueError("invalid model cursor")
            seen.add(cursor)
        else:
            raise ValueError("incomplete model catalog")
        try:
            auth, plan = _codex_account(proc.rpc(100, "account/read", {"refreshToken": False}))
        except MetadataRejected:
            auth, plan = None, None
        # Explicit read rejection must not erase a valid catalog. Transport
        # failures or cleanup uncertainty invalidate the entire observation.
        try:
            quotas = _quota_windows(proc.rpc(101, "account/rateLimits/read"))
            source = "official_codex_account_rate_limits_read"
        except MetadataRejected:
            quotas, source = (), None
        return _models(rows, codex=True), auth, plan, source, quotas


def _agy_metadata(p, workspace, deadline, cancel):
    with _MetadataProcess([p.binary, "models"], workspace, deadline, cancel, interactive=False) as proc:
        rows = []
        for _ in range(MAX_MODELS + 16):
            line = proc.line()
            if line is None:
                break
            if "\t" in line:
                mid, name = line.rstrip("\r\n").split("\t", 1)
                rows.append({"id": mid.strip(), "name": name.strip()})
        else:
            raise ValueError("incomplete model catalog")
        while proc.p.poll() is None:
            proc.check()
            time.sleep(.05)
        if proc.p.returncode:
            raise RuntimeError("official model list failed")
        return _models(rows, codex=False), None, None, None, ()


class NativeObservations:
    """One instance per persistent Host; snapshots are local, not grant material."""
    def __init__(self, *, metadata_gate, clock=time.time):
        if not callable(metadata_gate):
            raise TypeError("trusted metadata authority required")
        self._gate, self._clock = metadata_gate, clock
        self._snapshots = {}
        self._lock = threading.Lock()
        self._refresh_lock = threading.Lock()

    def refresh(self, provider, account, workspace, *, cancel):
        """Explicit Host probe only, outside UI reads; gate must hold global lease.

        Does not refresh tokens, infer, switch profiles or read private files.
        metadata_gate(provider, account, NativeProfile, absolute_workspace)
        must positively approve the executable hash/path, selected slot and
        scope under the global lease. The caller owns the lease throughout and
        reconciles ProcessCleanupUncertain. Never run as an automatic retry.
        """
        if provider not in NATIVE or not isinstance(account, str) or not MODEL.fullmatch(account):
            raise ValueError("invalid provider or slot")
        root = str(Path(workspace).resolve(strict=True))
        if not Path(root).is_dir():
            raise ValueError("invalid workspace")
        key = (provider, account)
        if not self._refresh_lock.acquire(blocking=False):
            raise RuntimeError("metadata refresh already active")
        try:
            # Never reuse stale metadata after a failed/revoked refresh.
            with self._lock:
                # The CLI profile can switch authenticated accounts without
                # changing executable/home. Invalidate other local aliases too.
                for old in tuple(self._snapshots):
                    if old[0] == provider:
                        self._snapshots.pop(old, None)
            p = profile(provider)
            if p is None:
                raise FileNotFoundError("native CLI not resolved in current profile")
            if cancel.is_set() or self._gate(provider, account, p, root) is not True:
                raise PermissionError("metadata authority denied")
            read = _codex_metadata if provider == "codex" else _agy_metadata
            models, auth, plan, source, quotas = read(p, root, time.monotonic()+30, cancel)
            if cancel.is_set() or profile(provider) != p or self._gate(provider, account, p, root) is not True:
                raise PermissionError("metadata profile or authority changed")
            m = Metadata(provider, account, p.profile_id, p.binary_sha256, uuid.uuid4().hex,
                         self._clock(), models, auth, plan, source, quotas)
            with self._lock:
                self._snapshots[key] = m
            return m
        finally:
            self._refresh_lock.release()

    def current(self, provider, account):
        with self._lock:
            m = self._snapshots.get((provider, account))
        if m is None or not m.observed_at <= self._clock() < m.observed_at + TTL:
            return None
        try:
            p = profile(provider)
        except (OSError, ValueError):
            return None
        if p is None or (p.profile_id, p.binary_sha256) != (m.profile_id, m.binary_sha256):
            return None
        return m

    def readiness(self, provider, account, model):
        m = self.current(provider, account)
        reasons = list(BLOCKERS)
        if m is None:
            reasons.insert(0, "profile_metadata_missing_or_stale")
        elif not any(mid == model for mid, _ in m.models):
            reasons.insert(0, "exact_model_not_listed")
        if not model:
            reasons.insert(0, "default_model_is_not_exact")
        return {"provider": provider, "account": account, "model": model,
                "eligible": False, "reasons": tuple(reasons),
                "observation_id": m.observation_id if m else None,
                "expires_at": m.observed_at+TTL if m else None,
                "profile_id": m.profile_id if m else None,
                "binary_sha256": m.binary_sha256 if m else None,
                "listed": bool(m and any(mid == model for mid, _ in m.models)),
                "auth_mode_observed": m.auth_mode if m else None,
                "plan_type_observed": m.plan_type if m else None,
                "quota_source": m.quota_source if m else None,
                "quota_windows": m.quota_windows if m else (),
                "identity_verified": False, "entitlement_verified": False,
                "no_paid_fallback_verified": False, "tool_free_verified": False,
                "request_limit": None, "timeout_limit_seconds": None, "hard_token_cap": None,
                "actual_model_verified": False}

    def observe(self, request, binding):
        m = self.current(request.provider, request.account)
        expected = ROUTES.get(request.provider, (None, None))[1]
        return Capability(*request.identity, m.auth_mode if m and m.auth_mode else "unknown",
            authenticated=bool(m and expected and m.auth_mode == expected),
            listed=bool(m and any(mid == request.model for mid, _ in m.models)),
            runnable=False, verified=False, billing="unknown", entitlement_verified=False,
            identity_verified=False, isolation_verified=False,
            observation_id=m.observation_id if m else "metadata-unavailable",
            expires_at=m.observed_at+TTL if m else self._clock(),
            binary_sha256=m.binary_sha256 if m else None)


def verify_native_terminal(request, binding, capability, terminal_event, status):
    """Installed schemas do NOT prove actual per-turn model + account identity.

    Codex Turn.model is absent; Thread.model is configured, not turn telemetry.
    agy result usage/status is not independently attested model/account. Do not
    infer identity from argv, UI slot, thread model, status or arbitrary fields.
    Future qualified official schema must be implemented and reviewed here.
    """
    return None


def install(manager, catalog, *, authorize, manual_gate, metadata_gate, clock=time.time):
    """Register concrete observer and verifier on the EXISTING A06 manager.

    Call once during persistent Host startup, before dispatch, not per read.
    No new queue/DB/manager or public IPC. The existing A06 dispatch path owns
    the only usage record and durable execution binding. All ordinary native
    routes through this manager now require its existing shared manual authority.
    LEAD must route C#/legacy/mobile entrypoints to this same authority.
    """
    from .execution_manager import ExecutionManager
    if not isinstance(manager, ExecutionManager):
        raise TypeError("existing A06 manager required")
    if manager.executor_registry is not None or (manager.manual_gate is not None and manager.manual_gate is not manual_gate):
        raise RuntimeError("execution authority already configured")
    if not callable(authorize) or not callable(manual_gate):
        raise TypeError("trusted Host authority required")
    observations = NativeObservations(metadata_gate=metadata_gate, clock=clock)
    registry = ExecutorRegistry(catalog, observe=observations.observe,
        authorize=authorize, cli_terminal_verifier=verify_native_terminal,
        cli_route_ready=lambda _: False, clock=clock)
    manager.manual_gate = manual_gate
    manager.executor_registry = registry
    return observations


class NativeExecutor:
    """TF01 bootstrap executor. One instance for one persistent host.

    The current native transport is NOT qualified for text collaboration.
    Authority/absence proofs are private host-side ports, not IPC flags.
    The absence of cross-entrypoint evidence prevents all live dispatch,
    including implicit legacy quota probes. No fixture transport is exposed
    by this production object.
    """
    def __init__(self, catalog, *, lookup_manual_grant=None, verify_execution=None,
                 verify_route_coverage=None, prove_absence=None,
                 verify_account_observation=None, clock=time.time):
        from .provider_registry import ProviderRegistry
        if not isinstance(catalog, ProviderRegistry):
            raise TypeError("trusted provider catalog required")
        self.catalog = catalog
        self.lookup_manual_grant = lookup_manual_grant
        self.verify_execution = verify_execution
        self.verify_route_coverage = verify_route_coverage
        self.prove_absence = prove_absence
        self.verify_account_observation = verify_account_observation
        self._account_grants = {}
        self._account_lock = threading.Lock()
        self.clock = clock
        self.host = self.manager = self.observations = None
        self._metadata_scope = None
        self._metadata_uncertain = False

    def collector(self, provider, account=None):
        if account is None:
            raise RuntimeError("explicit account-bound metadata authority required")
        return self.collect_account(provider, account)

    def collect_account(self, provider, account):
        """Read a previously approved, independently account-bound observation.

        No provider launch, no timestamp refresh, no alternate slot, no
        entitlement promotion. Identity verifier must independently establish
        current authenticated account and exact observation/grant; local slot,
        email/plan labels, profile hash and model listing are insufficient.
        UsageManager serializes acceptance and rejects reused observations.
        """
        if not self._coverage(self.host) or not callable(self.verify_account_observation):
            raise PermissionError("independent account observation proof unavailable")
        key = (provider, account)
        with self._account_lock:
            scope = self._account_grants.get(key)
            m = self.observations.current(provider, account)
            if scope is None or m is None or scope[0] != m.observation_id:
                raise PermissionError("account observation missing or stale")
            _, grant_ref, binding = scope
            grant = self.host.authority.grant(grant_ref)
            lease = self.host.authority.lease()
            if (not lease or grant["purpose"] != "manual" or grant["binding"] != binding
                    or any(binding.get(k) != getattr(m,k) for k in
                           ("provider","account","profile_id","binary_sha256"))
                    or binding.get("route") != "provider-metadata"
                    or self.host.authority.enabled()[0] != 1
                    or self.verify_account_observation(m, binding, grant_ref, lease) is not True
                    or self.observations.current(provider, account) != m
                    or self.host.authority.grant(grant_ref) != grant
                    or self.host.authority.lease() != lease
                    or self.host.authority.enabled()[0] != 1
                    or not self._coverage(self.host)):
                raise PermissionError("account observation authority changed")
            # Current Antigravity models command has no quota identity evidence.
            if (provider != "codex" or m.auth_mode != "chatgpt_subscription"
                    or m.quota_source != "official_codex_account_rate_limits_read"
                    or not m.quota_windows):
                raise PermissionError("account quota observation unavailable")
            buckets = {}
            for pool, kind, used, minutes, reset in m.quota_windows:
                if used is None or minutes is None or reset is None:
                    raise PermissionError("incomplete quota window")
                buckets.setdefault(pool, {"limitId": pool})[kind] = {
                    "usedPercent": used, "windowDurationMins": minutes, "resetsAt": reset}
            return {"status": "ok", "provider": provider, "account": account,
                    "identity_verified": True, "profile_id": m.profile_id,
                    "observation_id": m.observation_id, "quota_source": m.quota_source,
                    "observedAt": dt.datetime.fromtimestamp(m.observed_at, dt.timezone.utc).isoformat(),
                    "rateLimitsByLimitId": buckets}

    def make_manager(self, usage, host):
        from .execution_manager import ExecutionManager
        if self.manager is not None:
            raise RuntimeError("executor already bound to persistent host")
        self.host = host
        manager = ExecutionManager(usage)
        self.observations = install(manager, self.catalog,
            authorize=self._authorize_registry, manual_gate=self._manual_gate,
            metadata_gate=self._metadata_gate, clock=self.clock)
        self.manager = manager
        usage.account_collector = self.collect_account
        return manager

    def readiness(self, provider, account, model):
        if self.observations is None:
            raise RuntimeError("executor not registered")
        return self.observations.readiness(provider, account, model)

    def authorize_text(self, attempt, material):
        try:
            request = material["request"]
            if attempt.stage not in ("plan", "implement", "review"):
                return False
            if request["provider"] not in NATIVE or not request["model"]:
                return False
            facts = self.readiness(request["provider"], request["account"], request["model"])
            # No current native implementation supplies the mandatory facts.
            # A listed model or observed subscription does not imply readiness.
            return facts["eligible"] is True and self._coverage(self.host)
        except (AttributeError, KeyError, RuntimeError, TypeError, ValueError):
            return False

    def _authorize_registry(self, request, binding, capability, phase):
        # There is no qualified native text route. Even a manufactured
        # Capability passed by a caller cannot authorize native inference.
        return False

    def _coverage(self, host):
        if host is not self.host or self.manager is None or self._metadata_uncertain:
            return False
        # LEAD must positively prove all direct/legacy/mobile/probe entrypoints
        # are coordinated by the same persistent authority. No default True.
        try:
            return (callable(self.verify_route_coverage)
                    and self.verify_route_coverage(host) is True)
        except Exception:
            return False

    def _manual_gate(self, request, route_id):
        if (not self._coverage(self.host) or not callable(self.lookup_manual_grant)
                or not callable(self.verify_execution)):
            raise PermissionError("shared manual authority not qualified")
        grant = self.lookup_manual_grant(request, route_id)
        if not isinstance(grant, str):
            raise PermissionError("exact manual grant unavailable")
        return self.host.manager_manual_gate(request, route_id, grant_ref=grant,
                                             verify_execution=self.verify_execution)

    def _metadata_gate(self, provider, account, native_profile, workspace):
        from .t023_wiring import fingerprint
        scope = self._metadata_scope
        if scope is None or not self._coverage(self.host):
            return False
        owner, grant, binding = scope
        if binding != dict(route="provider-metadata", provider=provider, account=account,
                           profile_id=native_profile.profile_id, binary_sha256=native_profile.binary_sha256,
                           workspace=workspace):
            return False
        return (self.host.authority.lease() == (owner, fingerprint(binding))
                and self.host.manual_launch_allowed(binding, grant, owner))

    def refresh_metadata(self, provider, account, workspace, *, grant_ref, cancel):
        """Explicit approved metadata operation under existing Host manual lease.

        Grant binding = metadata_binding(...). No native auth change, inference
        or raw credential reads. Uncertain cleanup retains authority lease.
        Phase D/authorized metadata only; no automatic invocation.
        """
        if not self._coverage(self.host):
            raise PermissionError("shared metadata authority not qualified")
        binding = self.metadata_binding(provider, account, workspace)
        with self.host.manual_lease(binding, grant_ref) as owner:
            self._metadata_scope = (owner, grant_ref, binding)
            try:
                with self._account_lock:
                    for old in tuple(self._account_grants):
                        if old[0] == provider:
                            self._account_grants.pop(old, None)
                m = self.observations.refresh(provider, account, workspace, cancel=cancel)
                with self._account_lock:
                    self._account_grants[provider, account] = (m.observation_id, grant_ref, binding)
                return m
            except ProcessCleanupUncertain:
                self._metadata_uncertain = True
                raise
            finally:
                self._metadata_scope = None

    @staticmethod
    def metadata_binding(provider, account, workspace):
        if provider not in NATIVE or not isinstance(account, str) or not MODEL.fullmatch(account):
            raise ValueError("invalid metadata scope")
        p = profile(provider)
        if p is None:
            raise FileNotFoundError("native CLI unresolved")
        root = Path(workspace).resolve(strict=True)
        if not root.is_dir():
            raise ValueError("invalid metadata workspace")
        return dict(route="provider-metadata", provider=provider, account=account,
                    profile_id=p.profile_id, binary_sha256=p.binary_sha256, workspace=str(root))

    def reconcile_global(self, host):
        from .process_guard import worker_lease
        if not self._coverage(host) or host.manager is not self.manager:
            return False
        try:
            # Lock order matches dispatch_runtime. Quarantine and pending rows
            # are not interpreted as absent workers.
            with worker_lease(host.queue.path), worker_lease(self.manager.usage.path):
                self.manager.assert_dispatch_available()
            return True
        except (OSError, RuntimeError, ValueError):
            return False

    def verify_absent(self, owner, binding, host):
        # Worker lock or terminal DB status alone is not proof that a remote
        # request or a process outside the shared authority is absent.
        if not self.reconcile_global(host) or not callable(self.prove_absence):
            return False
        try:
            return (host.authority.lease() == (owner, binding)
                    and self.prove_absence(owner, binding, host) is True)
        except Exception:
            return False

    def verify_terminal(self, attempt, receipt, material):
        # No qualified native schema; TF01 itself handles not_dispatched.
        # In particular do not accept runtime_receipt.process_absent (local
        # accounting boundary) as independent provider identity evidence.
        return False

    def verified_observed(self, attempt, receipt, material):
        """TF03 usage port: no independently verified remote count/time."""
        return None

    def verify_output(self, attempt, receipt, result, material):
        if not self.verify_terminal(attempt, receipt, material):
            return False
        text = result.get("output_text")
        return (isinstance(text, str) and 0 < len(text) <= 16000
                and result.get("status") == "completed"
                and result.get("id") == receipt.get("execution_id")
                and result.get("usage_id") == receipt.get("usage_id")
                and hashlib.sha256(text.encode("utf-8")).hexdigest() == result.get("output_sha256"))
