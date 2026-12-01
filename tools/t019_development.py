"""T019 task-level DAG orchestration. No live adapters or host code execution.

The trusted desktop/controller supplies an encrypted CAS store, local approvals
and adapters. Model output is data only. A persisted running receipt is never
automatically replayed, even if the external effect may not have occurred.
"""
from dataclasses import asdict, dataclass
import copy
import hashlib
import json
import re
import uuid
from typing import Protocol

from .development_graph import DevelopmentGraph, Node
from .worktree_review import check_path

STAGES = ("implement", "stage", "review", "test", "merge")
TERMINAL = ("passed", "failed", "cancelled", "interrupted")
AI = ("implement", "review")


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=True, allow_nan=False).encode()).hexdigest()


def hexid(value, length=64):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{%d}" % length, value):
        raise ValueError("invalid identity")
    return value


def identifier(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", value):
        raise ValueError("invalid identifier")
    return value


@dataclass(frozen=True)
class Agent:
    provider: str
    account: str
    model: str

    def __post_init__(self):
        for v in (self.provider, self.account, self.model):
            if not isinstance(v, str) or not 1 <= len(v) <= 128 or any(ord(c) < 32 for c in v):
                raise ValueError("agent identity")


@dataclass(frozen=True)
class Task:
    id: str
    depends: tuple
    paths: tuple
    writer: Agent
    reviewer: Agent
    request_sha256: str


@dataclass(frozen=True)
class Receipt:
    """Construct only in the trusted adapter, never deserialize model JSON here.

    evidence is an opaque reference digest, not guest attestation. candidate is
    the exact actual worktree diff hash; proposal is the typed patch hash.
    """
    passed: bool
    evidence: str
    candidate: str | None = None
    proposal: str | None = None
    usage_id: str | None = None
    worktree_ref: str | None = None


class Store(Protocol):
    def load(self, graph_id: str) -> dict: ...
    def cas(self, graph_id: str, expected_version: int | None, state: dict) -> None: ...


class Adapters(Protocol):
    # Each call must enforce actual scope/identity again. A receipt is returned
    # only after known completion. Exceptions mean ambiguous, not retryable.
    def reserve(self, preview: dict, attempt: str) -> str: ...
    def execute(self, preview: dict, attempt: str, reservation: str) -> Receipt: ...
    def release(self, reservation: str, attempt: str) -> None: ...
    def stage(self, preview: dict, attempt: str) -> Receipt: ...
    def test(self, preview: dict, attempt: str) -> Receipt: ...
    def merge(self, preview: dict, attempt: str) -> Receipt: ...
    def cancel(self, attempt: str) -> None: ...
    def sandbox_ready(self, preview: dict) -> bool: ...


def validate_tasks(tasks, *, text_only=False):
    tasks = tuple(tasks)
    if not 1 <= len(tasks) <= 8 or any(type(t) is not Task for t in tasks):
        raise ValueError("task count")
    ids = {identifier(t.id) for t in tasks}
    if len(ids) != len(tasks):
        raise ValueError("duplicate task")
    occupied = set()
    for t in tasks:
        hexid(t.request_sha256)
        if type(t.writer) is not Agent or type(t.reviewer) is not Agent or t.writer.provider == t.reviewer.provider:
            raise ValueError("independent review provider required")
        if type(t.depends) is not tuple or any(d not in ids for d in t.depends):
            raise ValueError("dependency")
        if type(t.paths) is not tuple or (bool(t.paths) if text_only else not 1 <= len(t.paths) <= 5):
            raise ValueError("file scope")
        for p in t.paths:
            if not isinstance(p, str) or check_path(p.encode()) != p or " " in p or p.casefold() in occupied:
                raise ValueError("overlapping or invalid file scope")
            # Reject noncanonical spellings (Git pathspec and Windows aliases).
            if any(x in ("", ".", "..") for x in p.split("/")):
                raise ValueError("noncanonical path")
            occupied.add(p.casefold())
    # Reuse foundation cycle/duplicate dependency checks. Index names keep
    # this validation independent of external task name length constraints.
    mapping = {t.id: "n" + str(i) for i, t in enumerate(tasks)}
    DevelopmentGraph([Node(mapping[t.id], "implement", tuple(mapping[d] for d in t.depends)) for t in tasks])
    return tasks


def blank():
    return {k: {"state": "pending"} for k in STAGES}


class Controller:
    """Single-controller workflow, CAS protects against stale windows/processes.

    Independent ready nodes can be assigned separately but actual dispatch is
    deliberately serial until T017/T020 prove parallel capability. A graph is
    anchored to one base: after one merge, remaining merges require a newly
    approved graph/rebase; never silently transfer evidence across bases.
    """
    def __init__(self, store: Store, adapters: Adapters, graph_id: str):
        self.store, self.adapters, self.id = store, adapters, identifier(graph_id)

    @classmethod
    def create(cls, store, adapters, tasks, *, repo_ref, branch, base, profile,
               repair_limit=2, attempt_limit=24):
        tasks = validate_tasks(tasks)
        hexid(repo_ref)
        hexid(base, 40)
        if (not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_/-]{1,100}", branch)
                or branch.casefold() in ("main", "master", "head") or "//" in branch
                or branch.startswith("/") or branch.endswith("/")):
            raise ValueError("explicit non-main branch required")
        if profile not in ("python", "dotnet"):
            raise ValueError("trusted profile")
        if type(repair_limit) is not int or not 0 <= repair_limit <= 3:
            raise ValueError("repair cap")
        if type(attempt_limit) is not int or not 1 <= attempt_limit <= 96:
            raise ValueError("attempt cap")
        graph_id = uuid.uuid4().hex
        state = dict(schema=1, id=graph_id, version=0, repo_ref=repo_ref, branch=branch,
                     base=base, profile=profile, repair_limit=repair_limit,
                     attempt_limit=attempt_limit, attempts=0, closed=False, merged=False,
                     tasks={t.id: asdict(t) for t in tasks},
                     records={t.id: blank() for t in tasks}, repairs={t.id: 0 for t in tasks},
                     history=[])
        # Normalize tuples for identical in-memory/JSON persistence.
        store.cas(graph_id, None, json.loads(json.dumps(state)))
        return cls(store, adapters, graph_id)

    def _load(self):
        s = copy.deepcopy(self.store.load(self.id))
        if s["id"] != self.id or s["schema"] != 1:
            raise ValueError("store identity")
        return s

    def _save(self, s):
        version = s["version"]
        s["version"] += 1
        self.store.cas(self.id, version, copy.deepcopy(s))

    @staticmethod
    def _ready(s):
        if s["closed"] or s["merged"] or s["attempts"] >= s["attempt_limit"]:
            return ()
        if any(r["state"] in ("running", "interrupted", "cancelling")
               for row in s["records"].values() for r in row.values()):
            return ()
        ready = []
        for task, row in s["records"].items():
            deps = s["tasks"][task]["depends"]
            if any(any(s["records"][d][k]["state"] != "passed" for k in ("review", "test"))
                   for d in deps):
                continue
            if row["implement"]["state"] == "pending":
                ready.append((task, "implement"))
            elif row["implement"]["state"] == "passed" and row["stage"]["state"] == "pending":
                ready.append((task, "stage"))
            elif row["stage"]["state"] == "passed":
                for k in ("review", "test"):
                    if row[k]["state"] == "pending":
                        ready.append((task, k))
                if all(rr[k]["state"] == "passed" for rr in s["records"].values() for k in ("review", "test")) and row["merge"]["state"] == "pending":
                    ready.append((task, "merge"))
        return tuple(ready)

    def ready(self):
        return self._ready(self._load())

    def status(self):
        return self._load()

    def _preview(self, s, task, stage):
        if (task, stage) not in self._ready(s):
            raise RuntimeError("stage not ready")
        t, row = s["tasks"][task], s["records"][task]
        return dict(graph=self.id, version=s["version"], task=task, stage=stage,
                    revision=s["repairs"][task], repo_ref=s["repo_ref"], branch=s["branch"],
                    base=s["base"], profile=s["profile"], paths=t["paths"],
                    request_sha256=t["request_sha256"],
                    agent=t["writer" if stage == "implement" else "reviewer"] if stage in AI else None,
                    records=copy.deepcopy(row),
                    dependencies={d: copy.deepcopy(s["records"][d]) for d in t["depends"]},
                    failure=next((h for h in reversed(s["history"])
                                  if h.get("task") == task and h.get("event") == "repair"), None))

    def preview(self, task, stage):
        return self._preview(self._load(), task, stage)

    def run(self, task, stage, *, approved_digest):
        """Trusted local action only; digest is not an authorization credential."""
        s = self._load()
        p = self._preview(s, task, stage)
        if digest(p) != approved_digest:
            raise PermissionError("approval stale or mismatched")
        if stage in ("test", "merge") and self.adapters.sandbox_ready(p) is not True:
            raise PermissionError("verified containment required")
        attempt = uuid.uuid4().hex
        r = s["records"][task][stage]
        r.update(state="running", attempt=attempt, approval=approved_digest)
        s["attempts"] += 1
        self._save(s)  # before reserve or any external effect
        try:
            if stage in AI:
                reservation = self.adapters.reserve(p, attempt)
                if not isinstance(reservation, str) or not reservation:
                    raise RuntimeError("reservation missing")
                self._reservation(task, stage, attempt, reservation)
                result = self.adapters.execute(p, attempt, reservation)
                # Invalid/mismatched receipts are ambiguous: never release
                # before the trusted receipt and active attempt are checked.
                self._check_receipt(p, result)
                current = self._load()
                active = current["records"][task][stage]
                if current["closed"] or active["state"] != "running" or active["attempt"] != attempt:
                    raise PermissionError("attempt no longer active")
                # Adapter must also revalidate the ledger and owned process
                # at its effect boundary; cross-store atomicity is not assumed.
                self.adapters.release(reservation, attempt)
            else:
                result = getattr(self.adapters, stage)(p, attempt)
                self._check_receipt(p, result)
        except Exception:
            self._complete(task, stage, attempt, "interrupted")
            raise
        self._complete(task, stage, attempt, "passed" if result.passed else "failed", result)

    def _reservation(self, task, stage, attempt, reservation):
        s = self._load()
        r = s["records"][task][stage]
        if r["state"] != "running" or r["attempt"] != attempt or s["closed"]:
            raise PermissionError("attempt no longer active")
        r["reservation"] = hexid(reservation)
        self._save(s)

    @staticmethod
    def _check_receipt(p, r):
        if type(r) is not Receipt or type(r.passed) is not bool:
            raise ValueError("trusted receipt required")
        hexid(r.evidence)
        stage, row = p["stage"], p["records"]
        if stage in AI and (not isinstance(r.usage_id, str) or not 1 <= len(r.usage_id) <= 128):
            raise ValueError("usage receipt missing")
        if stage == "implement" and r.passed:
            hexid(r.proposal)
        if stage == "stage" and r.passed:
            if r.proposal != row["implement"]["proposal"]:
                raise PermissionError("patch changed")
            hexid(r.candidate)
            hexid(r.worktree_ref)
        if stage in ("review", "test", "merge"):
            if r.candidate != row["stage"]["candidate"] or r.worktree_ref != row["stage"]["worktree_ref"]:
                raise PermissionError("candidate receipt mismatch")
            if stage == "merge" and any(row[k]["candidate"] != r.candidate for k in ("review", "test")):
                raise PermissionError("merge evidence mismatch")

    def _complete(self, task, stage, attempt, state, receipt=None):
        s = self._load()
        r = s["records"][task][stage]
        if r["state"] != "running" or r["attempt"] != attempt:
            raise PermissionError("stale or cancelled receipt")
        if stage == "stage" and state == "passed":
            refs = {rr["stage"].get("worktree_ref") for rr in s["records"].values()}
            refs.update(h["old"]["stage"].get("worktree_ref") for h in s["history"] if h.get("event") == "repair")
            if receipt.worktree_ref in refs:
                r["state"] = "interrupted"
                s["history"].append(dict(task=task, stage=stage, event="worktree_reuse", attempt=attempt))
                self._save(s)
                raise PermissionError("worktree already used")
        r["state"] = state
        if receipt is not None:
            r.update(asdict(receipt))
        s["history"].append(dict(task=task, stage=stage, event=state, attempt=attempt,
                                 evidence=r.get("evidence")))
        if stage == "merge" and state == "passed":
            s["merged"] = True
        self._save(s)

    def repair_preview(self, task):
        s = self._load()
        row = s["records"][task]
        if (s["closed"] or s["merged"] or s["repairs"][task] >= s["repair_limit"]
                or s["attempts"] >= s["attempt_limit"]
                or not any(row[k]["state"] == "failed" for k in ("review", "test"))
                or any(r["state"] in ("running", "interrupted", "cancelling")
                       for rr in s["records"].values() for r in rr.values())):
            raise RuntimeError("repair unavailable")
        return dict(graph=self.id, version=s["version"], task=task, revision=s["repairs"][task]+1,
                    old=copy.deepcopy(row), base=s["base"], paths=s["tasks"][task]["paths"])

    def repair(self, task, *, approved_digest):
        p = self.repair_preview(task)
        if digest(p) != approved_digest:
            raise PermissionError("repair approval changed")
        s = self._load()
        if s["version"] != p["version"]:
            raise PermissionError("stale repair")
        s["history"].append(dict(task=task, event="repair", revision=p["revision"], old=p["old"]))
        s["repairs"][task] += 1
        s["records"][task] = blank()
        self._save(s)

    def recover(self):
        """Call only after controller/worker absence is established externally."""
        s = self._load()
        changed = False
        for task, row in s["records"].items():
            for stage, r in row.items():
                if r["state"] in ("running", "cancelling"):
                    r["state"] = "interrupted"
                    s["history"].append(dict(task=task, stage=stage, event="interrupted", attempt=r["attempt"]))
                    changed = True
        if changed:
            self._save(s)

    def cancel(self, *, approved_digest):
        s = self._load()
        if digest(s) != approved_digest:
            raise PermissionError("cancel approval changed")
        active = []
        s["closed"] = True
        for row in s["records"].values():
            for r in row.values():
                if r["state"] == "running":
                    active.append(r["attempt"])
                    r["state"] = "cancelling"
                elif r["state"] == "pending":
                    r["state"] = "cancelled"
        self._save(s)
        # A cancellation request is not a confirmed process exit.
        for attempt in active:
            self.adapters.cancel(attempt)


