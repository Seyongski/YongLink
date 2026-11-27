"""Official API-key model discovery and Gemini CLI headless adapter.

Live CLI launch is deliberately gated until a concrete runtime has passed
tool-denial/isolation qualification. Fixtures use an injected runner, never a
production request flag. No OAuth token harvesting or subscription fallback.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import urllib.request
import urllib.parse
from .gemini_compat import resolve
from .usage_manager import token, TOKEN_FIELDS, now

MODEL=re.compile(r"gemini-[A-Za-z0-9._-]{1,120}\Z")
# Only reviewed versions with real isolation evidence may be added here.
QUALIFIED_VERSIONS=frozenset()

def credential(env=None):
    env=os.environ if env is None else env
    key=env.get("GEMINI_API_KEY","").strip()
    if not key or len(key)>4096 or any(ord(x)<33 or ord(x)>126 for x in key):
        raise PermissionError("Gemini API key not configured")
    return key, "gemini-key-"+hashlib.sha256(("YongLink Gemini account\0"+key).encode()).hexdigest()

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def fetch_models(key,page):
    url="https://generativelanguage.googleapis.com/v1beta/models?"+urllib.parse.urlencode({"pageSize":100,**({"pageToken":page} if page else {})})
    req=urllib.request.Request(url,headers={"x-goog-api-key":key,"Accept":"application/json"})
    opener=urllib.request.build_opener(NoRedirect())
    with opener.open(req,timeout=20) as r:
        raw=r.read(2*1024*1024+1)
    if len(raw)>2*1024*1024:raise ValueError("model response too large")
    return json.loads(raw)

def discover(env=None,fetch=fetch_models,resolver=resolve):
    node,entry,version=resolver(env)
    if not node or not entry:raise FileNotFoundError("Gemini CLI / Node not detected")
    key,slot=credential(env)
    items={};page="";seen=set()
    for _ in range(10):
        data=fetch(key,page)
        if not isinstance(data,dict) or not isinstance(data.get("models"),list):raise ValueError("invalid model response")
        for x in data["models"]:
            if not isinstance(x,dict):continue
            name=x.get("name","")
            if not isinstance(name,str) or not name.startswith("models/"):continue
            mid=name[7:]
            if MODEL.fullmatch(mid) and isinstance(x.get("supportedGenerationMethods"),list) and "generateContent" in x["supportedGenerationMethods"]:
                label=x.get("displayName")
                items[mid]={"id":mid,"name":label[:160] if isinstance(label,str) and label.strip() else mid}
        page=data.get("nextPageToken","")
        if not page:break
        if not isinstance(page,str) or len(page)>4096 or page in seen:raise ValueError("invalid page token")
        seen.add(page)
    else:raise ValueError("too many model pages")
    if not items:raise RuntimeError("no compatible models")
    return {"account":slot,"models":list(items.values()),"execution_enabled":version in QUALIFIED_VERSIONS,
            "version":version,"model_source":"official_gemini_api_models_list"}

class GeminiEvents:
    def __init__(self,model):
        self.model=model;self.text="";self.final=None;self.failed=False;self.initialized=False;self.terminal=False;self.policy_violation=False
    def feed(self,event):
        if not isinstance(event,dict):return None
        kind=event.get("type")
        if self.terminal:
            self.failed=True;return None
        if kind=="init":
            if self.initialized or not isinstance(event.get("session_id"),str):self.failed=True
            self.initialized=True
            return {"type":"progress","phase":"init"}
        if kind=="message" and event.get("role")=="assistant" and isinstance(event.get("content"),str):
            content=event["content"]
            if event.get("delta") is True:self.text=(self.text+content)[-65536:]
            else:self.text=content[-65536:]
            return {"type":"message","text":self.text}
        if kind in ("tool_use","tool_result"):
            self.policy_violation=True;self.failed=True
            return {"type":"provider_error"}
        if kind=="error" and event.get("severity")!="warning":
            self.failed=True
            return {"type":"provider_error"}
        if kind=="result":
            self.terminal=True
            stats=event.get("stats")
            stats=stats if isinstance(stats,dict) else {}
            if not self.initialized or event.get("status")!="success" or event.get("error") or (stats.get("tool_calls") not in (None,0)):
                self.failed=True
            # 'cached' is the official input-token breakdown. No inference of
            # reasoning tokens or total from differences or per-model sums.
            mapping={"input_tokens":"input_tokens","output_tokens":"output_tokens","cache_read_tokens":"cached","total_tokens":"total_tokens"}
            self.final={"source":"official_gemini_cli_stream","tokens":{k:token(stats.get(mapping[k])) if k in mapping else None for k in TOKEN_FIELDS}}
            return {"type":"usage"}
        return None

def launch_config(root,node,entry,model,prompt,key):
    if not MODEL.fullmatch(model) or not isinstance(prompt,str) or not prompt.strip() or len(prompt)>8000 or "\x00" in prompt:raise ValueError("invalid Gemini request")
    root=Path(root)
    home=root/"home";home.mkdir()
    config=home/".gemini";config.mkdir()
    work=root/"work";work.mkdir()
    # Defense in depth, not a substitute for real qualification. No original
    # project or user settings, extensions or MCP credentials are imported.
    settings={"security":{"auth":{"selectedType":"gemini-api-key"},"disableYoloMode":True},"tools":{"core":[],"allowed":[]},"mcpServers":{},"advanced":{"ignoreLocalEnv":True},"general":{"enableAutoUpdate":False}}
    (config/"settings.json").write_text(json.dumps(settings),encoding="utf-8")
    # Do not override machine/enterprise policy files.
    keep=("PATH","SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","TEMP","TMP","LANG","SYSTEMDRIVE")
    env={k:os.environ[k] for k in keep if k in os.environ}
    env.update({"GEMINI_API_KEY":key,"GEMINI_CLI_HOME":str(home),"HOME":str(home),"USERPROFILE":str(home),"APPDATA":str(home),"LOCALAPPDATA":str(home),"GEMINI_CLI_SURFACE":"YongLink"})
    return [node,entry,"--output-format","stream-json","--model",model],prompt,str(work),env

def run(usage,account,model,prompt,*,approved,timeout=120,cancel=None,emit=None,
        resolver=resolve,runner=None,environ=None,qualified=QUALIFIED_VERSIONS):
    if approved is not True:raise PermissionError("explicit API cost approval required")
    if type(timeout) is not int or not 5<=timeout<=900:raise ValueError("timeout")
    if not isinstance(model,str) or not MODEL.fullmatch(model) or not isinstance(prompt,str) or not prompt.strip() or len(prompt)>8000 or "\x00" in prompt:raise ValueError("invalid request")
    node,entry,version=resolver(environ)
    if not node or not entry or version not in qualified:raise PermissionError("Gemini runtime isolation qualification required")
    key,slot=credential(environ)
    if slot!=account:raise PermissionError("Gemini account changed; reconnect")
    if runner is None:
        from .execution_manager import run_process
        runner=run_process
    cancel=cancel or threading.Event();emit=emit or (lambda e:None)
    parser=GeminiEvents(model);status="failed";started=now()
    def notify(e):emit(e)
    try:
        if cancel.is_set():status="cancelled"
        else:
            with tempfile.TemporaryDirectory(prefix="YongLink-gemini-") as root:
                args,stdin,work,env=launch_config(root,node,entry,model,prompt,key)
                notify({"type":"status","status":"running"})
                status=runner(args,stdin,work,timeout,cancel,parser,notify,env=env)
                if status not in ("completed","failed","cancelled"):status="failed"
                if status=="completed" and (parser.failed or not parser.terminal or parser.final is None):status="failed"
    except Exception:status="failed"
    tokens=parser.final["tokens"] if parser.final is not None else {}
    record=usage.record_gemini(account,model,started,status,tokens)
    notify({"type":"status","status":status})
    return {"provider":"gemini-cli","model":model,"status":status,"usage_report":record}
