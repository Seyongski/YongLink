"""Scoped read projections for already-open R01/R02/R03 runtime stores.

Host resolves visible graph/project/account scope; UI cannot choose storage roots.
No provider refresh, construction, or mutations here.
"""
from pathlib import Path
from .t022_read import history, _read
from .t023_wiring_facade import work_summary
from .t023_wiring import Blocked


def task_rows(graph, *, snapshot=None):
    snap = graph.public_status() if snapshot is None else snapshot
    rows = []
    for row in snap["tasks"]:
        states = row["states"]
        active = snap.get("active")
        ready_stage = next((stage for task, stage in snap.get("ready", []) if task == row["task_id"]), None)
        if active and active["task_id"] == row["task_id"]:
            # Graph intent alone is not proof of running. Actual queue state is
            # projected separately, and uncertainty is never shown as progress.
            state = "unknown" if snap["uncertain"] else "blocked_approval"
        elif states and all(v == "passed" for v in states.values()):
            state = "completed"
        elif any(v == "failed" for v in states.values()):
            state = "failed"
        elif ready_stage is not None and snap["approved"]:
            # A ready intent is not proof that the Host accepted or enqueued it.
            state = "blocked_approval"
        else:
            state = "draft" if not snap["approved"] else "blocked_dependency"
        rows.append(dict(project_id=snap["project_id"], graph_id=snap["graph_id"],
                         task_id=row["task_id"], id=row["task_id"], title=row["task_id"],
                         depends_on=row["depends_on"], state=state,
                         stage_states=states, attempt_count=None, attempt_limit=None,
                         allowed_paths=row.get("paths", []),
                         role=None, stage=active["stage"] if active and active["task_id"] == row["task_id"] else ready_stage,
                         repair_generation=row.get("repairs"),
                         reason=("uncertain graph attempt" if snap["uncertain"] else
                                 "failed stage: " + ", ".join(k for k,v in states.items() if v == "failed")
                                 if state == "failed" else "ready intent; dispatch not confirmed" if ready_stage else "graph intent/status only")))
    return rows


def queue_row(queue, job_id, visible_projects):
    r = queue.runtime_get(job_id)
    if r["project_id"] not in visible_projects:
        raise Blocked("queue scope changed")
    allowed = ("project_id", "graph_id", "task_id", "attempt_id", "execution_id",
               "usage_id", "reservation_id", "state", "stage", "queue_stage", "priority", "revision",
               "created_at", "updated_at", "stage_generation")
    return dict({k:r.get(k) for k in allowed}, job_id=r["queue_job_id"],
                attempt_count=None, attempt_limit=None,
                queue_local_attempt=r.get("attempt"), queue_local_attempt_limit=r.get("max_attempts"),
                provider_id=None, model_id=None, allowed_actions=[], reason="read-only")


def scoped_queue(queue, visible_projects, *, limit=200):
    # Read the exact scoped binding rows before selecting a bounded page.
    # Do not expose standalone/foreign account rows through runtime facade.
    visible_projects = sorted(set(visible_projects))
    if not visible_projects:
        return [], True
    if type(limit) is not int or not 1 <= limit <= 200:
        raise ValueError("queue page limit")
    placeholders = ",".join("?" for _ in visible_projects)
    rows = _read(queue.path, """SELECT b.job_id FROM runtime_bindings b
        JOIN queue_jobs q ON q.id=b.job_id WHERE b.project_id IN (""" +
        placeholders + """) ORDER BY CASE WHEN q.state IN ('running','cancel_requested')
        THEN 0 WHEN q.state='queued' THEN 1 ELSE 2 END, q.priority DESC,q.updated_at DESC,q.id
        LIMIT ?""", (*visible_projects, limit+1))
    result = []
    for item in rows[:limit]:
        result.append(queue_row(queue, item["job_id"], visible_projects))
    return result, len(rows) <= limit


def runtime_summary(usage_path, accounts, graphs, projects, queue, *, complete_graph_scope=False):
    # Explicit origin tags only. A bounded history page may miss older normal
    # rows; indicate completeness only if seven found or fewer than page limit.
    graphs = list(graphs)
    visible = {p["id"] for p in projects}
    h = [dict(r, usage_id=r["id"], kind=r.get("origin", "unknown"))
         for r in history(usage_path, accounts, visible_projects=visible)]
    snapshots = [(g, g.public_status()) for g in graphs]
    if any(s["project_id"] not in visible for _, s in snapshots):
        raise Blocked("graph scope changed")
    rows = [r for g, snap in snapshots for r in task_rows(g, snapshot=snap)]
    jobs, complete = scoped_queue(queue, [p["id"] for p in projects])
    # Current attempt selected by graph active identity, not arbitrary historical retry.
    active = {}
    for g, s in snapshots:
        if s.get("active") and not s.get("uncertain"):
            active[(s["project_id"], s["graph_id"], s["active"]["task_id"])] = s["active"]["attempt_id"]
    for row in rows:
        key = (row["project_id"], row["graph_id"], row["task_id"])
        matches = [j for j in jobs if (j["project_id"], j["graph_id"], j["task_id"]) == key
                   and j["attempt_id"] == active.get(key)]
        if len(matches) == 1 and matches[0]["state"] in ("queued","running","cancel_requested"):
            row["state"] = matches[0]["state"]
            row["stage"] = matches[0]["stage"]
            row["usage_id"] = matches[0]["usage_id"]
            row["reason"] = "persisted queue state for exact active attempt"
    summary = work_summary(h, rows, projects, counts_complete=complete_graph_scope and complete,
        history_complete=len(h)<100 or len({r["usage_id"] for r in h if r.get("origin")=="normal"})>=7)
    # Bounded independent origin query, not a guess from the latest 100 rows.
    normal = [dict(r, usage_id=r["id"], kind="normal")
              for r in history(usage_path, accounts, normal_only=True)]
    summary["recent_normal"] = normal
    # Do not infer full coverage when old/unclassified rows or missing scope exist.
    summary["recent_normal_complete"] = len(normal) == 7 or (
        summary["recent_normal_complete"] and summary["unknown_origin_count"] == 0
        and bool(accounts) and Path(usage_path).is_file()
        and any(c["name"] == "origin" for c in _read(usage_path, "PRAGMA table_info(tasks)")))
    return summary, h, jobs
