"""Read-only UI projections of TF01's actual canonical Authority domain.

No second store, revisions, commands, grants or provider I/O. These ports are
bound only to the concrete private TF01 RuntimeDomain, not fixture adapters.
"""
from threading import RLock
from .t023_wiring import Blocked, identity
from .t023_wiring_facade import MUTATE


def bind_domain_projections(domain, ports):
    if (getattr(domain, "auth", None) is not domain.host.authority
            or not callable(getattr(domain, "import_receipt", None))
            or not callable(getattr(domain, "command_status", None))):
        raise ValueError("canonical TF01 domain required")
    domain.import_receipt()  # check retained source/cutover
    reads = dict(ports)
    cache_revision = None
    pending_by_project = {}
    cache_lock = RLock()

    def visible(pid):
        identity(pid)
        if not any(p["id"] == pid for p in domain.ui_scope()["projects"]):
            raise Blocked("project scope")

    def pending(pid):
        # The current canonical schema encrypts command bodies. Cache this
        # bounded projection only at the authoritative common revision; never
        # infer receipt state from UI or create a second persisted index.
        nonlocal cache_revision, pending_by_project
        with cache_lock:
            rev = domain.ui_revision()
            if cache_revision != rev:
                with domain.auth.tx() as db:
                    rows = db.execute("SELECT id,body FROM ui_commands ORDER BY rowid LIMIT 8193").fetchall()
                if len(rows) > 8192:
                    raise Blocked("command receipt projection bound")
                found = {}
                for rid, raw in rows:
                    entry = domain.auth.unseal(raw)
                    if entry.get("state") == "pending":
                        project = identity(entry["project_id"])
                        action = entry["action"]
                        if action not in MUTATE:
                            raise Blocked("unknown pending operation")
                        found.setdefault(project, []).append(
                            {"request_id": identity(rid), "action": action})
                if domain.ui_revision() != rev:
                    raise Blocked("receipt snapshot revision changed")
                pending_by_project, cache_revision = found, rev
            return pending_by_project.get(pid, [])

    def command_get(req):
        pid = req.get("project_id")
        visible(pid)
        p = req.get("payload") or {}
        rid = identity(p.get("request_id"))
        with domain.auth.tx() as db:
            row = db.execute("SELECT digest FROM ui_commands WHERE id=?", (rid,)).fetchone()
        if row is None:
            # Absence is not a positive no-effect proof.
            raise Blocked("command receipt unavailable")
        result = domain.command_status(pid, rid, row[0])
        if result.get("data", {}).get("action") != p.get("action"):
            raise Blocked("command action mismatch")
        return result

    project_read = reads["project.get"]
    def project_get(req):
        result = project_read(req)
        if result.get("ok") is True:
            p = result["data"]["project"]
            pid = p["id"]
            visible(pid)
            items = pending(pid)
            p["unresolved_command"] = dict(items[0]) if items else None
            p["unresolved_command_count"] = len(items)
        return result

    def revoke_allowed(pid):
        # A retained approval may be revoked even if it has expired. Do not
        # infer approval from an estimate or a prepared request.
        visible(pid)
        if not domain.ui_capabilities().get("policy.revoke") is True:
            return False
        proposal = domain.auth.planner_request(pid)
        campaign = domain.host.ledger.policy_snapshot(pid).get("campaign")
        if not proposal or not campaign:
            return False
        ref = campaign.get("approval_sha256")
        with domain.auth.tx() as db:
            row = db.execute("SELECT revoked FROM grants WHERE ref=?", (ref,)).fetchone()
        if row is None or row[0] != 0:
            return False
        grant = domain.auth.grant(ref, current=False)
        return grant.get("purpose") == "policy" and grant.get("project_id") == pid

    def append_action(data, action):
        old = data.get("allowed_actions", [])
        if not isinstance(old, list):
            raise Blocked("invalid action projection")
        data["allowed_actions"] = list(dict.fromkeys([*old, action]))

    for action in ("budget.simulate", "policy.review"):
        original = reads[action]
        def policy_read(req, original=original):
            result = original(req)
            pid = req.get("project_id")
            if result.get("ok") is True and pid is not None and revoke_allowed(pid):
                append_action(result["data"], "policy.revoke")
            return result
        reads[action] = policy_read

    plan_read = reads["plan.get"]
    def plan_get(req):
        result = plan_read(req)
        if result.get("ok") is not True:
            return result
        data = result["data"]
        pid = data.get("project_id")
        visible(pid)
        if revoke_allowed(pid):
            append_action(data, "policy.revoke")
        # Exact TF01 journal/material identity is required for both usage
        # projection and the Planner-specific cancellation route.
        record = domain.host.journal.planner_for_project(pid)
        job = data.get("queue_job_id")
        if record is not None and job:
            attempt = record[0]
            if attempt.project_id == pid and attempt.attempt_id == data.get("attempt_id"):
                material = domain.host.material(attempt)
                if (material.get("request_id") == data.get("request_id")
                        and material.get("spec", {}).get("queue_job_id") == job):
                    policy = getattr(getattr(domain.host, "workflow", None), "policy", None)
                    projection = getattr(policy, "usage_projection", None)
                    if callable(projection):
                        try:
                            usage = projection(attempt)
                        except PermissionError:
                            usage = None  # exact ledger registration not available
                        if usage is not None:
                            observed = data.setdefault("usage", {})
                            def count(key):
                                v = usage.get(key)
                                if v is not None and (type(v) is not int or v < 0):
                                    raise Blocked("invalid accounting projection")
                                return v
                            for source,target in (("provider_requests","observed_requests"),
                                                  ("provider_time_seconds","observed_time_seconds"),
                                                  ("provider_tokens","observed_tokens")):
                                v = count(source)
                                if observed.get(target) is not None and observed[target] != v:
                                    raise Blocked("conflicting accounting projection")
                                observed[target] = v
                            data["local_registry_elapsed_ns"] = count("local_registry_elapsed_ns")
                            data["local_registry_invocations"] = count("local_registry_invocations")
                            if usage.get("accounting_unknown") is True:
                                reasons = data.setdefault("reason_codes", [])
                                if "accounting_blocked" not in reasons:
                                    reasons.append("accounting_blocked")
                    # TF01 accepts a Planner-scoped queue.cancel before enqueue
                    # only for an actual durable journal, never an allocated ID.
                    state, _ = domain.auth.project(pid)
                    if (record[1] < 6 and state in ("running", "paused")
                            and data.get("state") in ("queued", "running")
                            and domain.ui_capabilities().get("queue.cancel") is True):
                        try:
                            queued = domain.host.queue.runtime_get(job)
                        except PermissionError:
                            queued = None
                        if queued is None or (queued.get("queue_job_id") == job
                                and queued.get("project_id") == pid
                                and queued.get("attempt_id") == attempt.attempt_id
                                and queued.get("task_id") == attempt.task_id):
                            data["task_id"] = attempt.task_id
                            append_action(data, "queue.cancel")
        return result

    reads.update({"project.get":project_get, "command.get":command_get, "plan.get":plan_get})

    def capabilities():
        # Read capability only: the underlying actual domain has a scoped
        # command_status port; all write/dispatch capability stays with TF01.
        return dict(domain.ui_capabilities(), **{"command.get":True})

    return reads, capabilities
