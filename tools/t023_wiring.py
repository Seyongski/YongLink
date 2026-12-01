"""T023 orchestration boundary. Peer stores remain authoritative.

Only a trusted host constructs Ports and calls advance/reconcile. IPC reads never
advance work. Journal stores correlation metadata, not prompts/grants/leases.
"""
from contextlib import closing, contextmanager
from dataclasses import dataclass, asdict
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from typing import Protocol


class Blocked(RuntimeError):
    pass


def fingerprint(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode()).hexdigest()


def identity(value):
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", value):
        raise ValueError("invalid identity")
    return value


@dataclass(frozen=True)
class Attempt:
    project_id: str
    graph_id: str
    task_id: str
    stage: str
    attempt_id: str
    request_sha: str

    def __post_init__(self):
        for field in (self.project_id, self.graph_id, self.task_id, self.attempt_id):
            identity(field)
        if self.stage not in ("plan", "implement", "review", "unit_test", "repair",
                              "integrate", "integration_test", "merge_review"):
            raise ValueError("stage")
        if not re.fullmatch(r"[0-9a-f]{64}", self.request_sha):
            raise ValueError("digest")


class Ports(Protocol):
    # All mutating calls must validate current durable authorization and exact
    # attempt identity; no grant comes from UI. No raw output in return values.
    def authorized(self, attempt: Attempt) -> bool: ...
    def ready(self) -> list[Attempt]: ...
    def reconcile_global(self) -> bool: ...
    def enqueue(self, attempt: Attempt) -> dict: ...
    def reserve(self, attempt: Attempt, links: dict) -> dict: ...
    def prepare_execution(self, attempt: Attempt, links: dict) -> dict: ...
    def execute(self, attempt: Attempt, links: dict) -> dict: ...
    def settle(self, attempt: Attempt, links: dict) -> dict: ...
    def apply(self, attempt: Attempt, links: dict) -> dict: ...
    def recover(self, attempt: Attempt, phase: str, links: dict) -> dict | None: ...


# Output identity fields per step. A receipt is required even for failed
# executions; peers must attest actual usage and absence, not a UI status.
STEPS = (
    ("enqueue", ("queue_job_id",)),
    ("reserve", ("reservation_id",)),
    ("prepare_execution", ("prepared_execution_id",)),
    ("execute", ("receipt_id", "usage_id", "execution_id")),
    ("settle", ("settlement_id",)),
    ("apply", ("graph_receipt_id",)),
)


