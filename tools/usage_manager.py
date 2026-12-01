"""YongLink shared usage backend; standard library only, no inference on refresh."""
import argparse
from contextlib import contextmanager, closing, ExitStack
import datetime as dt
import json
import math
import os
import re
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import uuid

try:
    from .usage_delta import quota_delta
    from .activation_a06_diagnostics import measured, collecting
except ImportError:
    from usage_delta import quota_delta
    from activation_a06_diagnostics import measured, collecting

TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
PROBES = {"codex":"codex_quota_probe.py", "antigravity-cli":"antigravity_quota_probe.py"}
UTC = dt.timezone.utc
CONTEXT_FIELDS = ("project_id","graph_id","task_id","stage","attempt_id","queue_job_id","execution_id","reservation_id")
_CONTEXT_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")

def usage_context(context):
    if context is None: return {"origin":"unknown",**dict.fromkeys(CONTEXT_FIELDS)}
    context=dict(context)
    if context=={"origin":"normal"}:return {"origin":"normal",**dict.fromkeys(CONTEXT_FIELDS)}
    if set(context)!={"origin",*CONTEXT_FIELDS} or context["origin"]!="collaboration":raise ValueError("usage context")
    if any(not isinstance(context[k],str) or not _CONTEXT_ID.fullmatch(context[k]) for k in CONTEXT_FIELDS):raise ValueError("usage identity")
    if context["stage"] not in ("plan","implement","review","unit_test","repair","integrate","integration_test","merge_review"):raise ValueError("usage stage")
    return context


@contextmanager
def schema_migration_lease(path):
    """Serialize only schema setup, including across processes, without holding a SQLite read/write lock while waiting."""
    try:
        from .process_guard import worker_lease
    except ImportError:
        from process_guard import worker_lease
    schema_lock=Path(str(Path(path).resolve())+".schema")
    deadline=time.monotonic()+15.0
    with ExitStack() as stack:
        while True:
            try:
                stack.enter_context(worker_lease(schema_lock))
                break
            except RuntimeError as exc:
                if str(exc)!="execution worker already active":raise
                if time.monotonic()>=deadline:
                    raise RuntimeError("schema migration busy; retry initialization") from exc
                time.sleep(.05)
        yield


def backup_before_migration(path, suffix, expected_version):
    """Called while a separate connection holds BEGIN IMMEDIATE (before writes)."""
    path=Path(path).resolve()
    backup=path.with_name(path.name+suffix+uuid.uuid4().hex+".bak")
    try:
        with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True,timeout=5)) as source:
            if source.execute("PRAGMA user_version").fetchone()[0]!=expected_version:
                raise RuntimeError("migration source version changed")
            with closing(sqlite3.connect(backup,timeout=5)) as dest:
                source.backup(dest)
                if dest.execute("PRAGMA quick_check").fetchone()[0]!="ok" or dest.execute("PRAGMA user_version").fetchone()[0]!=expected_version:
                    raise RuntimeError("migration backup verification failed")
        return backup
    except BaseException:
        # Only this invocation's newly allocated backup; never remove the source.
        if backup.is_file():backup.unlink()
        raise


def now():
    return dt.datetime.now(UTC).isoformat()

def timestamp(value):
    try:
        if type(value) in (int,float):
            d = dt.datetime.fromtimestamp(value, UTC)
        elif isinstance(value,str):
            d = dt.datetime.fromisoformat(value.replace("Z","+00:00"))
        else:
            return None
        if d.tzinfo is None or d <= dt.datetime(1970,1,2,tzinfo=UTC):
            return None
        return d.astimezone(UTC).isoformat()
    except (ValueError,OverflowError,OSError):
        return None

def pct(v):
    return float(v) if type(v) in (float,int) and math.isfinite(v) and 0 <= v <= 100 else None

def minutes(v):
    return v if type(v) is int and v > 0 else None

def token(v):
    return v if type(v) is int and v >= 0 else None

def nonempty(v):
    return isinstance(v,str) and bool(v.strip())

