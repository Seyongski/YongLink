"""T007: bounded, explicitly approved CLI execution with durable usage reports.
No shell interpolation, automatic retry, paid fallback or unsafe bypass flags.
"""
import argparse
from contextlib import contextmanager, closing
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
from .process_telemetry import ProcessTelemetry
from .usage_manager import UsageManager, TOKEN_FIELDS, token, now, usage_context, schema_migration_lease
from .activation_a06_diagnostics import measured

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

def preflight(provider, args, workspace, *, cancel=None):
    if provider=="codex":
        p,job=spawn_guarded([args[0],"login","status"],cwd=workspace,env=subscription_env(),stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,encoding="utf-8",errors="replace")
        until=time.monotonic()+15
        communicated=False
        try:
            while True:
                if cancel is not None and cancel.is_set():return
                if time.monotonic()>=until:raise PreflightFailure("login status timeout")
                try:out,_=p.communicate(timeout=.1);communicated=True;break
                except subprocess.TimeoutExpired:continue
            if p.returncode or "logged in using chatgpt" not in out.lower():raise PreflightFailure("ChatGPT subscription login not verified")
        finally:
            if not drain_process(p,job):raise ProcessCleanupUncertain("auth process cleanup uncertain")
            # communicate's Windows reader must be drained before releasing handles.
            if not communicated:
                try:p.communicate(timeout=1)
                except (OSError,ValueError,subprocess.TimeoutExpired) as exc:raise ProcessCleanupUncertain("auth pipe cleanup uncertain") from exc
            # communicate has completed; closing here cannot block behind its reader.
            for stream in (p.stdin,p.stdout,p.stderr):
                if stream is not None and not stream.closed:
                    try:stream.close()
                    except (OSError,ValueError) as exc:raise ProcessCleanupUncertain("auth pipe close failed") from exc
    # Antigravity uses the existing CLI account; trusted adapter must verify eligibility.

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

class PreflightFailure(RuntimeError):
    """Authorization failed before provider launch."""

class ProcessCleanupUncertain(RuntimeError):
    """The process tree could not be proven drained; never blindly replay."""

def resume_suspended_process(p):
    """Resume the sole initial thread of our own CREATE_SUSPENDED child."""
    import ctypes as c
    from ctypes import wintypes as w
    class ThreadEntry(c.Structure):
        _fields_=[("size",w.DWORD),("usage",w.DWORD),("tid",w.DWORD),("pid",w.DWORD),
                  ("base_priority",w.LONG),("delta_priority",w.LONG),("flags",w.DWORD)]
    k=c.WinDLL("kernel32",use_last_error=True)
    k.CreateToolhelp32Snapshot.argtypes=[w.DWORD,w.DWORD];k.CreateToolhelp32Snapshot.restype=w.HANDLE
    for name in ("Thread32First","Thread32Next"):
        f=getattr(k,name);f.argtypes=[w.HANDLE,c.POINTER(ThreadEntry)];f.restype=w.BOOL
    k.OpenThread.argtypes=[w.DWORD,w.BOOL,w.DWORD];k.OpenThread.restype=w.HANDLE
    k.GetProcessIdOfThread.argtypes=[w.HANDLE];k.GetProcessIdOfThread.restype=w.DWORD
    k.ResumeThread.argtypes=[w.HANDLE];k.ResumeThread.restype=w.DWORD
    k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
    snap=k.CreateToolhelp32Snapshot(4,0)
    if snap==c.c_void_p(-1).value or not snap:raise OSError("thread snapshot failed")
    tids=[]
    try:
        entry=ThreadEntry();entry.size=c.sizeof(entry)
        ok=k.Thread32First(snap,c.byref(entry))
        while ok:
            if entry.pid==p.pid:tids.append(entry.tid)
            entry.size=c.sizeof(entry);ok=k.Thread32Next(snap,c.byref(entry))
        if len(tids)!=1:raise OSError("ambiguous suspended primary thread")
        thread=k.OpenThread(0x0802,False,tids[0]) # query limited + suspend/resume
        if not thread:raise OSError("open suspended primary thread failed")
        try:
            if k.GetProcessIdOfThread(thread)!=p.pid or k.ResumeThread(thread)!=1:
                raise OSError("resume suspended primary thread failed")
        finally:k.CloseHandle(thread)
    finally:k.CloseHandle(snap)


