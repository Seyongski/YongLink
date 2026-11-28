"""T007: bounded, explicitly approved CLI execution with durable usage reports.
No shell interpolation, automatic retry, paid fallback or unsafe bypass flags.
"""
import argparse
import json
import os
from pathlib import Path
import queue
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import threading
import time
import uuid

from .provider_paths import resolve_agy, resolve_codex
from .process_guard import WindowsJob, worker_lease
from .usage_manager import UsageManager, TOKEN_FIELDS, token, now

MODEL_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}\Z")
ACTIVE = ("queued","running","finalizing")

class EventParser:
    def __init__(self, provider, model):
        self.provider, self.model = provider, model
        self.final = None
        self.failed = False
        self.text = ""
    def feed(self, event):
        if not isinstance(event,dict): return None
        if self.provider=="codex":
            kind=event.get("type")
            if kind=="turn.completed":
                raw=event.get("usage")
                if isinstance(raw,dict):
                    self.final={"source":"official_codex_events","provider":self.provider,"model_id":self.model,
                                "tokens":{k:token(raw.get("cached_input_tokens" if k=="cache_read_tokens" else "reasoning_output_tokens" if k=="thinking_tokens" else k)) for k in TOKEN_FIELDS}}
                    if self.final["tokens"]["thinking_tokens"] is None:
                        self.final["tokens"]["thinking_tokens"]=token(raw.get("reasoning_tokens"))
                else: self.final={"source":"official_codex_events","provider":self.provider,"model_id":self.model,"tokens":{}}
                return {"type":"usage"}
            if kind=="turn.failed": self.failed=True; return {"type":"provider_error"}
            if kind=="item.completed":
                item=event.get("item")
                if isinstance(item,dict) and item.get("type")=="agent_message" and isinstance(item.get("text"),str):
                    self.text=item["text"][-65536:]
                    return {"type":"message","text":self.text}
            if kind in ("thread.started","turn.started","item.started","item.updated"):
                return {"type":"progress","phase":kind}
        else:
            kind=event.get("event")
            if kind=="result":
                result=event.get("result")
                if not isinstance(result,dict) or result.get("status")!="SUCCESS" or result.get("command"):
                    self.failed=True; return {"type":"provider_error"}
                raw=result.get("usage")
                self.final={"source":"official_headless_json","provider":self.provider,"model_id":self.model,"tokens":{k:token(raw.get(k)) for k in TOKEN_FIELDS} if isinstance(raw,dict) else {}}
                if isinstance(result.get("response"),str): self.text=result["response"][-65536:]
                return {"type":"message","text":self.text}
            if kind in ("text_delta","step_update","conversation_started","init"):
                # Only user-facing text, never reasoning/tool payloads.
                if kind=="text_delta" and isinstance(event.get("text"),str):
                    return {"type":"text_delta","text":event["text"][-65536:]}
                return {"type":"progress","phase":kind}
        return None

def build_command(provider, model, prompt, workspace, timeout, codex=None, agy=None):
    if provider not in ("codex","antigravity-cli"): raise ValueError("unsupported execution provider")
    if model is not None and (not isinstance(model,str) or not MODEL_ID.fullmatch(model)): raise ValueError("invalid model id")
    if not isinstance(prompt,str) or not prompt.strip() or len(prompt)>8000 or "\x00" in prompt: raise ValueError("invalid prompt")
    root=Path(workspace).resolve(strict=True)
    if not root.is_dir(): raise ValueError("workspace is not a directory")
    if type(timeout) is not int or not 5<=timeout<=900: raise ValueError("timeout outside allowed range")
    if provider=="codex":
        exe=codex or resolve_codex()
        if not exe: raise FileNotFoundError("Codex CLI not found")
        args=[exe,"exec","--json","--sandbox","read-only","--skip-git-repo-check","--ignore-user-config","-c",'model_provider="openai"',"-C",str(root)]
        if model: args+=["-m",model]
        return args+["-"],prompt
    exe=agy or resolve_agy()
    if not exe: raise FileNotFoundError("Antigravity CLI not found")
    args=[exe,"--mode","plan","--sandbox","--disable-slash-commands","--print-timeout",str(timeout)+"s","--output-format","stream-json"]
    if model: args+=["--model",model]
    # CLI prompt argument is a single argv element; not evaluated by a shell.
    return args+["--print="+prompt],None

def subscription_env():
    env=os.environ.copy()
    for k in ("OPENAI_API_KEY","CODEX_API_KEY","GEMINI_API_KEY","GOOGLE_API_KEY","ANTHROPIC_API_KEY","OPENAI_BASE_URL","OPENAI_API_BASE"):
        env.pop(k,None)
    return env