def parse_plan(text, *, agents, requests, allowed_paths, text_only=False):
    """Parse untrusted plan shape against local identities and request refs.

    agents maps approved aliases to Agent; requests maps local task IDs to the
    exact approved request digest. The model cannot choose a new account or
    broaden the path scope. Local plan approval is still required after parsing.
    """
    if not isinstance(text, str) or len(text) > 16000:
        raise ValueError("plan size")
    def unique(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                raise ValueError("duplicate field")
            out[k] = v
        return out
    data = json.loads(text, object_pairs_hook=unique)
    if type(data) is not list or not 1 <= len(data) <= 8:
        raise ValueError("plan shape")
    tasks = []
    for row in data:
        if type(row) is not dict or set(row) != {"id", "depends", "paths", "writer", "reviewer"}:
            raise ValueError("plan schema")
        if any(type(row[k]) is not str for k in ("id", "writer", "reviewer")):
            raise ValueError("plan identity")
        if any(type(row[k]) is not list or any(type(v) is not str for v in row[k])
               for k in ("depends", "paths")):
            raise ValueError("plan lists")
        if row["id"] not in requests or row["writer"] not in agents or row["reviewer"] not in agents:
            raise PermissionError("unapproved task or agent")
        if not set(row["paths"]) <= set(allowed_paths):
            raise PermissionError("unapproved file")
        tasks.append(Task(row["id"], tuple(row["depends"]), tuple(row["paths"]),
                          agents[row["writer"]], agents[row["reviewer"]], requests[row["id"]]))
    return validate_tasks(tasks, text_only=text_only)


# T023: separate schema, no conversion of uncorrelated legacy graphs.
# The store contains opaque IDs/digests only, not prompts, credentials or leases.
def runtime_id(value):
    # Actual R01 execution/queue GUID and usage GUID formats; never hash IDs
    # into invented aliases. Reservation IDs must be public IDs, not leases.
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise ValueError("runtime identity")
    return value


def _graph_dpapi(raw, protect):
    import ctypes
    import os
    from ctypes import wintypes as w
    if os.name != "nt":
        raise PermissionError("Windows DPAPI required")
    class Blob(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("data", ctypes.c_void_p)]
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    fn = crypt.CryptProtectData if protect else crypt.CryptUnprotectData
    fn.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                   ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(Blob)]
    fn.restype = w.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    if not 0 < len(raw) <= 3 * 1024 * 1024:
        raise ValueError("DPAPI input bound")
    buf = ctypes.create_string_buffer(raw)
    inp, out = Blob(len(raw), ctypes.addressof(buf)), Blob()
    try:
        if not fn(ctypes.byref(inp), None, None, None, None, 1, ctypes.byref(out)):
            raise PermissionError("graph DPAPI unavailable")
        if not out.data or not 0 < out.size <= 3 * 1024 * 1024:
            raise ValueError("DPAPI output bound")
        return ctypes.string_at(out.data, out.size)
    finally:
        ctypes.memset(buf, 0, len(buf))
        if out.data:
            ctypes.memset(out.data, 0, out.size)
            kernel.LocalFree(out.data)


