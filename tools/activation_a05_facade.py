"""Host-injected full-domain T022 adapter. No worker, provider or DB lifecycle.

The Host owns one durable revision and command receipts; this class cannot
mint grants or advance revisions. Registration is explicit by the LEAD.
"""
from .t023_wiring import Blocked
from .t023_wiring_facade import READ, SELECT, MUTATE, ALL


class RuntimeUIAdapter:
    """Bind a trusted host's typed UI ports, not IPC-controlled callables.

    read_ports: action -> (request) -> envelope (no writes)
    select_port: (action, request) -> envelope (session selection only)
    command_port: (action, request, digest) -> durable envelope
    capabilities: callable returning current host capability booleans.
    All ports must independently authorize account/project/attempt scope.
    Commands must perform replay-before-CAS and trusted human approval.
    """
    def __init__(self, *, revision, capabilities, read_ports, select_port, command_port):
        if set(read_ports) != READ or not all(callable(p) for p in read_ports.values()):
            raise ValueError("complete read domain required")
        if not all(callable(p) for p in (revision, capabilities, select_port, command_port)):
            raise ValueError("trusted runtime ports required")
        self._revision = revision
        self._capabilities = capabilities
        self._reads = dict(read_ports)
        self._select = select_port
        self._command = command_port

    def revision(self):
        return self._revision()

    def capabilities(self):
        caps = self._capabilities()
        if not isinstance(caps, dict):
            raise Blocked("invalid host capabilities")
        return {k: caps.get(k) is True for k in ALL | {"sandbox_verified"}}

    def _snapshot(self, port, *args):
        before = self.revision()
        result = port(*args)
        after = self.revision()
        if before != after or not isinstance(result, dict) or result.get("revision") != after:
            raise Blocked("snapshot revision changed")
        return result

    def read(self, action, request):
        if action not in READ:
            raise ValueError("read operation")
        return self._snapshot(self._reads[action], request)

    def select(self, action, request):
        if action not in SELECT:
            raise ValueError("selection operation")
        # Session selection must not mutate the persisted revision domain.
        return self._snapshot(self._select, action, request)

    def command(self, action, request, digest):
        if action not in MUTATE:
            raise ValueError("command operation")
        # Merge preview is revision-bound read-only; it cannot grant approval.
        if action == "candidate.merge_preview":
            return self._snapshot(self._command, action, request, digest)
        # No facade-side CAS or retry: the host owns durable replay/receipt.
        return self._command(action, request, digest)