def normalize(provider, data):
    if not isinstance(data,dict) or data.get("status")!="ok":
        raise ValueError("probe failed")
    observed = timestamp(data.get("observedAt" if provider=="codex" else "observed_at"))
    if not observed:
        raise ValueError("missing observation time")
    buckets, credits = {}, {}
    def add(pool, window, duration, used, reset, label):
        if not nonempty(pool) or not nonempty(window):
            raise ValueError("invalid bucket")
        key=(pool,window)
        row={"pool":pool,"window":window,"window_minutes":duration,"metric":"percent",
             "used":used,"remaining":None if used is None else round(100-used,6),
             "reset_at":timestamp(reset),"label":label}
        if key in buckets and buckets[key]!=row:
            raise ValueError("conflicting shared bucket")
        buckets[key]=row
    if provider=="codex":
        by_id=data.get("rateLimitsByLimitId") or {}
        if not isinstance(by_id,dict): raise ValueError("invalid buckets")
        sources=list(by_id.items())
        primary=data.get("rateLimits")
        if isinstance(primary,dict):
            pid=primary.get("limitId") or "codex"
            if not any((isinstance(x,dict) and (x.get("limitId") or k)==pid) for k,x in sources):
                sources.append((pid,primary))
        for key, group in sources:
            if not isinstance(group,dict): continue
            pool=group.get("limitId") or key
            for w in ("primary","secondary"):
                item=group.get(w)
                if isinstance(item,dict):
                    add(pool,w,minutes(item.get("windowDurationMins")),pct(item.get("usedPercent")),item.get("resetsAt"),group.get("limitName") or pool)
            c=group.get("credits")
            if isinstance(c,dict):
                credits[pool]={k:c.get(k) for k in ("hasCredits","unlimited","balance") if type(c.get(k)) in (bool,int,str,type(None)) or (type(c.get(k)) is float and math.isfinite(c[k]))}
    elif provider=="antigravity-cli":
        for group in data["groups"]:
            for item in group["buckets"]:
                remaining=pct(item.get("remaining_percent"))
                w=item.get("window")
                add(item["id"],w,{"weekly":10080,"5h":300}.get(w),None if remaining is None else round(100-remaining,6),item.get("reset_at"),group["name"])
    else:
        raise ValueError("unsupported provider")
    if not buckets:
        raise ValueError("no quota buckets")
    return {"provider":provider,"observed_at":observed,"buckets":list(buckets.values()),"credits":credits}

def probe(provider):
    script=PROBES.get(provider)
    if not script: raise ValueError("unsupported provider")
    try:
        p=subprocess.run([sys.executable,"-B","-m","tools."+Path(script).stem],cwd=Path(__file__).resolve().parents[1],
                         stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=50)
        if p.returncode: raise RuntimeError("probe exit")
        return json.loads(p.stdout)
    except (OSError,subprocess.TimeoutExpired,ValueError) as exc:
        raise RuntimeError("probe unavailable") from exc

def default_db():
    base=os.environ.get("LOCALAPPDATA") if os.name=="nt" else os.environ.get("XDG_DATA_HOME")
    root=Path(base) if base else Path.home()/(".local/share" if os.name!="nt" else "AppData/Local")
    return root/"YongLink"/"usage.sqlite3"

