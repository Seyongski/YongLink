"""Trusted process-only authority. Never expose these methods as raw IPC.
DPAPI is current-user protection, not a sandbox against same-user code.
"""
from contextlib import contextmanager, closing
import json
import math
from pathlib import Path
import sqlite3
import time
import uuid

from .t019_development import _graph_dpapi
from .t023_wiring import Blocked, fingerprint, identity

def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)

def token():
    return uuid.uuid4().hex + uuid.uuid4().hex

class Authority:
    def __init__(self, path, *, clock=time.time):
        self.path, self.clock = Path(path), clock

    @contextmanager
    def tx(self, create=False):
        uri = self.path.resolve().as_uri() + ("?mode=rwc" if create else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, timeout=2)) as db:
            db.execute("BEGIN IMMEDIATE")
            try:
                if not create and db.execute("PRAGMA user_version").fetchone()[0] != 1:
                    raise Blocked("authority schema")
                yield db
                db.commit()
            except BaseException:
                db.rollback()
                raise

    def initialize(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.tx(create=True) as db:
            if db.execute("PRAGMA user_version").fetchone()[0] not in (0, 1):
                raise Blocked("authority schema")
            db.execute("CREATE TABLE IF NOT EXISTS grants(ref TEXT PRIMARY KEY, payload BLOB NOT NULL, revoked INTEGER NOT NULL DEFAULT 0)")
            db.execute("CREATE TABLE IF NOT EXISTS materials(attempt TEXT PRIMARY KEY, payload BLOB NOT NULL, digest TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS results(attempt TEXT PRIMARY KEY, payload BLOB NOT NULL, digest TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS projects(id TEXT PRIMARY KEY, state TEXT NOT NULL, revision INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS control(id INTEGER PRIMARY KEY CHECK(id=1), enabled INTEGER NOT NULL, revision INTEGER NOT NULL)")
            db.execute("INSERT OR IGNORE INTO control VALUES(1,0,0)")
            db.execute("CREATE TABLE IF NOT EXISTS lease(id INTEGER PRIMARY KEY CHECK(id=1), owner TEXT NOT NULL, binding TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS planner_requests(project TEXT PRIMARY KEY, request_id TEXT NOT NULL UNIQUE, payload BLOB NOT NULL, digest TEXT NOT NULL)")
            db.execute("PRAGMA user_version=1")

    @staticmethod
    def seal(value):
        return _graph_dpapi(canonical(value).encode(), True)

    @staticmethod
    def unseal(value):
        return json.loads(_graph_dpapi(value, False))

    def issue(self, scope, proof, *, confirm):
        # The trusted UI/controller verifies a human decision over the exact
        # immutable scope. A public bool, model output or arbitrary IPC is not proof.
        fields = {"purpose", "project_id", "binding", "expires_at"}
        if set(scope) != fields or scope["purpose"] not in ("planner", "plan", "merge", "repair", "manual", "policy"):
            raise ValueError("grant scope")
        identity(scope["project_id"])
        if not isinstance(scope["binding"], dict) or not scope["binding"]:
            raise ValueError("grant binding")
        raw = canonical(scope)
        expiry = scope["expires_at"]
        if type(expiry) not in (float, int) or not math.isfinite(expiry) or not self.clock() < expiry:
            raise ValueError("grant expiry")
        if proof is None or isinstance(proof, bool) or confirm(json.loads(raw), proof) is not True:
            raise PermissionError("trusted explicit approval required")
        ref = token()
        with self.tx() as db:
            db.execute("INSERT INTO grants(ref,payload) VALUES(?,?)", (ref, self.seal(json.loads(raw))))
        return ref

    def grant(self, ref, *, current=True):
        with self.tx() as db:
            row = db.execute("SELECT payload,revoked FROM grants WHERE ref=?", (ref,)).fetchone()
        if not row:
            raise Blocked("unknown grant")
        value = self.unseal(row[0])
        if current and (row[1] or self.clock() >= value["expires_at"]):
            raise Blocked("revoked or expired grant")
        return value

    def revoke(self, ref):
        with self.tx() as db:
            if db.execute("UPDATE grants SET revoked=1 WHERE ref=?", (ref,)).rowcount != 1:
                raise Blocked("unknown grant")

    def put_result(self, attempt, result):
        raw = canonical(result)
        sha = fingerprint(result)
        with self.tx() as db:
            old = db.execute("SELECT digest FROM results WHERE attempt=?", (attempt,)).fetchone()
            if old:
                if old[0] != sha:
                    raise Blocked("immutable result conflict")
                return
            db.execute("INSERT INTO results VALUES(?,?,?)", (identity(attempt), self.seal(json.loads(raw)), sha))

    def result(self, attempt):
        with self.tx() as db:
            row = db.execute("SELECT payload,digest FROM results WHERE attempt=?", (attempt,)).fetchone()
        if not row:
            raise Blocked("protected result unavailable")
        value = self.unseal(row[0])
        if fingerprint(value) != row[1]:
            raise Blocked("result digest mismatch")
        return value

    def put_material(self, attempt, material):
        raw = canonical(material)
        sha = fingerprint(material)
        with self.tx() as db:
            row = db.execute("SELECT digest FROM materials WHERE attempt=?", (attempt,)).fetchone()
            if row:
                if row[0] != sha:
                    raise Blocked("immutable material conflict")
                return
            db.execute("INSERT INTO materials VALUES(?,?,?)", (identity(attempt), self.seal(json.loads(raw)), sha))

    def material(self, attempt):
        with self.tx() as db:
            row = db.execute("SELECT payload,digest FROM materials WHERE attempt=?", (attempt,)).fetchone()
        if not row:
            raise Blocked("missing request material")
        value = self.unseal(row[0])
        if fingerprint(value) != row[1]:
            raise Blocked("material digest mismatch")
        return value

    def planner_request(self, project_id, request_id=None):
        with self.tx() as db:
            row = db.execute("SELECT request_id,payload,digest FROM planner_requests WHERE project=?",
                             (identity(project_id),)).fetchone()
        if row is None:
            return None
        if request_id is not None and row[0] != identity(request_id):
            raise Blocked("Planner request identity conflict")
        value = self.unseal(row[1])
        if fingerprint(value) != row[2] or value["request_id"] != row[0]:
            raise Blocked("Planner request integrity")
        return value

    def put_planner_request(self, project_id, request_id, value):
        identity(project_id)
        identity(request_id)
        if value["request_id"] != request_id or value["material"]["spec"]["project_id"] != project_id:
            raise Blocked("Planner request scope")
        sha = fingerprint(value)
        with self.tx() as db:
            row = db.execute("SELECT project,request_id,digest FROM planner_requests WHERE project=? OR request_id=?",
                             (project_id,request_id)).fetchall()
            if row:
                if row != [(project_id,request_id,sha)]:
                    raise Blocked("immutable Planner request conflict")
                return
            db.execute("INSERT INTO planner_requests VALUES(?,?,?,?)",
                       (project_id,request_id,self.seal(value),sha))

    def has_planner_material(self, project_id):
        """Detect durable material written before an interrupted journal register."""
        with self.tx() as db:
            rows = db.execute("SELECT payload,digest FROM materials").fetchall()
        for payload, sha in rows:
            value = self.unseal(payload)
            if fingerprint(value) != sha:
                raise Blocked("material digest mismatch")
            spec = value.get("spec", {})
            if spec.get("project_id") == project_id and spec.get("stage") == "plan":
                return True
        return False

    def project(self, project):
        with self.tx() as db:
            row = db.execute("SELECT state,revision FROM projects WHERE id=?", (project,)).fetchone()
        return row or ("new", 0)

    def transition(self, project, action, expected_revision):
        identity(project)
        transitions = {"start": ("new", "running"), "pause": ("running", "paused"),
                       "resume": ("paused", "running"), "stop": (("running", "paused"), "stopping"),
                       "finish": (("running", "stopping"), "finished")}
        before, after = transitions[action]
        with self.tx() as db:
            row = db.execute("SELECT state,revision FROM projects WHERE id=?", (project,)).fetchone() or ("new", 0)
            if row[1] != expected_revision or row[0] not in ((before,) if isinstance(before,str) else before):
                raise Blocked("stale or invalid lifecycle transition")
            db.execute("INSERT INTO projects VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET state=excluded.state,revision=excluded.revision", (project, after, row[1]+1))
        return row[1]+1

    def projects(self):
        with self.tx() as db:
            return db.execute("SELECT id,state,revision FROM projects ORDER BY id").fetchall()

    def enabled(self):
        with self.tx() as db:
            return tuple(db.execute("SELECT enabled,revision FROM control WHERE id=1").fetchone())

    def set_enabled(self, enabled, expected_revision):
        if type(enabled) is not bool:
            raise ValueError("boolean")
        with self.tx() as db:
            if db.execute("UPDATE control SET enabled=?,revision=revision+1 WHERE id=1 AND revision=?", (int(enabled),expected_revision)).rowcount != 1:
                raise Blocked("stale global control")

    def acquire(self, binding, *, recovery=False):
        owner = token()
        with self.tx() as db:
            if not recovery and db.execute("SELECT enabled FROM control WHERE id=1").fetchone()[0] != 1:
                raise Blocked("global execution disabled")
            if db.execute("SELECT 1 FROM lease").fetchone():
                raise Blocked("global execution lease unresolved")
            db.execute("INSERT INTO lease VALUES(1,?,?)", (owner, fingerprint(binding)))
        return owner

    def lease(self):
        with self.tx() as db:
            return db.execute("SELECT owner,binding FROM lease WHERE id=1").fetchone()

    def release(self, owner):
        # Caller must independently prove terminal/no-effect before releasing.
        with self.tx() as db:
            if db.execute("DELETE FROM lease WHERE id=1 AND owner=?", (owner,)).rowcount != 1:
                raise Blocked("lease identity conflict")

    def recover_lease(self, owner, verify_absent):
        row = self.lease()
        if not row or row[0] != owner or verify_absent(*row) is not True:
            raise Blocked("unresolved global lease")
        self.release(owner)