def scoped_read_ports(*, revision, scope, queue, usage_path, graph_for, domain_reads,
                      queue_metadata=None):
    """Concrete read ports over existing stores; host supplies trusted scope.

    scope() -> {accounts, projects, graphs, complete_graph_scope}; projects
    are sanitized visible snapshots, graphs are already-open graph objects.
    domain_reads provide draft/catalog/plan/candidate/scheduler projections.
    queue_metadata(row) optionally supplies host-attested display metadata and
    action allowlist for that exact row; no access is granted here.
    """
    from .t023_wiring_read import runtime_summary, queue_row, scoped_queue, task_rows
    from .t023_wiring import identity
    from .t022_read import history
    from .t023_wiring_facade import READ

    def envelope(data):
        return {"ok": True, "revision": revision(), "data": data}

    def visible(request):
        current = scope()
        ids = {p["id"] for p in current["projects"]}
        project_id = request.get("project_id")
        if project_id is not None and project_id not in ids:
            raise Blocked("project scope")
        return current, ids if project_id is None else {project_id}

    def detail(row):
        if queue_metadata is None:
            return row
        meta = queue_metadata(dict(row))
        if not isinstance(meta, dict):
            raise Blocked("queue display metadata")
        # Never overwrite persisted identity, lifecycle, priority or usage.
        fields = ("title", "project_name", "role", "provider_id", "model_id",
                  "reason", "depends_on", "candidate_id", "observed_tokens",
                  "token_target", "started_at", "finished_at", "elapsed_seconds",
                  "attempt_count", "attempt_limit",
                  "allowed_actions")
        result = dict(row, **{k: meta[k] for k in fields if k in meta})
        actions = result["allowed_actions"]
        if not isinstance(actions, list) or any(
            a not in MUTATE or not a.startswith("queue.") for a in actions
        ):
            raise Blocked("queue action metadata")
        return result

    def exact_row(request):
        _, ids = visible(request)
        payload = request.get("payload") or {}
        if request.get("job_id") is not None and payload.get("job_id") is not None and request["job_id"] != payload["job_id"]:
            raise Blocked("conflicting job identity")
        job = identity(request.get("job_id") or payload.get("job_id"))
        row = queue_row(queue, job, ids)
        for key in ("project_id", "task_id", "attempt_id"):
            if request.get(key) != row[key]:
                raise Blocked("queue identity mismatch")
        return detail(row)

    def queue_list(request):
        current, ids = visible(request)
        rows, complete = scoped_queue(queue, ids)
        return envelope(dict(items=[detail(r) for r in rows], correlation_complete=complete and current["complete_graph_scope"]))

    def queue_get(request):
        return envelope({"item": exact_row(request)})

    def queue_log(request):
        row = exact_row(request)
        payload = request.get("payload") or {}
        cursor = payload.get("cursor")
        if cursor is not None and (not isinstance(cursor, str) or not cursor.isascii()
                                   or not cursor.isdecimal() or len(cursor) > 18):
            raise ValueError("event cursor")
        after = int(cursor) if cursor is not None else 0
        events = queue.runtime_events(row["job_id"], after=after, limit=101)
        entries = []
        for event in events[:100]:
            if event.get("queue_job_id") != row["job_id"] or any(event.get(k) != row[k] for k in ("project_id", "graph_id", "task_id", "attempt_id")):
                raise Blocked("event scope")
            # Only typed event metadata; no provider transcript or arbitrary text.
            state = event.get("state")
            stage = event.get("stage")
            if state not in ("queued", "running", "cancel_requested", "completed", "failed",
                             "cancelled", "interrupted", "paused"):
                state = "unknown"
            if stage not in ("pending", "claimed", "dispatching", "provider_started",
                             "provider_returned", "terminal", "preflight", "executing", "finalizing"):
                stage = "unknown"
            entries.append({"at": event["at"], "message": state + " / " + stage})
        return envelope(dict({k: row[k] for k in ("job_id", "project_id", "task_id", "attempt_id")},
                             redacted=True, entries=entries, transcript_available=False,
                             next_cursor=str(events[99]["seq"]) if len(events)>100 else None))

    def work(request):
        current, ids = visible(request)
        graphs = current["graphs"] if request.get("project_id") is None else [g for g in current["graphs"] if g.public_status()["project_id"] in ids]
        summary, _, _ = runtime_summary(usage_path, current["accounts"], graphs,
            [p for p in current["projects"] if p["id"] in ids], queue,
            complete_graph_scope=current["complete_graph_scope"])
        return envelope(summary)

    def history_list(request):
        current, _ = visible(request)
        visible_ids = {p["id"] for p in current["projects"]}
        rows = history(usage_path, current["accounts"], visible_projects=visible_ids,
                       project_id=request.get("project_id"))
        return envelope(dict(items=[dict(r, usage_id=r["id"], kind=r["origin"]) for r in rows],
                             classification_complete=all(r["origin"] != "unknown" for r in rows)))

    def graph_get(request):
        _, ids = visible(request)
        pid = request.get("project_id")
        if pid is None or pid not in ids:
            raise Blocked("graph project required")
        graph = graph_for(pid)
        snap = graph.public_status()
        if snap["project_id"] != pid:
            raise Blocked("graph identity")
        rows = task_rows(graph, snapshot=snap)
        jobs, complete = scoped_queue(queue, {pid})
        active = snap.get("active")
        for row in rows:
            attempts = [detail(j) for j in jobs if j["graph_id"] == snap["graph_id"]
                        and j["task_id"] == row["task_id"]]
            row["attempts"] = attempts
            matches = [j for j in attempts if active and not snap["uncertain"]
                       and active["task_id"] == row["task_id"] and j["attempt_id"] == active["attempt_id"]]
            if len(matches) == 1 and matches[0]["state"] in ("queued", "running", "cancel_requested"):
                row.update(state=matches[0]["state"], stage=matches[0]["stage"],
                           usage_id=matches[0]["usage_id"], reason=matches[0]["reason"])
        # The host's plan projection supplies review/approval eligibility. It
        # must match this exact digest; graph intent alone grants nothing.
        plan = domain_reads["plan.get"](request)
        data = plan.get("data", {})
        verified = (plan.get("ok") is True and plan.get("revision") == revision()
                    and data.get("graph_id") == snap["graph_id"]
                    and data.get("plan_sha") == snap["plan_digest"])
        actions = data.get("allowed_actions", []) if verified else []
        if not isinstance(actions, list):
            raise Blocked("plan action metadata")
        return envelope(dict(project_id=pid, graph_id=snap["graph_id"], plan_sha=snap["plan_digest"],
            read_only=not verified, reviewed=verified and data.get("reviewed") is True,
            allowed_actions=["plan.approve_start"] if not snap["approved"] and not snap["uncertain"] and "plan.approve_start" in actions else [],
            tasks=rows, integration=snap["integration"], approved_state=snap["approved"],
            attempts_complete=complete, base_sha=snap.get("base_sha")))

    owned = {"queue.list": queue_list, "queue.get": queue_get, "queue.log": queue_log,
             "work.summary": work, "history.list": history_list, "graph.get": graph_get}
    if set(domain_reads) != READ - set(owned):
        raise ValueError("host domain read ports incomplete")
    return {**domain_reads, **owned}


