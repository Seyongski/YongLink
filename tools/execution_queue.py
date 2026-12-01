"""T017 durable, explicit execution queue. Separate DB; no prompt or credential persistence.

Only the existing CLI ExecutionManager adapter is supported here. No automatic
replay, autonomous scheduling, privilege expansion or production DB migration.
"""
from contextlib import contextmanager, closing, nullcontext
import hashlib
import json
from pathlib import Path
import re
import sqlite3
import threading
import uuid

from .process_guard import worker_lease
from .usage_manager import now, backup_before_migration, schema_migration_lease
from .activation_a06_diagnostics import measured

ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
TERMINAL = ("completed", "failed", "cancelled", "interrupted")
ACTIVE = ("running", "cancel_requested")
STAGES = ("claimed", "dispatching", "provider_returned", "terminal")
RUNTIME_STAGES = ("plan","implement","review","unit_test","repair","integrate","integration_test","merge_review")
RUNTIME_STAGE_ALIASES = {"planner":"plan","worker":"implement","validator":"review","integration":"integrate","test":"unit_test"}

def logical_stage(stage):
    return "implement" if stage=="repair" else stage

def ident(v):
    if not isinstance(v, str) or not ID.fullmatch(v):
        raise ValueError("invalid identifier")
    return v

def digest(v):
    if not isinstance(v, str) or not DIGEST.fullmatch(v):
        raise ValueError("invalid digest")
    return v

