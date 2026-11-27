"""Gemini CLI compatibility readiness. No authentication or model request is made.
Personal Google subscription requests were discontinued June 18, 2026.
The supported key/enterprise route must be explicitly authorized and tested before execution.
"""
import os
from pathlib import Path
import shutil
import json

def resolve(environ=None, which=shutil.which):
    env=os.environ if environ is None else environ
    node=which("node.exe") or which("node")
    if not node and env.get("ProgramFiles"):
        p=Path(env["ProgramFiles"])/"nodejs"/"node.exe"
        if p.is_file():node=str(p)
    # Official npm package entry; never execute a .cmd shim or invoke a shell.
    roots=[]
    if env.get("APPDATA"):roots.append(Path(env["APPDATA"])/"npm")
    if env.get("NPM_CONFIG_PREFIX"):roots.append(Path(env["NPM_CONFIG_PREFIX"]))
    if node:roots.append(Path(node).parent)
    found=which("gemini.cmd") or which("gemini")
    if found:roots.append(Path(found).parent)
    for root in roots:
        package=root/"node_modules"/"@google"/"gemini-cli"
        manifest=package/"package.json"
        try:
            if manifest.stat().st_size>2*1024*1024:continue
            data=json.loads(manifest.read_text(encoding="utf-8"))
            if data.get("name")!="@google/gemini-cli":continue
            bin=data.get("bin")
            entry=bin.get("gemini") if isinstance(bin,dict) else bin
            if not isinstance(entry,str):continue
            p=(package/entry).resolve()
            if package.resolve() not in p.parents or not p.is_file() or p.suffix not in (".js",".mjs",".cjs"):continue
            return node,str(p),str(data.get("version",""))
        except (OSError,ValueError,TypeError):continue
    return node,None,None

def readiness(environ=None, which=shutil.which):
    env=os.environ if environ is None else environ
    node,entry,version=resolve(env,which)
    # Only presence booleans; never return credentials or inspect saved authentication.
    return {"node_installed":bool(node),"cli_installed":bool(entry),"version":version,
            "api_key_configured":bool(env.get("GEMINI_API_KEY")),
            "personal_subscription_supported":False,
            "execution_enabled":False,
            "reason":"requires_supported_credentials_and_live_safety_validation"}