def scheduler_project_view(status, project_id, *, visible_projects, attempt_id=None,
                           attempt_project=None, verified_token_cap=None):
    """Translate A02 status only. Host independently scopes the attempt and cap.

    Ledger hard limits/reservations are recorded budget constraints, not proof
    that a provider enforces a per-call token cap. That proof is a separate
    exact-attempt Host input; absent proof remains unknown. No eligibility or
    provider capacity is minted here.
    """
    if project_id not in visible_projects or status.get("runtime_max_parallel") != 1:
        raise Blocked("scheduler scope or parallel contract")
    project = status.get("projects", {}).get(project_id)
    if not isinstance(project, dict):
        return {"configured": False, "runtime_max_parallel": 1, "reason": "project ledger unavailable"}
    def number(mapping, key):
        value = mapping.get(key) if isinstance(mapping, dict) else None
        return value if type(value) is int and value >= 0 else None
    jobs = [j for j in status.get("jobs", []) if j.get("id") == attempt_id]
    job = jobs[0] if attempt_id is not None and attempt_project == project_id and len(jobs) == 1 else {}
    hard_limits = project.get("hard_limits", {})
    hard_caps = job.get("hard_caps", {})
    observed = project.get("observed", {})
    recorded_cap = number(hard_caps, "tokens")
    enforceable = (type(verified_token_cap) is int and verified_token_cap > 0
                   and recorded_cap == verified_token_cap)
    active = status.get("active")
    reserved = project.get("active_reserved")
    return dict(configured=True, runtime_max_parallel=1,
                active_count=int(active) if type(active) is bool else None,
                policy_mode=project.get("policy_mode"),
                observed_attempts=number(observed, "requests"),
                attempt_limit=number(hard_limits, "requests"),
                observed_tokens=number(observed, "tokens"),
                token_target=number(job, "token_target"),
                hard_token_cap_enforced=enforceable,
                hard_token_cap=verified_token_cap if enforceable else None,
                ledger_token_limit=number(hard_limits, "tokens"),
                ledger_attempt_token_cap=recorded_cap,
                reservation_count=(int(bool(reserved)) if isinstance(reserved, dict) else None),
                unknown_attempts=number(project, "unknown_attempts"),
                token_unknown_attempts=number(project, "token_unknown_attempts"),
                reason=("accounting uncertain" if project.get("accounting_blocked") is True else
                        job.get("reason", "ledger observation only; host authorization separate")))


