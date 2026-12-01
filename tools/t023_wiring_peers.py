"""Concrete R01/R03 AI-stage bridge; no production registration or grant issuer.

Host supplies a durable immutable request/spec resolver, scoped authorization,
global exclusion, verified graph application and evidence reconciliation.
All IDs allocated by the host or returned by actual peer stores.
"""
from .t023_wiring import Blocked, fingerprint, identity


def bound_request_digest(request, spec, scope):
    """Legacy strict R04 fixture or explicitly generated A02/A06 v3 contract."""
    from .execution_queue import request_digest
    activation = spec.get("activation")
    generated = "stage_generation" in scope or "predecessor_receipt" in scope
    if activation is None and not generated:
        return request_digest(request)
    if (not isinstance(activation, dict) or not generated
            or type(scope.get("stage_generation")) is not int
            or not 0 <= scope["stage_generation"] <= 3
            or "predecessor_receipt" not in scope
            or "predecessor_receipt" not in activation
            or activation.get("stage_generation") != scope["stage_generation"]
            or activation["predecessor_receipt"] != scope["predecessor_receipt"]
            or (scope["predecessor_receipt"] is not None and
                (not isinstance(scope["predecessor_receipt"], str) or
                 len(scope["predecessor_receipt"]) != 64 or
                 any(c not in "0123456789abcdef" for c in scope["predecessor_receipt"])))
            or not request.get("model")):
        raise Blocked("activation generation or predecessor mismatch")
    try:
        return request_digest(request, runtime=True)
    except TypeError as exc:
        raise Blocked("A06 generated request API not integrated") from exc