def spawn_guarded(args,**kwargs):
    flags={"creationflags":subprocess.CREATE_NEW_PROCESS_GROUP|0x00000004} if os.name=="nt" else {"start_new_session":True}
    with measured("process.spawn"):
        p=subprocess.Popen(args,**kwargs,**flags)
    job=None
    try:
        with measured("process.job_assign"):
            job=WindowsJob(p)
        if os.name=="nt":
            with measured("process.resume"):
                resume_suspended_process(p)
        return p,job
    except BaseException as exc:
        try:
            try:
                if job is not None:job.terminate_and_wait()
            finally:
                try:
                    if p.poll() is None:p.kill()
                    p.wait(timeout=5)
                finally:
                    for stream in (p.stdin,p.stdout,p.stderr):
                        if stream is not None:stream.close()
        except BaseException as cleanup:
            raise ProcessCleanupUncertain("guarded launch cleanup failed") from cleanup
        raise ProcessCleanupUncertain("guarded process launch failed") from exc


def drain_process(p,job,before_close=None):
    drained=False
    try:
        with measured("process.job_drain"):
            drained=job.terminate_and_wait(before_close=before_close)
    except Exception:drained=False
    finally:
        if os.name!="nt":
            # Kill the owned group even if the root has already exited.
            try:os.killpg(p.pid,signal.SIGKILL)
            except ProcessLookupError:pass
            except OSError:drained=False
        if p.poll() is None:
            try:p.kill()
            except OSError:pass
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:drained=False
    return drained and p.poll() is not None


def run_process(args, prompt_input, workspace, timeout, cancel, parser, emit, *, env=None, collect_resources=False):
    if cancel.is_set():return "cancelled"
    q=queue.Queue(maxsize=64)
    finished=threading.Event()
    max_line=1024*1024
    overflow=object()
    p,job=spawn_guarded(args,cwd=workspace,env=subscription_env() if env is None else env,stdin=subprocess.PIPE if prompt_input is not None else subprocess.DEVNULL,
                       stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,encoding="utf-8",errors="replace")
    # Telemetry is diagnostic only: never change execution or cleanup policy.
    try: telemetry=ProcessTelemetry(job) if collect_resources else None
    except Exception: telemetry=None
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
        except (OSError,ValueError):put(overflow)
        finally:
            p.stdout.close()
            put(None)
    reader_thread=threading.Thread(target=reader,daemon=True)
    def writer():
        try:p.stdin.write(prompt_input)
        except (OSError,ValueError):pass
        finally:
            try:p.stdin.close()
            except (OSError,ValueError):pass
    writer_thread=None
    if prompt_input is not None:
        writer_thread=threading.Thread(target=writer,daemon=True)
    deadline=time.monotonic()+timeout
    try:
        reader_thread.start()
        if writer_thread is not None:writer_thread.start()
        while True:
            if cancel.is_set(): return "cancelled"
            if time.monotonic()>=deadline: return "failed"
            if telemetry is not None: telemetry.sample()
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
            if telemetry is not None: telemetry.sample()
            time.sleep(.05)
        if cancel.is_set(): return "cancelled"
        return "completed" if p.returncode==0 and parser.final is not None and not parser.failed else "failed"
    finally:
        finished.set()
        if telemetry is not None:
            try:telemetry.sample(force=True)
            except Exception:pass
        drained=drain_process(p,job,before_close=telemetry.capture_accounting if telemetry is not None else None)
        # Never wait indefinitely for a descendant retaining the pipe handle.
        if reader_thread.ident is not None:reader_thread.join(timeout=1)
        elif p.stdout is not None:p.stdout.close()
        if writer_thread is not None:
            if writer_thread.ident is not None:writer_thread.join(timeout=1)
            elif p.stdin is not None:p.stdin.close()
        if telemetry is not None:
            try: parser.resource_report=telemetry.report(drained)
            except Exception: pass
        if not drained or reader_thread.is_alive() or (writer_thread is not None and writer_thread.is_alive()):raise ProcessCleanupUncertain("Process or pipe cleanup not confirmed")
        # Only close remaining streams after all owners exit; closing a pipe
        # while a reader is blocked can itself hang on the stream lock.
        for stream in (p.stdin,p.stdout,p.stderr):
            if stream is not None and not stream.closed:
                try:stream.close()
                except (OSError,ValueError) as exc:raise ProcessCleanupUncertain("pipe close failed") from exc