def request_digest(request,*,runtime=False):
    """Bind approval to all execution fields, including prompt, without storing it."""
    if not isinstance(request, dict) or set(request) != {"provider","account","model","prompt","workspace","timeout"}:
        raise ValueError("execution request shape")
    if request["provider"] not in (("codex","antigravity-cli","chatgpt") if runtime else ("codex","antigravity-cli")):
        raise ValueError("unsupported queue provider")
    if runtime and request["provider"]=="chatgpt" and request["model"] is None:
        raise ValueError("exact ChatGPT model required")
    ident(request["account"])
    if request["model"] is not None:
        ident(request["model"])
    p = request["prompt"]
    if not isinstance(p,str) or not p.strip() or len(p)>8000 or "\x00" in p:
        raise ValueError("invalid prompt")
    w = request["workspace"]
    if not isinstance(w,str) or not w or "\x00" in w or len(w)>4096:
        raise ValueError("invalid workspace")
    if type(request["timeout"]) is not int or not 5<=request["timeout"]<=900:
        raise ValueError("invalid timeout")
    raw=json.dumps(request,sort_keys=True,ensure_ascii=True,separators=(",",":"),allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()

class ExecutionQueue:
    def __init__(self,path,*,enable_generation=False):
        if type(enable_generation) is not bool:raise ValueError("generation migration flag")
        self.path=Path(path).resolve()
        self.generation_enabled=False
        self._local_cancel_lock=threading.Lock()
        self._local_cancel={}
        # Only an explicit, separate sidecar. Existing usage DB must never be adopted.
        if self.path.name.lower()!="execution-queue.sqlite3":
            raise ValueError("dedicated queue database required")
        if not self.path.parent.is_dir():
            raise ValueError("queue parent missing")
        def schema_version(c):
            v=c.execute("PRAGMA user_version").fetchone()[0]
            tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if v==0 and tables:raise ValueError("unexpected database")
            if v not in (0,1,2,3) or (v==1 and tables!={"queue_jobs","queue_events"}) or (v in (2,3) and tables!={"queue_jobs","queue_events","runtime_bindings","runtime_commands","runtime_projects"}):
                raise ValueError("unsupported queue schema")
            if v in (2,3):
                fields={r[1] for r in c.execute("PRAGMA table_info(runtime_bindings)")}
                generation_fields={"stage_generation","predecessor_receipt"}
                if (v==3 and not generation_fields<=fields) or (v==2 and generation_fields & fields):
                    raise ValueError("unsupported generation schema")
            return v
        if self.path.is_file():
            with self.read() as c:
                c.execute("BEGIN")
                version=schema_version(c)
                if version==3:
                    self.generation_enabled=True
                    return
                if version==2 and not enable_generation:return
        # The optional v3 migration is never triggered by old callers. Acquire
        # the queue worker lease before the schema lease for v3 migration.
        with (worker_lease(self.path) if enable_generation else nullcontext()),schema_migration_lease(self.path),self.tx() as c:
            v=schema_version(c)
            if v==3:
                self.generation_enabled=True
                return
            if v==2 and not enable_generation:return
            if v==1:backup_before_migration(self.path,".v1-",1)
            if v==2 and enable_generation:
                if c.execute("SELECT 1 FROM queue_jobs WHERE state IN ('running','cancel_requested','interrupted')").fetchone():
                    raise RuntimeError("reconcile queue before generation migration")
                backup_before_migration(self.path,".a06-v2-",2)
            if v==0:
                c.execute("""CREATE TABLE queue_jobs(
                    id TEXT PRIMARY KEY, request_ref TEXT NOT NULL, request_sha256 TEXT NOT NULL,
                    priority INTEGER NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL,
                    max_attempts INTEGER NOT NULL, lease TEXT, stage TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
                    execution_id TEXT, usage_id TEXT)""")
                c.execute("""CREATE TABLE queue_events(
                    seq INTEGER PRIMARY KEY, job_id TEXT NOT NULL REFERENCES queue_jobs(id),
                    attempt INTEGER NOT NULL, state TEXT NOT NULL, stage TEXT NOT NULL,
                    at TEXT NOT NULL, execution_id TEXT, usage_id TEXT)""")
                c.execute("CREATE UNIQUE INDEX queue_single_active ON queue_jobs((1)) WHERE state IN ('running','cancel_requested')")
            if v<2:
                c.execute("""CREATE TABLE runtime_bindings(
                    job_id TEXT PRIMARY KEY REFERENCES queue_jobs(id), project_id TEXT NOT NULL,
                    graph_id TEXT NOT NULL, task_id TEXT NOT NULL, stage TEXT NOT NULL,
                    attempt_id TEXT NOT NULL UNIQUE, approval_digest TEXT NOT NULL,
                    reservation_id TEXT UNIQUE, predecessor TEXT UNIQUE REFERENCES runtime_bindings(job_id))""")
                c.execute("CREATE INDEX runtime_task ON runtime_bindings(project_id,graph_id,task_id,stage)")
                c.execute("""CREATE TABLE runtime_commands(request_id TEXT PRIMARY KEY,
                    command_sha TEXT NOT NULL, result TEXT NOT NULL)""")
                c.execute("CREATE TABLE runtime_projects(project_id TEXT PRIMARY KEY, paused INTEGER NOT NULL, revision INTEGER NOT NULL)")
                c.execute("CREATE INDEX queue_event_job_seq ON queue_events(job_id,seq)")
                c.execute("CREATE INDEX queue_event_execution ON queue_events(execution_id)")
                c.execute("PRAGMA user_version=2")
            if enable_generation:
                if c.execute("SELECT 1 FROM queue_jobs WHERE state IN ('running','cancel_requested','interrupted')").fetchone():
                    raise RuntimeError("reconcile queue before generation migration")
                c.execute("ALTER TABLE runtime_bindings ADD COLUMN stage_generation INTEGER CHECK(stage_generation>=0)")
                c.execute("ALTER TABLE runtime_bindings ADD COLUMN predecessor_receipt TEXT")
                c.execute("PRAGMA user_version=3")
                self.generation_enabled=True
    @contextmanager
    def read(self):
        with closing(sqlite3.connect(self.path.as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
            c.row_factory=sqlite3.Row
            yield c
    @contextmanager
    def tx(self):
        with measured("queue.connect"):
            c=sqlite3.connect(self.path,timeout=5,isolation_level=None)
        c.row_factory=sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys=ON")
            c.execute("PRAGMA synchronous=FULL")
            with measured("queue.begin_immediate"):
                c.execute("BEGIN IMMEDIATE")
            with measured("queue.body"):
                yield c
            with measured("queue.commit"):
                c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            with measured("queue.close"):
                c.close()
    @staticmethod
    def _row(c,job_id):
        r=c.execute("SELECT * FROM queue_jobs WHERE id=?",(ident(job_id),)).fetchone()
        if r is None: raise KeyError("unknown queued job")
        return dict(r)
    def _event(self,c,job_id):
        r=self._row(c,job_id)
        c.execute("INSERT INTO queue_events(job_id,attempt,state,stage,at,execution_id,usage_id) VALUES(?,?,?,?,?,?,?)",
                  (job_id,r["attempt"],r["state"],r["stage"],now(),r["execution_id"],r["usage_id"]))
        return r
    def get(self,job_id):
        with self.read() as c:return self._row(c,job_id)
    def events(self,job_id):
        with self.read() as c:
            self._row(c,job_id)
            return [dict(r) for r in c.execute("SELECT * FROM queue_events WHERE job_id=? ORDER BY seq",(job_id,))]
    def pending(self):
        with self.read() as c:
            return [dict(r) for r in c.execute("SELECT * FROM queue_jobs WHERE state='queued' ORDER BY priority DESC,created_at,id")]
    def list_jobs(self,limit=100,*,legacy_only=False):
        if type(limit) is not int or not 1<=limit<=200:
            raise ValueError("queue list limit")
        with self.read() as c:
            return [dict(r) for r in c.execute(
                "SELECT * FROM queue_jobs "+("WHERE NOT EXISTS(SELECT 1 FROM runtime_bindings WHERE job_id=queue_jobs.id) " if legacy_only else "")+"ORDER BY CASE WHEN state IN ('running','cancel_requested') THEN 0 WHEN state='queued' THEN 1 ELSE 2 END,priority DESC,updated_at DESC,id LIMIT ?",(limit,))]
    def enqueue(self,request_ref,request_sha256,*,approved=False,priority=0,max_attempts=3,job_id=None):
        if approved is not True: raise PermissionError("queue approval required")
        ident(request_ref);digest(request_sha256)
        if type(priority) is not int or not -10<=priority<=10:raise ValueError("priority")
        if type(max_attempts) is not int or not 1<=max_attempts<=3:raise ValueError("attempt limit")
        job_id=ident(job_id or uuid.uuid4().hex)
        t=now()
        with self.tx() as c:
            c.execute("INSERT INTO queue_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                      (job_id,request_ref,request_sha256,priority,"queued",0,max_attempts,None,"pending",t,t,None,None))
            return self._event(c,job_id)
    def claim(self,job_id,request_sha256,*,approved=False,runtime=None):
        if approved is not True:raise PermissionError("fresh dispatch approval required")
        digest(request_sha256)
        with self.tx() as c:
            r=self._row(c,job_id)
            binding=self._binding(c,job_id)
            if binding is not None:
                if runtime is None: raise PermissionError("collaboration claim requires trusted runtime")
                expected,reservation,command_id,execution_id=runtime
                ident(reservation);ident(command_id);ident(execution_id)
                if type(expected) is not int:raise ValueError("queue revision")
                if self._revision(c,job_id)!=expected: raise RuntimeError("stale queue revision")
                if c.execute("SELECT 1 FROM runtime_projects WHERE project_id=? AND paused=1",(binding["project_id"],)).fetchone():
                    raise RuntimeError("project paused")
                if binding["reservation_id"] is not None: raise RuntimeError("already reserved")
                if c.execute("SELECT 1 FROM runtime_commands WHERE request_id=?",(command_id,)).fetchone(): raise RuntimeError("claim already processed")
                if c.execute("SELECT 1 FROM queue_jobs q JOIN runtime_bindings b ON b.job_id=q.id WHERE q.state='interrupted'").fetchone():
                    raise RuntimeError("unreconciled collaboration dispatch")
                c.execute("UPDATE runtime_bindings SET reservation_id=? WHERE job_id=?",(reservation,job_id))
            elif runtime is not None: raise PermissionError("unlinked queue job")
            if r["state"]!="queued" or r["attempt"]>=r["max_attempts"]:raise RuntimeError("job not claimable")
            if r["request_sha256"]!=request_sha256:raise PermissionError("approved request changed")
            lease=uuid.uuid4().hex;execution_id=runtime[3] if runtime is not None else uuid.uuid4().hex
            if c.execute("SELECT 1 FROM queue_events WHERE execution_id=? LIMIT 1",(execution_id,)).fetchone():raise RuntimeError("execution ID already used")
            try:
                c.execute("UPDATE queue_jobs SET state='running',attempt=attempt+1,lease=?,stage='claimed',updated_at=?,execution_id=?,usage_id=NULL WHERE id=?",
                          (lease,now(),execution_id,job_id))
            except sqlite3.IntegrityError as e:raise RuntimeError("another job active") from e
            result=self._event(c,job_id)
            if binding is not None:
                self._save_command(c,command_id,["claim",job_id,expected,reservation,execution_id],self._runtime_row(c,job_id))
            return result
    def _owned(self,c,job_id,lease):
        r=self._row(c,job_id)
        if r["state"] not in ACTIVE or not isinstance(lease,str) or r["lease"]!=lease:
            raise PermissionError("stale or foreign lease")
        return r
    def checkpoint(self,job_id,lease,stage):
        if stage not in STAGES[1:-1]:raise ValueError("checkpoint stage")
        with self.tx() as c:
            r=self._owned(c,job_id,lease)
            if STAGES.index(stage)!=STAGES.index(r["stage"])+1:raise RuntimeError("invalid stage transition")
            c.execute("UPDATE queue_jobs SET stage=?,updated_at=? WHERE id=?",(stage,now(),job_id))
            return self._event(c,job_id)
    @contextmanager
    def local_cancel_signal(self,job_id,execution_id,event):
        # Same-instance acceleration only; cross-process cancellation still reads
        # durable queue state. Key by execution so a retry cannot inherit a signal.
        key=(job_id,execution_id)
        with self._local_cancel_lock:
            if key in self._local_cancel:raise RuntimeError("duplicate local cancellation watcher")
            self._local_cancel[key]=event
        try:yield
        finally:
            with self._local_cancel_lock:
                self._local_cancel.pop(key,None)
    def _notify_committed_cancel(self,row):
        if row["state"]!="cancel_requested":return
        with self._local_cancel_lock:
            event=self._local_cancel.get((row["id"],row["execution_id"]))
            if event is not None:event.set()
    def cancel(self,job_id):
        with self.tx() as c:
            r=self._row(c,job_id)
            if self._binding(c,job_id): raise PermissionError("use scoped collaboration cancel")
            if r["state"]=="queued":state,stage="cancelled","terminal"
            elif r["state"]=="running":state,stage="cancel_requested",r["stage"]
            else:state,stage=r["state"],r["stage"]
            if state!=r["state"]:
                c.execute("UPDATE queue_jobs SET state=?,stage=?,updated_at=? WHERE id=?",(state,stage,now(),job_id))
                r=self._event(c,job_id)
        # Only signal after commit; no transaction or lock held during execution.
        self._notify_committed_cancel(r)
        return r
    def finish(self,job_id,lease,state,*,usage_id=None):
        if state not in TERMINAL:raise ValueError("terminal state")
        if usage_id is not None:ident(usage_id)
        with self.tx() as c:
            r=self._owned(c,job_id,lease)
            if state=="completed" and (r["stage"]!="provider_returned" or usage_id is None):
                raise RuntimeError("completion requires returned provider and usage record")
            c.execute("UPDATE queue_jobs SET state=?,stage='terminal',lease=NULL,usage_id=?,updated_at=? WHERE id=?",
                      (state,usage_id,now(),job_id))
            return self._event(c,job_id)
    def reconcile_interrupted(self,job_id,execution_id,state,usage_id,*,runtime=False):
        """Caller holds queue and execution worker leases and verified terminal evidence."""
        if state not in ("completed","failed","cancelled") or (state=="completed" and not usage_id):
            raise ValueError("reconciliation result")
        if usage_id is not None:ident(usage_id)
        with self.tx() as c:
            row=self._row(c,job_id)
            if self._binding(c,job_id) is not None and not runtime:raise PermissionError("scoped reconciliation required")
            if row["state"]!="interrupted" or row["execution_id"]!=execution_id:
                raise PermissionError("reconciliation attempt changed")
            c.execute("UPDATE queue_jobs SET state=?,usage_id=?,updated_at=? WHERE id=?",
                      (state,usage_id,now(),job_id))
            return self._event(c,job_id)
    def unresolved(self):
        with self.read() as c:
            return [dict(r) for r in c.execute("""SELECT q.* FROM queue_jobs q
                WHERE q.state='interrupted' AND EXISTS(SELECT 1 FROM queue_events e
                WHERE e.job_id=q.id AND e.attempt=q.attempt AND e.stage='dispatching')""")]
    def recover(self,job_id,lease,*,confirmed_no_worker=False):
        # Caller must independently verify the old process/job has ended.
        # A timestamp alone never proves that it is safe to recover/retry.
        if confirmed_no_worker is not True:raise PermissionError("verify owned process termination")
        with worker_lease(self.path):
            with self.tx() as c:
                if self._binding(c,job_id):raise PermissionError("scoped collaboration recovery required")
            return self.finish(job_id,lease,"interrupted")
    def retry(self,job_id,request_sha256,*,approved=False,confirmed_no_worker=False,verify=None):
        if approved is not True or confirmed_no_worker is not True:raise PermissionError("fresh retry approval and process absence required")
        digest(request_sha256)
        with worker_lease(self.path), self.tx() as c:
            r=self._row(c,job_id)
            if self._binding(c,job_id): raise PermissionError("retry requires a fresh collaboration attempt")
            if r["request_sha256"]!=request_sha256:raise PermissionError("approved request changed")
            if r["state"] not in ("failed","cancelled","interrupted") or r["attempt"]>=r["max_attempts"]:
                raise RuntimeError("retry unavailable")
            if verify is not None:
                verify(r,[dict(e) for e in c.execute("SELECT * FROM queue_events WHERE job_id=? AND attempt=? ORDER BY seq",(job_id,r["attempt"]))])
            c.execute("UPDATE queue_jobs SET state='queued',stage='pending',lease=NULL,execution_id=NULL,usage_id=NULL,updated_at=? WHERE id=?",(now(),job_id))
            return self._event(c,job_id)
    @staticmethod
    def _binding(c,job_id):
        row=c.execute("SELECT * FROM runtime_bindings WHERE job_id=?",(job_id,)).fetchone()
        return dict(row) if row is not None else None

    @staticmethod
    def _revision(c,job_id):
        return c.execute("SELECT COALESCE(MAX(seq),0) FROM queue_events WHERE job_id=?",(job_id,)).fetchone()[0]

    def _runtime_row(self,c,job_id):
        b=self._binding(c,job_id)
        if b is None: raise PermissionError("not a collaboration attempt")
        r=self._row(c,job_id)
        return dict({k:v for k,v in r.items() if k not in ("lease","request_ref","stage")},**b,queue_job_id=job_id,queue_stage=r["stage"],revision=self._revision(c,job_id))

    def runtime_get(self,job_id):
        with self.read() as c:
            c.execute("BEGIN")
            return self._runtime_row(c,ident(job_id))

    @staticmethod
    def _command_sha(payload):
        return hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()

    def _replay(self,c,request_id,payload):
        row=c.execute("SELECT * FROM runtime_commands WHERE request_id=?",(ident(request_id),)).fetchone()
        if row is None: return None
        if row["command_sha"]!=self._command_sha(payload): raise PermissionError("conflicting request id")
        return json.loads(row["result"])

    def _save_command(self,c,request_id,payload,result):
        c.execute("INSERT INTO runtime_commands VALUES(?,?,?)",(ident(request_id),self._command_sha(payload),json.dumps(result)))
        return result

    def runtime_enqueue(self,job_id,request_ref,sha,scope,*,request_id,authorize,priority=0,predecessor=None,expected_revision=None):
        """Trusted in-process adapter only; authorize must verify persisted approval/graph/dependency.
        One job per attempt, with a unique predecessor for retry; no provider call here.
        """
        ident(job_id);ident(request_ref);digest(sha)
        if job_id!=request_ref: raise PermissionError("reference identity")
        scope=dict(scope)
        old_fields={"project_id","graph_id","task_id","stage","attempt_id","approval_digest"}
        generated="stage_generation" in scope
        if set(scope)!=(old_fields|{"stage_generation","predecessor_receipt"} if generated else old_fields):
            raise ValueError("attempt scope")
        if generated:
            if not self.generation_enabled:raise PermissionError("generation schema not enabled")
            if type(scope["stage_generation"]) is not int or not 0<=scope["stage_generation"]<=3:
                raise ValueError("stage generation outside bounded repair contract")
            if predecessor is None:
                # A task may reach its first review only after an earlier
                # implementation generation failed. Host still verifies the
                # actual graph generation; there is no prior review receipt.
                if (scope["stage_generation"]!=0 and scope["stage"]!="review") or scope["predecessor_receipt"] is not None or expected_revision is not None:
                    raise ValueError("initial generation scope")
            else:
                digest(scope["predecessor_receipt"])
        for key in ("project_id","graph_id","task_id","attempt_id"):ident(scope[key])
        digest(scope["approval_digest"])
        if not isinstance(scope["stage"],str):raise ValueError("stage")
        scope["stage"]=RUNTIME_STAGE_ALIASES.get(scope["stage"],scope["stage"])
        if scope["stage"] not in RUNTIME_STAGES: raise ValueError("stage")
        if type(priority) is not int or not -10<=priority<=10: raise ValueError("priority")
        if predecessor is not None: ident(predecessor)
        payload=["enqueue",job_id,sha,scope,priority,predecessor,expected_revision]
        if authorize("enqueue",dict(scope,job_id=job_id,request_sha256=sha,predecessor=predecessor,expected_revision=expected_revision,priority=priority)) is not True:
            raise PermissionError("trusted scope approval required")
        with self.tx() as c:
            if c.execute("PRAGMA user_version").fetchone()[0]==3 and not generated:
                # Existing command replay remains valid; new writes must use
                # the versioned generation contract after activation.
                replay=self._replay(c,request_id,payload)
                if replay is not None:return replay
                raise PermissionError("explicit generation required in v3")
            replay=self._replay(c,request_id,payload)
            if replay is not None:return replay
            previous=c.execute("SELECT b.*,q.state,q.stage AS queue_stage FROM runtime_bindings b JOIN queue_jobs q ON q.id=b.job_id WHERE b.project_id=? AND b.graph_id=? AND b.task_id=? AND b.stage=?",tuple(scope[k] for k in ("project_id","graph_id","task_id","stage"))).fetchall()
            if generated and logical_stage(scope["stage"])=="implement":
                previous=c.execute("""SELECT b.*,q.state,q.stage AS queue_stage FROM runtime_bindings b
                    JOIN queue_jobs q ON q.id=b.job_id WHERE b.project_id=? AND b.graph_id=?
                    AND b.task_id=? AND b.stage IN ('implement','repair')""",
                    tuple(scope[k] for k in ("project_id","graph_id","task_id"))).fetchall()
            if generated and scope["stage"]=="repair" and scope["stage_generation"]==0:
                raise ValueError("repair requires a new generation")
            if generated and scope["stage"]=="implement" and scope["stage_generation"]!=0:
                raise ValueError("map later implementation generations to repair")
            if predecessor is None and previous: raise RuntimeError("logical task stage already registered")
            if predecessor is not None:
                if len(previous)>=(4 if generated else 3):raise RuntimeError("attempt limit reached")
                prior=next((r for r in previous if r["job_id"]==predecessor),None)
                if prior is None or any(r["approval_digest"]==scope["approval_digest"] for r in previous) or self._revision(c,predecessor)!=expected_revision:
                    raise PermissionError("retry requires reconciled predecessor and fresh approval")
                if generated:
                    if any(r.get("stage_generation") is None for r in map(dict,previous)):
                        raise PermissionError("legacy generation unknown; reviewed migration required")
                    generation=scope["stage_generation"]
                    if prior["stage_generation"]!=max(r["stage_generation"] for r in previous):
                        raise PermissionError("stale predecessor generation")
                    if any(r["predecessor"]==predecessor for r in previous):
                        raise PermissionError("predecessor already consumed")
                    if any(r["state"] not in ("failed","cancelled","completed") for r in previous):
                        raise RuntimeError("logical stage has unsettled attempt")
                    if generation==prior["stage_generation"]:
                        if prior["state"] not in ("failed","cancelled") or any(r["state"]=="completed" and r["stage_generation"]==generation for r in previous):
                            raise PermissionError("same generation already completed")
                    elif (generation<=prior["stage_generation"] or
                          (scope["stage"]!="review" and generation!=prior["stage_generation"]+1) or
                          prior["state"] not in ("failed","cancelled","completed")):
                        raise PermissionError("repair generation must be newer and settled")
                else:
                    if any(dict(r).get("stage_generation") is not None for r in previous):
                        raise PermissionError("explicit generation contract required")
                    if prior["state"] not in ("failed","cancelled") or any(r["state"] in ("queued","running","cancel_requested","interrupted","completed") for r in previous):
                        raise RuntimeError("logical stage not retryable")
            t=now()
            c.execute("INSERT INTO queue_jobs VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",(job_id,request_ref,sha,priority,"queued",0,1,None,"pending",t,t,None,None))
            fields=("project_id","graph_id","task_id","stage","attempt_id","approval_digest")
            values=(job_id,*(scope[k] for k in fields),predecessor)
            if generated:
                c.execute("INSERT INTO runtime_bindings(job_id,project_id,graph_id,task_id,stage,attempt_id,approval_digest,predecessor,stage_generation,predecessor_receipt) VALUES(?,?,?,?,?,?,?,?,?,?)",(*values,scope["stage_generation"],scope["predecessor_receipt"]))
            else:
                c.execute("INSERT INTO runtime_bindings(job_id,project_id,graph_id,task_id,stage,attempt_id,approval_digest,predecessor) VALUES(?,?,?,?,?,?,?,?)",values)
            self._event(c,job_id)
            return self._save_command(c,request_id,payload,self._runtime_row(c,job_id))

    def runtime_change(self,job_id,operation,*,request_id,expected_revision,authorize,priority=None):
        snapshot=self.runtime_get(job_id)
        if operation not in ("cancel","stop","priority"):raise ValueError("queue command")
        if authorize(operation,dict(snapshot,expected_revision=expected_revision,new_priority=priority)) is not True:raise PermissionError("trusted command required")
        payload=[operation,job_id,expected_revision,priority]
        with self.tx() as c:
            replay=self._replay(c,request_id,payload)
            if replay is not None:return replay
            row=self._runtime_row(c,job_id)
            if type(expected_revision) is not int or row["revision"]!=expected_revision:raise RuntimeError("stale queue revision")
            if operation=="priority":
                if row["state"]!="queued" or type(priority) is not int or not -10<=priority<=10:raise ValueError("priority unavailable")
                c.execute("UPDATE queue_jobs SET priority=?,updated_at=? WHERE id=?",(priority,now(),job_id))
            else:
                if operation=="stop" and row["state"] not in ACTIVE:raise RuntimeError("no active attempt")
                if row["state"]=="queued":state,stage="cancelled","terminal"
                elif row["state"] in ACTIVE:state,stage="cancel_requested",self._row(c,job_id)["stage"]
                else:raise RuntimeError("attempt already terminal")
                c.execute("UPDATE queue_jobs SET state=?,stage=?,updated_at=? WHERE id=?",(state,stage,now(),job_id))
            self._event(c,job_id)
            return self._save_command(c,request_id,payload,self._runtime_row(c,job_id))

    def runtime_project(self,project_id):
        with self.read() as c:
            row=c.execute("SELECT paused,revision FROM runtime_projects WHERE project_id=?",(ident(project_id),)).fetchone()
            return dict(project_id=project_id,paused=bool(row[0]) if row else False,revision=row[1] if row else 0)

    def runtime_pause(self,project_id,paused,*,request_id,expected_revision,authorize):
        ident(project_id)
        if type(paused) is not bool or type(expected_revision) is not int:raise ValueError("pause revision")
        payload=["pause",project_id,paused,expected_revision]
        if authorize("pause",dict(project_id=project_id,paused=paused,expected_revision=expected_revision)) is not True:raise PermissionError("trusted project command required")
        with self.tx() as c:
            replay=self._replay(c,request_id,payload)
            if replay is not None:return replay
            row=c.execute("SELECT revision FROM runtime_projects WHERE project_id=?",(project_id,)).fetchone()
            if (row[0] if row else 0)!=expected_revision:raise RuntimeError("stale project revision")
            rev=expected_revision+1
            c.execute("INSERT INTO runtime_projects VALUES(?,?,?) ON CONFLICT(project_id) DO UPDATE SET paused=excluded.paused,revision=excluded.revision",(project_id,int(paused),rev))
            return self._save_command(c,request_id,payload,dict(project_id=project_id,paused=paused,revision=rev))

    def runtime_reconcile(self,job_id,receipt,*,request_id,expected_revision,authorize):
        """Called only under both worker leases by trusted recovery adapter."""
        snapshot=self.runtime_get(job_id)
        if authorize("recover",dict(snapshot,expected_revision=expected_revision)) is not True:raise PermissionError("trusted recovery required")
        payload=["recover",job_id,expected_revision,receipt]
        with self.tx() as c:
            replay=self._replay(c,request_id,payload)
            if replay is not None:return replay
            row=self._runtime_row(c,job_id)
            if type(expected_revision) is not int or row["revision"]!=expected_revision or row["state"] not in (*ACTIVE,"interrupted"):raise RuntimeError("stale recovery")
            if not isinstance(receipt,dict) or receipt.get("execution_id")!=row["execution_id"] or receipt.get("status") not in ("completed","failed","cancelled"):
                raise PermissionError("verified terminal receipt required")
            if receipt.get("kind")=="not_dispatched":
                if receipt.get("usage_id") is not None or receipt["status"]!="cancelled" or row["queue_stage"] not in ("claimed","terminal") or not c.execute("SELECT 1 FROM queue_events WHERE job_id=? AND stage='claimed' AND execution_id=?",(job_id,row["execution_id"])).fetchone() or c.execute("SELECT 1 FROM queue_events WHERE job_id=? AND stage='dispatching'",(job_id,)).fetchone():raise PermissionError("not-dispatched evidence mismatch")
            else:ident(receipt.get("usage_id"))
            c.execute("UPDATE queue_jobs SET state=?,stage='terminal',lease=NULL,usage_id=?,updated_at=? WHERE id=?",(receipt["status"],receipt["usage_id"],now(),job_id))
            self._event(c,job_id)
            return self._save_command(c,request_id,payload,self._runtime_row(c,job_id))

    def runtime_dispatch_replay(self,job_id,request_id,expected_revision,reservation_id,execution_id):
        with self.read() as c:
            c.execute("BEGIN")
            replay=self._replay(c,request_id,["claim",job_id,expected_revision,reservation_id,execution_id])
            return self._runtime_row(c,job_id) if replay is not None else None

    def runtime_events(self,job_id,*,after=0,limit=100):
        if type(after) is not int or after<0 or type(limit) is not int or not 1<=limit<=200:raise ValueError("event cursor")
        with self.read() as c:
            if self._binding(c,ident(job_id)) is None:raise PermissionError("unlinked job")
            b=self._binding(c,job_id)
            return [dict(e,queue_job_id=job_id,attempt_id=b["attempt_id"],project_id=b["project_id"],graph_id=b["graph_id"],task_id=b["task_id"]) for e in c.execute("SELECT * FROM queue_events WHERE job_id=? AND seq>? ORDER BY seq LIMIT ?",(job_id,after,limit))]


def run_one(queue,job_id,request,manager,*,approved=False,cancel=None,emit=None,on_result=None,before_claim=None,after_claim=None,before_provider=None,runtime=None):
    """Explicit single dispatch through existing manager; never starts a background queue."""
    if approved is not True:raise PermissionError("fresh dispatch approval required")
    if runtime is not None and (not callable(after_claim) or not callable(before_provider)):raise PermissionError("scheduler start and launch callbacks required")
    # Freeze a copy of the exact request before approval check/dispatch.
    request=dict(request)
    sha=request_digest(request,runtime=runtime is not None)
    cancel=cancel if cancel is not None else threading.Event()
    # Duck-typed legacy runners may synthesize arbitrary attributes (e.g. Mock).
    # Use the declared session protocol, not a dynamic attribute lookup.
    managed=callable(getattr(type(manager),"dispatch_session",None))
    if runtime is not None and not managed:raise PermissionError("managed collaboration session required")
    session=manager.dispatch_session() if managed else nullcontext(manager.run)
    # Global manual gate precedes queue and usage worker leases. Runtime Host
    # already holds its global lease before invoking this function.
    manual_gate=(manager.manual_authority(request,job_id) if managed and runtime is None
                 and callable(getattr(type(manager),"manual_authority",None)) else nullcontext(None))
    with manual_gate as manual_check,worker_lease(queue.path),session as execute:
        if before_claim is not None:before_claim()
        row=queue.claim(job_id,sha,approved=True,runtime=runtime)
        lease=row["lease"]
        usage=None
        try:
            if cancel.is_set() or queue.get(job_id)["state"]=="cancel_requested":
                return queue.finish(job_id,lease,"cancelled")
            # R03 start requires the durable R01 claim. No DB transaction is held
            # across the callback, but both worker leases protect the launch.
            if after_claim is not None:after_claim(queue.runtime_get(job_id))
            if cancel.is_set() or queue.get(job_id)["state"]=="cancel_requested":
                if runtime is None:return queue.finish(job_id,lease,"cancelled")
                cancel.set()
            queue.checkpoint(job_id,lease,"dispatching")
            # A bounded internal watcher observes durable cancellation even when
            # the provider emits nothing. It never launches another task.
            stop=threading.Event()
            monitor_failed=threading.Event()
            def watch():
                while not stop.is_set():
                    try:
                        if queue.get(job_id)["state"]=="cancel_requested":cancel.set()
                    except Exception:
                        if not stop.is_set():monitor_failed.set();cancel.set()
                        return
                    if stop.wait(.25):return
            watcher=threading.Thread(target=watch,name="queue-cancel-watch",daemon=True)
            def stop_monitor():
                stop.set()
                if watcher.is_alive():watcher.join(2)
            with queue.local_cancel_signal(job_id,row["execution_id"],cancel):
                watcher.start()
                try:
                    context={}
                    if runtime is not None:
                        binding=queue.runtime_get(job_id)
                        context={k:binding[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","reservation_id")}
                        context.update(origin="collaboration",queue_job_id=job_id,execution_id=row["execution_id"])
                    extras={"context":context,"before_provider":before_provider,"on_provider_done":stop_monitor} if context else {"context":{"origin":"normal"},"on_provider_done":stop_monitor} if managed else {}
                    if runtime is not None and binding.get("stage_generation") is not None:
                        extras["adapter_binding"]=binding
                    if manual_check is not None:extras["manual_check"]=manual_check
                    result=execute(request["provider"],request["account"],request["model"],request["prompt"],request["workspace"],
                                       approved=True,timeout=request["timeout"],cancel=cancel,emit=emit,job_id=row["execution_id"],**extras)
                finally:
                    stop_monitor()
            if not isinstance(result,dict) or result.get("id")!=row["execution_id"] or result.get("status") not in ("completed","failed","cancelled"):
                raise RuntimeError("ambiguous execution result")
            usage=result.get("usage_id")
            if watcher.is_alive():raise RuntimeError("queue cancellation watcher did not exit")
            if managed and usage is not None:
                report=result.get("usage_report")
                if not isinstance(report,dict) or report.get("id")!=usage or report.get("status")!=result["status"]:raise RuntimeError("usage receipt mismatch")
            if runtime is not None:
                report=result.get("usage_report")
                if not isinstance(report,dict) or report.get("id")!=usage or report.get("status")!=result["status"] or any(report.get(k)!=v for k,v in context.items()):
                    raise RuntimeError("missing or mismatched collaboration receipt")
            if result.get("error") not in (None,"provider_failed_or_timeout","quota_preflight_unavailable","PreflightFailure"):
                raise RuntimeError("execution cleanup or accounting uncertain")
            # A stopped watcher that signalled cancellation on a transient read
            # failure is not evidence of uncertain process/usage after a verified
            # managed terminal result. Never trust an arbitrary runner's report.
            if monitor_failed.is_set():
                if not managed:raise RuntimeError("queue cancellation observation uncertain")
                if emit is not None:
                    try:emit({"type":"queue_monitor_warning","reason":"cancel_observation_failed","job_id":row["execution_id"]})
                    except Exception:pass
            queue.checkpoint(job_id,lease,"provider_returned")
            terminal=queue.finish(job_id,lease,result["status"],usage_id=usage)
            if on_result is not None:
                try:on_result(result)
                except Exception:pass  # durable state remains authoritative
            return terminal
        except Exception:
            # No automatic re-execution, including ambiguous accounting failures.
            return queue.finish(job_id,lease,"interrupted",usage_id=usage)
