"""Clean VM offline package gate. Run inside a fresh interactive Windows guest.
Never imports host provider credentials, and refuses the physical host.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))
from vm_guest_qa import preflight
from installer_smoke import installed, digest
from smoke_test import run_smoke

def sha(path):
    with path.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def checked(args,timeout=600):
    p=subprocess.run([str(a) for a in args],stdin=subprocess.DEVNULL,stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout)
    if p.returncode:raise RuntimeError(f"process failed: {Path(args[0]).name}, exit {p.returncode}")
    return p

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--setup",type=Path,default=HERE/"YongLink-0.1.0-alpha.1-win-x64-setup.exe")
    p.add_argument("--zip",type=Path,default=HERE/"YongLink-0.1.0-alpha.1-win-x64-portable.zip")
    p.add_argument("--portable",type=Path,default=HERE/"YongLink-0.1.0-alpha.1-win-x64")
    p.add_argument("--report",type=Path,default=HERE/"qa-result.json")
    a=p.parse_args()
    result={"preflight":preflight(),"checks":[],"offline_status":"failed","provider_live_auth":"not_tested"}
    def pass_check(name,**details):
        result["checks"].append({"name":name,"status":"pass",**details})
        print("PASS",name,flush=True)
    install_started=False
    stage=Path(os.environ["LOCALAPPDATA"])/"Programs/YongLink"
    try:
        if not result["preflight"]["eligible"]:raise RuntimeError("clean VM preflight failed")
        if installed() is not None or stage.exists():raise RuntimeError("existing installation; refuse QA")
        pass_check("fresh VM and no development tools")
        for file in (a.setup,a.zip):
            expected=Path(str(file)+".sha256").read_text(encoding="ascii").split()[0]
            actual=sha(file)
            if actual.lower()!=expected.lower():raise RuntimeError("package integrity failure")
            pass_check("package SHA-256",file=file.name,sha256=actual)
        run_smoke(a.portable.resolve(),HERE/"portable-profile")
        pass_check("portable independent GUI, Python, SQLite, IPC, unconnected state")
        install_flags=["/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/TASKS="]
        install_started=True
        checked([a.setup,*install_flags,"/LOG="+str(HERE/"install.log")])
        reg=installed()
        if not reg or Path(reg).resolve()!=stage.resolve():raise RuntimeError("default installation registry mismatch")
        if not (stage/"YongLink.exe").is_file():raise RuntimeError("installed exe missing")
        links=list((Path(os.environ["APPDATA"])/"Microsoft/Windows/Start Menu/Programs").rglob("YongLink.lnk"))
        if not links:raise RuntimeError("start menu shortcut missing")
        pass_check("per-user default installation and start menu registration")
        run_smoke(stage,HERE/"installed-profile")
        pass_check("installed package independent GUI, IPC and missing CLI handling")
        # Use the actual guest user profile, not the synthetic smoke profile, for persistence.
        py=stage/"runtime/python/python.exe"
        p=subprocess.run([str(py),"-I","-B","-m","tools.ui_bridge"],cwd=stage,input=json.dumps({"version":1,"action":"refresh","providers":[],"force":True})+"\n",capture_output=True,encoding="utf-8",timeout=180)
        if p.returncode or not any(json.loads(line).get("data")=={} for line in p.stdout.splitlines()):raise RuntimeError("actual-profile empty bridge failed")
        db=Path(os.environ["LOCALAPPDATA"])/"YongLink/usage.sqlite3"
        if not db.is_file():raise RuntimeError("per-user DB missing")
        with sqlite3.connect(db) as c:
            if c.execute("PRAGMA integrity_check").fetchone()[0]!="ok":raise RuntimeError("DB integrity failed")
        original=digest(db)
        checked([a.setup,*install_flags,"/LOG="+str(HERE/"reinstall.log")])
        if not installed() or not (stage/"YongLink.exe").is_file() or digest(db)!=original:raise RuntimeError("reinstall persistence failure")
        pass_check("same-version reinstall preserves actual user database")
        checked([stage/"unins000.exe","/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART"])
        if installed() is not None or (stage/"YongLink.exe").exists() or digest(db)!=original:raise RuntimeError("uninstall persistence failure")
        if any(link.exists() for link in links):raise RuntimeError("start menu shortcut remained")
        pass_check("uninstall registration and shortcut removal, user database retained")
        result["offline_status"]="passed"
    except Exception as exc:
        result["error"]=str(exc)[:400]
        result["error_type"]=type(exc).__name__
        # Do not uninstall an existing unrelated installation. This script owns only the install above.
        if install_started and installed() and Path(installed()).resolve()==stage.resolve():
            try:
                checked([stage/"unins000.exe","/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART"])
                result["failed_install_cleanup"]="done"
            except Exception as cleanup:result["failed_install_cleanup"]=type(cleanup).__name__
    finally:
        a.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("Offline status:",result["offline_status"],flush=True)
    return 0 if result["offline_status"]=="passed" else 1
if __name__=="__main__":sys.exit(main())
