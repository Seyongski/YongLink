"""T023 Activation provider port v1. Trusted in-process API, not public IPC.

A01 owns grants/material and the global lease; A02 owns policy/reservation;
A06 owns durable dispatch and accounting. No adapter starts its own job or
writes a second usage record. Existing legacy paths remain unchanged.
"""
from dataclasses import dataclass
from pathlib import Path
import hashlib
import json
import re
import time
from typing import Callable

from .provider_registry import ProviderRegistry
from .execution_manager import EventParser, build_command, preflight, run_process
from .usage_manager import TOKEN_FIELDS, token

VERSION = 1
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
SHA = re.compile(r"[0-9a-f]{64}\Z")
ROUTES = {
    "codex": ("codex_app_server", "chatgpt_subscription"),
    "antigravity-cli": ("antigravity_cli", "google_account"),
    "chatgpt": ("chatgpt_official", "eligible_subscription"),
    "gemini-cli": ("gemini_cli", None),
    "claude-code": ("claude_cli", None),
}
AI_STAGES = {"plan", "implement", "review", "repair"}
SOURCES = {"codex": "official_codex_events",
           "antigravity-cli": "official_headless_json",
           "chatgpt": "official_siwc_responses"}


def _id(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("invalid identity")
    return value


def _sha(value):
    if not isinstance(value, str) or not SHA.fullmatch(value):
        raise ValueError("invalid digest")
    return value


@dataclass(frozen=True)
class Request:
    provider: str
    account: str
    model: str
    prompt: str
    workspace: str
    timeout: int

    def __post_init__(self):
        for value in (self.provider, self.account, self.model):
            _id(value)
        if self.provider == "chatgpt" and not re.fullmatch(r"siwc-[0-9a-f]{64}", self.account):
            raise ValueError("invalid ChatGPT account slot")
        if not isinstance(self.prompt, str) or not self.prompt.strip() or len(self.prompt) > 8000 or "\0" in self.prompt:
            raise ValueError("invalid prompt")
        if not isinstance(self.workspace, str) or not self.workspace or len(self.workspace) > 4096 or "\0" in self.workspace:
            raise ValueError("invalid workspace")
        if type(self.timeout) is not int or not 5 <= self.timeout <= 900:
            raise ValueError("invalid timeout")

    @property
    def identity(self):
        return (self.provider, self.account, self.model)

    @property
    def sha256(self):
        # Same canonical shape/hash as T017 request_digest, without its
        # two-provider restriction. A06 must explicitly extend that allowlist.
        raw = json.dumps(vars(self), sort_keys=True, ensure_ascii=True,
                         separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Binding:
    request_sha256: str
    approval_sha256: str
    execution_id: str
    origin: str
    project_id: str | None = None
    graph_id: str | None = None
    task_id: str | None = None
    stage: str | None = None
    stage_generation: int | None = None
    attempt_id: str | None = None
    queue_job_id: str | None = None
    reservation_id: str | None = None

    def __post_init__(self):
        _sha(self.request_sha256)
        _sha(self.approval_sha256)
        _id(self.execution_id)
        scoped = (self.project_id, self.graph_id, self.task_id, self.attempt_id,
                  self.queue_job_id, self.reservation_id)
        if self.origin == "collaboration":
            for value in scoped:
                _id(value)
            if self.stage not in AI_STAGES or type(self.stage_generation) is not int or not 0 <= self.stage_generation <= 3 or (self.stage in ("plan", "implement") and self.stage_generation != 0) or (self.stage == "repair" and self.stage_generation == 0):
                raise ValueError("invalid AI stage binding")
        elif self.origin != "normal" or any(v is not None for v in (*scoped, self.stage, self.stage_generation)):
            raise ValueError("invalid execution origin")


@dataclass(frozen=True)
class Capability:
    provider: str
    account: str
    model: str
    auth_mode: str
    authenticated: bool
    listed: bool
    runnable: bool
    verified: bool
    billing: str
    entitlement_verified: bool
    identity_verified: bool
    isolation_verified: bool
    observation_id: str
    expires_at: float
    binary_sha256: str | None = None
    quota_unit: str | None = None
    hard_token_cap: int | None = None
    no_paid_fallback_verified: bool = False
    request_limit: int | None = None
    timeout_limit_seconds: int | None = None
    no_hidden_retry_verified: bool = False
    provider_deadline_verified: bool = False
    qualification_id: str | None = None

    @property
    def sha256(self):
        """Bind all independently verified semantics to A02 capability digest."""
        raw = json.dumps(dict(version=VERSION, **vars(self)), sort_keys=True,
                         ensure_ascii=True, separators=(",", ":"), allow_nan=False)
        return hashlib.sha256(raw.encode("ascii")).hexdigest()

    @property
    def identity(self):
        return (self.provider, self.account, self.model)


@dataclass(frozen=True)
class Receipt:
    binding: Binding
    identity: tuple
    status: str
    invoked: bool
    terminal_verified: bool
    actual_model: str | None
    source: str | None
    tokens: tuple
    reason: str | None = None
    transport_status: str | None = None
    terminal_evidence_id: str | None = None

    def usage(self):
        return {"source": self.source, "provider": self.identity[0],
                "model_id": self.actual_model, "tokens": dict(self.tokens)}


def _receipt(request, binding, status, *, invoked=False, terminal=False,
             model=None, source=None, raw=None, reason=None, transport_status=None, terminal_evidence_id=None):
    return Receipt(binding, request.identity, status, invoked, terminal, model,
                   source, tuple((k, token((raw or {}).get(k))) for k in TOKEN_FIELDS), reason, transport_status, terminal_evidence_id)


@dataclass(frozen=True)
class CliTerminalEvidence:
    """A qualified official-event verifier, not a requested-model echo."""
    execution_id: str
    provider: str
    account: str
    actual_model: str
    status: str
    evidence_id: str


class ObservedEventParser(EventParser):
    # Reuse existing bounded parser. Preserve only the last official terminal
    # event in memory for a separately qualified schema verifier.
    terminal_event = None
    policy_violation = False
    _delta_text = ""

    def feed(self, event):
        if self.policy_violation:
            return None
        if isinstance(event, dict):
            item = event.get("item")
            result = event.get("result")
            text = (item.get("text") if isinstance(item, dict) and item.get("type") == "agent_message"
                    else result.get("response") if isinstance(result, dict) and event.get("event") == "result"
                    else event.get("text") if event.get("event") == "text_delta" else None)
            if isinstance(text, str) and len(text) > 65536:
                self.policy_violation = True
                return None
            if self.provider == "antigravity-cli":
                if event.get("event") == "text_delta" and isinstance(text, str):
                    if self.terminal_event is not None or len(self._delta_text) + len(text) > 65536:
                        self.policy_violation = True
                        return None
                    self._delta_text += text
                elif event.get("event") == "result" and isinstance(result, dict):
                    if self._delta_text and isinstance(text, str) and text != self._delta_text:
                        # Cannot prove a complete output when the final result
                        # and streamed text disagree. Never silently replace it.
                        self.policy_violation = True
                        return None
                    if self._delta_text and not isinstance(text, str):
                        # Existing legacy parser emits an empty message in this
                        # case, which would erase the valid streamed output.
                        self.text = self._delta_text
        update = super().feed(event)
        if isinstance(event, dict) and (
            self.provider == "codex" and event.get("type") in ("turn.completed", "turn.failed") or
            self.provider == "antigravity-cli" and event.get("event") == "result"
        ):
            if self.terminal_event is not None:
                self.policy_violation = True
                self.final = None
                return None
            self.terminal_event = event
        return update


class ExecutorRegistry:
    """Composition-root injection only. Catalog strings never import code.

    observe(request,binding) obtains fresh trusted evidence under Host lease.
    authorize(request,binding,capability,phase) validates lease, exact material,
    grant, reservation, expiry, entitlement and containment (no UI booleans).
    chatgpt_transport is the trusted C# host port, never a model/URL/argv input.
    cli_terminal_verifier is a qualified official event verifier; no default
    verifier is installed because current CLI schemas lack proven identity.
    """
    def __init__(self, catalog: ProviderRegistry, *, observe: Callable,
                 authorize: Callable, chatgpt_transport=None, cli_terminal_verifier=None, clock=time.time, cli_route_ready=None):
        if not callable(observe) or not callable(authorize):
            raise TypeError("trusted authority and observation ports required")
        self._catalog = catalog
        self._observe = observe
        self._authorize = authorize
        self._chatgpt = chatgpt_transport
        self._cli_terminal_verifier = cli_terminal_verifier
        self._clock = clock
        self._cli_route_ready = cli_route_ready

    def capabilities(self):
        # Static availability only, not user entitlement or verified account.
        entries = []
        for e in self._catalog.list(True):
            route = ROUTES.get(e["id"])
            mapped = bool(route and route[0] == e["adapter"])
            supported = bool(mapped and route[1] and e["enabled"] and
                             e["lifecycle"] != "retired" and e["execution_probe"] == "verified")
            if e["id"] == "chatgpt" and not callable(self._chatgpt):
                supported = False
            if e["id"] in ("codex", "antigravity-cli") and (not callable(self._cli_terminal_verifier) or
                    (self._cli_route_ready is not None and self._cli_route_ready(e["id"]) is not True)):
                supported = False
            entries.append({"provider": e["id"], "adapter": e["adapter"],
                            "route_available": supported, "account_verified": False,
                            "model_verified": False, "hard_token_cap": None,
                            "stream": supported, "stream_kind": ({"codex": "message", "antigravity-cli": "text_delta", "chatgpt": "text_delta"}.get(e["id"]) if supported else None),
                            "cancel": supported, "provider_cancel_verified": False,
                            "quota_probe": e["quota_probe"],
                            "reason": None if supported else "unqualified_or_transport_missing"})
        return entries

    def _check(self, request, binding, phase):
        if request.sha256 != binding.request_sha256:
            raise PermissionError("request digest mismatch")
        e = next((e for e in self._catalog.list(True) if e["id"] == request.provider), None)
        route = ROUTES.get(request.provider)
        if not e or not route or not route[1] or e["adapter"] != route[0] or not e["enabled"] or e["lifecycle"] == "retired" or e["execution_probe"] != "verified" or route[1] not in e["auth_modes"]:
            raise PermissionError("provider route unqualified")
        if request.provider == "chatgpt" and not callable(self._chatgpt):
            raise PermissionError("ChatGPT host transport absent")
        if request.provider != "chatgpt" and not callable(self._cli_terminal_verifier):
            raise PermissionError("qualified CLI terminal verifier absent")
        if request.provider != "chatgpt" and self._cli_route_ready is not None and self._cli_route_ready(request.provider) is not True:
            raise PermissionError("native terminal or tool-free qualification unavailable")
        c = self._observe(request, binding)
        if (not isinstance(c, Capability) or c.identity != request.identity or
            c.auth_mode != route[1] or c.billing != "subscription" or
            not all(v is True for v in (c.authenticated, c.listed, c.runnable, c.verified,
                        c.entitlement_verified, c.identity_verified, c.isolation_verified, c.no_paid_fallback_verified,
                        c.no_hidden_retry_verified, c.provider_deadline_verified)) or
            not isinstance(c.expires_at, (int, float)) or not self._clock() < c.expires_at < float("inf")):
            raise PermissionError("exact fresh subscription capability required")
        _id(c.observation_id)
        _id(c.qualification_id)
        if (type(c.request_limit) is not int or c.request_limit != 1 or
            type(c.timeout_limit_seconds) is not int or not request.timeout <= c.timeout_limit_seconds <= 900):
            raise PermissionError("verified request/time cap required")
        if self._clock() + request.timeout > c.expires_at:
            raise PermissionError("capability expires before execution budget")
        if c.hard_token_cap is not None:
            # Existing transports cannot enforce an exact hard token cap.
            raise PermissionError("hard token cap unsupported by route")
        if request.provider != "chatgpt":
            _sha(c.binary_sha256)
        if self._authorize(request, binding, c, phase) is not True:
            raise PermissionError("host grant or reservation denied")
        return c

    def preflight(self, request, binding):
        """No provider invocation; trusted host observation/authorization only."""
        return self._check(request, binding, "preflight")

    def execute(self, request, binding, *, cancel, emit):
        """Called exactly once by A06 inside durable dispatch session.

        Returns unpersisted receipt. Unknown terminal/accounting must quarantine;
        neither cancellation nor exception is evidence of a free attempt.
        """
        invoked = False
        deadline = time.monotonic() + request.timeout
        user_cancel = cancel
        class DeadlineCancel:
            def remaining_seconds(self):
                return max(0., deadline - time.monotonic())

            def is_set(self):
                return user_cancel.is_set() or self.remaining_seconds() <= 0
        cancel = DeadlineCancel()
        try:
            if cancel.is_set():
                return _receipt(request, binding, "cancelled", terminal=True, reason="before_dispatch")
            c = self.preflight(request, binding)
            def notify(event):
                # UI failure must never cause replay or invalidate provider accounting.
                try:
                    emit(event)
                except Exception:
                    pass
            if request.provider == "chatgpt":
                fresh = self._check(request, binding, "launch")
                if fresh.qualification_id != c.qualification_id:
                    raise PermissionError("qualification changed before launch")
                if cancel.is_set():
                    return _receipt(request, binding, "cancelled", terminal=True, reason="before_dispatch")
                invoked = True
                result = self._chatgpt(request, binding, cancel, notify)
                # Only the trusted port may construct receipts; reject mismatches.
                if (not isinstance(result, Receipt) or result.binding != binding or
                    result.identity != request.identity or type(result.invoked) is not bool or
                    type(result.terminal_verified) is not bool or
                    result.status not in ("completed", "failed", "cancelled", "interrupted") or
                    (result.invoked and result.source not in (None, SOURCES["chatgpt"])) or
                    (result.status == "completed" and (not result.invoked or not result.terminal_verified or
                                                       result.actual_model != request.model or result.source != SOURCES["chatgpt"])) or
                    (result.actual_model is not None and result.actual_model != request.model) or
                    (result.invoked and result.terminal_verified and
                     (result.actual_model != request.model or result.source != SOURCES["chatgpt"] or
                      not isinstance(result.terminal_evidence_id, str) or not ID.fullmatch(result.terminal_evidence_id))) or
                    (not result.invoked and result.terminal_verified and result.status not in ("failed", "cancelled"))):
                    raise RuntimeError("ChatGPT transport receipt mismatch")
                return _receipt(request, binding,
                                result.status if result.terminal_verified else "interrupted",
                                invoked=result.invoked, terminal=result.terminal_verified,
                                model=result.actual_model, source=result.source,
                                raw=dict(result.tokens), reason=result.reason, transport_status=result.transport_status,
                                terminal_evidence_id=result.terminal_evidence_id)
            root = str(Path(request.workspace).resolve(strict=True))
            args, stdin = build_command(request.provider, request.model, request.prompt,
                                        root, request.timeout)
            exe = Path(args[0]).resolve(strict=True)
            if not exe.is_file() or exe.suffix.lower() != ".exe":
                raise PermissionError("native approved executable required")
            def check_binary(capability):
                with exe.open("rb") as f:
                    actual = hashlib.file_digest(f, "sha256").hexdigest()
                if actual != capability.binary_sha256 or actual != c.binary_sha256:
                    raise PermissionError("executable identity changed")
            check_binary(c)
            args[0] = str(exe)
            preflight(request.provider, args, root, cancel=cancel)
            fresh = self._check(request, binding, "launch")
            check_binary(fresh)
            if fresh.qualification_id != c.qualification_id:
                raise PermissionError("qualification changed before launch")
            if cancel.is_set():
                return _receipt(request, binding, "cancelled", terminal=True, reason="before_dispatch")
            parser = ObservedEventParser(request.provider, request.model)
            invoked = True
            status = run_process(args, stdin, root, max(0, deadline - time.monotonic()), cancel, parser, notify)
            # Current CLI events tag requested model in parser.final; they do NOT
            # independently attest actual model. Never convert that into proof.
            final = parser.final or {}
            try:
                proof = self._cli_terminal_verifier(request, binding, fresh, parser.terminal_event, status)
            except Exception:
                proof = None
            if (isinstance(proof, CliTerminalEvidence) and
                proof.execution_id == binding.execution_id and
                (proof.provider, proof.account, proof.actual_model) == request.identity and
                status in ("completed", "failed", "cancelled") and proof.status == status and
                parser.terminal_event is not None and not parser.policy_violation and
                (status != "completed" or (parser.final is not None and not parser.failed))):
                if not isinstance(proof.evidence_id, str) or not ID.fullmatch(proof.evidence_id):
                    proof = None
            else:
                proof = None
            if proof is not None:
                return _receipt(request, binding, status, invoked=True, terminal=True,
                                model=proof.actual_model, source=final.get("source"),
                                raw=final.get("tokens"), transport_status=status,
                                terminal_evidence_id=proof.evidence_id)
            return _receipt(request, binding, "interrupted", invoked=True,
                            terminal=False, source=final.get("source"),
                            raw=final.get("tokens"), transport_status=status,
                            reason=("actual_model_unverified" if status == "completed" else
                                    "local_cancel_terminal_unverified" if user_cancel.is_set() else
                                    "local_deadline_terminal_unverified" if cancel.remaining_seconds() <= 0 else
                                    "terminal_or_usage_unverified"))
        except Exception:
            # Even preflight subprocess cleanup can be uncertain; no automatic replay.
            return _receipt(request, binding, "interrupted", invoked=invoked,
                            reason="adapter_or_authority_unverified")
