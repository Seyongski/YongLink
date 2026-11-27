"""Read-only official Antigravity CLI quota probe. Does not send a model prompt."""
import datetime as dt
import json
import subprocess
import sys
try:
    from .provider_paths import resolve_agy
except ImportError:
    from provider_paths import resolve_agy

def normalize(payload):
    if payload.get("status") != "SUCCESS" or payload.get("num_turns") != 0:
        raise ValueError("not a successful read-only command")
    command = payload.get("command", {})
    if command.get("name") != "usage":
        raise ValueError("unexpected command response")
    usage = payload.get("usage", {})
    if usage.get("total_tokens") != 0:
        raise ValueError("unexpected token consumption")
    groups = []
    for group in command["data"]["groups"]:
        buckets = []
        for bucket in group["buckets"]:
            fraction = bucket.get("remaining_fraction")
            if type(fraction) not in (int, float) or not 0 <= fraction <= 1:
                fraction = None
            raw = bucket.get("reset_time")
            reset = None
            if isinstance(raw, str):
                try:
                    stamp = dt.datetime.fromisoformat(raw.replace("Z", "+00:00"))
                    if stamp.tzinfo and stamp > dt.datetime(1970, 1, 2, tzinfo=dt.timezone.utc):
                        reset = stamp.astimezone(dt.timezone.utc).isoformat()
                except ValueError:
                    pass
            buckets.append({"id":bucket["id"], "window":bucket.get("window"),
                "remaining_percent":None if fraction is None else round(fraction*100, 6),
                "reset_at":reset})
        groups.append({"name":group["name"], "buckets":buckets})
    return {"status":"ok","source":"official_cli_usage","observed_at":dt.datetime.now(dt.timezone.utc).isoformat(),"groups":groups,"total_tokens":0,"num_turns":0}

def main():
    path = resolve_agy()
    if not path:
        print(json.dumps({"status":"unavailable","reason":"agy executable not found"}))
        return 2
    try:
        p = subprocess.run([path,"--mode","plan","--print-timeout","15s","-p","/usage","--output-format","json"],stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=25)
        if p.returncode:
            print(json.dumps({"status":"error","exit_code":p.returncode}))
            return 3
        print(json.dumps(normalize(json.loads(p.stdout)),ensure_ascii=False,indent=2))
        return 0
    except (OSError,ValueError,KeyError,TypeError,subprocess.TimeoutExpired) as exc:
        print(json.dumps({"status":"error","reason":type(exc).__name__}))
        return 4

if __name__ == "__main__":
    sys.exit(main())