class RuntimeStore:
    """Dedicated SQLite CAS store. Instantiate only in the trusted runtime."""
    def __init__(self, path):
        import sqlite3
        from contextlib import closing
        from pathlib import Path
        self.path = str(Path(path).resolve())
        self.uri = Path(self.path).as_uri()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS runtime_graph_v2 ("
                       "id TEXT PRIMARY KEY, project TEXT NOT NULL UNIQUE, "
                       "version INTEGER NOT NULL, body BLOB NOT NULL)")

    def load(self, graph_id):
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.uri + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT body,version,project FROM runtime_graph_v2 WHERE id=?",
                             (identifier(graph_id),)).fetchone()
        if row is None:
            raise KeyError(graph_id)
        if not isinstance(row[0], bytes):
            raise ValueError("encrypted graph required")
        state = json.loads(_graph_dpapi(row[0], False))
        if state["version"] != row[1] or state["project_id"] != row[2] or state["id"] != graph_id:
            raise ValueError("graph index mismatch")
        return state

    def project_graph_id(self, project_id):
        """Private read-only lookup of the unique persisted project graph."""
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(self.uri + "?mode=ro", uri=True)) as db:
            row = db.execute("SELECT id FROM runtime_graph_v2 WHERE project=?",
                             (identifier(project_id),)).fetchone()
        return row[0] if row else None

    def cas(self, graph_id, expected_version, state):
        import sqlite3
        from contextlib import closing
        identifier(graph_id)
        if (state["id"] != graph_id or state["schema"] != 2 or
                state["version"] != (0 if expected_version is None else expected_version + 1)):
            raise ValueError("runtime envelope")
        body = json.dumps(state, sort_keys=True, allow_nan=False).encode()
        if len(body) > 2 * 1024 * 1024:
            raise ValueError("graph storage bound")
        body = _graph_dpapi(body, True)
        with closing(sqlite3.connect(self.uri + "?mode=rw", uri=True)) as db, db:
            if expected_version is None:
                db.execute("INSERT INTO runtime_graph_v2 VALUES (?,?,?,?)",
                           (graph_id, state["project_id"], 0, body))
            else:
                cur = db.execute("UPDATE runtime_graph_v2 SET version=?,body=? "
                                 "WHERE id=? AND version=? AND project=?",
                                 (state["version"], body, graph_id, expected_version, state["project_id"]))
                if cur.rowcount != 1:
                    raise PermissionError("stale graph CAS")


