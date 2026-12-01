"""T022 envelope over a host-injected trusted runtime.

The host, not the IPC caller, chooses the adapter and grants. The adapter
must own durable CAS/request receipts across its actions and return sanitized
snapshots. No adapter is registered by this module.
"""
from .t023_wiring import identity, fingerprint, Blocked

READ = frozenset(("project.list", "project.get", "agents.list", "budget.simulate",
                  "plan.get", "policy.review", "command.get", "graph.get", "candidate.list", "candidate.get",
                  "history.list", "work.summary", "queue.list", "queue.get",
                  "queue.log", "scheduler.get"))
SELECT = frozenset(("project.select", "task.select"))
MUTATE = frozenset(("project.save_draft", "policy.prepare", "policy.approve", "policy.revoke", "plan.request", "plan.approve_start",
                    "candidate.review", "candidate.test", "candidate.repair",
                    "candidate.merge_preview", "candidate.merge_approve",
                    "queue.pause", "queue.resume", "queue.stop", "queue.cancel",
                    "queue.recover", "queue.retry", "queue.priority"))
ALL = READ | SELECT | MUTATE
FIELDS = {"project_id", "task_id", "attempt_id", "candidate_id", "expected_revision",
          "request_id", "payload", "job_id"}
# Explicit scope/credential grants must originate outside this envelope.
PRIVATE = {"approved", "approval", "grant", "lease", "credential", "password",
           "api_key", "access_token", "refresh_token", "secret", "raw_prompt",
           "grant_ref", "approval_ref", "credential_ref", "request_ref", "repo_ref", "budget_ref", "proof"}


def reject_private(value, depth=0):
    if depth > 16:
        raise ValueError("request depth")
    if isinstance(value, dict):
        for key, v in value.items():
            if key.lower() in PRIVATE:
                raise ValueError("private field")
            reject_private(v, depth+1)
    elif isinstance(value, list):
        if len(value) > 512:
            raise ValueError("array size")
        for v in value:
            reject_private(v, depth+1)


def capabilities(adapter):
    supplied = adapter.capabilities() if adapter is not None else {}
    # The candidate UI also consumes this host-verified, non-action capability.
    return {action: supplied.get(action) is True for action in sorted(ALL | {"sandbox_verified"})}


def error(revision, caps, code, message, retryable=False):
    return {"ok": False, "revision": revision, "data": {}, "capabilities": caps,
            "error": {"code": code, "message": message, "retryable": retryable}}


def dispatch(action, request, adapter=None):
    caps = {action: False for action in sorted(ALL | {"sandbox_verified"})}
    revision = 0
    submitted = False
    try:
        if adapter is not None:
            revision = adapter.revision()
            if type(revision) is not int or revision < 0:
                revision = 0
                raise Blocked("invalid revision")
            caps = capabilities(adapter)
        if action not in ALL or not caps.get(action, False):
            return error(revision, caps, "unsupported",
                         "host_not_registered" if adapter is None else "Trusted runtime action unavailable")
        if not isinstance(request, dict) or set(request) - FIELDS:
            raise ValueError("request envelope")
        reject_private(request)
        for field in ("project_id", "task_id", "attempt_id", "candidate_id", "job_id"):
            if request.get(field) is not None:
                identity(request[field])
        if request.get("payload") is not None and not isinstance(request["payload"], dict):
            raise ValueError("payload")
        if action in MUTATE:
            # Preview is read-only, but bound to a revision and candidate identity.
            if action != "candidate.merge_preview":
                identity(request.get("request_id"))
            expected = request.get("expected_revision")
            if type(expected) is not int or expected < 0:
                raise ValueError("revision")
            # Adapter must check exact replay BEFORE CAS and atomically persist
            # receipt; do not perform a non-atomic facade revision comparison.
            command_digest = fingerprint([action, request])
            submitted = True
            result = adapter.command(action, request, command_digest)
        elif action in SELECT:
            result = adapter.select(action, request)
        else:
            result = adapter.read(action, request)
        if (not isinstance(result, dict) or type(result.get("ok")) is not bool
                or type(result.get("revision")) is not int or result["revision"] < 0
                or not isinstance(result.get("data"), dict)):
            raise Blocked("unverified facade response")
        reject_private(result)
        if not result["ok"] and not isinstance(result.get("error"), dict):
            raise Blocked("missing error")
        return {**result, "capabilities": capabilities(adapter)}
    except (ValueError, TypeError, KeyError):
        if submitted:
            return error(revision, dict.fromkeys(caps, False), "not_ready",
                         "Runtime result unavailable; reconcile", True)
        return error(revision, caps, "invalid_request", "Invalid runtime request")
    except Exception:
        # Do not expose exception text, credentials or paths. A command may
        # have committed; callers must reconcile, not retry with a new ID.
        return error(revision, dict.fromkeys(caps, False), "not_ready", "Runtime result unavailable; reconcile", True)


def handle_runtime(req, send, *, adapter=None):
    if (not isinstance(req, dict) or set(req) != {"version", "action", "operation", "request"}
            or type(req["version"]) is not int or req["version"] != 1
            or req["action"] != "t023_runtime"):
        raise ValueError("runtime IPC envelope")
    send("t023_runtime", data=dispatch(req["operation"], req["request"], adapter))


def work_summary(history, tasks, projects, *, counts_complete, history_complete):
    """Inputs are authoritative, account-scoped persisted snapshots; never infer origin."""
    normal = [h for h in history if h.get("origin") == "normal" and h.get("usage_id")]
    seen = set()
    recent = []
    for h in normal:  # backend provides descending timestamp order
        if h["usage_id"] not in seen:
            recent.append(dict(h, kind="normal"))
            seen.add(h["usage_id"])
        if len(recent) == 7:
            break
    counts = dict.fromkeys(("waiting", "running", "completed", "failed", "other"), 0)
    logical = set()
    for task in tasks:
        key = tuple(task.get(k) for k in ("project_id", "graph_id", "task_id"))
        if not all(key) or key in logical:
            counts_complete = False
            continue
        logical.add(key)
        state = task.get("state")
        category = ("waiting" if state in ("draft", "blocked_dependency", "queued",
                    "blocked_quota", "blocked_budget", "blocked_approval", "paused")
                    else "running" if state in ("running", "cancel_requested")
                    else state if state in ("completed", "failed") else "other")
        counts[category] += 1
    return {"recent_normal": recent, "projects": projects,
            "counts": counts if counts_complete else dict.fromkeys(counts),
            "counts_complete": counts_complete,
            "recent_normal_complete": history_complete,
            "unknown_origin_count": sum(h.get("origin") not in ("normal", "collaboration")
                                        for h in history)}