class Journal:
    def __init__(self, path, ports: Ports):
        self.path = Path(path)
        self.ports = ports

    def initialize(self):
        # Explicit trusted startup only; never invoked from a read endpoint.
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._tx(create=True) as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 2):
                raise Blocked("unknown journal schema")
            db.execute("""CREATE TABLE IF NOT EXISTS attempts(
                attempt_id TEXT PRIMARY KEY, spec TEXT NOT NULL,
                logical_key TEXT NOT NULL UNIQUE, step INTEGER NOT NULL DEFAULT 0,
                pending INTEGER NOT NULL DEFAULT 0, links TEXT NOT NULL DEFAULT '{}')""")
            db.execute("PRAGMA user_version=2")

    @contextmanager
    def _tx(self, *, create=False):
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not create and db.execute("PRAGMA user_version").fetchone()[0] != 2:
                    raise Blocked("journal requires explicit schema migration")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def register(self, attempt):
        if self.ports.authorized(attempt) is not True:
            raise Blocked("no trusted grant")
        spec = json.dumps(asdict(attempt), sort_keys=True)
        key = fingerprint([attempt.project_id, attempt.graph_id, attempt.task_id,
                           attempt.stage, attempt.attempt_id])
        with self._tx() as db:
            row = db.execute("SELECT spec FROM attempts WHERE attempt_id=?",
                             (attempt.attempt_id,)).fetchone()
            if row:
                if row[0] != spec:
                    raise Blocked("attempt identity conflict")
                return
            db.execute("INSERT INTO attempts(attempt_id,spec,logical_key) VALUES(?,?,?)",
                       (attempt.attempt_id, spec, key))

    @staticmethod
    def _decode(row):
        return Attempt(**json.loads(row[0])), row[1], bool(row[2]), json.loads(row[3])

    def record(self, attempt_id):
        """Private exact journal receipt; no effect or new registration."""
        with self._tx() as db:
            row = db.execute("SELECT spec,step,pending,links FROM attempts WHERE attempt_id=?",
                             (identity(attempt_id),)).fetchone()
        return self._decode(row) if row else None

    def planner_for_project(self, project_id):
        """Private durable Planner deduplication, including terminal attempts."""
        with self._tx() as db:
            rows = db.execute("SELECT spec,step,pending,links FROM attempts").fetchall()
        matches = [self._decode(row) for row in rows
                   if json.loads(row[0])["project_id"] == project_id
                   and json.loads(row[0])["stage"] == "plan"]
        if len(matches) > 1:
            raise Blocked("multiple Planner attempts require reconciliation")
        return matches[0] if matches else None

    def in_progress(self):
        """Trusted read: unfinished effect or registered attempt blocks other routes."""
        with self._tx() as db:
            return db.execute("SELECT 1 FROM attempts WHERE step<? LIMIT 1",
                              (len(STEPS),)).fetchone() is not None

    def next_unfinished(self):
        """Read the next durable attempt without asking peers for new work."""
        with self._tx() as db:
            row = db.execute("""SELECT spec,step,pending,links FROM attempts
                WHERE step<? ORDER BY CASE WHEN step>0 THEN 0 ELSE 1 END,rowid LIMIT 1""",
                (len(STEPS),)).fetchone()
        return self._decode(row) if row else None

    def project_in_progress(self, project_id):
        with self._tx() as db:
            rows = db.execute("SELECT spec FROM attempts WHERE step<?", (len(STEPS),)).fetchall()
        return any(Attempt(**json.loads(row[0])).project_id == project_id for row in rows)

    def _pending(self):
        with self._tx() as db:
            rows = db.execute("SELECT spec,step,pending,links FROM attempts WHERE pending=1").fetchall()
        if len(rows) > 1:
            raise Blocked("multiple uncertain operations")
        return self._decode(rows[0]) if rows else None

    def _complete(self, attempt, step, links, result):
        phase, keys = STEPS[step]
        if not isinstance(result, dict) or result.get("attempt_id") != attempt.attempt_id:
            raise Blocked("unverified attempt receipt")
        if result.get("request_sha") != attempt.request_sha:
            raise Blocked("receipt digest mismatch")
        if any(result.get(k) != v for k, v in links.items()):
            raise Blocked("receipt link mismatch")
        if phase in ("execute", "settle") and result.get("process_absent") is not True:
            raise Blocked("process cleanup not verified")
        if phase == "execute" and result.get("terminal_state") not in ("completed", "failed", "cancelled"):
            raise Blocked("terminal state not verified")
        merged = dict(links)
        if phase == "execute":
            kind = result.get("kind")
            if kind not in ("execution", "not_dispatched"):
                raise Blocked("terminal receipt kind missing")
            if kind == "execution" and (result.get("usage_id") is None or
                                       result.get("execution_id") != links["prepared_execution_id"]):
                raise Blocked("execution identity or usage missing")
            if kind == "not_dispatched" and (result["terminal_state"] != "cancelled" or
                    result.get("usage_id") is not None or
                    result.get("execution_id") not in (None, links["prepared_execution_id"])):
                raise Blocked("invalid no-dispatch receipt")
            merged.update(terminal_state=result["terminal_state"], kind=kind)
        for key in keys:
            value = result.get(key)
            if phase == "execute" and result.get("kind") == "not_dispatched" and key in ("usage_id", "execution_id") and value is None:
                merged[key] = None
            else:
                merged[key] = identity(value)
        with self._tx() as db:
            n = db.execute("""UPDATE attempts SET step=?,pending=0,links=?
                WHERE attempt_id=? AND step=? AND pending=1 AND links=?""",
                (step+1, json.dumps(merged, sort_keys=True), attempt.attempt_id,
                 step, json.dumps(links, sort_keys=True))).rowcount
            if n != 1:
                raise Blocked("journal CAS conflict")

    def reconcile(self):
        # Only the singleton host recovery owner may invoke this after startup
        # or fault, never concurrent with a live advance call.
        pending = self._pending()
        if pending:
            attempt, step, _, links = pending
            result = self.ports.recover(attempt, STEPS[step][0], dict(links))
            if result is None:
                raise Blocked("uncertain operation; no replay")
            self._complete(attempt, step, links, result)
        if self.ports.reconcile_global() is not True:
            raise Blocked("global reconciliation incomplete")

    def cancel_unenqueued(self, attempt, verify):
        """Only step zero, no pending effect; positive store absence proof.

        Terminal cancellation of registration, not a fabricated queue/usage
        receipt. Never permits a new Planner request or any dispatch replay.
        """
        row = self.record(attempt.attempt_id)
        if row != (attempt, 0, False, {}) or verify(attempt) is not True:
            raise Blocked("pre-enqueue absence not verified")
        links = json.dumps({"kind":"never_enqueued","terminal_state":"cancelled",
                            "no_effect_verified":True},sort_keys=True)
        with self._tx() as db:
            n = db.execute("UPDATE attempts SET step=?,links=? WHERE attempt_id=? AND step=0 AND pending=0 AND links='{}'",
                           (len(STEPS),links,attempt.attempt_id)).rowcount
            if n != 1:
                raise Blocked("pre-enqueue cancel CAS conflict")
        return True

    def cancel_queue_only(self, attempt, cancel):
        """Step one cancellation with durable intent, exact queue receipt only.
        Never pretend a scheduler reservation/usage existed.
        """
        row = self.record(attempt.attempt_id)
        if row is None or row[0] != attempt or row[1] != 1:
            raise Blocked("queue-only cancellation scope")
        _, _, pending, links = row
        if pending and links.get("cancel_intent") is not True:
            raise Blocked("reservation effect must reconcile first")
        if not pending:
            original = json.dumps(links, sort_keys=True)
            links["cancel_intent"] = True
            with self._tx() as db:
                if db.execute("UPDATE attempts SET pending=1,links=? WHERE attempt_id=? AND step=1 AND pending=0 AND links=?",
                              (json.dumps(links,sort_keys=True),attempt.attempt_id,original)).rowcount != 1:
                    raise Blocked("queue-only cancellation CAS")
        receipt = cancel(attempt, dict(links))
        if (receipt.get("kind") != "not_dispatched" or receipt.get("terminal_state") != "cancelled"
                or receipt.get("execution_id") is not None or receipt.get("usage_id") is not None
                or receipt.get("reservation_id") is not None or receipt.get("process_absent") is not True
                or receipt.get("queue_job_id") != links["queue_job_id"]
                or receipt.get("attempt_id") != attempt.attempt_id
                or receipt.get("request_sha256") != attempt.request_sha):
            raise Blocked("queue-only absence receipt mismatch")
        terminal = dict(queue_job_id=links["queue_job_id"],receipt_id=identity(receipt["receipt_id"]),
                        kind="not_dispatched",terminal_state="cancelled",no_effect_verified=True)
        with self._tx() as db:
            if db.execute("UPDATE attempts SET step=?,pending=0,links=? WHERE attempt_id=? AND step=1 AND pending=1 AND links=?",
                          (len(STEPS),json.dumps(terminal,sort_keys=True),attempt.attempt_id,json.dumps(links,sort_keys=True))).rowcount != 1:
                raise Blocked("queue-only terminal CAS")
        return True

    def advance_reserved_cancel(self, attempt):
        """Explicit host stop of a reserved attempt with no launch.

        Uses the same durable prepare/execute receipt boundaries. The execute
        boundary in this path is a verified cancellation, never a provider call.
        Unknown effects remain pending and require ordinary reconciliation.
        """
        if self._pending() or self.ports.reconcile_global() is not True:
            raise Blocked("reconcile before cancellation")
        row = self.next_unfinished()
        if not row or row[0] != attempt or row[1] not in (2, 3):
            raise Blocked("no matching reserved attempt to cancel")
        _, step, _, links = row
        with self._tx() as db:
            if db.execute("SELECT 1 FROM attempts WHERE pending=1").fetchone():
                raise Blocked("another operation active")
            n = db.execute("UPDATE attempts SET pending=1 WHERE attempt_id=? AND step=? AND pending=0",
                           (attempt.attempt_id, step)).rowcount
            if n != 1:
                raise Blocked("journal cancellation CAS conflict")
        result = (self.ports.prepare_execution(attempt, dict(links)) if step == 2
                  else self.ports.cancel_before_dispatch(attempt, dict(links)))
        if step == 3 and (result.get("kind") != "not_dispatched" or result.get("terminal_state") != "cancelled"):
            raise Blocked("cancellation is not verified no-dispatch")
        self._complete(attempt, step, links, result)
        return True

    def advance(self):
        """One durable step, invoked only by trusted singleton runtime loop.
        A crash after intent but before receipt quarantines until reconciliation.
        No DB transaction is held across peer calls.
        """
        if self._pending() or self.ports.reconcile_global() is not True:
            raise Blocked("reconcile before dispatch")
        # Finish already started work before asking for fresh approvals/ready
        # nodes. In particular grant expiry cannot suppress settlement.
        with self._tx() as db:
            in_progress = db.execute("SELECT 1 FROM attempts WHERE step<?",
                                     (len(STEPS),)).fetchone()
        if not in_progress:
            for attempt in self.ports.ready():
                self.register(attempt)
        with self._tx() as db:
            row = db.execute("""SELECT spec,step,pending,links FROM attempts
                WHERE step<? ORDER BY CASE WHEN step>0 THEN 0 ELSE 1 END,rowid LIMIT 1""",
                (len(STEPS),)).fetchone()
        if row is None:
            return False
        attempt, step, _, links = self._decode(row)
        if step <= 3 and self.ports.authorized(attempt) is not True:
            raise Blocked("authorization revoked or expired")
        with self._tx() as db:
            if db.execute("SELECT 1 FROM attempts WHERE pending=1").fetchone():
                raise Blocked("another operation active")
            n = db.execute("UPDATE attempts SET pending=1 WHERE attempt_id=? AND step=? AND pending=0",
                           (attempt.attempt_id, step)).rowcount
            if n != 1:
                raise Blocked("journal CAS conflict")
        result = getattr(self.ports, STEPS[step][0])(attempt, dict(links))
        self._complete(attempt, step, links, result)
        return True