class ExecutionManager:
    def __init__(self, usage=None, runner=run_process, auth_check=preflight, *, executor_registry=None, manual_gate=None):
        self.usage=usage or UsageManager()
        self.runner=runner
        self.auth_check=auth_check
        self.executor_registry=executor_registry
        self.manual_gate=manual_gate
        if manual_gate is not None and not callable(manual_gate):
            raise TypeError("trusted manual gate required")
        def ready(c):
            names={r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE name IN ('execution_jobs','execution_single_active')")}
            return names=={"execution_jobs","execution_single_active"}
        with self.usage.db() as c:
            if ready(c):return
        # No repeated schema DDL on ordinary manager construction. The same
        # schema lease as UsageManager prevents concurrent partial setup.
        with schema_migration_lease(self.usage.path),self.usage.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if ready(c):return
            c.execute("""CREATE TABLE IF NOT EXISTS execution_jobs(
              id TEXT PRIMARY KEY, provider TEXT NOT NULL, account TEXT NOT NULL,
              model TEXT, status TEXT NOT NULL, created_at TEXT NOT NULL,
              updated_at TEXT NOT NULL, usage_id TEXT, error TEXT)""")
            c.execute("""CREATE UNIQUE INDEX IF NOT EXISTS execution_single_active
              ON execution_jobs((1)) WHERE status IN ('queued','running','finalizing')""")
    def _update(self,job_id,status,usage_id=None,error=None):
        with self.usage.db() as c:
            # A commit can succeed even if its caller subsequently raises.
            # Never overwrite an already durable terminal row.
            c.execute("UPDATE execution_jobs SET status=?,updated_at=?,usage_id=COALESCE(?,usage_id),error=? WHERE id=? AND status IN ('queued','running','finalizing')",(status,now(),usage_id,error,job_id))
    def get(self,job_id):
        with self.usage.db() as c:
            c.execute("BEGIN")
            row=c.execute("SELECT * FROM execution_jobs WHERE id=?",(job_id,)).fetchone()
            if not row: raise KeyError("unknown execution")
            out=dict(row)
            task=c.execute("SELECT * FROM tasks WHERE id=?",(out["usage_id"],)).fetchone() if out["usage_id"] else None
            if out["usage_id"] and task is None:raise RuntimeError("execution usage missing")
            out["usage_report"]=self.usage._task_report(task) if task is not None else None
            return out
    def assert_dispatch_available(self):
        with self.usage.db() as c:
            if c.execute("SELECT 1 FROM execution_jobs WHERE status IN ('queued','running','finalizing') OR error IN ('ProcessCleanupUncertain','usage_finalization_failed','execution_uncertain') LIMIT 1").fetchone():
                raise RuntimeError("unresolved execution or accounting; dispatch blocked")
            if (self.executor_registry is not None or self.manual_gate is not None) and c.execute("SELECT 1 FROM tasks WHERE status='running' LIMIT 1").fetchone():
                raise RuntimeError("unresolved usage; dispatch blocked")
        # Also block canonical queue claims whose execution row was never written.
        # Read-only, no creation and no queue worker lock inversion.
        queue_path=self.usage.path.parent / "execution-queue" / "execution-queue.sqlite3"
        if queue_path.is_file():
            with closing(sqlite3.connect(queue_path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
                linked=" OR EXISTS(SELECT 1 FROM runtime_bindings b WHERE b.job_id=q.id)" if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_bindings'").fetchone() else ""
                if c.execute("SELECT 1 FROM queue_jobs q WHERE state IN ('running','cancel_requested') OR (state='interrupted' AND (EXISTS(SELECT 1 FROM queue_events e WHERE e.job_id=q.id AND e.attempt=q.attempt AND e.stage='dispatching')"+linked+")) LIMIT 1").fetchone():
                    raise RuntimeError("unreconciled queue dispatch; dispatch blocked")
    @contextmanager
    def dispatch_session(self):
        # Queue takes its lease first; this lease covers preclaim through final receipt.
        # No nested acquisition by the managed runner, no claim before quarantine check.
        with worker_lease(self.usage.path):
            self.assert_dispatch_available()
            yield self._run
    @contextmanager
    def manual_authority(self,request,route_id):
        """Host gate holds its global lease outside all local worker leases.

        The yielded callable is a fresh grant/lease check for this exact route.
        No gate in activation mode means no legacy/manual launch.
        """
        if self.manual_gate is None:
            if self.executor_registry is not None:
                raise PermissionError("global manual authority not configured")
            yield None
            return
        with self.manual_gate(dict(request),route_id) as check:
            if not callable(check):raise PermissionError("global manual authority missing")
            yield check

    def run(self,provider,account,model,prompt,workspace,*,approved=False,timeout=120,cancel=None,emit=None,job_id=None,context=None):
        if approved is not True:raise PermissionError("explicit execution approval required")
        job_id=job_id or str(uuid.uuid4())
        request=dict(provider=provider,account=account,model=model,prompt=prompt,workspace=str(Path(workspace).resolve(strict=True)),timeout=timeout)
        with self.manual_authority(request,job_id) as check,self.dispatch_session() as execute:
            return execute(provider,account,model,prompt,workspace,approved=approved,timeout=timeout,cancel=cancel,emit=emit,job_id=job_id,context=context,manual_check=check)
    def _run(self,provider,account,model,prompt,workspace,*,approved=False,timeout=120,cancel=None,emit=None,job_id=None,context=None,before_provider=None,on_provider_done=None,adapter_binding=None,manual_check=None):
        if approved is not True: raise PermissionError("explicit execution approval required")
        adapter_mode=adapter_binding is not None
        if not adapter_mode:self.usage._validate(provider,account)
        root=str(Path(workspace).resolve(strict=True))
        job_id=job_id or str(uuid.uuid4())
        if not isinstance(job_id,str) or not MODEL_ID.fullmatch(job_id): raise ValueError("invalid job id")
        ctx=usage_context(context)
        linked=ctx["origin"]=="collaboration"
        if linked and (ctx["execution_id"]!=job_id or not callable(before_provider)):raise PermissionError("execution identity or launch gate missing")
        if adapter_mode:
            # A03 imports our legacy process helpers; lazy import avoids a
            # circular import and keeps unactivated legacy installations usable.
            from .activation_a03_executors import Request, Binding, Receipt, ExecutorRegistry, SOURCES
            if not linked or not isinstance(self.executor_registry,ExecutorRegistry):
                raise PermissionError("trusted A03 registry and collaboration scope required")
            if any(adapter_binding.get(k)!=v for k,v in ctx.items() if k!="origin"):
                raise PermissionError("adapter execution binding mismatch")
            adapter_request=Request(provider,account,model,prompt,str(workspace),timeout)
            bound=Binding(request_sha256=adapter_binding["request_sha256"],
                approval_sha256=adapter_binding["approval_digest"],
                execution_id=job_id,origin="collaboration",
                project_id=ctx["project_id"],graph_id=ctx["graph_id"],task_id=ctx["task_id"],
                stage=ctx["stage"],stage_generation=adapter_binding["stage_generation"],
                attempt_id=ctx["attempt_id"],queue_job_id=ctx["queue_job_id"],
                reservation_id=ctx["reservation_id"])
            if adapter_request.sha256!=bound.request_sha256:
                raise PermissionError("adapter request digest mismatch")
        elif linked and self.executor_registry is not None:
            raise PermissionError("activation requires explicit generation binding")
        def check_manual():
            if linked:return
            if self.manual_gate is None and self.executor_registry is None:return
            from .execution_queue import request_digest
            request=dict(provider=provider,account=account,model=model,prompt=prompt,workspace=root,timeout=timeout)
            evidence=dict(provider=provider,account=account,model=model,workspace=root,
                          execution_id=job_id,request_sha256=request_digest(request))
            if not callable(manual_check) or manual_check(evidence) is not True:
                raise PreflightFailure("global manual authority revoked or missing")
        if not linked:
            check_manual()
            args,stdin=build_command(provider,model,prompt,workspace,timeout)
        cancel=cancel or threading.Event()
        emit=emit or (lambda event:None)
        output=""
        output_overflow=False
        # UI callback failures must not terminate accounting or trigger a retry.
        def notify(event):
            nonlocal output,output_overflow
            if adapter_mode and isinstance(event,dict) and event.get("type") in ("message","text_delta") and isinstance(event.get("text"),str):
                value=event["text"] if event["type"]=="message" else output+event["text"]
                if len(value)>65536:
                    output_overflow=True
                    output=""
                elif not output_overflow:output=value
            try: emit(dict(event,job_id=job_id))
            except Exception: pass
        if not linked:
            with self.usage.db() as c:
                try: c.execute("INSERT INTO execution_jobs(id,provider,account,model,status,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",(job_id,provider,account,model,"queued",now(),now()))
                except sqlite3.IntegrityError as exc: raise RuntimeError("active job or duplicate job ID") from exc
        usage_id=None
        parser=EventParser(provider,model)
        status="failed"
        error=None
        notify({"type":"status","status":"queued"})
        invoked=False
        adapter_evidence=None
        if adapter_mode:
            adapter_evidence=dict(registry_called=False,provider_invoked=False,
                terminal_verified=None,terminal_evidence_id=None,actual_model=None,
                registry_elapsed_ns=0,observed_requests=None,
                stage_generation=bound.stage_generation,request_sha256=bound.request_sha256,
                approval_sha256=bound.approval_sha256)
        try:
            # Persist identity before auth/quota checks so failed Planner attempts
            # are visible and cannot be mistaken for normal chat or replayed.
            if adapter_mode:usage_id=self.usage.begin_adapter_task(provider,account,model,context=ctx)
            elif linked:usage_id=self.usage.begin_task(provider,account,model,context=ctx,defer_refresh=True,create_execution=True)
            if cancel.is_set(): status="cancelled"
            elif adapter_mode:
                self._update(job_id,"running",usage_id)
                notify({"type":"status","status":"running"})
                # Ledger/Host check exact reservation and grant before even
                # the adapter's own preflight. No legacy quota refresh here;
                # A02 owns strict vs explicitly approved limited policy.
                if before_provider() is not True:raise PreflightFailure("launch authorization changed")
                if cancel.is_set():status="cancelled"
                else:
                    invoked=True  # conservative until a verified receipt says otherwise
                    adapter_evidence.update(registry_called=True,provider_invoked=None,terminal_verified=False)
                    started=time.monotonic_ns()
                    try:
                        receipt=self.executor_registry.execute(adapter_request,bound,cancel=cancel,emit=notify)
                    finally:
                        adapter_evidence["registry_elapsed_ns"]=time.monotonic_ns()-started
                    if (not isinstance(receipt,Receipt) or receipt.binding!=bound
                        or receipt.identity!=adapter_request.identity or type(receipt.invoked) is not bool
                        or type(receipt.terminal_verified) is not bool
                        or receipt.status not in ("completed","failed","cancelled","interrupted")
                        or receipt.actual_model not in (None,model)
                        or receipt.source not in (None,SOURCES[provider])):
                        raise ProcessCleanupUncertain("adapter receipt mismatch")
                    proof=receipt.terminal_evidence_id
                    if proof is not None and (not isinstance(proof,str) or not MODEL_ID.fullmatch(proof)):
                        raise ProcessCleanupUncertain("adapter evidence identity mismatch")
                    verified=receipt.terminal_verified and receipt.status!="interrupted"
                    adapter_evidence.update(provider_invoked=receipt.invoked if verified or receipt.invoked else None,
                        terminal_verified=verified,terminal_evidence_id=proof if verified else None,
                        actual_model=receipt.actual_model)
                    invoked=receipt.invoked
                    parser.final=receipt.usage()
                    if not receipt.terminal_verified or receipt.status=="interrupted":
                        status="failed";error="execution_uncertain"
                    elif receipt.status=="completed" and (not invoked or receipt.actual_model!=model or receipt.source!=SOURCES[provider]):
                        status="failed";error="execution_uncertain"
                    else:
                        status=receipt.status
                        if status=="failed":error="provider_failed_or_timeout"
            else:
                try:
                    check_manual()
                    if linked:args,stdin=build_command(provider,model,prompt,workspace,timeout)
                    if self.auth_check is preflight:self.auth_check(provider,args,root,cancel=cancel)
                    else:self.auth_check(provider,args,root)
                except ProcessCleanupUncertain:raise
                except Exception as exc:
                    if linked:raise PreflightFailure("authorization failed") from exc
                    raise
                if cancel.is_set(): status="cancelled"
                else:
                    if linked:before_id=self.usage.prepare_task(usage_id)
                    else:
                        check_manual()
                        usage_id=self.usage.begin_task(provider,account,model,context=context,bind_execution_id=job_id)
                        before_id=self.usage.get_task(usage_id)["before_id"]
                    self._update(job_id,"running",usage_id)
                    notify({"type":"status","status":"running"})
                    if cancel.is_set(): status="cancelled"
                    elif not before_id: error="quota_preflight_unavailable"
                    else:
                        if linked:
                            if before_provider() is not True:raise PreflightFailure("launch authorization changed")
                        else:check_manual()
                        if cancel.is_set():status="cancelled"
                        else:
                            invoked=True
                            status=self.runner(args,stdin,root,timeout,cancel,parser,notify)
                            if status not in ("completed","failed","cancelled"): status="failed"
                            if status=="failed": error="provider_failed_or_timeout"
        except Exception as exc:
            status="failed";error=("ProcessCleanupUncertain" if isinstance(exc,ProcessCleanupUncertain) else "execution_uncertain" if invoked or (linked and usage_id is None) else type(exc).__name__)
        except KeyboardInterrupt:
            status="cancelled"
            if invoked:error="execution_uncertain"
        finally:
            # Provider/auth process has returned or raised; cancellation polling
            # must not compete with the accounting/finalization DB writes. The
            # queue still accepts durable stop requests and validates the receipt.
            if on_provider_done is not None:on_provider_done()
            settled=False
            if usage_id:
                try:
                    self._update(job_id,"finalizing",usage_id)
                    notify({"type":"status","status":"finalizing"})
                    options={"refresh":False,"adapter":True,"adapter_evidence":adapter_evidence} if adapter_mode else {"refresh":invoked} if linked else {}
                    self.usage.finish_task(usage_id,parser.final,status=status,execution=(job_id,error),**options)
                    settled=True
                except Exception:
                    status="failed"; error=error if error in ("ProcessCleanupUncertain","execution_uncertain") else "usage_finalization_failed"
            if not settled:self._update(job_id,status,usage_id,error)
            result=self.get(job_id)
            notify({"type":"status","status":result["status"]})
        if adapter_mode:
            # Only trusted on_result receives this transient text; queue
            # snapshots/usage DB never persist it. Host DPAPI result store owns
            # durable payload. Overflow is not a complete Planner response.
            result["output_text"]=output if not output_overflow else None
            result["output_complete"]=bool(output and not output_overflow and result["status"]=="completed")
        return result
    def recover_interrupted(self,*,confirmed_no_worker=False):
        if confirmed_no_worker is not True: raise PermissionError("verify no active worker first")
        if self.executor_registry is not None or self.manual_gate is not None:
            raise PermissionError("trusted Host recovery required in activation mode")
        # Explicit recovery only. The lease also rejects recovery while a current worker holds it.
        with worker_lease(self.usage.path):
            return self._recover_rows()
    def _recover_rows(self):
        with self.usage.db() as c:
            rows=c.execute("SELECT id,usage_id FROM execution_jobs WHERE status IN ('queued','running','finalizing')").fetchall()
            for row in rows:
                if row["usage_id"] and c.execute("SELECT 1 FROM tasks WHERE id=? AND origin='collaboration'",(row["usage_id"],)).fetchone():
                    raise PermissionError("scoped runtime recovery required")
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
