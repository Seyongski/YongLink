"""Singleton runtime driver over T023 Journal and PeerPorts.

All dependencies are trusted process-local ports. A05/IPC must never construct
these from request data. No provider call during initialize or navigation.
"""
from contextlib import contextmanager
import threading
import uuid
from pathlib import Path
from typing import Protocol

from .activation_a01_authority import Authority, canonical
from .t023_wiring import Attempt, Blocked, Journal, fingerprint, identity
from .t023_wiring_peers import PeerPorts, bound_request_digest
from .execution_queue import request_digest
from .t017_reference import read_reference
from .t019_development import _graph_dpapi


class Workflow(Protocol):
    """A02/A03/A04/A06 composition; each predicate must be independently verified.

    next_material must return durable already-approved AI intent material or None.
    It must reconcile any graph begin before returning; local stages use their
    own durable intent/effect/receipt, never a synthetic AI usage record.
    """
    def confirm_human(self, scope, proof) -> bool: ...
    def authorize_material(self, attempt, material, grant) -> bool: ...
    def next_material(self, project_id, host) -> tuple[Attempt, dict] | None: ...
    def reconcile_global(self, host) -> bool: ...
    def can_finish(self, project_id, host) -> bool: ...
    def stop_project(self, project_id, host) -> None: ...
    def ledger_evidence(self, attempt, operation, material, grant) -> object: ...
    def verify_ledger(self, operation, scope, evidence, host) -> bool: ...
    def verify_terminal(self, attempt, receipt, material) -> bool: ...
    def verified_observed(self, attempt, receipt) -> dict | None: ...
    def persist_result(self, attempt, result) -> None: ...
    def apply_graph(self, attempt, links, host) -> str: ...
    def recover_evidence(self, attempt, phase, links, host) -> dict | None: ...
    def verify_absent(self, owner, binding, host) -> bool: ...
    def authorize_graph(self, action, payload, grant) -> bool: ...
    def verify_graph_receipt(self, intent, receipt, host) -> bool: ...


