"""Read-only T022 adapter. No initialization, migration, provider or dispatch."""
from contextlib import closing
from pathlib import Path
import sqlite3

from .usage_manager import UsageManager, default_db
from .execution_queue import ident

PROVIDERS = {"codex", "antigravity-cli", "chatgpt", "gemini-cli", "claude-code"}


def _read(path, query, args=()):
    path = Path(path)
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro",
                                 uri=True, timeout=1)) as conn:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        return [dict(r) for r in conn.execute(query, args)]


def history(path, accounts, *, normal_only=False, visible_projects=None, project_id=None):
    if not isinstance(accounts, dict) or any(
        p not in PROVIDERS or not isinstance(a, str) or not a.strip()
        for p, a in accounts.items()
    ):
        raise ValueError("account scope")
    if not accounts:
        return []
    clause = " OR ".join("(provider=? AND account=?)" for _ in accounts)
    args = tuple(v for pair in accounts.items() for v in pair)
    # Apply account/project scope before LIMIT. Legacy rows without origin
    # remain unknown, and cannot be attributed to a project.
    filters = ["(" + clause + ")"]
    if normal_only or visible_projects is not None or project_id is not None:
        columns = {c["name"] for c in _read(path, "PRAGMA table_info(tasks)")}
        if normal_only:
            if "origin" not in columns:
                return []
            filters.append("origin='normal'")
        if project_id is not None:
            if visible_projects is None or project_id not in visible_projects:
                raise ValueError("project scope")
            if not {"origin", "project_id"} <= columns:
                return []
            filters.append("origin='collaboration' AND project_id=?")
            args += (project_id,)
        elif visible_projects is not None and "origin" in columns:
            ids = sorted(set(visible_projects))
            if ids and "project_id" in columns:
                filters.append("(origin!='collaboration' OR project_id IN (" +
                               ",".join("?" for _ in ids) + "))")
                args += tuple(ids)
            else:
                filters.append("origin!='collaboration'")
    rows = _read(path, "SELECT * FROM tasks WHERE " + " AND ".join(filters) +
                 " ORDER BY started_at DESC,id LIMIT " + ("7" if normal_only else "100"), args)
    # Same persisted usage/report decoding as the existing History UI.
    return [UsageManager._task_report(row) for row in rows]


def queue(path):
    # Legacy queue has no graph/project linkage. Never manufacture such IDs.
    rows = _read(path, """SELECT id,priority,state,attempt,max_attempts,stage,
                        created_at,updated_at,execution_id,usage_id
                        FROM queue_jobs ORDER BY
                        CASE WHEN state IN ('running','cancel_requested') THEN 0
                        WHEN state='queued' THEN 1 ELSE 2 END,
                        priority DESC,updated_at DESC,id LIMIT 200""")
    return [dict(job_id=r.pop("id"), project_id=None, task_id=None,
                 attempt_id=r.get("execution_id"), provider_id=None,
                 model_id=None, attempt_count=r["attempt"], attempt_limit=r["max_attempts"], allowed_actions=[], reason="legacy_queue_unlinked",
                 **r) for r in rows]


def queue_events(path, job_id):
    ident(job_id)
    rows = _read(path, """SELECT seq,job_id,attempt,state,stage,at,execution_id,usage_id
                        FROM queue_events WHERE job_id=? ORDER BY seq DESC LIMIT 100""",
                 (job_id,))
    return list(reversed(rows))


def handle_read(req, send, *, usage_path=None):
    if set(req) not in ({"version", "action", "accounts"}, {"version", "action", "accounts", "job_id"}) or type(req["version"]) is not int or req["version"] != 1 or req["action"] != "t022_read":
        raise ValueError("T022 read envelope")
    path = Path(usage_path) if usage_path is not None else default_db()
    queue_path = path.parent / "execution-queue" / "execution-queue.sqlite3"
    data = {"history": history(path, req["accounts"]), "jobs": queue(queue_path)}
    if "job_id" in req:
        data["events"] = queue_events(queue_path, req["job_id"])
    send("t022_read", data=data)
