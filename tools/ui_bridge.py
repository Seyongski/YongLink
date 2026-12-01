"""Versioned stdin/NDJSON desktop bridge. No prompts, credentials or raw tool logs on disk."""
import json
import os
import queue
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time

from .usage_manager import UsageManager
from .execution_manager import ExecutionManager
from .provider_paths import resolve_agy, resolve_codex

def send(kind, **fields):
    print(json.dumps(dict(type=kind, **fields), ensure_ascii=False, allow_nan=False), flush=True)

def models(provider):
    if provider == "antigravity-cli":
        exe=resolve_agy()
        if not exe: raise FileNotFoundError("agy")
        p=subprocess.run([exe,"models"],stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=20)
        if p.returncode: raise RuntimeError("model list failed")
        items=[]
        for line in p.stdout.splitlines():
            if "\t" in line:
                mid,name=line.split("\t",1)
                if mid.strip() and name.strip(): items.append({"id":mid.strip(),"name":name.strip()})
        return items
    if provider!="codex": raise ValueError("provider")
    exe=resolve_codex()
    if not exe: raise FileNotFoundError("codex")
    p=subprocess.Popen([exe,"app-server","--listen","stdio://"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,encoding="utf-8",errors="replace")
    q=queue.Queue()
    def reader():
        for line in p.stdout:
            try: q.put(json.loads(line))
            except ValueError: pass
        q.put(None)
    threading.Thread(target=reader,daemon=True).start()
    def tx(v): p.stdin.write(json.dumps(v)+"\n");p.stdin.flush()
    def rx(i):
        end=time.monotonic()+15
        while time.monotonic()<end:
            v=q.get(timeout=max(.1,end-time.monotonic()))
            if v is None: break
            if v.get("id")==i:
                if "error" in v: raise RuntimeError("model list rejected")
                return v["result"]
        raise RuntimeError("model list timeout")
    try:
        tx({"id":1,"method":"initialize","params":{"clientInfo":{"name":"yonglink_desktop","version":"0.1.0"}}});rx(1)
        tx({"method":"initialized"})
        tx({"id":2,"method":"model/list","params":{"limit":100}});r=rx(2)
        return [{"id":x["model"],"name":x.get("displayName") or x["model"]} for x in r.get("data",[]) if isinstance(x,dict) and isinstance(x.get("model"),str) and not x.get("hidden",False)]
    finally:
        p.terminate()
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:p.kill();p.wait(timeout=3)

def handle(req, usage=None, execution=None, cancel=None, execution_queue=None, scheduler=None, *, runtime_adapter=None):
    if req.get("version")!=1: raise ValueError("unsupported bridge version")
    action=req.get("action")
    if action=="t023_runtime":
        from .t023_wiring_facade import handle_runtime
        return handle_runtime(req,send,adapter=runtime_adapter)
    if action=="t022_read":
        from .t022_read import handle_read
        return handle_read(req,send,usage_path=usage.path if usage is not None else None)
    if isinstance(action,str) and action.startswith("queue_"):
        from .t017_dispatch import handle_queue
        return handle_queue(req,send,usage=usage,manager=execution,cancel=cancel,queue=execution_queue)
    if action=="mcp_fixture_check":
        if set(req)!={"version","action"}:
            raise PermissionError("fixed diagnostic only")
        from .system_mcp_fixture import verify
        send("mcp_fixture_check",data=verify())
        return
    if action=="t019_fixture_graph":
        if set(req)!={"version","action"}:
            raise PermissionError("fixed graph diagnostic only")
        from .system_graph_fixture import preview
        send("t019_fixture_graph",data=preview())
        return
    if action=="t020_status":
        if set(req)!={"version","action"}:
            raise PermissionError("scheduler status only")
        if scheduler is None:
            send("t020_status",configured=False)
        else:
            send("t020_status",configured=True,data=scheduler.status())
        return
    if action=="detect_cli":
        # Only resolve native executable paths; no process launch, auth or network.
        send("cli_status",data={key:{"installed":bool(resolve())} for key,resolve in (("codex",resolve_codex),("antigravity-cli",resolve_agy))})
        return
    if action=="claude_readiness":
        from .claude_adapter import readiness
        send(action,data=readiness());return
    if action=="claude_models":
        if req.get("approved") is not True:raise PermissionError("explicit account check required")
        from .claude_adapter import discover
        send(action,data=discover());return
    if action=="gemini_readiness":
        from .gemini_compat import readiness
        send("gemini_readiness",data=readiness());return
    if action=="gemini_models":
        if req.get("approved") is not True:raise PermissionError("explicit account check required")
        from .gemini_adapter import discover
        send("gemini_models",data=discover());return
    if action=="code_snapshot":
        from .code_candidate import snapshot
        send("code_snapshot",data=snapshot(req["repository"],req["paths"]));return
    if action=="code_candidate":
        from .code_candidate import generate
        send("code_candidate",data=generate(req["repository"],req["base"],req["edits"]));return
    if action in ("candidate_prepare","candidate_review","candidate_merge"):
        from .candidate_validation import prepare,review,merge
        args=(req["repository"],req["candidate"],req["base"])
        if action=="candidate_prepare":
            if req.get("approved") is not True:raise PermissionError("approval required")
            send(action,data=prepare(*args,req["python_runtime"],profile=req.get("profile","python"),dotnet_runtime=req.get("dotnet_runtime")));return
        if action=="candidate_review":
            send(action,data=review(*args,req["report"]));return
        send(action,data=merge(*args,req["report"],approved=req.get("approved"),reviewed=req.get("reviewed"),expected_diff=req["sha256"],expected_report=req["report_sha256"]));return
    if action=="worktree_review":
        if req.get("approved") is not True:raise PermissionError("approval required")
        from .worktree_review import stage
        digest=req.get("sha256")
        if not isinstance(digest,str) or len(digest)!=64 or any(c not in "0123456789abcdef" for c in digest):raise ValueError("patch digest")
        send("worktree_review",data=stage(req["repository"],req["patch"],approved=True,expected_sha256=digest));return
    usage=usage or UsageManager()
    if action=="record_chatgpt":
        record=usage.record_chatgpt(req["account"],req["model"],req["started_at"],req["status"],req["tokens"])
        send("report",job={"provider":"chatgpt","model":record["model"],"status":record["status"],"usage_report":record})
        return
    slots=req.get("accounts",{"codex":"local-codex","antigravity-cli":"local-google"})
    providers=req.get("providers",["codex","antigravity-cli"])
    if not isinstance(providers,list) or any(x not in (("codex","antigravity-cli","chatgpt","gemini-cli","claude-code") if action=="history" else ("codex","antigravity-cli")) for x in providers) or len(set(providers))!=len(providers):
        raise ValueError("invalid providers")
    if action in ("refresh","latest"):
        result={}
        for provider in providers:
            account=slots[provider]
            if action=="refresh": result[provider]=usage.refresh(provider,account,force=req.get("force") is True)
            else:
                snapshot=usage.latest(provider,account)
                result[provider]={"status":"cached" if snapshot else "unavailable","snapshot":snapshot}
        send("quotas",data=result)
    elif action=="models":
        send("models",provider=req["provider"],items=models(req["provider"]))
    elif action=="history":
        selected={provider:slots[provider] for provider in providers}
        if all(isinstance(account,str) and account.strip() for account in selected.values()):
            send("history",items=usage.recent_tasks(selected))
        else:
            # Preserve legacy handling of unsupported slot values until separately approved.
            with usage.db() as c:
                where=" OR ".join("(provider=? AND account=?)" for _ in providers)
                args=[v for provider,account in selected.items() for v in (provider,account)]
                rows=c.execute("SELECT id FROM tasks WHERE "+where+" ORDER BY started_at DESC LIMIT 100",args).fetchall()
            send("history",items=[usage.get_task(r["id"]) for r in rows])
    elif action=="run":
        if req.get("approved") is not True: raise PermissionError("approval required")
        if req.get("provider")=="claude-code":
            from .claude_adapter import run
            result=run(usage,slots["claude-code"],req.get("model"),req["prompt"],approved=True,timeout=req.get("timeout",120),cancel=cancel,emit=lambda e:send("execution",event=e))
            send("report",job=result);return
        if req.get("provider")=="gemini-cli":
            from .gemini_adapter import run
            result=run(usage,slots["gemini-cli"],req.get("model"),req["prompt"],approved=True,
                       timeout=req.get("timeout",120),cancel=cancel,emit=lambda e:send("execution",event=e))
            send("report",job=result);return
        manager=execution or ExecutionManager(usage)
        result=manager.run(req["provider"],slots[req["provider"]],req.get("model"),req["prompt"],req["workspace"],approved=True,
            timeout=req.get("timeout",120),cancel=cancel,emit=lambda e:send("execution",event=e))
        send("report",job=result)
    else: raise ValueError("unknown action")

def read_request(read):
    """Keep bytes already read after the first line for the control reader."""
    pending=b""
    while b"\n" not in pending:
        block=read(4096)
        if not block: raise EOFError("missing request")
        pending+=block
        if len(pending)>100000: raise ValueError("request too large")
    line,rest=pending.split(b"\n",1)
    return json.loads(line),rest

def read_controls(read,pending,cancel):
    try:
        while True:
            while b"\n" in pending:
                line,pending=pending.split(b"\n",1)
                try:
                    if json.loads(line).get("action")=="cancel":cancel.set()
                except (ValueError,AttributeError):pass
            if len(pending)>8192: break
            block=read(4096)
            if not block: break
            pending+=block
    finally: cancel.set()

def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        # Read from the same unbuffered pipe throughout; early cancel bytes cannot
        # be hidden in a different Python buffered reader.
        read=lambda size:os.read(sys.stdin.fileno(),size)
        req,pending=read_request(read)
        cancel=threading.Event()
        if req.get("action") in ("run","queue_dispatch"):
            if pending:
                for line in pending.split(b"\n")[:-1]:
                    try:
                        if json.loads(line).get("action")=="cancel":cancel.set()
                    except (ValueError,AttributeError):pass
            threading.Thread(target=read_controls,args=(read,pending,cancel),daemon=True).start()
        handle(req,cancel=cancel)
        send("done")
        return 0
    except Exception as e:
        send("error",reason=type(e).__name__)
        return 2
if __name__=="__main__":
    sys.exit(main())
