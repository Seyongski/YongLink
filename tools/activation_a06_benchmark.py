"""Phase B only: paired local SQLite/process timings; no real providers.

Run only under the three exclusive measurement locks assigned by LEAD.
No installation, production DB, timeout relaxation or durability changes.
APSW xSync is optional and is a *different* instrumented SQLite connection.
"""
import argparse
from collections import defaultdict
from contextlib import closing, ExitStack
from functools import wraps
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import threading
import time
from unittest.mock import patch
import uuid

from .activation_a06_diagnostics import capture_timings, measured
from .execution_manager import ExecutionManager, run_process
from .execution_queue import ExecutionQueue, run_one, request_digest
from .usage_manager import UsageManager, now


def snapshot(_):
    limit={"limitId":"codex","primary":{"usedPercent":10,"windowDurationMins":300,"resetsAt":4070000000},
           "secondary":{"usedPercent":20,"windowDurationMins":10080,"resetsAt":4070000000},
           "credits":{"hasCredits":False,"unlimited":False,"balance":"0"}}
    return {"status":"ok","observedAt":now(),"rateLimits":limit,"rateLimitsByLimitId":{"codex":limit}}


def local_runner(args,stdin,root,timeout,cancel,parser,emit):
    # Explicit fixture executable; never launch any provider or read credentials.
    code='print(\'{"type":"turn.completed","usage":{"input_tokens":1}}\',flush=True)'
    with measured("fixture.local_child_lifecycle"):
        return run_process([sys.executable,"-I","-c",code],None,root,timeout,cancel,parser,emit,
                           env={k:v for k,v in os.environ.items() if k.upper() in ("SYSTEMROOT","WINDIR","PATH","TEMP","TMP")})


def instrument_method(owner,name,phase):
    original=getattr(owner,name)
    @wraps(original)
    def wrapped(*args,**kwargs):
        with measured(phase):
            return original(*args,**kwargs)
    return patch.object(owner,name,wrapped)


def summary(rows):
    grouped=defaultdict(list)
    errors=defaultdict(int)
    for row in rows:
        if row["ok"]:grouped[row["phase"]].append(row["ns"]/1e6)
        else:errors[row["phase"]]+=1
    result={}
    for phase in sorted(set(grouped)|set(errors)):
        values=sorted(grouped[phase])
        def pct(p):return values[max(0,math.ceil(p*len(values))-1)] if values else None
        result[phase]={"count":len(values),"failures":errors[phase],"p50_ms":pct(.5),
                       "p95_ms":pct(.95),"p99_ms":pct(.99),"max_ms":pct(1)}
    return result


def sqlite_pair(c,i,flush_file):
    # Actual SQLite phases for the same insert, with FULL synchronous unchanged.
    with measured("sqlite3.begin_immediate"):c.execute("BEGIN IMMEDIATE")
    try:
        with measured("sqlite3.insert"):c.execute("INSERT INTO probe VALUES(?)",(i,))
        with measured("sqlite3.commit"):c.commit()
    except BaseException:
        c.rollback();raise
    with measured("sqlite3.context_exit_after_explicit_commit"):
        c.__enter__();c.__exit__(None,None,None)
    # Separately observe the normal implicit context-commit path.
    c.__enter__()
    try:
        with measured("sqlite3.context_insert_including_begin"):
            c.execute("INSERT INTO context_probe VALUES(?)",(i,))
    except BaseException:
        c.__exit__(*sys.exc_info());raise
    with measured("sqlite3.context_exit_with_commit"):c.__exit__(None,None,None)
    # This is OS flush-stack latency, NOT SQLite xSync or physical disk alone.
    with flush_file.open("ab",buffering=0) as f:
        with measured("os.write_4k"):f.write(b"x"*4096)
        with measured("os.fsync_4k"):os.fsync(f.fileno())