def bind_runtime_ui(host, *, queue, usage_path, planner=None):
    """Private startup binding to the existing persistent Host, never per IPC call.

    Host supplies its durable full-domain methods. No provider calls, migration,
    grants or fixture fallback. An incomplete Host fails registration closed.
    """
    domains = dict(host.ui_domain_reads())
    # Actual TF01 PlannerDomain owns the authoritative persisted correlation.
    # LEAD supplies the full domain and common revision, never a competing DB.
    if planner is not None:
        if planner.host.queue is not queue:
            raise ValueError("Planner queue identity")
        # The concrete TF01 domain can project its own exact status, action
        # allowlist and accounting evidence. Do not replace it with a narrower
        # PlannerDomain read (which intentionally lacks cancellation authority).
        if getattr(host, "planner", None) is planner:
            if getattr(host, "host", None) is not planner.host:
                raise ValueError("domain Host identity")
        else:
            def visible(pid):
                return any(p["id"] == pid for p in host.ui_scope()["projects"])
            domains["plan.get"] = lambda req: planner.plan_read(
                req, revision=host.ui_revision, visible=visible)
    caps = host.ui_capabilities
    if callable(getattr(host, "import_receipt", None)) and callable(getattr(host, "command_status", None)):
        from .tf04_domain_projection import bind_domain_projections
        domains, caps = bind_domain_projections(host, domains)
    plan_read = domains["plan.get"]

    def exact_plan(request):
        result = plan_read(request)
        requested = (request.get("payload") or {}).get("plan_request_id")
        if requested is not None and result.get("ok") is True:
            data = result.get("data", {})
            if (data.get("project_id") != request.get("project_id")
                    or data.get("request_id") != requested
                    or data.get("state") not in {
                        "queued", "running", "cancel_requested", "completed",
                        "failed", "cancelled", "interrupted", "unknown"}):
                raise Blocked("plan request identity or state")
            usage = data.get("usage")
            if usage is not None:
                if not isinstance(usage, dict):
                    raise Blocked("plan usage")
                observed = usage.get("observed_tokens")
                if observed is not None and (type(observed) is not int or observed < 0):
                    raise Blocked("plan usage")
            if data["state"] == "completed" and not (
                    isinstance(data.get("graph_id"), str) and data["graph_id"]
                    and isinstance(data.get("plan_sha"), str)
                    and len(data["plan_sha"]) == 64
                    and all(c in "0123456789abcdef" for c in data["plan_sha"])):
                raise Blocked("completed plan graph identity")
        return result

    command_read = domains["command.get"]

    def exact_command(request):
        pid = request.get("project_id")
        payload = request.get("payload") or {}
        rid, action = payload.get("request_id"), payload.get("action")
        from .t023_wiring import identity
        identity(pid); identity(rid)
        if action not in MUTATE or set(payload) != {"request_id", "action"}:
            raise Blocked("command receipt query")
        if not any(p["id"] == pid for p in host.ui_scope()["projects"]):
            raise Blocked("command receipt scope")
        result = command_read(request)
        if result.get("ok") is True:
            data = result.get("data", {})
            if (data.get("project_id") != pid or data.get("request_id") != rid
                    or data.get("action") != action or data.get("state") not in
                    {"pending", "committed", "no_effect", "unknown"}):
                raise Blocked("command receipt identity")
            if data["state"] == "no_effect" and data.get("no_effect_verified") is not True:
                raise Blocked("no-effect proof unavailable")
        return result

    domains["command.get"] = exact_command
    domains["plan.get"] = exact_plan
    reads = scoped_read_ports(
        revision=host.ui_revision, scope=host.ui_scope, queue=queue,
        usage_path=usage_path, graph_for=host.ui_graph,
        domain_reads=domains, queue_metadata=host.ui_queue_metadata)
    return RuntimeUIAdapter(
        revision=host.ui_revision, capabilities=caps,
        read_ports=reads, select_port=host.ui_select, command_port=host.ui_command)