class RuntimeHost:
    def __init__(self, root, queue, ledger, manager, workflow, *, clock=None):
        self.root = Path(root)
        self.authority = Authority(self.root / "authority.sqlite", **({"clock": clock} if clock else {}))
        self.workflow, self.queue, self.ledger, self.manager = workflow, queue, ledger, manager
        self.ports = PeerPorts(queue, ledger, manager, self)
        self.journal = Journal(self.root / "journal.sqlite", self.ports)
        self._shutdown = threading.Event()
        self._wake = threading.Event()
        self._lock = threading.Lock()
        self._domain_thread = None
        self._events_lock = threading.Lock()
        self._events = {}
        self._output = {}
        self._thread = None
        self._singleton = None
        self._active_owner = None
        self.blocked = None

    def initialize(self):
        if self._singleton is not None or self._shutdown.is_set():
            raise Blocked("host already initialized or closed")
        self.root.mkdir(parents=True, exist_ok=True)
        # Windows OS lock is released on process exit; durable lease is NOT.
        import msvcrt
        f = (self.root / "host.lock").open("a+b")
        try:
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        except BaseException:
            f.close()
            raise
        self._singleton = f
        try:
            self.authority.initialize()
            self.journal.initialize()
        except BaseException:
            f.close()
            self._singleton = None
            raise

    def _require_host(self):
        if self._singleton is None:
            raise Blocked("trusted singleton not initialized")

    def issue_grant(self, scope, proof):
        self._require_host()
        return self.authority.issue(scope, proof, confirm=self.workflow.confirm_human)

    def revoke(self, ref):
        self._require_host()
        self.authority.revoke(ref)
        policy = getattr(self.workflow, "policy", None)
        invalidate = getattr(policy, "invalidate_evidence", None)
        if callable(invalidate):
            invalidate()
        with self._events_lock:
            events = list(self._events.items())
        for (_, aid), event in events:
            try:
                m = self.authority.material(aid)
                if ref in (m["grant_ref"], m["spec"].get("campaign_approval_sha256")):
                    event.set()
            except (Blocked, KeyError):
                # Unknown binding is not proof of safe continuation.
                event.set()
        # A correlated request must not remain dispatchable after explicit
        # grant/campaign revocation. Existing historical fixtures without a
        # durable Planner proposal keep their explicit lifecycle contract.
        grant = self.authority.grant(ref,current=False)
        pid=grant["project_id"]
        if grant["purpose"] in ("planner","plan","policy") and self.authority.planner_request(pid) is not None:
            state,rev=self.authority.project(pid)
            if state in ("running","paused"):
                self.lifecycle(pid,"stop",rev)
        self._wake.set()

    def lifecycle(self, project, action, revision):
        self._require_host()
        if action == "finish" and self.workflow.can_finish(project, self) is not True:
            raise Blocked("terminal project evidence missing")
        rev = self.authority.transition(project, action, revision)
        if action == "stop":
            # Durable stopping first; repeated reconciliation must finish cancel.
            with self._events_lock:
                for (pid, _), event in self._events.items():
                    if pid == project:
                        event.set()
        self._wake.set()
        return rev

    def set_enabled(self, enabled, revision):
        self._require_host()
        self.authority.set_enabled(enabled, revision)
        self._wake.set()

    @staticmethod
    def _check_material(attempt, m):
        spec, scope, request = m["spec"], m["scope"], m["request"]
        for k in ("project_id", "graph_id", "task_id", "stage", "attempt_id"):
            if getattr(attempt, k) != spec[k] or spec[k] != scope[k]:
                raise Blocked("attempt scope mismatch")
        if (bound_request_digest(request, spec, scope) != attempt.request_sha or spec["request_sha256"] != attempt.request_sha
                or spec["approval_sha256"] != scope["approval_digest"]
                or spec["approval_sha256"] != m["grant_ref"]
                or any(request[k] != spec[k] for k in ("provider", "account", "model"))
                or spec["subscription_only"] is not True):
            raise Blocked("request or grant mismatch")
        for k in ("queue_job_id",):
            identity(spec[k])
        identity(m["execution_id"])
        if attempt.stage not in ("plan", "implement", "review", "repair"):
            raise Blocked("local stage cannot use AI queue")

    @staticmethod
    def planner_binding(attempt, m):
        # Approval binds exact request digest, provider/account/model, workspace,
        # cap/policy and attempt IDs before the newly issued grant is inserted.
        spec = dict(m["spec"])
        spec.pop("approval_sha256", None)
        scope = dict(m["scope"])
        scope.pop("approval_digest", None)
        binding = dict(spec=spec, scope=scope, request_sha256=attempt.request_sha,
                       workspace=m["request"]["workspace"], execution_id=m["execution_id"],
                       predecessor=m.get("predecessor"), predecessor_revision=m.get("predecessor_revision"))
        if "plan_config" in m:
            binding["plan_config"] = m["plan_config"]
        if "request_id" in m:
            binding["request_id"] = m["request_id"]
        return binding

    def request_planner(self, attempt, material, proof, expires_at):
        self._require_host()
        with self.execution_gate():
            return self._request_planner_locked(attempt, material, proof, expires_at)

    def _request_planner_locked(self, attempt, material, proof, expires_at):
        if self._shutdown.is_set() or attempt.stage != "plan":
            raise Blocked("Planner attempt required")
        import copy
        m = copy.deepcopy(material)
        if "plan_config" in m:
            previous = self.journal.planner_for_project(attempt.project_id)
            if previous is not None:
                if previous[0] != attempt:
                    raise Blocked("project already has a Planner request")
                stored = self.material(attempt)
                if self.planner_binding(attempt, stored) != self.planner_binding(attempt, m):
                    raise Blocked("conflicting Planner request")
                # Do not issue a second grant or dispatch a second request.
                return stored["grant_ref"]
            # A crash after material commit but before journal registration
            # must never permit reissuing the Planner under another attempt.
            if self.authority.has_planner_material(attempt.project_id):
                raise Blocked("unregistered Planner material requires reconciliation")
        if self.authority.project(attempt.project_id)[0] != "running" or self.authority.enabled()[0] != 1 or self.authority.lease():
            raise Blocked("project or global execution not enabled")
        ref = self.issue_grant(dict(purpose="planner", project_id=attempt.project_id,
                                   binding=self.planner_binding(attempt, m),
                                   expires_at=expires_at), proof)
        m["grant_ref"] = m["spec"]["approval_sha256"] = m["scope"]["approval_digest"] = ref
        try:
            self.register_material(attempt, m)
            self.journal.register(attempt)
        except BaseException:
            self.authority.revoke(ref)
            raise
        self._wake.set()
        return ref

    def _grant(self, attempt, m, *, current=True):
        g = self.authority.grant(m["grant_ref"], current=current)
        if g["project_id"] != attempt.project_id or g["purpose"] != (
                "planner" if attempt.stage == "plan" else "plan" if attempt.stage != "repair" else "repair"):
            raise Blocked("approval purpose mismatch")
        if attempt.stage == "plan" and g["binding"] != self.planner_binding(attempt, m):
            raise Blocked("Planner grant binding mismatch")
        return g

    def register_material(self, attempt, m):
        self._require_host()
        self._check_material(attempt, m)
        grant = self._grant(attempt, m)
        if self.workflow.authorize_material(attempt, m, grant) is not True:
            raise Blocked("material outside approved scope")
        self.authority.put_material(attempt.attempt_id, m)
        self._write_reference(attempt, m)

    def _write_reference(self, attempt, m):
        root = Path(self.manager.usage.path).parent / "conversations" / "t017-queue"
        ref = m["spec"]["queue_job_id"]
        import re
        if not re.fullmatch(r"[0-9a-f]{32}", ref):
            raise Blocked("queue reference must be opaque GUID")
        request = m["request"]
        root.mkdir(parents=True, exist_ok=True)
        path = root / (ref + ".dpapi")
        if not path.exists():
            turn = uuid.uuid4().hex
            record = dict(Id=ref, Sha=attempt.request_sha, Request=request, TurnId=turn,
                          Conversation=dict(Id=ref, Provider=request["provider"], Account=request["account"],
                          Workspace=request["workspace"], Turns=[dict(Id=turn, Request=request["prompt"], Status="queued")]))
            encrypted = _graph_dpapi(canonical(record).encode(), True)
            if len(encrypted) > 1024 * 1024:
                raise Blocked("reference too large")
            # Exclusive creation; an interrupted write is quarantined, never replaced.
            import os
            try:
                with path.open("xb") as f:
                    f.write(encrypted)
                    f.flush()
                    os.fsync(f.fileno())
            except FileExistsError:
                pass
        read_reference(root, ref, attempt.request_sha, request)

    def material(self, attempt):
        m = self.authority.material(attempt.attempt_id)
        self._check_material(attempt, m)
        return m

    def authorized(self, attempt):
        try:
            if self._shutdown.is_set() or self.authority.enabled()[0] != 1 or self.authority.project(attempt.project_id)[0] != "running":
                return False
            m = self.material(attempt)
            return self.workflow.authorize_material(attempt, m, self._grant(attempt, m)) is True
        except (Blocked, PermissionError, ValueError, KeyError):
            return False

    def ready(self):
        if self._shutdown.is_set() or self.authority.enabled()[0] != 1:
            return []
        for project, state, _ in self.authority.projects():
            if state != "running":
                continue
            item = self.workflow.next_material(project, self)
            if item is None:
                continue
            attempt, m = item
            if attempt.project_id != project:
                raise Blocked("ready project mismatch")
            self.register_material(attempt, m)
            return [attempt]
        return []

    def reconcile_global(self):
        return self.workflow.reconcile_global(self) is True

    def authorize_queue(self, attempt, operation, evidence):
        try:
            m = self.material(attempt)
            expected = dict(m["scope"], request_sha256=attempt.request_sha,
                            queue_job_id=m["spec"]["queue_job_id"], job_id=m["spec"]["queue_job_id"],
                            **{k:m["request"][k] for k in ("provider","account","model","workspace")})
            for k, v in expected.items():
                if k in evidence and evidence[k] != v:
                    return False
            required = ("project_id", "graph_id", "task_id", "stage", "attempt_id",
                        "request_sha256", "approval_digest")
            if any(evidence.get(k) != expected[k] for k in required):
                return False
            if evidence.get("queue_job_id", evidence.get("job_id")) != m["spec"]["queue_job_id"]:
                return False
            for k in ("stage_generation", "predecessor_receipt"):
                if k in m["scope"] and (k not in evidence or evidence[k] != m["scope"][k]):
                    return False
            if operation == "cancel":
                # Stop is an explicit persisted lifecycle command, not a
                # renewed execution grant. No provider launch is allowed.
                pending = self.journal._pending()
                lease = self.authority.lease()
                if (self.authority.project(attempt.project_id)[0] != "stopping"
                        or not pending or pending[0] != attempt
                        or not (pending[1] == 3 or (pending[1] == 1 and pending[3].get("cancel_intent") is True))
                        or self._active_owner is None or not lease or lease[0] != self._active_owner):
                    return False
                self._grant(attempt, m, current=False)
                return True
            if operation in ("receipt", "recover", "dispatch_replay"):
                self._grant(attempt, m, current=False)
                return True
            if operation not in ("enqueue", "dispatch", "start", "launch"):
                return False
            return (self._active_owner is not None and self.authority.lease() is not None
                    and self.authority.lease()[0] == self._active_owner and self.authorized(attempt))
        except (Blocked, PermissionError, ValueError, KeyError):
            return False

    resolve_reference = staticmethod(read_reference)

    def ledger_evidence(self, attempt, operation):
        m = self.material(attempt)
        settlement = operation in ("finish", "cancel", "quarantine", "reconcile_usage")
        if not settlement and not self.authorized(attempt):
            raise Blocked("ledger grant invalid")
        return self.workflow.ledger_evidence(attempt, operation, m, self._grant(attempt, m, current=not settlement))

    def verify_ledger(self, operation, scope, evidence):
        return self.workflow.verify_ledger(operation, scope, evidence, self) is True

    def verify_terminal(self, attempt, receipt):
        return self.workflow.verify_terminal(attempt, receipt, self.material(attempt)) is True

    def verified_observed(self, attempt, receipt):
        return self.workflow.verified_observed(attempt, receipt)

    def cancel_event(self, attempt):
        with self._events_lock:
            event = self._events.setdefault((attempt.project_id, attempt.attempt_id), threading.Event())
            if self.authority.project(attempt.project_id)[0] == "stopping" or self._shutdown.is_set():
                event.set()
            return event

    def output_sink(self, attempt):
        """Capture bounded user-facing stream only; never public journal text."""
        execution_id = self.material(attempt)["execution_id"]
        with self._events_lock:
            if attempt.attempt_id in self._output:
                raise Blocked("output capture already started")
            self._output[attempt.attempt_id] = ("", False)
        def emit(event):
            if not isinstance(event, dict) or event.get("type") not in ("message", "text_delta"):
                return
            with self._events_lock:
                text, invalid = self._output[attempt.attempt_id]
                chunk = event.get("text")
                if (invalid or not isinstance(chunk, str) or len(chunk) >= 65536
                        or event.get("job_id") != execution_id):
                    self._output[attempt.attempt_id] = ("", True)
                    return
                text = chunk if event["type"] == "message" else text + chunk
                try:
                    size = len(text.encode("utf-8"))
                except UnicodeError:
                    self._output[attempt.attempt_id] = ("", True)
                    return
                if len(text) > 65536 or size > 262144:
                    self._output[attempt.attempt_id] = ("", True)
                else:
                    self._output[attempt.attempt_id] = (text, False)
        return emit

    def on_result(self, attempt):
        def persist(result):
            # The queue callback is best effort; missing durable result blocks
            # completed graph application rather than replaying the provider.
            if result.get("id") != self.material(attempt)["execution_id"]:
                raise Blocked("terminal result identity mismatch")
            with self._events_lock:
                text, invalid = self._output.pop(attempt.attempt_id, ("", True))
            import hashlib
            saved = dict(result, output_text=None if invalid else text,
                         output_sha256=None if invalid else hashlib.sha256(text.encode("utf-8")).hexdigest())
            self.authority.put_result(attempt.attempt_id, saved)
            self.workflow.persist_result(attempt, saved)
        return persist

    def result(self, attempt):
        return self.authority.result(attempt.attempt_id)

    def apply_graph(self, attempt, links):
        if links.get("terminal_state") == "completed":
            result = self.result(attempt)
            if (result.get("id") != links.get("execution_id") or result.get("usage_id") != links.get("usage_id")
                    or result.get("status") != "completed" or not result.get("output_text")):
                raise Blocked("verified terminal output unavailable")
        receipt = self.workflow.apply_graph(attempt, links, self)
        with self._events_lock:
            self._events.pop((attempt.project_id, attempt.attempt_id), None)
        return receipt

    def recover_evidence(self, attempt, phase, links):
        # Read-only positive evidence. Never reconstruct a missing peer effect
        # or retry a provider based on absence of a local receipt.
        m = self.material(attempt)
        if phase == "enqueue":
            try:
                row = self.ports._check_row(attempt, self.queue.runtime_get(m["spec"]["queue_job_id"]))
                if row["state"] != "queued" or row["execution_id"] is not None:
                    return None
                return self.ports._reply(attempt, links, queue_job_id=row["queue_job_id"])
            except (Blocked, KeyError, ValueError, RuntimeError, PermissionError):
                return None
        if phase in ("reserve", "prepare_execution"):
            active = self.ledger.recovery_record()
            if not active or active["spec"] != m["spec"] or active["state"] != "reserved":
                return None
            if phase == "reserve":
                return self.ports._reply(attempt, links, reservation_id=active["reservation_id"])
            if active["reservation_id"] != links["reservation_id"]:
                return None
            return self.ports._reply(attempt, links, prepared_execution_id=m["execution_id"])
        return self.workflow.recover_evidence(attempt, phase, links, self)

    def approve_plan(self, graph, proof, expires_at, *, request_id, expected_version):
        # Exact RuntimeGraph approval preview, separate from Planner invocation.
        self._require_host()
        preview = graph.approval_preview()
        if preview["version"] != expected_version:
            raise Blocked("stale plan approval")
        state = graph.status()
        ref = self.issue_grant(dict(purpose="plan", project_id=state["project_id"],
                                   binding=preview, expires_at=expires_at), proof)
        try:
            reply = graph.approve(request_id=request_id, expected_version=expected_version, approval_ref=ref)
        except BaseException:
            # Ambiguous CAS must be recovered by graph evidence, never reissued.
            self.authority.revoke(ref)
            raise
        self._wake.set()
        return reply

    # RuntimeGraph RuntimeTrust interface, including distinct plan/merge approvals.
    def authorize(self, action, payload, approval_ref):
        try:
            grant = self.authority.grant(approval_ref)
            if action not in ("plan", "dispatch", "repair", "merge"):
                return False
            if action == "plan" and grant["binding"] != payload:
                return False
            if action in ("plan", "repair", "merge") and grant["purpose"] != action:
                return False
            if action == "dispatch" and grant["purpose"] not in ("plan", "repair"):
                return False
            if "project_id" in payload and payload["project_id"] != grant["project_id"]:
                return False
            return self.workflow.authorize_graph(action, payload, grant) is True
        except (Blocked, PermissionError, ValueError, KeyError):
            return False

    def verify_receipt(self, intent, receipt):
        return self.workflow.verify_graph_receipt(intent, receipt, self) is True

    @contextmanager
    def execution_gate(self):
        # Lock order: in-process mutex -> OS gate -> short authority transaction.
        # No database transaction remains open over any peer or provider call.
        import msvcrt
        if not self._lock.acquire(blocking=False):
            raise Blocked("execution gate busy")
        f = None
        try:
            f = (self.root / "execution.lock").open("a+b")
            f.seek(0, 2)
            if f.tell() == 0:
                f.write(b"0")
                f.flush()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            yield
        finally:
            if f is not None:
                f.close()
            self._lock.release()

    @contextmanager
    def _domain_gate(self):
        # Only the trusted domain can serialize an entire command. The normal
        # execution gate remains non-reentrant (manual routes/tick included).
        with self.execution_gate():
            self._domain_thread = threading.get_ident()
            try:
                yield
            finally:
                self._domain_thread = None

    @contextmanager
    def _command_gate(self):
        # Nested private Planner/approval operations may share the domain
        # command's gate, never a manual execution or scheduler tick gate.
        if self._domain_thread == threading.get_ident():
            yield
        else:
            with self.execution_gate():
                yield

    def tick(self):
        self._require_host()
        with self.execution_gate():
            # A lease surviving crash/failed peer is never silently cleared.
            stale = self.authority.lease()
            if stale:
                self.authority.recover_lease(stale[0], lambda o,b: self.workflow.verify_absent(o,b,self))
            owner = self.authority.acquire({"route":"runtime-host"}, recovery=True)
            self._active_owner = owner
            try:
                # Resume only exact queue-cancellation intent, or positively
                # prove an interrupted reserve did not reach the ledger.
                pending_before=self.journal.next_unfinished()
                if pending_before and pending_before[1]<=3:
                    a=pending_before[0]
                    if self.authority.planner_request(a.project_id) is not None:
                        m=self.material(a)
                        refs=[m["grant_ref"],m["spec"].get("campaign_approval_sha256")]
                        with self.authority.tx() as db:
                            revoked=any(ref is not None and db.execute("SELECT 1 FROM grants WHERE ref=? AND revoked=1",(ref,)).fetchone() for ref in refs)
                        state,rev=self.authority.project(a.project_id)
                        if revoked and state in ("running","paused"):
                            self.lifecycle(a.project_id,"stop",rev)
                uncertain = self.journal._pending()
                cancel_queue = getattr(self.workflow,"cancel_queue_only",None)
                if uncertain and uncertain[1]==1 and callable(cancel_queue):
                    a,_,_,links=uncertain
                    if links.get("cancel_intent") is True:
                        self.journal.cancel_queue_only(a,lambda a,l:cancel_queue(a,l,self))
                    elif self.authority.project(a.project_id)[0]=="stopping" and self.ledger.recovery_record() is None:
                        proof=getattr(self.workflow,"recover_reserve_no_effect",None)
                        if callable(proof) and proof(a,links,self) is True:
                            # Positively proven no scheduler effect; convert
                            # existing reserve intent into cancellation intent.
                            import json
                            with self.journal._tx() as db:
                                if db.execute("UPDATE attempts SET pending=0 WHERE attempt_id=? AND step=1 AND pending=1 AND links=?",
                                              (a.attempt_id,json.dumps(links,sort_keys=True))).rowcount!=1:
                                    raise Blocked("reserve absence CAS")
                self.journal.reconcile()
                pending = self.journal.next_unfinished()
                for project, state, rev in self.authority.projects():
                    if state == "stopping":
                        # The host owns reserved/no-dispatch cancellation and
                        # already-terminal settlement; do not let a peer release
                        # their reservation behind the journal.
                        if pending and pending[0].project_id == project and pending[1] >= 2:
                            continue
                        self.workflow.stop_project(project, self)
                        if not self.journal.project_in_progress(project) and self.workflow.can_finish(project, self) is True:
                            self.authority.transition(project, "finish", rev)
                verify_unenqueued = getattr(self.workflow, "verify_unenqueued", None)
                if (pending and pending[1] == 0 and not pending[2]
                        and self.authority.project(pending[0].project_id)[0] == "stopping"
                        and callable(verify_unenqueued)):
                    changed = self.journal.cancel_unenqueued(pending[0],
                        lambda a: verify_unenqueued(a,self))
                elif (pending and pending[1] == 1 and not pending[2]
                        and self.authority.project(pending[0].project_id)[0]=="stopping"
                        and callable(cancel_queue)):
                    changed=self.journal.cancel_queue_only(pending[0],lambda a,l:cancel_queue(a,l,self))
                elif (pending and pending[1] in (2, 3) and
                        self.authority.project(pending[0].project_id)[0] == "stopping"):
                    changed = self.journal.advance_reserved_cancel(pending[0])
                elif (pending and pending[1] <= 3 and
                        (self.authority.project(pending[0].project_id)[0] == "paused"
                         or self.authority.enabled()[0] != 1)):
                    # Pause is not failed or completed. A verified in-flight
                    # terminal may still be settled after a pause or disable.
                    changed = False
                else:
                    changed = self.journal.advance()
                if not changed and not self.journal.in_progress():
                    for project, state, rev in self.authority.projects():
                        if state == "running" and self.workflow.can_finish(project, self) is True:
                            self.authority.transition(project, "finish", rev)
                if self.workflow.reconcile_global(self) is not True:
                    raise Blocked("peer reconciliation incomplete")
                self.authority.release(owner)
                return changed
            finally:
                self._active_owner = None

    def start_loop(self):
        self._require_host()
        if self._thread is not None:
            raise Blocked("runtime loop already started")
        def run():
            while not self._shutdown.is_set():
                try:
                    changed = self.tick()
                    self.blocked = None
                except Exception:
                    # Public state contains no provider exception/prompt.
                    self.blocked = "reconciliation_or_authorization_required"
                    changed = False
                self._wake.wait(0.1 if changed else 1.0)
                self._wake.clear()
        self._thread = threading.Thread(target=run, name="YongLinkRuntimeHost", daemon=False)
        self._thread.start()

    def shutdown(self, timeout=10):
        self._shutdown.set()
        with self._events_lock:
            for event in self._events.values():
                event.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise Blocked("runtime still draining; singleton retained")
        with self.execution_gate():
            if self._singleton:
                self._singleton.close()
                self._singleton = None

    @contextmanager
    def manual_lease(self, binding, grant_ref):
        """Common direct chat/manual/mobile gate; release only verified absence.
        A03/A06 must invoke at real dispatch, not from UI navigation.
        """
        self._require_host()
        grant = self.authority.grant(grant_ref)
        if grant["purpose"] != "manual" or grant["binding"] != binding or not isinstance(binding, dict):
            raise Blocked("manual grant mismatch")
        with self.execution_gate():
            yield from self._manual_locked(binding, grant_ref, grant)

    def _manual_locked(self, binding, grant_ref, grant):
        if self._shutdown.is_set():
            raise Blocked("host shutting down")
        owner = self.authority.acquire(binding)
        try:
            if self.journal.in_progress() or self.workflow.reconcile_global(self) is not True:
                raise Blocked("runtime unresolved")
            if self._shutdown.is_set() or self.authority.grant(grant_ref) != grant or self.authority.enabled()[0] != 1:
                raise Blocked("manual grant revoked")
            yield owner
        finally:
            if self.workflow.verify_absent(owner, fingerprint(binding), self) is True:
                self.authority.release(owner)

    def manager_manual_gate(self, request, route_id, *, grant_ref, verify_execution):
        """A06 manual_gate injection. Grant lookup and queue execution binding
        are trusted host-side; no public approval or caller-generated ref.
        """
        binding = dict(route_id=identity(route_id), request_sha256=request_digest(request),
                       **{k: request[k] for k in ("provider", "account", "model", "workspace")})
        @contextmanager
        def guarded():
            with self.manual_lease(binding, grant_ref) as owner:
                def check(evidence):
                    return (isinstance(evidence, dict)
                            and all(evidence.get(k) == v for k, v in binding.items() if k != "route_id")
                            and verify_execution(route_id, evidence) is True
                            and self.manual_launch_allowed(binding, grant_ref, owner))
                yield check
        return guarded()

    def manual_launch_allowed(self, binding, grant_ref, owner):
        try:
            grant = self.authority.grant(grant_ref)
            return (not self._shutdown.is_set() and self.authority.enabled()[0] == 1
                    and grant["purpose"] == "manual" and grant["binding"] == binding
                    and self.authority.lease() == (owner, fingerprint(binding)))
        except (Blocked, PermissionError, ValueError, KeyError):
            return False
