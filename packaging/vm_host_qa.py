"""Drive the isolated T009-B offline QA VM via VirtualBox. No host auth data.
Requires an existing dedicated VM identity marker and verified official ISO.
The VM is shut down after the offline test; it is not deleted before full gate review.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import time

EXPECTED="a61adeab895ef5a4db436e0a7011c92a2ff17bb0357f58b13bbc4062e535e7b9"
VM_NAME="YongLink-T009B-QA"
USER="YongLinkQA"
GUEST=r"C:\YongLinkQA"
VERSION="0.1.0-alpha.1"
BASE=f"YongLink-{VERSION}-win-x64"

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--root",type=Path,required=True)
    ap.add_argument("--vbox",type=Path,required=True)
    ap.add_argument("--report",type=Path,required=True)
    ap.add_argument("--resume",action="store_true",help="Resume an existing running QA guest without reinstalling Windows")
    a=ap.parse_args()
    root=a.root.resolve(strict=True)
    if root.name!=VM_NAME:raise ValueError("dedicated VM root required")
    identity=json.loads((root/"vm-identity.json").read_text(encoding="utf-8"))
    uid=identity["uuid"]
    if identity["name"]!=VM_NAME or not re.fullmatch(r"[0-9a-fA-F-]{36}",uid):raise ValueError("unexpected VM identity")
    v=str(a.vbox.resolve(strict=True))
    iso=root/"Win11EnterpriseEval.iso"
    kit=root/"kit"
    pwd=root/"guest-password.txt"
    result={"vm":VM_NAME,"offline_status":"not_run","provider_live_auth":"not_tested","vm_shutdown":"not_run"}
    def log(msg):print(msg,flush=True)
    def run(*args,timeout=60,check=True):
        p=subprocess.run([v,*map(str,args)],stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=timeout)
        if check and p.returncode:raise RuntimeError(f"VBox {args[0]} failed: {p.returncode} {p.stderr[:400]}")
        return p
    def info():return run("showvminfo",uid,"--machinereadable").stdout
    def state():return re.search(r'(?m)^VMState="([^"]+)"',info()).group(1)
    def guest(sub,*args,timeout=90,check=True):
        return run("guestcontrol",uid,sub,"--username="+USER,"--passwordfile="+str(pwd),*args,timeout=timeout,check=check)
    def exe(path,*args,timeout=90,check=True):
        return guest("run","--exe="+path,"--profile","--wait-stdout","--wait-stderr","--timeout="+str(int(timeout*1000)-2000),"--",*args,timeout=timeout,check=check)
    started=False
    try:
        data=info()
        if f'name="{VM_NAME}"' not in data or "YongLink-T009B-QA" not in next(x for x in data.splitlines() if x.startswith("CfgFile=")):raise RuntimeError("VM identity mismatch")
        if state() not in (("running","poweroff") if a.resume else ("poweroff",)):raise RuntimeError("unexpected VM power state")
        cfg=next(x.split("=",1)[1] for x in data.splitlines() if x.startswith("CfgFile="))
        if root not in Path(json.loads(cfg)).resolve().parents:raise RuntimeError("VM configuration outside dedicated root")
        memory=re.search(r"Memory available:\s*(\d+) MByte",run("list","hostinfo").stdout)
        if not a.resume and (not memory or int(memory.group(1))<8192):raise RuntimeError("host has less than 8 GiB available; VM start blocked")
        if a.resume and not pwd.is_file():raise RuntimeError("existing guest password marker missing")
        if not a.resume and pwd.exists():raise RuntimeError("previous install credential marker exists; inspect instead of replaying")
        # Do not attach any unverified media.
        if not iso.is_file():raise RuntimeError("verified ISO not present")
        if a.resume:
            # Existing guest disk is already installed from the verified image.
            # No ISO is reattached; verify prior installation evidence instead.
            prior=[]
            for record in root.glob("host-report*.json"):
                try: prior.append(json.loads(record.read_text(encoding="utf-8")))
                except (OSError,ValueError):pass
            if not any(r.get("vm")==VM_NAME and r.get("iso_sha256")==EXPECTED for r in prior):
                raise RuntimeError("missing previously verified ISO evidence")
            actual=EXPECTED
        else:
            with iso.open("rb") as f:actual=hashlib.file_digest(f,"sha256").hexdigest()
            if actual!=EXPECTED:raise RuntimeError("ISO hash mismatch")
        result["iso_sha256"]=actual
        log("PASS prior verified ISO evidence (existing installed guest)" if a.resume else "PASS official ISO hash")
        if not a.resume:
            detected=run("unattended","detect","--iso="+str(iso),timeout=100).stdout
            log("Unattended detect: "+detected[:1200])
            if "Windows" not in detected and "windows" not in detected:raise RuntimeError("Windows image not detected")
            pwd.write_text("YLqa!"+secrets.token_urlsafe(24)+"7a",encoding="ascii")
        for name in (BASE+"-setup.exe",BASE+"-portable.zip"):
            file=kit/name
            expected=Path(str(file)+".sha256").read_text(encoding="ascii").split()[0]
            with file.open("rb") as f:
                if hashlib.file_digest(f,"sha256").hexdigest()!=expected:raise RuntimeError("QA package hash mismatch")
        if not a.resume:
            ga=a.vbox.resolve().parent/"VBoxGuestAdditions.iso"
            if not ga.is_file():raise RuntimeError("Guest Additions ISO missing")
            run("unattended","install",uid,"--iso="+str(iso),"--user="+USER,"--user-password-file="+str(pwd),"--admin-password-file="+str(pwd),"--full-user-name=YongLink QA","--hostname=yonglink-qa.test","--locale=en_US","--country=US","--install-additions","--additions-iso="+str(ga),"--start-vm=headless",timeout=180)
            started=True
            log("VM unattended Windows setup started")
        else:
            log("Resuming existing Windows installation; no reinstall or password change")
            if state()=="poweroff":run("startvm",uid,"--type","gui",timeout=90)
        # Poll only this VM. This is a bounded synchronous test runner.
        deadline=time.monotonic()+(3600 if a.resume else 1800)
        last=0
        while time.monotonic()<deadline:
            if state() not in ("running","starting"):raise RuntimeError("guest stopped during installation")
            try:
                p=exe(r"C:\Windows\System32\whoami.exe",timeout=15,check=False)
                q=exe(r"C:\Windows\System32\quser.exe",timeout=15,check=False) if p.returncode==0 else None
                if p.returncode==0 and q is not None and q.returncode==0 and USER.lower() in q.stdout.lower():
                    result["guest_ready"]=True
                    log("PASS Guest Additions, guest local account and interactive desktop")
                    break
            except (OSError,subprocess.TimeoutExpired,RuntimeError):pass
            if time.monotonic()-last>60:
                log("Waiting for guest Windows setup / Guest Additions")
                last=time.monotonic()
            time.sleep(12)
        else:raise TimeoutError("guest setup or interactive desktop not ready")
        guest("mkdir","--parents",GUEST)
        for p in sorted(kit.iterdir()):
            if p.is_file():guest("copyto",str(p),GUEST+"\\"+p.name,timeout=300)
        log("Guest QA kit transferred (no host credentials)")
        exe(r"C:\Windows\System32\tar.exe","-xf",GUEST+"\\"+BASE+"-portable.zip","-C",GUEST,timeout=180)
        py=GUEST+"\\"+BASE+r"\runtime\python\python.exe"
        # Interactive scheduled task uses the newly-created guest user only.
        task="YongLinkQA-CleanPackage"
        task_action=f'"{py}" -I -B "{GUEST}\\vm_guest_full_qa.py"'
        exe(r"C:\Windows\System32\schtasks.exe","/Create","/TN",task,"/TR",task_action,"/SC","ONCE","/ST","00:00","/RU",USER,"/IT","/F")
        exe(r"C:\Windows\System32\schtasks.exe","/Run","/TN",task)
        log("Interactive clean VM package verification launched")
        deadline=time.monotonic()+1800
        while time.monotonic()<deadline:
            p=guest("stat",GUEST+r"\qa-result.json",timeout=20,check=False)
            if p.returncode==0:
                guest("copyfrom",GUEST+r"\qa-result.json",str(root/"guest-report.json"),timeout=60)
                try:
                    report=json.loads((root/"guest-report.json").read_text(encoding="utf-8"))
                    result["guest_report"]=report
                    result["offline_status"]=report["offline_status"]
                    log("Guest offline verification: "+result["offline_status"])
                    break
                except (ValueError,KeyError):pass
            time.sleep(8)
        else:raise TimeoutError("guest QA report not produced")
        exe(r"C:\Windows\System32\schtasks.exe","/Delete","/TN",task,"/F",check=False)
    except Exception as exc:
        result["error_type"]=type(exc).__name__
        result["error"]=str(exc)[:600]
        log("BLOCKED "+result["error"])
    finally:
        # Never power off another VM. Ask the guest to shut down normally.
        try:
            current=state()
            if current=="running" and result.get("offline_status")=="passed":
                if pwd.exists():
                    try:exe(r"C:\Windows\System32\shutdown.exe","/s","/t","0",timeout=30,check=False)
                    except Exception:pass
                # ACPI power-button is graceful, not hard poweroff.
                if state()=="running":run("controlvm",uid,"acpipowerbutton",check=False)
                end=time.monotonic()+120
                while state()=="running" and time.monotonic()<end:time.sleep(5)
            result["vm_shutdown"]=state()
        except Exception as e:result["vm_shutdown"]="unknown: "+type(e).__name__
        # Leave the dedicated VM stopped for the remaining real-account gate.
        # Local guest password is not committed; it remains only in its disposable root.
        a.report.parent.mkdir(parents=True,exist_ok=True)
        temp=a.report.with_suffix(".tmp")
        temp.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        temp.replace(a.report)
        log("QA report: "+str(a.report))
        log("Final guest power state: "+result["vm_shutdown"])
    return 0 if result["offline_status"]=="passed" and result["vm_shutdown"]=="poweroff" else 2
if __name__=="__main__":raise SystemExit(main())
