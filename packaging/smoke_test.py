"""Isolated same-machine package QA, not a substitute for a clean Windows VM."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

def clean_env(root):
    drop=("BANG","YONGLINK","PYTHON","DOTNET","CODEX","GEMINI","GOOGLE","ANTHROPIC","OPENAI","AGY")
    env={k:v for k,v in os.environ.items() if not k.upper().startswith(drop)}
    for sub in ("Local","Roaming","User","Temp"):
        (root/sub).mkdir(parents=True,exist_ok=True)
    system=os.environ["SystemRoot"]
    env.update(PATH=str(Path(system)/"System32")+";"+system,LOCALAPPDATA=str(root/"Local"),USERPROFILE=str(root/"User"),HOME=str(root/"User"),APPDATA=str(root/"Roaming"),TEMP=str(root/"Temp"),TMP=str(root/"Temp"),DOTNET_ROOT=str(root/"missing-dotnet"),DOTNET_MULTILEVEL_LOOKUP="0")
    return env

def run_smoke(stage,root):
    env=clean_env(root)
    py=stage/"runtime/python/python.exe"
    def run(args,req=None):
        kwargs={"input":json.dumps(req)+"\n"} if req is not None else {"stdin":subprocess.DEVNULL}
        p=subprocess.run([str(py),"-I","-B",*args],cwd=stage,env=env,encoding="utf-8",capture_output=True,timeout=300,**kwargs)
        if p.returncode:raise RuntimeError("bundled Python failed: "+p.stderr[:300])
        return p.stdout
    assert run(["-c","import sqlite3,ssl,tools.ui_bridge;print('OK')"]).strip()=="OK"
    print("PASS bundled Python/SQLite/SSL/IPC imports",flush=True)
    def call(req):
        rows=[json.loads(x) for x in run(["-m","tools.ui_bridge"],dict(version=1,**req)).splitlines()]
        assert rows[-1]["type"]=="done"
        return rows[0]
    assert call({"action":"refresh","providers":[],"force":True})["data"]=={}
    data=call({"action":"refresh","providers":["codex","antigravity-cli"],"force":True})["data"]
    assert all(x["status"]=="unavailable" and x["snapshot"] is None for x in data.values())
    assert call({"action":"history","providers":[]})["items"]==[]
    db=root/"Local/YongLink/usage.sqlite3";assert db.is_file()
    print("PASS no-provider default, missing CLI, SQLite outside installation, no auth/inference",flush=True)
    exe=stage/"YongLink.exe"
    p=subprocess.run([str(exe),"--self-test"],cwd=stage,env=env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=300)
    report=stage/"self-test-result.txt"
    try:
        value=report.read_text(encoding="utf-8");print(value,flush=True)
        assert p.returncode==0 and value.startswith("PASS:")
    finally:
        if report.exists():report.unlink()
    print("PASS standalone GUI",flush=True)
    return db

def main():
    p=argparse.ArgumentParser();p.add_argument("source",type=Path);p.add_argument("--temp-root",type=Path);a=p.parse_args()
    with tempfile.TemporaryDirectory(prefix="YongLink QA 한글 ",dir=a.temp_root) as d:
        root=Path(d)
        if a.source.suffix.lower()==".zip":
            with zipfile.ZipFile(a.source) as z:
                for n in z.namelist():
                    if Path(n).is_absolute() or ".." in Path(n).parts:raise ValueError("unsafe archive")
                z.extractall(root/"extract")
            stage=next((root/"extract").iterdir())
        else:
            stage=root/"YongLink 설치 파일"
            shutil.copytree(a.source,stage)
        run_smoke(stage,root/"profile")
        print("PASS relocated Korean/space path, system-only PATH",flush=True)
if __name__=="__main__":main()