def optional_xsync(root,samples,write):
    try:import apsw
    except ImportError:return {"available":False,"reason":"APSW not installed; no dependency installed"}
    base=apsw.vfs_names()[0]
    name="a06-"+uuid.uuid4().hex
    class TimedFile(apsw.VFSFile):
        def __init__(self,filename,flags):super().__init__(base,filename,flags)
        def xSync(self,flags):
            with measured("apsw.vfs_xSync"):return super().xSync(flags)
    class TimedVFS(apsw.VFS):
        def __init__(self):super().__init__(name,base)
        def xOpen(self,filename,flags):return TimedFile(filename,flags)
    vfs=None
    conn=None
    count=0
    try:
        vfs=TimedVFS()
        conn=apsw.Connection(str(root/"apsw.sqlite3"),vfs=name)
        conn.execute("PRAGMA journal_mode=DELETE")
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("CREATE TABLE probe(id INTEGER)")
        for i in range(samples):
            with capture_timings() as rows:
                try:
                    with measured("apsw.begin_immediate"):conn.execute("BEGIN IMMEDIATE")
                    with measured("apsw.insert"):conn.execute("INSERT INTO probe VALUES(?)",(i,))
                    with measured("apsw.commit"):conn.execute("COMMIT")
                    count+=1
                except Exception:
                    if not conn.get_autocommit():conn.execute("ROLLBACK")
                finally:write("apsw",i,rows)
        return {"available":True,"samples_completed":count,"sqlite_version":apsw.sqlitelibversion(),"vfs":base,
                "note":"Separate APSW SQLite build/VFS, not direct Python sqlite3 xSync"}
    except Exception as exc:return {"available":False,"reason":type(exc).__name__,"samples_completed":count}
    finally:
        if conn is not None:conn.close()
        if vfs is not None:vfs.unregister()


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--evidence",type=Path,required=True)
    p.add_argument("--samples",type=int,default=100)
    p.add_argument("--confirm-assigned-slot",action="store_true")
    p.add_argument("--apsw-xsync",action="store_true")
    p.add_argument("--label",choices=("base","candidate","unlabeled"),default="unlabeled")
    a=p.parse_args()
    if not a.confirm_assigned_slot or not 100<=a.samples<=1000:
        p.error("assigned exclusive slot and 100..1000 samples required")
    expected=Path("F:/YongLink-Worktrees/activation-t023/evidence/A06").resolve()
    if a.evidence.resolve()!=expected:p.error("only A06 evidence directory")
    for lock in (Path("F:/YongLink-Benchmarks/T016/.measurement-lock"),Path("F:/YongLink-Benchmarks/T016/MEASUREMENT.lock"),Path("F:/YongLink-Worktrees/activation-t023/TEST_SLOT")):
        if not lock.is_dir():p.error("exclusive lock missing; LEAD must verify ownership separately")
    root=expected/("paired-"+a.label+"-"+uuid.uuid4().hex)
    root.mkdir(parents=True,exist_ok=False)
    (root/"execution-queue").mkdir()
    q=ExecutionQueue(root/"execution-queue"/"execution-queue.sqlite3")
    usage=UsageManager(root/"usage.sqlite3",snapshot)
    manager=ExecutionManager(usage,local_runner,lambda *a:None)
    req=dict(provider="codex",account="synthetic",model="fixture",prompt="fixture",workspace=str(root),timeout=30)
    sha=request_digest(req)
    raw=[]
    failures=[]
    attempted=0
    with (root/"raw.jsonl").open("x",encoding="utf-8") as log:
        def write(kind,i,rows):
            for item in rows:
                row=dict(item,sample=i,kind=kind);raw.append(row);log.write(json.dumps(row)+"\n")
            log.flush()
        with closing(sqlite3.connect(root/"paired.sqlite3",timeout=5)) as c:
            c.execute("PRAGMA journal_mode=DELETE");c.execute("PRAGMA synchronous=FULL")
            c.execute("CREATE TABLE probe(id INTEGER)");c.execute("CREATE TABLE context_probe(id INTEGER)");c.commit()
            with ExitStack() as stack:
                stack.enter_context(patch("tools.execution_manager.resolve_codex",return_value="fixture.exe"))
                for owner,name,phase in ((ExecutionQueue,"claim","queue.claim_total"),
                    (ExecutionQueue,"checkpoint","queue.checkpoint_total"),(ExecutionQueue,"finish","queue.finish_total"),
                    (UsageManager,"begin_task","usage.begin_task_total"),(UsageManager,"refresh","usage.refresh_total"),
                    (UsageManager,"finish_task","usage.finish_task_total")):
                    stack.enter_context(instrument_method(owner,name,phase))
                for i in range(a.samples):
                    attempted+=1
                    with capture_timings() as rows:
                        try:
                            sqlite_pair(c,i,root/"flush-proxy.bin")
                            job="sample-"+str(i)
                            with measured("fixture.queue_enqueue"):
                                q.enqueue(job,sha,approved=True,job_id=job)
                            with measured("fixture.dispatch_total"):
                                result=run_one(q,job,req,manager,approved=True,cancel=threading.Event())
                                if result["state"]!="completed":raise RuntimeError("fixture dispatch not completed")
                        except Exception as exc:
                            failures.append({"sample":i,"error":type(exc).__name__})
                            # Do not reuse an uncertain process/accounting state.
                            break
                        finally:write("paired",i,rows)
        xsync=optional_xsync(root,a.samples,write) if a.apsw_xsync and not failures else {"available":False,"reason":"not requested or fixture blocked"}
    report={"label":a.label,"root":str(root),"requested":a.samples,"attempted":attempted,"completed":attempted-len(failures),
            "failures":failures,"sqlite_version":sqlite3.sqlite_version,"xsync":xsync,
            "timings":summary(raw),"notes":["isolated F: local synthetic child","main-thread spans only",
            "OS fsync proxy includes filesystem/storage stack; not physical disk-only",
            "usage.body includes implicit BEGIN; explicit sqlite3 probe isolates BEGIN",
            "APSW xSync is separate build; compare with ETW for actual sqlite3 I/O attribution"]}
    (root/"summary.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
    return int(bool(failures) or attempted!=a.samples or (a.apsw_xsync and xsync.get("samples_completed",0)!=a.samples))

if __name__=="__main__":sys.exit(main())