class UsageManager:
    def __init__(self,path=None,collector=probe,*,account_collector=None):
        self.path=Path(path) if path is not None else default_db()
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.collector=collector
        if account_collector is not None and not callable(account_collector):
            raise TypeError("trusted account collector required")
        self.account_collector=account_collector
        def ready(c):
            version=c.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0,1):raise ValueError("unsupported database version")
            tables={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "usage_context_schema" not in tables:return False
            marker=c.execute("SELECT version FROM usage_context_schema").fetchall()
            if version!=1 or [r[0] for r in marker]!=[1] or not {"snapshots","refresh_attempts","tasks"}<=tables or not {"origin",*CONTEXT_FIELDS}<={r[1] for r in c.execute("PRAGMA table_info(tasks)")}:
                raise ValueError("unsupported usage context schema")
            return True
        with self.db() as c:
            c.execute("BEGIN")
            if ready(c):return
        # Wait outside every SQLite transaction. This is a one-time startup
        # migration gate, not a longer busy timeout for ordinary execution.
        with schema_migration_lease(self.path),self.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if ready(c):return
            version=c.execute("PRAGMA user_version").fetchone()[0]
            columns={r[1] for r in c.execute("PRAGMA table_info(tasks)")}
            if version==1 and columns and "origin" not in columns:
                backup_before_migration(self.path,".t023-",1)
            schema="""
            CREATE TABLE IF NOT EXISTS snapshots(
              id INTEGER PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
              observed_at TEXT NOT NULL, payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS snapshot_lookup ON snapshots(provider,account,id);
            CREATE TABLE IF NOT EXISTS refresh_attempts(
              id INTEGER PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
              attempted_at TEXT NOT NULL, status TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS tasks(
              id TEXT PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL, model TEXT,
              started_at TEXT NOT NULL, ended_at TEXT, status TEXT NOT NULL,
              before_id INTEGER REFERENCES snapshots(id), after_id INTEGER REFERENCES snapshots(id),
              usage TEXT, report TEXT);
            """
            for statement in schema.split(";"):
                if statement.strip():c.execute(statement)
            columns={r[1] for r in c.execute("PRAGMA table_info(tasks)")}
            if "origin" not in columns:
                c.execute("ALTER TABLE tasks ADD COLUMN origin TEXT NOT NULL DEFAULT 'unknown'")
                for key in CONTEXT_FIELDS:c.execute("ALTER TABLE tasks ADD COLUMN "+key+" TEXT")
            elif not set(CONTEXT_FIELDS)<=columns:raise ValueError("incomplete usage context schema")
            c.execute("CREATE TABLE IF NOT EXISTS usage_context_schema(version INTEGER PRIMARY KEY CHECK(version=1))")
            c.execute("INSERT OR IGNORE INTO usage_context_schema VALUES(1)")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS usage_execution_identity ON tasks(execution_id) WHERE execution_id IS NOT NULL")
            c.execute("CREATE UNIQUE INDEX IF NOT EXISTS usage_attempt_identity ON tasks(attempt_id) WHERE attempt_id IS NOT NULL")
            c.execute("PRAGMA user_version=1")
    @contextmanager
    def db(self):
        with measured("usage.connect"):
            c=sqlite3.connect(self.path,timeout=5)
        c.row_factory=sqlite3.Row
        try:
            c.execute("PRAGMA foreign_keys=ON")
            if not collecting():
                with c: yield c
            else:
                # Explicit commit only in diagnostic mode; same transaction and
                # synchronous policy. Context exit measured independently.
                c.__enter__()
                try:
                    with measured("usage.body_including_implicit_begin"):
                        yield c
                    if c.in_transaction:
                        with measured("usage.commit"):
                            c.commit()
                except BaseException:
                    with measured("usage.context_exit_rollback"):
                        c.__exit__(*sys.exc_info())
                    raise
                else:
                    with measured("usage.context_exit_after_commit"):
                        c.__exit__(None,None,None)
        finally:
            with measured("usage.close"):
                c.close()
    def _validate(self,provider,account):
        if provider not in PROBES or not nonempty(account):
            raise ValueError("unknown provider or missing local account slot")
    @staticmethod
    def _snapshot(row,account):
        return None if row is None else dict(json.loads(row["payload"]),snapshot_id=row["id"],account=account)
    def latest(self,provider,account):
        self._validate(provider,account)
        with self.db() as c:
            row=c.execute("SELECT id,payload FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",(provider,account)).fetchone()
        return self._snapshot(row,account)
    def _cached_state(self,provider,account):
        # One statement/connection: snapshot and attempt status are read consistently.
        with self.db() as c:
            row=c.execute("""SELECT id,payload,
                (SELECT status FROM refresh_attempts WHERE provider=? AND account=?
                 ORDER BY id DESC LIMIT 1) AS last_status
                FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1""",
                (provider,account,provider,account)).fetchone()
        return self._snapshot(row,account),row["last_status"] if row is not None else None
    def scheduler_observation(self,provider,account):
        """Read only existing observation; never refresh or infer capacity."""
        if provider not in PROBES:
            return {"status":"unavailable","snapshot":None}
        self._validate(provider,account)
        snapshot,status=self._cached_state(provider,account)
        return {"status":"cached" if snapshot and status=="ok" else "stale" if snapshot else "unavailable","snapshot":snapshot}

    def refresh(self,provider,account,*,force=False,max_age=60):
        self._validate(provider,account)
        if type(max_age) not in (int,float) or not math.isfinite(max_age) or max_age<0: raise ValueError("invalid cache age")
        scoped = self.account_collector is not None
        if force or max_age==0 or scoped:
            # Zero TTL cannot reuse a snapshot; skip the attempt-status query.
            old=self.latest(provider,account)
        else:
            old,last_status=self._cached_state(provider,account)
            if old:
                age=(dt.datetime.now(UTC)-dt.datetime.fromisoformat(old["observed_at"])).total_seconds()
                if 0<=age<max_age and last_status=="ok":
                    return {"status":"cached","snapshot":old}
        try:
            if scoped:
                # Explicit account-bound observation only. The trusted port
                # may consume an already approved observation, never infer or
                # start an implicit provider probe. No fallback to legacy.
                raw=self.account_collector(provider,account)
                if (not isinstance(raw,dict) or raw.get("provider")!=provider
                        or raw.get("account")!=account
                        or raw.get("identity_verified") is not True
                        or not isinstance(raw.get("observation_id"),str)
                        or not _CONTEXT_ID.fullmatch(raw["observation_id"])
                        or not isinstance(raw.get("profile_id"),str)
                        or not re.fullmatch(r"[0-9a-f]{64}",raw["profile_id"])
                        or not isinstance(raw.get("quota_source"),str)
                        or not _CONTEXT_ID.fullmatch(raw["quota_source"])):
                    raise PermissionError("exact account observation unavailable")
                data=normalize(provider,raw)
                age=(dt.datetime.now(UTC)-dt.datetime.fromisoformat(data["observed_at"])).total_seconds()
                if not 0<=age<120:
                    raise ValueError("account observation expired")
                data.update(observation_id=raw["observation_id"],profile_id=raw["profile_id"],
                            quota_source=raw["quota_source"],identity_verified=True)
            else:
                data=normalize(provider,self.collector(provider))
        except (RuntimeError,OSError,ValueError,KeyError,TypeError,AttributeError):
            with self.db() as c:
                c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)",(provider,account,now(),"error"))
            return {"status":"stale" if old else "unavailable","snapshot":old}
        with self.db() as c:
            if scoped:
                # Compare under the writer transaction. A cached observation
                # cannot become a second fresh before/after measurement, even
                # across processes/restart. Keep historic observation time.
                c.execute("BEGIN IMMEDIATE")
                prior=c.execute("SELECT id,payload FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",(provider,account)).fetchone()
                previous=self._snapshot(prior,account)
                if previous and (previous.get("observation_id")==data["observation_id"]
                        or dt.datetime.fromisoformat(previous["observed_at"])>=dt.datetime.fromisoformat(data["observed_at"])):
                    c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)",(provider,account,now(),"error"))
                    return {"status":"stale","snapshot":previous}
            cur=c.execute("INSERT INTO snapshots(provider,account,observed_at,payload) VALUES(?,?,?,?)",(provider,account,data["observed_at"],json.dumps(data,allow_nan=False)))
            sid=cur.lastrowid
            c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)",(provider,account,now(),"ok"))
        return {"status":"fresh","snapshot":dict(data,snapshot_id=sid,account=account)}
    def history(self,provider,account,limit=100,*,before_id=None):
        self._validate(provider,account)
        if type(limit) is not int or not 1<=limit<=1000: raise ValueError("invalid history limit")
        if before_id is not None and (type(before_id) is not int or not 1<=before_id<=2**63-1):
            raise ValueError("invalid history cursor")
        query="SELECT id,payload FROM snapshots WHERE provider=? AND account=?"
        args=[provider,account]
        if before_id is not None:
            query+=" AND id<?"
            args.append(before_id)
        with self.db() as c:
            rows=c.execute(query+" ORDER BY id DESC LIMIT ?",(*args,limit)).fetchall()
        return [self._snapshot(r,account) for r in rows]
    def recent_tasks(self,accounts,limit=100):
        """Read bounded task reports in one transaction; explicit provider/account slots only."""
        if not isinstance(accounts,dict) or any(p not in (*PROBES,"chatgpt","gemini-cli","claude-code") or not nonempty(a) for p,a in accounts.items()):
            raise ValueError("invalid task accounts")
        if type(limit) is not int or not 1<=limit<=100: raise ValueError("invalid task history limit")
        if not accounts: return []
        where=" OR ".join("(provider=? AND account=?)" for _ in accounts)
        args=[v for pair in accounts.items() for v in pair]
        with self.db() as c:
            rows=c.execute("SELECT * FROM tasks WHERE "+where+" ORDER BY started_at DESC LIMIT ?",(*args,limit)).fetchall()
        return [self._task_report(row) for row in rows]
    def begin_task(self,provider,account,model=None,*,context=None,defer_refresh=False,create_execution=False,bind_execution_id=None):
        return self._begin_task(provider,account,model,context=context,defer_refresh=defer_refresh,create_execution=create_execution,bind_execution_id=bind_execution_id)

    def begin_adapter_task(self,provider,account,model,*,context):
        """Internal A03 path; no quota probe or second provider usage write."""
        if provider=="chatgpt":
            if not isinstance(account,str) or not re.fullmatch(r"siwc-[0-9a-f]{64}",account):
                raise ValueError("invalid ChatGPT account identity")
        else:self._validate(provider,account)
        if not nonempty(model) or usage_context(context)["origin"]!="collaboration":
            raise ValueError("adapter task identity")
        return self._begin_task(provider,account,model,context=context,defer_refresh=True,create_execution=True,adapter=True)

    def _begin_task(self,provider,account,model=None,*,context=None,defer_refresh=False,create_execution=False,adapter=False,bind_execution_id=None):
        if not adapter:self._validate(provider,account)
        if model is not None and not nonempty(model): raise ValueError("invalid model")
        ctx=usage_context(context)
        sid=None
        if not defer_refresh:
            r=self.refresh(provider,account,force=True)
            sid=r["snapshot"]["snapshot_id"] if r["status"]=="fresh" else None
        task_id=str(uuid.uuid4())
        with self.db() as c:
            if create_execution:
                if ctx["origin"]!="collaboration" or not defer_refresh:raise ValueError("linked execution creation")
                c.execute("INSERT INTO execution_jobs(id,provider,account,model,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(ctx["execution_id"],provider,account,model,"queued",now(),now()))
            keys=("origin",*CONTEXT_FIELDS)
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,status,before_id,"+",".join(keys)+") VALUES("+",".join("?" for _ in range(7+len(keys)))+")",(task_id,provider,account,model,now(),"running",sid,*(ctx[k] for k in keys)))
            if ctx["origin"]=="collaboration" and bind_execution_id is not None:
                raise ValueError("duplicate execution binding")
            if ctx["origin"]=="collaboration" or bind_execution_id is not None:
                execution_id=ctx["execution_id"] if ctx["origin"]=="collaboration" else bind_execution_id
                if not isinstance(execution_id,str) or not _CONTEXT_ID.fullmatch(execution_id):
                    raise ValueError("execution identity")
                cur=c.execute("UPDATE execution_jobs SET usage_id=? WHERE id=? AND provider=? AND account=? AND model IS ? AND status='queued' AND usage_id IS NULL",(task_id,execution_id,provider,account,model))
                if cur.rowcount!=1:raise RuntimeError("execution/usage binding changed")
        return task_id
    def prepare_task(self,task_id):
        t=self.get_task(task_id)
        if t["status"]!="running":raise RuntimeError("task not running")
        r=self.refresh(t["provider"],t["account"],force=True)
        sid=r["snapshot"]["snapshot_id"] if r["status"]=="fresh" else None
        with self.db() as c:
            if sid is None:
                # Failed refresh recorded its own attempt. NULL -> NULL is
                # redundant; still validate that the task has not changed.
                if not c.execute("SELECT 1 FROM tasks WHERE id=? AND status='running' AND before_id IS NULL",(task_id,)).fetchone():
                    raise RuntimeError("task preflight changed")
            else:
                cur=c.execute("UPDATE tasks SET before_id=? WHERE id=? AND status='running' AND before_id IS NULL",(sid,task_id))
                if cur.rowcount!=1:raise RuntimeError("task preflight changed")
        return sid
    def record_chatgpt(self,account,model,started_at,status,tokens,*,context=None):
        """Record only official Responses fields; never invent subscription snapshots."""
        import re
        if not isinstance(account,str) or not re.fullmatch(r"siwc-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid ChatGPT record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid ChatGPT result")
        ctx=usage_context(context)
        if ctx["origin"]=="collaboration":raise PermissionError("provider collaboration accounting unsupported")
        task_id=str(uuid.uuid4())
        usage={"source":"official_siwc_responses","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"oauth_verified_registration_slot","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report,origin) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (task_id,"chatgpt",account,model,started,now(),status,json.dumps(usage),json.dumps(report),ctx["origin"]))
        return self.get_task(task_id)
    def record_gemini(self,account,model,started_at,status,tokens,*,context=None):
        import re
        if not isinstance(account,str) or not re.fullmatch(r"gemini-key-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid Gemini record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid Gemini result")
        ctx=usage_context(context)
        if ctx["origin"]=="collaboration":raise PermissionError("provider collaboration accounting unsupported")
        task_id=str(uuid.uuid4())
        usage={"source":"official_gemini_cli_stream","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"api_key_slot_not_billing_identity","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report,origin) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (task_id,"gemini-cli",account,model,started,now(),status,json.dumps(usage),json.dumps(report),ctx["origin"]))
        return self.get_task(task_id)
    def record_claude(self,account,model,started_at,status,tokens,*,context=None):
        import re
        if not isinstance(account,str) or not re.fullmatch(r"claude-key-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid Claude record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid Claude result")
        ctx=usage_context(context)
        if ctx["origin"]=="collaboration":raise PermissionError("provider collaboration accounting unsupported")
        task_id=str(uuid.uuid4())
        usage={"source":"official_claude_cli_stream","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        usage["cache_creation_input_tokens"]=token(tokens.get("cache_creation_input_tokens"))
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"api_key_slot_not_billing_identity","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report,origin) VALUES(?,?,?,?,?,?,?,?,?,?)",
                      (task_id,"claude-code",account,model,started,now(),status,json.dumps(usage),json.dumps(report),ctx["origin"]))
        return self.get_task(task_id)
    def get_task(self,task_id):
        with self.db() as c:
            r=c.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone()
        if not r: raise KeyError("unknown task")
        return self._task_report(r)
    @staticmethod
    def _task_report(r):
        out=dict(r)
        out.setdefault("origin","unknown")
        for key in CONTEXT_FIELDS:out.setdefault(key,None)
        for key in ("usage","report"):
            if out[key] is not None: out[key]=json.loads(out[key])
        return out
    def finish_task(self,task_id,usage=None,status="completed",*,refresh=True,execution=None,adapter=False,adapter_evidence=None):
        t=self.get_task(task_id)
        if t["status"]!="running" or status not in ("completed","failed","cancelled"):
            raise ValueError("invalid task transition")
        usage=usage if usage is not None else {}
        if not isinstance(usage,dict): raise ValueError("invalid usage")
        if usage.get("provider",t["provider"])!=t["provider"]: raise ValueError("provider mismatch")
        if usage.get("model_id") is not None and t["model"] is not None and usage["model_id"]!=t["model"]: raise ValueError("model mismatch")
        model_ids=usage.get("model_ids")
        if model_ids is not None and t["model"] is not None and model_ids!=[t["model"]]: raise ValueError("model mismatch")
        raw=usage.get("tokens",{})
        if not isinstance(raw,dict): raise ValueError("invalid tokens")
        source=usage.get("source")
        if adapter:
            sources={"codex":"official_codex_events","antigravity-cli":"official_headless_json","chatgpt":"official_siwc_responses"}
            if refresh or execution is None or t["origin"]!="collaboration" or t["provider"] not in sources or source not in (None,sources[t["provider"]]):
                raise ValueError("invalid adapter accounting")
            fields={"registry_called","provider_invoked","terminal_verified","terminal_evidence_id",
                    "actual_model","registry_elapsed_ns","observed_requests","stage_generation",
                    "request_sha256","approval_sha256"}
            if not isinstance(adapter_evidence,dict) or set(adapter_evidence)!=fields:
                raise ValueError("adapter evidence shape")
            ev=dict(adapter_evidence)
            if (type(ev["registry_called"]) is not bool or
                any(v is not None and type(v) is not bool for v in (ev["provider_invoked"],ev["terminal_verified"])) or
                type(ev["registry_elapsed_ns"]) is not int or ev["registry_elapsed_ns"]<0 or
                ev["observed_requests"] is not None or type(ev["stage_generation"]) is not int or
                not 0<=ev["stage_generation"]<=3 or ev["actual_model"] not in (None,t["model"]) or
                any(not isinstance(ev[k],str) or not re.fullmatch(r"[0-9a-f]{64}",ev[k]) for k in ("request_sha256","approval_sha256")) or
                (ev["terminal_evidence_id"] is not None and
                 (not isinstance(ev["terminal_evidence_id"],str) or not _CONTEXT_ID.fullmatch(ev["terminal_evidence_id"]))) or
                (not ev["registry_called"] and (ev["provider_invoked"] is not False or ev["terminal_verified"] is not None or ev["registry_elapsed_ns"]!=0))):
                raise ValueError("adapter evidence identity")
            if status=="completed" and (ev["provider_invoked"] is not True or ev["terminal_verified"] is not True or ev["actual_model"]!=t["model"]):
                raise ValueError("completed adapter evidence missing")
        elif adapter_evidence is not None:raise ValueError("unexpected adapter evidence")
        elif source not in (None,"official_headless_json","official_codex_events","local_transcript_import"):
            raise ValueError("invalid usage source")
        cleaned={"source":source,"tokens":{k:token(raw.get(k)) for k in TOKEN_FIELDS}}
        r=self.refresh(t["provider"],t["account"],force=True) if refresh else {}
        after=r["snapshot"] if r.get("status")=="fresh" else None
        with self.db() as c:
            row=c.execute("SELECT payload FROM snapshots WHERE id=?",(t["before_id"],)).fetchone()
            before=json.loads(row[0]) if row else None
            deltas=compare(before,after,t["account"])
            report={"quota_deltas":deltas,"attribution":"official_adapter_fields_only" if adapter else "observed_account_delta_only",
                    "account_identity":"adapter_bound_slot_not_independent_identity_proof" if adapter else "local_slot_not_verified",
                    "before_available":before is not None,"after_available":after is not None}
            if adapter:report["adapter_evidence"]=ev
            cur=c.execute("UPDATE tasks SET ended_at=?,status=?,after_id=?,usage=?,report=? WHERE id=? AND status='running'",(now(),status,after["snapshot_id"] if after else None,json.dumps(cleaned),json.dumps(report),task_id))
            if cur.rowcount!=1: raise ValueError("task already finished")
            if execution is not None:
                job_id,error=execution
                cur=c.execute("""UPDATE execution_jobs SET status=?,updated_at=?,error=?
                    WHERE id=? AND usage_id=? AND provider=? AND account=? AND model IS ?
                    AND status='finalizing'""",
                    (status,now(),error,job_id,task_id,t["provider"],t["account"],t["model"]))
                if cur.rowcount!=1:raise RuntimeError("execution terminal binding changed")
            # Read the exact row inside the transaction, not a second connection
            # after commit. A failed read rolls back both terminal records.
            result=self._task_report(c.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone())
        return result