def preflight(provider, args, workspace):
    if provider=="codex":
        result=subprocess.run([args[0],"login","status"],cwd=workspace,env=subscription_env(),stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=15)
        if result.returncode or "logged in using chatgpt" not in (result.stdout+" "+result.stderr).lower():
            raise RuntimeError("ChatGPT subscription login not verified")
    # Antigravity mode is the existing official CLI account. Its headless CLI
    # does not expose a verified auth-mode contract here; explicit approval is required.

def stop_process(p):
    if p.poll() is not None: return
    if os.name=="nt":
        try:
            subprocess.run(["taskkill.exe","/PID",str(p.pid),"/T","/F"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=5)
        except (OSError,subprocess.TimeoutExpired): pass
    else:
        try: os.killpg(p.pid,signal.SIGTERM)
        except (OSError,ProcessLookupError): pass
    if p.poll() is None:
        try: p.terminate(); p.wait(timeout=3)
        except subprocess.TimeoutExpired: p.kill()
        except OSError: pass
    try: p.wait(timeout=3)
    except subprocess.TimeoutExpired: pass

def run_process(args, prompt_input, workspace, timeout, cancel, parser, emit, *, env=None):
    if cancel.is_set():return "cancelled"
    q=queue.Queue(maxsize=64)
    finished=threading.Event()
    max_line=1024*1024
    overflow=object()
    kwargs={"creationflags":subprocess.CREATE_NEW_PROCESS_GROUP} if os.name=="nt" else {"start_new_session":True}
    p=subprocess.Popen(args,cwd=workspace,env=subscription_env() if env is None else env,stdin=subprocess.PIPE if prompt_input is not None else subprocess.DEVNULL,
                       stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="utf-8",errors="replace",**kwargs)
    try:job=WindowsJob(p)
    except Exception:
        stop_process(p)
        if p.stdout:p.stdout.close()
        if p.stdin:p.stdin.close()
        return "failed"
    def put(value):
        while not finished.is_set():
            try: q.put(value,timeout=.1); return
            except queue.Full: pass
    def reader():
        try:
            while not finished.is_set():
                line=p.stdout.readline(max_line+1)
                if not line:break
                if len(line)>max_line:
                    put(overflow);break
                put(line)
        finally:
            p.stdout.close()
            put(None)
    reader_thread=threading.Thread(target=reader,daemon=True)
    reader_thread.start()
    def writer():
        try: p.stdin.write(prompt_input); p.stdin.close()
        except (OSError,ValueError): pass
    if prompt_input is not None: threading.Thread(target=writer,daemon=True).start()
    deadline=time.monotonic()+timeout
    try:
        while True:
            if cancel.is_set(): return "cancelled"
            if time.monotonic()>=deadline: return "failed"
            try: line=q.get(timeout=.1)
            except queue.Empty: continue
            if line is None: break
            if line is overflow:return "failed"
            try: event=json.loads(line)
            except ValueError: continue
            update=parser.feed(event)
            if update: emit(update)
            if getattr(parser,"policy_violation",False):return "failed"
        while p.poll() is None:
            if cancel.is_set(): return "cancelled"
            if time.monotonic()>=deadline: return "failed"
            time.sleep(.05)
        if cancel.is_set(): return "cancelled"
        return "completed" if p.returncode==0 and parser.final is not None and not parser.failed else "failed"
    finally:
        finished.set()
        drained=job.terminate_and_wait()
        stop_process(p)
        # Never wait indefinitely for a descendant retaining the pipe handle.
        reader_thread.join(timeout=1)
        if not drained or p.poll() is None:raise RuntimeError("Process cleanup not confirmed")

class ExecutionManager:
    def __init__(self, usage=None, runner=run_process, auth_check=preflight):
        self.usage=usage or UsageManager()
        self.runner=runner
        self.auth_check=auth_check
        with self.usage.db() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS execution_jobs(
              id TEXT PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
              model TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL, usage_id TEXT, error TEXT);
            CREATE UNIQUE INDEX IF NOT EXISTS execution_single_active
              ON execution_jobs((1)) WHERE status IN ('queued','running','finalizing');
            """)
    def _update(self,job_id,status,usage_id=None,error=None):
        with self.usage.db() as c:
            c.execute("UPDATE execution_jobs SET status=?,updated_at=?,usage_id=COALESCE(?,usage_id),error=? WHERE id=?",(status,now(),usage_id,error,job_id))
    def get(self,job_id):
        with self.usage.db() as c:
            row=c.execute("SELECT * FROM execution_jobs WHERE id=?",(job_id,)).fetchone()
        if not row: raise KeyError("unknown execution")
        out=dict(row)
        out["usage_report"]=self.usage.get_task(out["usage_id"]) if out["usage_id"] else None
        return out
    def run(self,provider,account,model,prompt,workspace,*,approved=False,timeout=120,cancel=None,emit=None,job_id=None):
        if approved is not True:raise PermissionError("explicit execution approval required")
        with worker_lease(self.usage.path):
            return self._run(provider,account,model,prompt,workspace,approved=approved,timeout=timeout,cancel=cancel,emit=emit,job_id=job_id)
    def _run(self,provider,account,model,prompt,workspace,*,approved=False,timeout=120,cancel=None,emit=None,job_id=None):
        if approved is not True: raise PermissionError("explicit execution approval required")
        self.usage._validate(provider,account)
        args,stdin=build_command(provider,model,prompt,workspace,timeout)
        root=str(Path(workspace).resolve(strict=True))
        job_id=job_id or str(uuid.uuid4())
        if not isinstance(job_id,str) or not MODEL_ID.fullmatch(job_id): raise ValueError("invalid job id")
        cancel=cancel or threading.Event()
        emit=emit or (lambda event:None)
        # UI callback failures must not terminate accounting or trigger a retry.
        def notify(event):
            try: emit(dict(event,job_id=job_id))
            except Exception: pass
        with self.usage.db() as c:
            try: c.execute("INSERT INTO execution_jobs(id,provider,account,model,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(job_id,provider,account,model,"queued",now(),now()))
            except sqlite3.IntegrityError as exc: raise RuntimeError("active job or duplicate job ID") from exc
        usage_id=None
        parser=EventParser(provider,model)
        status="failed"
        error=None
        notify({"type":"status","status":"queued"})
        try:
            if cancel.is_set(): status="cancelled"
            else:
                self.auth_check(provider,args,root)
                usage_id=self.usage.begin_task(provider,account,model)
                self._update(job_id,"running",usage_id)
                notify({"type":"status","status":"running"})
                if cancel.is_set(): status="cancelled"
                elif not self.usage.get_task(usage_id)["before_id"]: error="quota_preflight_unavailable"
                else:
                    status=self.runner(args,stdin,root,timeout,cancel,parser,notify)
                    if status not in ("completed","failed","cancelled"): status="failed"
                    if status=="failed": error="provider_failed_or_timeout"
        except Exception as exc:
            status="failed";error=type(exc).__name__
        except KeyboardInterrupt:
            status="cancelled"
        finally:
            if usage_id:
                try:
                    self._update(job_id,"finalizing",usage_id)
                    notify({"type":"status","status":"finalizing"})
                    self.usage.finish_task(usage_id,parser.final,status=status)
                except Exception:
                    status="failed"; error="usage_finalization_failed"
            self._update(job_id,status,usage_id,error)
            notify({"type":"status","status":status})
        return self.get(job_id)
    def recover_interrupted(self,*,confirmed_no_worker=False):
        if confirmed_no_worker is not True: raise PermissionError("verify no active worker first")
        # Explicit recovery only. The lease also rejects recovery while a current worker holds it.
        with worker_lease(self.usage.path):
            return self._recover_rows()
    def _recover_rows(self):
        with self.usage.db() as c:
            rows=c.execute("SELECT id,usage_id FROM execution_jobs WHERE status IN ('queued','running','finalizing')").fetchall()
            for row in rows:
                if row["usage_id"]:
                    c.execute("UPDATE tasks SET status='failed',ended_at=? WHERE id=? AND status='running'",(now(),row["usage_id"]))
                c.execute("UPDATE execution_jobs SET status='failed',updated_at=?,error='interrupted_no_retry' WHERE id=?",(now(),row["id"]))
        return len(rows)

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--db",type=Path)
    p.add_argument("--account",required=True)
    p.add_argument("--model")
    p.add_argument("--workspace",type=Path,required=True)
    p.add_argument("--timeout",type=int,default=120)
    p.add_argument("--approve",action="store_true",help="Approve a bounded run on the existing authenticated CLI account")
    p.add_argument("provider",choices=("codex","antigravity-cli"))
    a=p.parse_args()
    if not a.approve: p.error("--approve required; prompt is read from stdin")
    prompt=sys.stdin.read(8001)
    m=ExecutionManager(UsageManager(a.db))
    result=m.run(a.provider,a.account,a.model,prompt,a.workspace,approved=True,timeout=a.timeout,
                 emit=lambda e:print(json.dumps(e,ensure_ascii=False),flush=True))
    print(json.dumps({"type":"report","job":result},ensure_ascii=False),flush=True)
    return 0 if result["status"]=="completed" else 2
if __name__=="__main__":
    sys.exit(main())
