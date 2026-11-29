"""YongLink shared usage backend; standard library only, no inference on refresh."""
import argparse
from contextlib import contextmanager
import datetime as dt
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import uuid

try:
    from .usage_delta import quota_delta
except ImportError:
    from usage_delta import quota_delta

TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")
PROBES = {"codex":"codex_quota_probe.py", "antigravity-cli":"antigravity_quota_probe.py"}
UTC = dt.timezone.utc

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
    def __init__(self,path=None,collector=probe):
        self.path=Path(path) if path is not None else default_db()
        self.path.parent.mkdir(parents=True,exist_ok=True)
        self.collector=collector
        with self.db() as c:
            version=c.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0,1): raise ValueError("unsupported database version")
            c.executescript("""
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
            PRAGMA user_version=1;
            """)
    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path,timeout=5)
        c.row_factory=sqlite3.Row
        c.execute("PRAGMA foreign_keys=ON")
        try:
            with c: yield c
        finally:
            c.close()
    def _validate(self,provider,account):
        if provider not in PROBES or not nonempty(account):
            raise ValueError("unknown provider or missing local account slot")
    def latest(self,provider,account):
        self._validate(provider,account)
        with self.db() as c:
            row=c.execute("SELECT * FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",(provider,account)).fetchone()
        return None if row is None else dict(json.loads(row["payload"]),snapshot_id=row["id"],account=account)
    def refresh(self,provider,account,*,force=False,max_age=60):
        self._validate(provider,account)
        if type(max_age) not in (int,float) or not math.isfinite(max_age) or max_age<0: raise ValueError("invalid cache age")
        old=self.latest(provider,account)
        if old and not force:
            age=(dt.datetime.now(UTC)-dt.datetime.fromisoformat(old["observed_at"])).total_seconds()
            with self.db() as c:
                last=c.execute("SELECT status FROM refresh_attempts WHERE provider=? AND account=? ORDER BY id DESC LIMIT 1",(provider,account)).fetchone()
            if 0<=age<max_age and last and last["status"]=="ok":
                return {"status":"cached","snapshot":old}
        try:
            data=normalize(provider,self.collector(provider))
        except (RuntimeError,OSError,ValueError,KeyError,TypeError,AttributeError):
            with self.db() as c:
                c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)",(provider,account,now(),"error"))
            return {"status":"stale" if old else "unavailable","snapshot":old}
        with self.db() as c:
            cur=c.execute("INSERT INTO snapshots(provider,account,observed_at,payload) VALUES(?,?,?,?)",(provider,account,data["observed_at"],json.dumps(data,allow_nan=False)))
            sid=cur.lastrowid
            c.execute("INSERT INTO refresh_attempts(provider,account,attempted_at,status) VALUES(?,?,?,?)",(provider,account,now(),"ok"))
        return {"status":"fresh","snapshot":dict(data,snapshot_id=sid,account=account)}
    def history(self,provider,account,limit=100):
        self._validate(provider,account)
        if type(limit) is not int or not 1<=limit<=1000: raise ValueError("invalid history limit")
        with self.db() as c:
            rows=c.execute("SELECT * FROM snapshots WHERE provider=? AND account=? ORDER BY id DESC LIMIT ?",(provider,account,limit)).fetchall()
        return [dict(json.loads(r["payload"]),snapshot_id=r["id"],account=account) for r in rows]
    def begin_task(self,provider,account,model=None):
        self._validate(provider,account)
        if model is not None and not nonempty(model): raise ValueError("invalid model")
        r=self.refresh(provider,account,force=True)
        sid=r["snapshot"]["snapshot_id"] if r["status"]=="fresh" else None
        task_id=str(uuid.uuid4())
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,status,before_id) VALUES(?,?,?,?,?,?,?)",(task_id,provider,account,model,now(),"running",sid))
        return task_id
    def record_chatgpt(self,account,model,started_at,status,tokens):
        """Record only official Responses fields; never invent subscription snapshots."""
        import re
        if not isinstance(account,str) or not re.fullmatch(r"siwc-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid ChatGPT record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid ChatGPT result")
        task_id=str(uuid.uuid4())
        usage={"source":"official_siwc_responses","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"oauth_verified_registration_slot","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?,?)",
                      (task_id,"chatgpt",account,model,started,now(),status,json.dumps(usage),json.dumps(report)))
        return self.get_task(task_id)
    def record_gemini(self,account,model,started_at,status,tokens):
        import re
        if not isinstance(account,str) or not re.fullmatch(r"gemini-key-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid Gemini record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid Gemini result")
        task_id=str(uuid.uuid4())
        usage={"source":"official_gemini_cli_stream","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"api_key_slot_not_billing_identity","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?,?)",
                      (task_id,"gemini-cli",account,model,started,now(),status,json.dumps(usage),json.dumps(report)))
        return self.get_task(task_id)
    def record_claude(self,account,model,started_at,status,tokens):
        import re
        if not isinstance(account,str) or not re.fullmatch(r"claude-key-[0-9a-f]{64}",account) or not nonempty(model) or len(model)>200:
            raise ValueError("invalid Claude record identity")
        started=timestamp(started_at)
        if not started or status not in ("completed","failed","cancelled") or not isinstance(tokens,dict):
            raise ValueError("invalid Claude result")
        task_id=str(uuid.uuid4())
        usage={"source":"official_claude_cli_stream","tokens":{k:token(tokens.get(k)) for k in TOKEN_FIELDS}}
        usage["cache_creation_input_tokens"]=token(tokens.get("cache_creation_input_tokens"))
        report={"quota_deltas":[],"attribution":"official_response_usage_only","account_identity":"api_key_slot_not_billing_identity","before_available":False,"after_available":False}
        with self.db() as c:
            c.execute("INSERT INTO tasks(id,provider,account,model,started_at,ended_at,status,usage,report) VALUES(?,?,?,?,?,?,?,?,?)",
                      (task_id,"claude-code",account,model,started,now(),status,json.dumps(usage),json.dumps(report)))
        return self.get_task(task_id)
    def get_task(self,task_id):
        with self.db() as c:
            r=c.execute("SELECT * FROM tasks WHERE id=?",(task_id,)).fetchone()
        if not r: raise KeyError("unknown task")
        out=dict(r)
        for key in ("usage","report"):
            if out[key] is not None: out[key]=json.loads(out[key])
        return out
    def finish_task(self,task_id,usage=None,status="completed"):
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
        if source not in (None,"official_headless_json","official_codex_events","local_transcript_import"):
            raise ValueError("invalid usage source")
        cleaned={"source":source,"tokens":{k:token(raw.get(k)) for k in TOKEN_FIELDS}}
        r=self.refresh(t["provider"],t["account"],force=True)
        after=r["snapshot"] if r["status"]=="fresh" else None
        with self.db() as c:
            row=c.execute("SELECT payload FROM snapshots WHERE id=?",(t["before_id"],)).fetchone()
            before=json.loads(row[0]) if row else None
            deltas=compare(before,after,t["account"])
            report={"quota_deltas":deltas,"attribution":"observed_account_delta_only",
                    "account_identity":"local_slot_not_verified","before_available":before is not None,"after_available":after is not None}
            cur=c.execute("UPDATE tasks SET ended_at=?,status=?,after_id=?,usage=?,report=? WHERE id=? AND status='running'",(now(),status,after["snapshot_id"] if after else None,json.dumps(cleaned),json.dumps(report),task_id))
            if cur.rowcount!=1: raise ValueError("task already finished")
        return self.get_task(task_id)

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