class PeerPorts:
    def __init__(self, queue, ledger, manager, host):
        self.queue, self.ledger, self.manager, self.host = queue, ledger, manager, host

    def authorized(self, attempt):
        return self.host.authorized(attempt) is True

    def ready(self):
        return self.host.ready()

    def reconcile_global(self):
        return self.host.reconcile_global() is True

    @staticmethod
    def _reply(attempt, links=None, **fields):
        return dict(links or {}, attempt_id=attempt.attempt_id,
                    request_sha=attempt.request_sha, **fields)

    @staticmethod
    def _command(attempt, operation):
        return fingerprint([attempt.attempt_id, attempt.request_sha, operation])

    def _material(self, attempt):
        m = self.host.material(attempt)
        if attempt.stage not in ("plan", "implement", "review", "repair"):
            raise Blocked("local graph stage is not an AI attempt")
        request, spec = m["request"], m["spec"]
        scope = m["scope"]
        for k in ("project_id", "graph_id", "task_id", "stage", "attempt_id"):
            if getattr(attempt, k) != spec[k] or spec[k] != scope[k]:
                raise Blocked("peer scope mismatch")
        if (bound_request_digest(request, spec, scope) != attempt.request_sha or
                spec["request_sha256"] != attempt.request_sha or
                scope["approval_digest"] != spec["approval_sha256"] or
                any(request[k] != spec[k] for k in ("provider", "account", "model"))):
            raise Blocked("peer request or approval mismatch")
        identity(m["execution_id"])
        return m

    def _auth(self, attempt):
        return lambda op, evidence: self.host.authorize_queue(attempt, op, evidence) is True

    def _ledger_args(self, attempt, operation):
        return dict(request_id=self._command(attempt, operation),
                    expected_revision=self.ledger.status()["revision"],
                    evidence=self.host.ledger_evidence(attempt, operation))

    def _check_row(self, attempt, row, links=None):
        m = self._material(attempt)
        for k in ("project_id", "graph_id", "task_id", "stage", "attempt_id"):
            if row.get(k) != getattr(attempt, k):
                raise Blocked("queue scope mismatch")
        if (row.get("request_sha256") != attempt.request_sha or
                row.get("approval_digest") != m["scope"]["approval_digest"] or
                row.get("queue_job_id") != m["spec"]["queue_job_id"]):
            raise Blocked("queue request mismatch")
        for k in ("stage_generation", "predecessor_receipt"):
            if k in m["scope"] and (k not in row or row[k] != m["scope"][k]):
                raise Blocked("queue generation mismatch")
        for k in ("queue_job_id", "reservation_id", "execution_id", "usage_id"):
            if links and k in links and row.get(k) != links[k]:
                raise Blocked("peer link mismatch")
        return row

    def enqueue(self, attempt, links=None):
        from .t017_dispatch import enqueue_runtime
        m = self._material(attempt)
        row = enqueue_runtime(self.queue, self.manager.usage.path, m["spec"]["queue_job_id"],
            m["request"], m["scope"], request_id=self._command(attempt, "enqueue"),
            authorize=self._auth(attempt), resolve_reference=self.host.resolve_reference,
            priority=m["spec"]["priority"], predecessor=m.get("predecessor"),
            expected_revision=m.get("predecessor_revision"))
        self._check_row(attempt, row)
        return self._reply(attempt, queue_job_id=row["queue_job_id"])

    def reserve(self, attempt, links):
        m = self._material(attempt)
        self._check_row(attempt, self.queue.runtime_get(links["queue_job_id"]), links)
        self.ledger.enqueue(m["spec"], **self._ledger_args(attempt, "scheduler_enqueue"))
        preview = self.ledger.preview()
        if not preview or preview["spec"] != m["spec"]:
            raise Blocked("official quota, priority or dependency prevents reservation")
        reply = self.ledger.reserve(preview, **self._ledger_args(attempt, "reserve"))
        if reply.get("replayed") is not False:
            raise Blocked("reservation replay requires reconciliation")
        return self._reply(attempt, links, reservation_id=reply["result"])

    def prepare_execution(self, attempt, links):
        # NOT claim: R01 owns actual claim and scheduler.start under both leases.
        m = self._material(attempt)
        active = self.ledger.recovery_record()
        if (not active or active["spec"] != m["spec"] or
                active.get("reservation_id") != links["reservation_id"] or
                active["state"] != "reserved"):
            raise Blocked("reservation not current")
        return self._reply(attempt, links, prepared_execution_id=m["execution_id"])

    def execute(self, attempt, links):
        from .t017_dispatch import dispatch_runtime
        m = self._material(attempt)
        row = self._check_row(attempt, self.queue.runtime_get(links["queue_job_id"]),
                              {"queue_job_id": links["queue_job_id"]})
        if links["prepared_execution_id"] != m["execution_id"]:
            raise Blocked("prepared execution mismatch")
        def start(evidence):
            if (evidence["execution_id"] != m["execution_id"] or
                    evidence["reservation_id"] != links["reservation_id"]):
                raise Blocked("claim mismatch")
            return self.ledger.start(attempt.attempt_id, links["reservation_id"], m["execution_id"],
                                     attempt.request_sha, **self._ledger_args(attempt, "start"))
        def authorize(operation, evidence):
            if not self._auth(attempt)(operation, evidence):
                return False
            if operation == "launch":
                return self.ledger.check_launch(attempt.attempt_id, links["reservation_id"],
                       m["execution_id"], attempt.request_sha,
                       evidence=self.host.ledger_evidence(attempt, "launch")) is True
            return True
        # Older R04 fixture hosts have no output sink. Actual RuntimeHost
        # supplies a bounded private stream sink; usage metadata is not output.
        sink = getattr(self.host, "output_sink", None)
        emit = sink(attempt) if callable(sink) else None
        dispatch_runtime(self.queue, links["queue_job_id"], m["request"], self.manager,
            request_id=self._command(attempt, "dispatch"), expected_revision=row["revision"],
            reservation_id=links["reservation_id"], execution_id=m["execution_id"],
            authorize=authorize, start_reserved=start,
            resolve_reference=self.host.resolve_reference,
            cancel=self.host.cancel_event(attempt), emit=emit, on_result=self.host.on_result(attempt))
        return self._execution_receipt(attempt, links)

    def cancel_before_dispatch(self, attempt, links):
        """Reserved/no-spawn cancellation; no launch or synthetic usage."""
        m = self._material(attempt)
        active = self.ledger.recovery_record()
        if (not active or active["spec"] != m["spec"]
                or active.get("reservation_id") != links["reservation_id"]
                or active.get("state") != "reserved" or active.get("execution_id") is not None
                or m["execution_id"] != links["prepared_execution_id"]):
            raise Blocked("not an unlaunched reservation")
        row = self._check_row(attempt, self.queue.runtime_get(links["queue_job_id"]),
                              {"queue_job_id": links["queue_job_id"]})
        if row.get("state") not in ("queued", "cancelled") or row.get("execution_id") is not None or row.get("usage_id") is not None:
            raise Blocked("queue has a dispatch or uncertain terminal state")
        if self.host.authorize_queue(attempt, "cancel", row) is not True:
            raise Blocked("explicit host stop required")
        if row["state"] == "queued":
            self.queue.runtime_change(row["queue_job_id"], "cancel",
                request_id=self._command(attempt, "reserved_cancel"),
                expected_revision=row["revision"], authorize=self._auth(attempt))
        receipt = self._execution_receipt(attempt, links)
        if receipt.get("kind") != "not_dispatched" or receipt.get("execution_id") is not None:
            raise Blocked("cancel did not establish absence of launch")
        return receipt

    def _execution_receipt(self, attempt, links):
        from .t017_dispatch import runtime_receipt
        r = runtime_receipt(self.queue, links["queue_job_id"], self.manager.usage.path,
                            authorize=self._auth(attempt))
        self._check_row(attempt, r, {"queue_job_id": links["queue_job_id"]})
        if (r["reservation_id"] not in (links["reservation_id"], None) or
                (r["kind"] == "execution" and r["reservation_id"] != links["reservation_id"]) or
                r["execution_id"] not in (links["prepared_execution_id"], None)):
            raise Blocked("terminal reservation or execution mismatch")
        if self.host.verify_terminal(attempt, r) is not True:
            raise Blocked("terminal evidence not trusted")
        return self._reply(attempt, links, **{k:r[k] for k in
             ("receipt_id", "usage_id", "execution_id", "kind", "terminal_state", "process_absent")})

    def settle(self, attempt, links):
        from .t017_dispatch import runtime_receipt
        r = runtime_receipt(self.queue, links["queue_job_id"], self.manager.usage.path,
                            authorize=self._auth(attempt))
        if (r["receipt_id"] != links["receipt_id"] or r["usage_id"] != links["usage_id"]
                or self.host.verify_terminal(attempt, r) is not True):
            raise Blocked("settlement evidence changed")
        active = self.ledger.recovery_record()
        if (not active or active["spec"] != self._material(attempt)["spec"] or
                active["reservation_id"] != links["reservation_id"]):
            raise Blocked("settlement reservation mismatch")
        execution_id = active.get("execution_id")
        if execution_id != r["execution_id"] and not (
                execution_id is None and r["kind"] == "not_dispatched"):
            raise Blocked("settlement execution mismatch")
        # No token inference: host may return None, which charges reserved caps.
        observed = None if r["kind"] == "not_dispatched" else self.host.verified_observed(attempt, r)
        args = self._ledger_args(attempt, "finish")
        reply = self.ledger.finish(attempt.attempt_id, links["reservation_id"], execution_id,
              r["terminal_state"], r["receipt_id"], r["usage_id"], observed, **args)
        if reply["result"] != r["terminal_state"]:
            raise Blocked("settlement not verified")
        return self._reply(attempt, links, settlement_id=args["request_id"], process_absent=True)

    def apply(self, attempt, links):
        # Host verifies actual peer settlement and graph intent/receipt, then CAS.
        # Never construct a graph receipt from UI or raw model text.
        receipt_id = self.host.apply_graph(attempt, dict(links))
        return self._reply(attempt, links, graph_receipt_id=identity(receipt_id))

    def recover(self, attempt, phase, links):
        # Recovery only reads actual existing evidence. Ambiguous writes stay
        # quarantined. Host must prove settlement/graph CAS independently.
        if phase == "execute":
            try:
                return self._execution_receipt(attempt, links)
            except (RuntimeError, PermissionError, ValueError):
                return None
        return self.host.recover_evidence(attempt, phase, dict(links))