class RuntimeTrust(Protocol):
    # Implemented by LEAD/R04, never by model output or a UI boolean.
    def authorize(self, action: str, payload: dict, approval_ref: str) -> bool: ...
    def verify_receipt(self, intent: dict, receipt: dict) -> bool: ...


RUNTIME_STAGES = ("implement", "stage", "review", "test")
INTEGRATION_TASK = "__integration__"


class RuntimeGraph:
    """Persisted outbox and exact receipt CAS; no direct provider/Git effects.

    A pending intent is a durable handoff, not a claim or successful execution.
    R04 must reconcile its exact attempt with R01/R03 before dispatch/recovery.
    """
    def __init__(self, store, trust, graph_id):
        self.store, self.trust, self.id = store, trust, identifier(graph_id)

    @classmethod
    def create(cls, store, trust, *, project_id, graph_id, planner_text, agents,
               requests, allowed_paths, repo_ref, branch, base, profile,
               budget_ref, planner_receipt, planner_intent, worker_aliases, validator_aliases,
               repair_limit=2, attempt_limit=48):
        identifier(project_id)
        identifier(graph_id)
        text_only = profile == "text"
        hexid(budget_ref)
        if text_only:
            if repo_ref is not None or base is not None or branch is not None or allowed_paths:
                raise PermissionError("text-only plan cannot bind repository or files")
        else:
            hexid(repo_ref)
            hexid(base, 40)
            if (not isinstance(branch, str) or not re.fullmatch(r"[A-Za-z0-9_/-]{1,100}", branch)
                    or branch.casefold() in ("main", "master", "head")
                    or branch.startswith("/") or branch.endswith("/") or "//" in branch):
                raise ValueError("protected or invalid branch")
        if profile not in ("python", "dotnet", "text") or type(repair_limit) is not int or not 0 <= repair_limit <= 3:
            raise ValueError("profile or repair limit")
        if type(attempt_limit) is not int or not 1 <= attempt_limit <= 96:
            raise ValueError("attempt limit")
        # Explicit role maps supplied by local configuration, not Planner.
        tasks = parse_plan(planner_text, agents=agents, requests=requests, allowed_paths=allowed_paths, text_only=text_only)
        workers = {agents[a] for a in worker_aliases}
        validators = {agents[a] for a in validator_aliases}
        if not workers or not validators or any(t.writer not in workers or t.reviewer not in validators for t in tasks):
            raise PermissionError("unapproved Worker/Validator role")
        if len({p for t in tasks for p in t.paths}) > 30:
            raise ValueError("aggregate path limit")
        if any(t.id == INTEGRATION_TASK for t in tasks):
            raise ValueError("reserved task")
        if (planner_intent.get("project_id") != project_id or planner_intent.get("graph_id") != graph_id
                or planner_intent.get("stage") != "planner" or planner_receipt.get("passed") is not True
                or planner_receipt.get("output_sha256") != hashlib.sha256(planner_text.encode()).hexdigest()
                or not cls._trusted(trust.verify_receipt(planner_intent, planner_receipt))):
            raise PermissionError("verified Planner receipt required")
        for key in ("attempt_id", "usage_id", "receipt_id", "queue_job_id", "execution_id", "reservation_id"):
            runtime_id(planner_receipt[key])
        for key in ("project_id", "graph_id", "task_id", "stage", "attempt_id", "request_digest", "base_sha"):
            if key not in planner_intent or planner_receipt.get(key) != planner_intent[key]:
                raise PermissionError("Planner identity mismatch")
        hexid(planner_intent["request_digest"])
        hexid(planner_receipt["evidence"])
        if planner_intent["base_sha"] != base:
            raise PermissionError("Planner base mismatch")
        scope = dict(project_id=project_id, graph_id=graph_id, repo_ref=repo_ref, branch=branch,
                     base_sha=base, profile=profile, budget_ref=budget_ref, repair_limit=repair_limit,
                     attempt_limit=attempt_limit, tasks={t.id: asdict(t) for t in tasks},
                     planner={k: planner_receipt[k] for k in ("attempt_id", "usage_id", "receipt_id", "output_sha256", "queue_job_id", "execution_id", "reservation_id")})
        scope["planner"]["intent_digest"] = digest(planner_intent)
        scope["planner"]["evidence"] = planner_receipt["evidence"]
        scope = json.loads(json.dumps(scope))
        state = dict(schema=2, id=graph_id, project_id=project_id, version=0, scope=scope,
                     plan_digest=digest(scope), approved=None, attempts=1, active=None,
                     rows={t.id: {k: {"state": "pending"} for k in (AI if text_only else RUNTIME_STAGES)} for t in tasks},
                     repairs={t.id: 0 for t in tasks}, integration={}, history=[], operations={}, repair_grants={})
        # Exact graph/Planner replay is harmless; a different plan for the
        # same graph/project must not overwrite prior state.
        import sqlite3
        try:
            store.cas(graph_id, None, state)
        except sqlite3.IntegrityError:
            try:
                old = store.load(graph_id)
            except KeyError:
                raise PermissionError("project already bound to another graph") from None
            if old["scope"] != scope or old["plan_digest"] != state["plan_digest"]:
                raise PermissionError("conflicting graph creation") from None
        return cls(store, trust, graph_id)

    @staticmethod
    def _trusted(value):
        return value is True

    def status(self):
        s = self.store.load(self.id)
        if s["schema"] != 2 or s["id"] != self.id or digest(s["scope"]) != s["plan_digest"]:
            raise ValueError("runtime graph integrity")
        return copy.deepcopy(s)

    def _change(self, action, request_id, expected_version, payload, fn):
        identifier(request_id)
        if type(expected_version) is not int or expected_version < 0:
            raise ValueError("expected version")
        signature = digest([action, expected_version, payload])
        s = self.status()
        old = s["operations"].get(request_id)
        if old is not None:
            if old["digest"] != signature:
                raise PermissionError("request ID conflict")
            return copy.deepcopy(old["result"])
        if s["version"] != expected_version:
            raise PermissionError("stale graph revision")
        if len(s["operations"]) >= 512:
            raise RuntimeError("operation limit")
        result = fn(s)
        s["operations"][request_id] = dict(digest=signature, result=result)
        s["version"] += 1
        try:
            self.store.cas(self.id, expected_version, s)
        except PermissionError:
            # A concurrent exact replay may have committed first.
            winner = self.status()["operations"].get(request_id)
            if winner is None or winner["digest"] != signature:
                raise
            return copy.deepcopy(winner["result"])
        return copy.deepcopy(result)

    def public_status(self):
        s = self.status()
        return dict(project_id=s["project_id"], graph_id=self.id, revision=s["version"],
                    plan_digest=s["plan_digest"], approved=s["approved"] is not None,
                    base_sha=s["scope"]["base_sha"], attempts=s["attempts"],
                    attempt_limit=s["scope"]["attempt_limit"],
                    tasks=[dict(task_id=t, depends_on=v["depends"], paths=v["paths"],
                                states={k:r["state"] for k,r in s["rows"][t].items()},
                                repairs=s["repairs"][t]) for t,v in s["scope"]["tasks"].items()],
                    integration={k:r["state"] for k,r in s["integration"].items()},
                    active=None if not s["active"] else
                        {k:s["active"][k] for k in ("task_id","stage","attempt_id")},
                    uncertain=s.get("uncertain", False), ready=self._ready(s))

    def approval_preview(self):
        s = self.status()
        return dict(graph_id=self.id, version=s["version"], plan_digest=s["plan_digest"], scope=s["scope"])

    def approve(self, *, request_id, expected_version, approval_ref):
        hexid(approval_ref)
        def apply(s):
            p = dict(graph_id=self.id, version=s["version"], plan_digest=s["plan_digest"], scope=s["scope"])
            if s["approved"] is not None or not self._trusted(self.trust.authorize("plan", p, approval_ref)):
                raise PermissionError("plan approval required")
            s["approved"] = approval_ref
            return {"plan_digest": s["plan_digest"]}
        return self._change("approve", request_id, expected_version, approval_ref, apply)

    @staticmethod
    def _ready(s):
        if not s["approved"] or s["active"] or s["attempts"] >= s["scope"]["attempt_limit"]:
            return []
        ready = []
        text_only = s["scope"]["profile"] == "text"
        done_stage = "review" if text_only else "test"
        for task, row in s["rows"].items():
            if any(s["rows"][d][done_stage]["state"] != "passed" for d in s["scope"]["tasks"][task]["depends"]):
                continue
            for stage in (AI if text_only else RUNTIME_STAGES):
                state = row[stage]["state"]
                if state != "passed":
                    if state == "pending":
                        ready.append((task, stage))
                    break
        if not text_only and all(row["test"]["state"] == "passed" for row in s["rows"].values()):
            for stage in ("integrate", "integration_review", "integration_test", "merge"):
                state = s["integration"].get(stage, {}).get("state", "pending")
                if state != "passed":
                    if state == "pending":
                        ready.append((INTEGRATION_TASK, stage))
                    break
        return ready

    def ready(self):
        return self._ready(self.status())

    def _preview(self, s, task, stage):
        if (task, stage) not in self._ready(s):
            raise PermissionError("stage not ready")
        scope = s["scope"]
        integration = task == INTEGRATION_TASK
        t = None if integration else scope["tasks"][task]
        row = s["integration"] if integration else s["rows"][task]
        return dict(project_id=s["project_id"], graph_id=self.id, task_id=task, stage=stage,
                    revision=s["version"], plan_digest=s["plan_digest"], base_sha=scope["base_sha"],
                    repo_ref=scope["repo_ref"], branch=scope["branch"], profile=scope["profile"],
                    budget_ref=scope["budget_ref"], paths=sorted({p for x in scope["tasks"].values() for p in x["paths"]}) if integration else t["paths"],
                    agent=None if integration or stage not in AI else t["writer" if stage == "implement" else "reviewer"],
                    request_sha256=None if integration else t["request_sha256"],
                    repair=0 if integration else s["repairs"][task],
                    repair_context=None if integration else copy.deepcopy(s.get("repair_grants", {}).get(task)),
                    predecessor=next((copy.deepcopy(h) for h in reversed(s["history"])
                                      if h["task_id"] == task and h["stage"] == stage), None),
                    records=copy.deepcopy(row),
                    dependencies=copy.deepcopy(s["rows"] if integration else {d: s["rows"][d] for d in t["depends"]}))

    def preview(self, task, stage):
        return self._preview(self.status(), task, stage)

    def begin(self, task, stage, *, request_id, expected_version, approval_ref=None):
        # merge has a distinct, exact human approval; normal dispatch still
        # requires current scoped plan authorization (including expiry/budget).
        def apply(s):
            p = self._preview(s, task, stage)
            ref = approval_ref if stage == "merge" else s["approved"]
            hexid(ref)
            if not self._trusted(self.trust.authorize("merge" if stage == "merge" else "dispatch", p, ref)):
                raise PermissionError("runtime authorization denied")
            attempt = uuid.uuid4().hex
            intent = dict(p, attempt_id=attempt, request_digest=digest(p), approval_ref=ref)
            s["active"] = intent
            s["attempts"] += 1
            return intent
        return self._change("begin", request_id, expected_version, [task, stage, approval_ref], apply)

    def pending_intent(self):
        return self.status()["active"]

    def complete(self, receipt, *, request_id, expected_version):
        # The trusted verifier must independently check R01 queue/execution/
        # usage, R03 reservation closure, sandbox/test evidence, and absence.
        def apply(s):
            p = s["active"]
            if not p or type(receipt) is not dict or type(receipt.get("passed")) is not bool:
                raise ValueError("active verified receipt required")
            identity = ("project_id", "graph_id", "task_id", "stage", "attempt_id", "request_digest", "base_sha")
            if any(receipt.get(k) != p[k] for k in identity):
                raise PermissionError("receipt identity mismatch")
            allowed = set(identity) | {"passed", "receipt_id", "evidence", "queue_job_id", "execution_id",
                                       "usage_id", "reservation_id", "proposal", "candidate_id", "diff_sha", "kind"}
            text_only = s["scope"]["profile"] == "text"
            if text_only:
                allowed -= {"proposal", "candidate_id", "diff_sha"}
                allowed |= {"output_sha256", "reviewed_output_sha256"}
            if set(receipt) - allowed:
                raise ValueError("unknown receipt fields")
            runtime_id(receipt["receipt_id"])
            hexid(receipt["evidence"])
            for k in set(receipt) & {"proposal", "diff_sha"}:
                hexid(receipt[k])
            for k in set(receipt) & {"queue_job_id", "execution_id", "usage_id", "reservation_id", "candidate_id"}:
                if receipt[k] is not None:
                    runtime_id(receipt[k])
            # Planner and each AI attempt must have distinct durable links.
            prior = [s["scope"]["planner"], *s["history"]]
            for k in ("receipt_id", "queue_job_id", "execution_id", "usage_id", "reservation_id"):
                if receipt.get(k) is not None and any(h.get(k) == receipt[k] for h in prior):
                    raise PermissionError("receipt link reused: " + k)
            stage = p["stage"]
            row = s["integration"] if p["task_id"] == INTEGRATION_TASK else s["rows"][p["task_id"]]
            kind = receipt.get("kind", "execution" if stage in AI else "local")
            if stage in AI:
                if kind == "not_dispatched":
                    if receipt["passed"] or receipt.get("usage_id") is not None:
                        raise PermissionError("no-dispatch cannot succeed or invent usage")
                    runtime_id(receipt["queue_job_id"])
                elif kind == "execution":
                    for k in ("queue_job_id", "execution_id", "usage_id", "reservation_id"):
                        runtime_id(receipt[k])
                else:
                    raise ValueError("AI receipt kind")
            elif kind != "local" or any(receipt.get(k) is not None for k in
                                         ("queue_job_id", "execution_id", "usage_id", "reservation_id")):
                raise ValueError("local stage cannot claim AI links")
            if text_only:
                if stage not in AI:
                    raise PermissionError("text-only graph has no local effects")
                if stage == "implement":
                    if "reviewed_output_sha256" in receipt:
                        raise ValueError("unexpected review binding")
                    if receipt["passed"]:
                        hexid(receipt["output_sha256"])
                else:
                    if receipt.get("reviewed_output_sha256") != row["implement"]["output_sha256"]:
                        raise PermissionError("reviewed text changed")
                    if receipt["passed"]:
                        hexid(receipt["output_sha256"])
                if "output_sha256" in receipt:
                    hexid(receipt["output_sha256"])
            elif stage == "implement" and receipt["passed"]:
                hexid(receipt["proposal"])
            if stage in ("stage", "integrate") and receipt["passed"]:
                runtime_id(receipt["candidate_id"])
                hexid(receipt["diff_sha"])
                if stage == "stage" and receipt.get("proposal") != row["implement"]["proposal"]:
                    raise PermissionError("proposal changed")
                if any(h.get("candidate_id") == receipt["candidate_id"] and h["stage"] in ("stage", "integrate")
                       for h in s["history"]):
                    raise PermissionError("candidate reused")
            if not text_only and stage in ("review", "test", "integration_review", "integration_test", "merge"):
                candidate = row["integrate" if p["task_id"] == INTEGRATION_TASK else "stage"]
                if any(receipt.get(k) != candidate[k] for k in ("candidate_id", "diff_sha")):
                    raise PermissionError("candidate changed")
            if not self._trusted(self.trust.verify_receipt(p, receipt)):
                raise PermissionError("unverified receipt")
            row[stage] = dict(receipt, state="passed" if receipt["passed"] else "failed")
            s["history"].append(copy.deepcopy(row[stage]))
            s["active"] = None
            s.pop("uncertain", None)
            return {"state": row[stage]["state"], "receipt_id": receipt["receipt_id"]}
        return self._change("complete", request_id, expected_version, receipt, apply)

    def repair_preview(self, task):
        s = self.status()
        return dict(graph_id=self.id, task_id=task, version=s["version"], plan_digest=s["plan_digest"],
                    old=copy.deepcopy(s["rows"][task]), repair=s["repairs"][task]+1)

    def repair(self, task, *, request_id, expected_version, approval_ref):
        hexid(approval_ref)
        def apply(s):
            row = s["rows"][task]
            if (s["active"] or s["repairs"][task] >= s["scope"]["repair_limit"]
                    or not any(r["state"] == "failed" for r in row.values())
                    or s["attempts"] >= s["scope"]["attempt_limit"]):
                raise PermissionError("repair unavailable")
            p = dict(graph_id=self.id, task_id=task, version=s["version"], plan_digest=s["plan_digest"],
                     old=copy.deepcopy(row), repair=s["repairs"][task]+1)
            if not self._trusted(self.trust.authorize("repair", p, approval_ref)):
                raise PermissionError("repair authorization denied")
            s["repairs"][task] += 1
            s.setdefault("repair_grants", {})[task] = dict(approval_ref=approval_ref,
                    approval_digest=digest(p), failed=[copy.deepcopy(r) for r in row.values()
                                                      if r["state"] == "failed"])
            s["rows"][task] = {k: {"state": "pending"} for k in (AI if s["scope"]["profile"] == "text" else RUNTIME_STAGES)}
            return {"repair": s["repairs"][task]}
        return self._change("repair", request_id, expected_version, [task, approval_ref], apply)

    def mark_uncertain(self, attempt_id, *, request_id, expected_version):
        """Quarantine, never clear or re-dispatch. Only verified complete can resolve."""
        def apply(s):
            if not s["active"] or s["active"]["attempt_id"] != attempt_id:
                raise PermissionError("wrong active attempt")
            s["uncertain"] = True
            return {"state": "interrupted", "attempt_id": attempt_id}
        return self._change("uncertain", request_id, expected_version, attempt_id, apply)
