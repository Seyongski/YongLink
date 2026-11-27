"""Read-only official Codex App Server quota probe. No model inference or credentials output."""
import datetime as dt
import json
import queue
import subprocess
import threading
import sys
try:
    from .provider_paths import resolve_codex
except ImportError:
    from provider_paths import resolve_codex
def main():
    exe = resolve_codex()
    if not exe:
        print(json.dumps({"status":"unavailable","reason":"codex executable not found"}))
        return 2
    p = subprocess.Popen([exe, "app-server", "--listen", "stdio://"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace")
    q = queue.Queue()
    def reader():
        for line in p.stdout:
            try: q.put(json.loads(line))
            except ValueError: pass
        q.put(None)
    threading.Thread(target=reader, daemon=True).start()
    def send(m):
        p.stdin.write(json.dumps(m)+"\n")
        p.stdin.flush()
    def response(i):
        import time
        end=time.monotonic()+15
        while time.monotonic()<end:
            m=q.get(timeout=max(.1,end-time.monotonic()))
            if m is None: raise RuntimeError("server exited")
            if m.get("id")==i: return m
        raise TimeoutError()
    def snapshot(s):
        if not isinstance(s,dict): return None
        out={k:s[k] for k in ("limitId","limitName","planType") if k in s and isinstance(s[k],(str,int,float,bool,type(None)))}
        for name in ("primary","secondary"):
            w=s.get(name)
            if isinstance(w,dict):
                out[name]={k:w[k] for k in ("usedPercent","windowDurationMins","resetsAt") if k in w}
        if isinstance(s.get("credits"),dict):
            out["credits"]={k:s["credits"][k] for k in ("hasCredits","unlimited","balance") if k in s["credits"]}
        return out
    try:
        send({"id":1,"method":"initialize","params":{"clientInfo":{"name":"yonglink_quota_probe","title":"YongLink Quota Probe","version":"0.1.0"}}})
        if "error" in response(1): raise RuntimeError("initialize failed")
        send({"method":"initialized"})
        send({"id":2,"method":"account/rateLimits/read"})
        r=response(2)
        if "error" in r:
            print(json.dumps({"status":"error","code":r["error"].get("code"),"reason":"official rate limit request rejected"}))
            return 3
        v=r.get("result",{})
        buckets=v.get("rateLimitsByLimitId") or {}
        print(json.dumps({"status":"ok","observedAt":dt.datetime.now(dt.timezone.utc).isoformat(),"rateLimits":snapshot(v.get("rateLimits")),"rateLimitsByLimitId":{k:snapshot(s) for k,s in buckets.items()}},ensure_ascii=False,indent=2))
        return 0
    except (RuntimeError,TimeoutError,queue.Empty,OSError) as e:
        print(json.dumps({"status":"error","reason":type(e).__name__}))
        return 4
    finally:
        p.terminate()
        try: p.wait(timeout=3)
        except subprocess.TimeoutExpired: p.kill()
if __name__=="__main__": sys.exit(main())