def compare(before,after,account):
    if not before or not after or before["provider"]!=after["provider"]: return []
    old={(x["pool"],x["window"]):x for x in before["buckets"]}
    new={(x["pool"],x["window"]):x for x in after["buckets"]}
    result=[]
    for key in sorted(old.keys()|new.keys()):
        a,b=old.get(key),new.get(key)
        if a and b:
            meta={"provider":before["provider"],"account":account}
            same_period=(a["reset_at"] is not None and before["observed_at"]<=after["observed_at"]<a["reset_at"])
            delta=quota_delta(dict(a,**meta),dict(b,**meta)) if same_period else {"status":"incomparable","delta":None}
        else: delta={"status":"incomparable","delta":None}
        result.append(dict(delta,pool=key[0],window=key[1],before_remaining=a["remaining"] if a else None,after_remaining=b["remaining"] if b else None))
    return result

def seconds_to_reset(reset_at,at=None):
    stamp=timestamp(reset_at)
    if not stamp: return None
    return max(0,int((dt.datetime.fromisoformat(stamp)-(at or dt.datetime.now(UTC))).total_seconds()))

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",type=Path)
    p.add_argument("--account",default="local-default")
    p.add_argument("--force",action="store_true")
    p.add_argument("action",choices=("refresh","history"))
    p.add_argument("provider",choices=tuple(PROBES))
    a=p.parse_args()
    m=UsageManager(a.db)
    result=m.refresh(a.provider,a.account,force=a.force) if a.action=="refresh" else m.history(a.provider,a.account)
    print(json.dumps(result,ensure_ascii=False,indent=2))
    return 2 if isinstance(result,dict) and result["status"] in ("stale","unavailable") else 0

if __name__=="__main__":
    sys.exit(main())
