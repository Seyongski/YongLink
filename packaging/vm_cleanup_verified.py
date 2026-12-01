"""Remove only the dedicated disposable T009-B VM after a verified offline pass.

Never deletes an active VM, never deletes an unrelated VM or project files.
Save a noncredential report in docs before removing disposable guest media.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time

NAME="YongLink-T009B-QA"
CHECKS={
    "fresh VM and no development tools",
    "package SHA-256",
    "portable independent GUI, Python, SQLite, IPC, unconnected state",
    "per-user default installation and start menu registration",
    "installed package independent GUI, IPC and missing CLI handling",
    "same-version reinstall preserves actual user database",
    "uninstall registration and shortcut removal, user database retained",
}
REPO=Path(__file__).resolve().parents[1]

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--root",type=Path,required=True)
    p.add_argument("--vbox",type=Path,required=True)
    p.add_argument("--wait-seconds",type=int,default=3600)
    a=p.parse_args()
    root=a.root.resolve(strict=True)
    if root.name!=NAME or root.parent!=Path(root.anchor):raise RuntimeError("unexpected disposable root")
    marker=json.loads((root/"vm-identity.json").read_text(encoding="utf-8"))
    uid=marker["uuid"]
    if marker.get("name")!=NAME or not re.fullmatch(r"[0-9a-fA-F-]{36}",uid):raise RuntimeError("identity mismatch")
    v=str(a.vbox.resolve(strict=True))
    deadline=time.monotonic()+max(0,min(a.wait_seconds,7200))
    report=root/"host-report.json"
    while not report.is_file():
        if time.monotonic()>deadline:raise TimeoutError("no QA report; VM retained")
        time.sleep(10)
    # Atomicity: report is a small file written directly by controller.
    for i in range(5):
        try:r=json.loads(report.read_text(encoding="utf-8"));break
        except (OSError,ValueError):
            if i==4:raise
            time.sleep(2)
    g=r.get("guest_report",{})
    passed={x["name"] for x in g.get("checks",[]) if x.get("status")=="pass"}
    hashes={x.get("file"):x.get("sha256") for x in g.get("checks",[]) if x.get("name")=="package SHA-256" and x.get("status")=="pass"}
    verified=(r.get("vm")==NAME and r.get("offline_status")=="passed" and g.get("offline_status")=="passed" and g.get("preflight",{}).get("eligible") is True and CHECKS<=passed and len(hashes)==2)
    out=REPO/"docs"/"T009B_VM_RESULT.json"
    # Whitelist report fields and preserve only noncredential facts.
    evidence={"vm":NAME,"offline_status":r.get("offline_status"),"provider_live_auth":"not_tested","iso_sha256":r.get("iso_sha256"),"guest_ready":r.get("guest_ready",False),"preflight":g.get("preflight"),"checks":g.get("checks",[]),"vm_shutdown":r.get("vm_shutdown"),"cleanup":"retained"}
    if not verified:
        evidence["failure_type"]=r.get("error_type",g.get("error_type","gate_incomplete"))
        out.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
        print("BLOCKED: offline verification incomplete; VM and ISO retained for diagnosis",flush=True)
        return 2
    if r.get("vm_shutdown")!="poweroff":raise RuntimeError("guest not safely shut down; retained")
    for name,h in hashes.items():
        if not isinstance(name,str) or Path(name).name!=name:raise ValueError("invalid artifact name")
        artifact=REPO/"dist"/name
        with artifact.open("rb") as f:
            if hashlib.file_digest(f,"sha256").hexdigest()!=h:raise RuntimeError("artifact hash mismatch")
    def call(*args):
        x=subprocess.run([v,*args],stdin=subprocess.DEVNULL,capture_output=True,encoding="utf-8",errors="replace",timeout=120)
        if x.returncode:raise RuntimeError(f"VBox {args[0]} exit {x.returncode}: {x.stderr[:300]}")
        return x.stdout
    info=call("showvminfo",uid,"--machinereadable")
    if f'name="{NAME}"' not in info or 'VMState="poweroff"' not in info:raise RuntimeError("VM identity or current power state mismatch")
    cfg=json.loads(next(x.split("=",1)[1] for x in info.splitlines() if x.startswith("CfgFile=")))
    if root not in Path(cfg).resolve().parents:raise RuntimeError("VM configuration outside disposable root")
    # No external writable disk may be attached. VirtualBox Guest Additions ISO
    # is read-only and belongs to the host installation, so detach all media first.
    for line in info.splitlines():
        m=re.match(r'^"(.+)-(\d+)-(\d+)"=(.+)$',line)
        if not m:continue
        controller,port,device,value=m.groups()
        try:media=json.loads(value)
        except ValueError:continue
        if not isinstance(media,str) or media in ("none","emptydrive"):continue
        f=Path(media)
        if f.suffix.lower() not in (".vdi",".vmdk",".vhd",".vhdx",".iso",".viso",".img"):continue
        if f.suffix.lower() in (".vdi",".vmdk",".vhd",".vhdx") and root not in f.resolve().parents:raise RuntimeError("external virtual disk; refusing cleanup")
        if root not in f.resolve().parents:
            call("storageattach",uid,"--storagectl",controller,"--port",port,"--device",device,"--medium","none")
    out.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    call("unregistervm",uid,"--delete")
    if uid.lower() in call("list","vms").lower():raise RuntimeError("VM still registered")
    # Explicit allowlist: only root created for this QA, not parent or project.
    if root.exists():shutil.rmtree(root)
    if root.exists():raise RuntimeError("temporary directory remains")
    prep=REPO/"dist"/"t009b-vm-prep"
    installer=prep/"VirtualBox-7.2.22-175245-Win.exe"
    if installer.is_file():installer.unlink()
    if prep.is_dir() and not any(prep.iterdir()):prep.rmdir()
    evidence["cleanup"]="vm_unregistered_and_temp_root_removed"
    evidence["virtualbox_host_application"]="retained; removal is separate elevated operation"
    out.write_text(json.dumps(evidence,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print("PASS: verified VM stopped, unregistered, temporary ISO/disk/account/kit removed; evidence saved",flush=True)
    return 0
if __name__=="__main__":raise SystemExit(main())
