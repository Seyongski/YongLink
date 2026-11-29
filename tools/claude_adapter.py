"""Claude Code official native CLI / Console API key integration.
No subscription OAuth interception, credential collection or automatic billing fallback.
Runtime launch remains fail-closed until a reviewed executable hash is qualified.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import threading
import urllib.parse
import urllib.request
from .usage_manager import TOKEN_FIELDS, token, now

MODEL=re.compile(r"claude-[A-Za-z0-9._-]{1,150}\Z")
QUALIFIED_HASHES=frozenset()

def resolve(env=None, which=shutil.which):
    env=os.environ if env is None else env
    candidates=[which("claude.exe")]
    for key,tail in (("USERPROFILE",(".local","bin","claude.exe")),("LOCALAPPDATA",("Programs","Claude","claude.exe"))):
        if env.get(key):candidates.append(Path(env[key]).joinpath(*tail))
    for candidate in candidates:
        if candidate:
            p=Path(candidate)
            if p.is_file() and p.suffix.lower()==".exe":return str(p.resolve())
    return None

def credential(env=None):
    env=os.environ if env is None else env
    key=env.get("ANTHROPIC_API_KEY","").strip()
    if not key or len(key)>4096 or any(ord(c)<33 or ord(c)>126 for c in key):raise PermissionError("Console API key required")
    return key,"claude-key-"+hashlib.sha256(("YongLink Claude Console\0"+key).encode()).hexdigest()

def readiness(env=None,resolver=resolve):
    env=os.environ if env is None else env
    return {"cli_installed":bool(resolver(env)),"api_key_configured":bool(env.get("ANTHROPIC_API_KEY")),"execution_enabled":False,"auth_verified":False}

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs):return None

def fetch_models(key,page):
    url="https://api.anthropic.com/v1/models?"+urllib.parse.urlencode({"limit":100,**({"after_id":page} if page else {})})
    req=urllib.request.Request(url,headers={"x-api-key":key,"anthropic-version":"2023-06-01","Accept":"application/json"})
    with urllib.request.build_opener(NoRedirect(),urllib.request.ProxyHandler({})).open(req,timeout=15) as r:
        raw=r.read(2*1024*1024+1)
    if len(raw)>2*1024*1024:raise ValueError("model response too large")
    return json.loads(raw)

def discover(env=None,fetch=fetch_models,resolver=resolve):
    key,slot=credential(env);items={};page="";seen=set()
    for _ in range(10):
        data=fetch(key,page)
        if not isinstance(data,dict) or not isinstance(data.get("data"),list) or type(data.get("has_more")) is not bool:raise ValueError("invalid model response")
        for x in data["data"]:
            if not isinstance(x,dict):continue
            mid=x.get("id")
            if isinstance(mid,str) and MODEL.fullmatch(mid) and x.get("type")=="model":
                label=x.get("display_name")
                items[mid]={"id":mid,"name":label[:160] if isinstance(label,str) and label.strip() else mid}
        if not data["has_more"]:break
        page=data.get("last_id")
        if not isinstance(page,str) or not MODEL.fullmatch(page) or page in seen:raise ValueError("invalid pagination")
        seen.add(page)
    else:raise ValueError("model page limit")
    if not items:raise ValueError("no models")
    return {"account":slot,"models":list(items.values()),"execution_enabled":False,"cli_installed":bool(resolver(env)),"model_source":"official_claude_api_models_list"}

class ClaudeEvents:
    def __init__(self,model):
        self.model=model;self.text="";self.final=None;self.failed=False;self.initialized=False;self.terminal=False;self.policy_violation=False
    def deny(self):
        self.policy_violation=self.failed=True
        return {"type":"provider_error"}
    def feed(self,e):
        if not isinstance(e,dict):self.failed=True;return None
        if self.terminal:self.failed=True;return None
        kind=e.get("type")
        if kind=="system" and e.get("subtype")=="init":
            if self.initialized or e.get("model")!=self.model or not isinstance(e.get("session_id"),str):self.failed=True
            self.initialized=True
            if e.get("tools")!=[] or e.get("mcp_servers") not in (None,[]):return self.deny()
            return {"type":"progress","phase":"init"}
        if kind=="stream_event":
            event=e.get("event")
            if not isinstance(event,dict):self.failed=True;return None
            block=event.get("content_block")
            if isinstance(block,dict) and block.get("type") not in ("text","thinking","redacted_thinking"):return self.deny()
            delta=event.get("delta")
            if event.get("type")=="content_block_delta" and isinstance(delta,dict):
                if delta.get("type")=="input_json_delta":return self.deny()
                if delta.get("type")=="text_delta" and isinstance(delta.get("text"),str):
                    self.text=(self.text+delta["text"])[-65536:];return {"type":"message","text":self.text}
        if kind=="assistant":
            msg=e.get("message")
            if not isinstance(msg,dict) or not isinstance(msg.get("content"),list):self.failed=True;return None
            if e.get("error") or msg.get("model")!=self.model:self.failed=True
            if any(not isinstance(b,dict) or b.get("type") not in ("text","thinking","redacted_thinking") for b in msg["content"]):return self.deny()
            self.text="".join(b["text"] for b in msg["content"] if b.get("type")=="text" and isinstance(b.get("text"),str))[-65536:]
            return {"type":"message","text":self.text}
        if kind in ("tool_use","tool_result","user"):return self.deny()
        if kind=="result":
            self.terminal=True
            if not self.initialized or e.get("subtype")!="success" or e.get("is_error") is not False or e.get("permission_denials") not in (None,[]) or not isinstance(e.get("result"),str):self.failed=True
            usage=e.get("usage");usage=usage if isinstance(usage,dict) else {}
            self.final={k:token(usage.get("cache_read_input_tokens" if k=="cache_read_tokens" else k)) if k in ("input_tokens","output_tokens","cache_read_tokens") else None for k in TOKEN_FIELDS}
            # Anthropic's uncached input, cache creation and cache read are separate.
            self.final["cache_creation_input_tokens"]=token(usage.get("cache_creation_input_tokens"))
            if isinstance(e.get("result"),str):
                self.text=e["result"][-65536:];return {"type":"message","text":self.text}
        if kind=="error":self.failed=True
        return None

def launch_config(root,exe,model,prompt,key):
    if not isinstance(model,str) or not MODEL.fullmatch(model) or not isinstance(prompt,str) or not prompt.strip() or len(prompt)>8000 or "\0" in prompt:raise ValueError("invalid request")
    root=Path(root);home=root/"home";home.mkdir();work=root/"work";work.mkdir()
    env={k:os.environ[k] for k in ("SYSTEMROOT","WINDIR","COMSPEC","PATHEXT","TEMP","TMP","SYSTEMDRIVE","PATH") if k in os.environ}
    env.update({"ANTHROPIC_API_KEY":key,"CLAUDE_CONFIG_DIR":str(home),"HOME":str(home),"USERPROFILE":str(home),"APPDATA":str(home),"LOCALAPPDATA":str(home),"DISABLE_AUTOUPDATER":"1"})
    # No OAuth or external provider env inherited, no shell, no persisted CLI session.
    return [exe,"--bare","-p","--output-format","stream-json","--verbose","--include-partial-messages","--model",model,"--tools","","--strict-mcp-config","--disallowedTools","*","--no-session-persistence","--no-chrome","--max-turns","1"],prompt,str(work),env

def run(usage,account,model,prompt,*,approved,timeout=120,cancel=None,emit=None,env=None,resolver=resolve,runner=None,qualified=QUALIFIED_HASHES):
    if approved is not True:raise PermissionError("explicit API billing approval required")
    if type(timeout) is not int or not 5<=timeout<=900:raise ValueError("timeout")
    if not isinstance(model,str) or not MODEL.fullmatch(model) or not isinstance(prompt,str) or not prompt.strip() or len(prompt)>8000 or "\0" in prompt:raise ValueError("invalid request")
    exe=resolver(env)
    if not exe or not qualified:raise PermissionError("Claude CLI runtime qualification required")
    with open(exe,"rb") as f:digest=hashlib.file_digest(f,"sha256").hexdigest()
    if digest not in qualified:raise PermissionError("unqualified Claude CLI executable")
    key,slot=credential(env)
    if account!=slot:raise PermissionError("account changed")
    if runner is None:
        from .execution_manager import run_process
        runner=run_process
    cancel=cancel or threading.Event();emit=emit or (lambda e:None)
    parser=ClaudeEvents(model);started=now();status="failed"
    try:
        if cancel.is_set():status="cancelled"
        else:
            with tempfile.TemporaryDirectory(prefix="YongLink-claude-") as root:
                args,stdin,work,procenv=launch_config(root,exe,model,prompt,key)
                emit({"type":"status","status":"running"})
                status=runner(args,stdin,work,timeout,cancel,parser,emit,env=procenv)
                if status not in ("completed","cancelled","failed") or status=="completed" and (parser.failed or not parser.terminal or parser.final is None):status="failed"
    except Exception:status="failed"
    record=usage.record_claude(account,model,started,status,parser.final or {})
    emit({"type":"status","status":status})
    return {"provider":"claude-code","model":model,"status":status,"usage_report":record}
