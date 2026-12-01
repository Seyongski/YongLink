"""Candidate snapshot, Windows Sandbox preparation, and explicit FF merge gate.

The guest report is NOT a cryptographic attestation: tested code can manipulate it.
The user must independently inspect the sandbox result and final diff, then approve.
No host build/test of AI-generated code is performed here.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import xml.etree.ElementTree as ET
from .worktree_review import git, patch_paths

def identity(repo, candidate, base):
    repo=Path(repo).resolve(strict=True);candidate=Path(candidate).resolve(strict=True)
    if repo==candidate or git(repo,"status","--porcelain","--untracked-files=normal"):raise ValueError("Clean original required")
    if git(repo,"rev-parse","HEAD").decode().strip()!=base or git(candidate,"rev-parse","HEAD").decode().strip()!=base:raise ValueError("Base changed")
    if git(repo,"rev-parse","--show-toplevel").decode().strip().replace("\\","/").casefold()!=repo.as_posix().casefold():raise ValueError("Repository root required")
    if Path(os.fsdecode(git(repo,"rev-parse","--path-format=absolute","--git-common-dir").strip())).resolve()!=Path(os.fsdecode(git(candidate,"rev-parse","--path-format=absolute","--git-common-dir").strip())).resolve():raise ValueError("Candidate not linked")
    listed=[Path(os.fsdecode(x[len(b"worktree "):])).resolve() for x in git(repo,"worktree","list","--porcelain","-z").split(b"\x00") if x.startswith(b"worktree ")]
    if candidate not in listed or b"detached" not in git(candidate,"worktree","list","--porcelain","-z").split(b"\x00"):raise ValueError("Worktree required")
    # A candidate itself must be detached, not merely another detached worktree in the list.
    if git(candidate,"rev-parse","--abbrev-ref","HEAD").strip()!=b"HEAD":raise ValueError("Candidate must be detached")
    if git(candidate,"diff","--cached","--name-only") or git(candidate,"ls-files","--others","--exclude-standard"):raise ValueError("Unexpected candidate files")
    diff=git(candidate,"diff","--no-ext-diff","--no-textconv","--binary","HEAD")
    names=patch_paths(repo,diff)
    git(candidate,"diff","--check")
    return repo,candidate,diff,hashlib.sha256(diff).hexdigest(),names

def sandbox_available():
    if os.name!="nt":return False
    return (Path(os.environ.get("WINDIR","C:/Windows"))/"System32"/"WindowsSandbox.exe").is_file()

# The guest uses only explicit fixed build/test profiles, never a model-supplied shell command.
GUEST = r'''import compileall, hashlib, json, os, pathlib, shutil, subprocess, sys, time
root=pathlib.Path(r"C:\YongLinkInput")
out=pathlib.Path(r"C:\YongLinkResult")
config=json.loads((root/"config.json").read_text(encoding="utf-8"))
work=pathlib.Path.home()/"YongLinkCandidate"
report={"base":config["base"],"sha256":config["sha256"],"profile":config["profile"],"steps":[],"passed":False}
try:
    shutil.copytree(root/"source",work)
    python=sys.executable
    if config["profile"]=="python":
        commands=[[python,"-I","-m","compileall","-q","."],[python,"-I","-c","import sys,unittest,os; sys.path.insert(0,os.getcwd()); suite=unittest.defaultTestLoader.discover('tests'); result=unittest.TextTestRunner(verbosity=2).run(suite); sys.exit(0 if result.testsRun>0 and result.wasSuccessful() else 1)"]]
    elif config["profile"]=="dotnet":
        dotnet=r"C:\YongLinkDotnet\dotnet.exe"
        commands=[[dotnet,"build","--no-restore","--nologo"],[dotnet,"test","--no-restore","--nologo"]]
    else:raise ValueError("profile")
    for i,args in enumerate(commands):
        with (out/("step-"+str(i)+".log")).open("wb") as f:
            p=subprocess.run(args,cwd=work,stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,timeout=180)
        report["steps"].append({"index":i,"exit":p.returncode})
        if p.returncode:break
    report["passed"]=len(report["steps"])==len(commands) and all(x["exit"]==0 for x in report["steps"])
except Exception as e:report["error"]=type(e).__name__
finally:
    (out/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
    print(json.dumps(report,indent=2))
    input("Review results; close Sandbox when done.")
'''

def prepare(repo,candidate,base,python_runtime,*,profile="python",dotnet_runtime=None,root=None):
    repo,candidate,diff,digest,names=identity(repo,candidate,base)
    if profile not in ("python","dotnet"):raise ValueError("Profile")
    py=Path(python_runtime).resolve(strict=True)
    if not (py/"python.exe").is_file():raise ValueError("Trusted Python runtime directory required")
    dn=None
    if profile=="dotnet":
        dn=Path(dotnet_runtime).resolve(strict=True)
        if not (dn/"dotnet.exe").is_file():raise ValueError("Trusted .NET SDK directory required")
    parent=Path(root or tempfile.gettempdir()).resolve(strict=True)
    if parent==repo or repo in parent.parents or parent==candidate or candidate in parent.parents:raise ValueError("External validation directory required")
    folder=Path(tempfile.mkdtemp(prefix="YongLink-validation-",dir=parent));inp=folder/"input";out=folder/"result"
    inp.mkdir();out.mkdir();source=inp/"source";source.mkdir()
    try:
        entries=git(candidate,"ls-files","--stage","-z").split(b"\x00")
        total=0;count=0;manifest={};folded=set()
        for raw in entries:
            if not raw:continue
            meta,name=raw.split(b"\t",1)
            if meta.split()[0] not in (b"100644",b"100755") or meta.split()[-1]!=b"0":raise ValueError("Unsupported tree entry")
            relative=Path(os.fsdecode(name));src=candidate/relative
            if relative.is_absolute() or ".." in relative.parts or src.is_symlink() or not src.is_file() or candidate not in src.resolve().parents:raise ValueError("Unsafe snapshot path")
            for part in (src,*src.parents):
                if part==candidate:break
                info=part.lstat()
                if part.is_symlink() or getattr(info,"st_file_attributes",0)&stat.FILE_ATTRIBUTE_REPARSE_POINT:
                    raise ValueError("Snapshot reparse point")
            info=src.stat()
            if info.st_nlink!=1:raise ValueError("Snapshot hardlink")
            count+=1;total+=info.st_size
            if count>5000 or total>64*1024*1024:raise ValueError("Snapshot limit")
            with src.open("rb") as f:raw=f.read(info.st_size+1)
            if len(raw)!=info.st_size:raise ValueError("Snapshot size changed")
            key=relative.as_posix()
            if key.casefold() in folded:raise ValueError("Snapshot case collision")
            folded.add(key.casefold())
            manifest[key]={"size":len(raw),"sha256":hashlib.sha256(raw).hexdigest()}
            dst=source/relative;dst.parent.mkdir(parents=True,exist_ok=True);dst.write_bytes(raw)
        if identity(repo,candidate,base)[3]!=digest:raise ValueError("Candidate changed")
        manifest_raw=json.dumps(manifest,sort_keys=True,separators=(",",":"),ensure_ascii=True).encode()
        snapshot_sha=hashlib.sha256(manifest_raw).hexdigest()
        (inp/"manifest.json").write_bytes(manifest_raw)
        (inp/"config.json").write_text(json.dumps({"base":base,"sha256":digest,"profile":profile,"snapshot_sha256":snapshot_sha}),encoding="utf-8")
        (inp/"runner.py").write_text(GUEST,encoding="utf-8")
        config=ET.Element("Configuration")
        for name,value in (("Networking","Disable"),("VGpu","Disable"),("ClipboardRedirection","Disable"),("PrinterRedirection","Disable"),("AudioInput","Disable"),("VideoInput","Disable")):ET.SubElement(config,name).text=value
        maps=ET.SubElement(config,"MappedFolders")
        for host,guest,readonly in [(inp,r"C:\YongLinkInput",True),(out,r"C:\YongLinkResult",False),(py,r"C:\YongLinkPython",True)]+([(dn,r"C:\YongLinkDotnet",True)] if dn else []):
            item=ET.SubElement(maps,"MappedFolder");ET.SubElement(item,"HostFolder").text=str(host);ET.SubElement(item,"SandboxFolder").text=guest;ET.SubElement(item,"ReadOnly").text=str(readonly).lower()
        logon=ET.SubElement(config,"LogonCommand")
        ET.SubElement(logon,"Command").text=r'C:\YongLinkPython\python.exe C:\YongLinkInput\runner.py'
        wsb=folder/"validate.wsb";ET.ElementTree(config).write(wsb,encoding="utf-8",xml_declaration=True)
        return {"config":str(wsb),"report":str(out/"report.json"),"base":base,"sha256":digest,"profile":profile,"snapshot_sha256":snapshot_sha,"snapshot_files":count,"snapshot_bytes":total,"sandbox_available":sandbox_available(),"status":"prepared_not_run"}
    except Exception:
        shutil.rmtree(folder,ignore_errors=True);raise

def review(repo,candidate,base,report):
    repo,candidate,diff,digest,names=identity(repo,candidate,base)
    path=Path(report)
    if path.stat().st_size>65536:raise ValueError("Report size")
    raw=path.read_bytes()
    if len(raw)>65536:raise ValueError("Report size")
    data=json.loads(raw.decode("utf-8"))
    if data.get("base")!=base or data.get("sha256")!=digest or data.get("profile") not in ("python","dotnet") or data.get("passed") is not True or data.get("steps")!=[{"index":0,"exit":0},{"index":1,"exit":0}]:
        raise ValueError("Candidate validation report missing or failed")
    return {"base":base,"sha256":digest,"diff":diff.decode("utf-8","strict"),"files":names,"report_sha256":hashlib.sha256(raw).hexdigest(),"profile":data["profile"]}

def merge(repo,candidate,base,report,*,approved=False,reviewed=False,expected_diff=None,expected_report=None):
    if approved is not True or reviewed is not True:raise PermissionError("Independent review and explicit merge approval required")
    r=review(repo,candidate,base,report)
    if r["sha256"]!=expected_diff or r["report_sha256"]!=expected_report:raise ValueError("Approved evidence changed")
    repo,candidate,diff,digest,names=identity(repo,candidate,base)
    if digest!=expected_diff:raise ValueError("Candidate changed")
    # User-selected clean original and exact reviewed diff only. Do not push.
    # Commit on detached worktree, check parent and committed diff, then FF.
    git(candidate,"add","--",*names)
    try:
        if hashlib.sha256(git(candidate,"diff","--cached","--no-ext-diff","--no-textconv","--binary","HEAD")).hexdigest()!=digest:raise ValueError("Index changed")
        git(candidate,"commit","-m","YongLink reviewed candidate")
    except Exception:
        git(candidate,"reset","--mixed","HEAD")
        raise
    commit=git(candidate,"rev-parse","HEAD").decode().strip()
    if git(candidate,"rev-parse","HEAD^").decode().strip()!=base or hashlib.sha256(git(candidate,"diff","--no-ext-diff","--no-textconv","--binary",base,commit)).hexdigest()!=digest:raise ValueError("Committed diff mismatch")
    if git(repo,"rev-parse","HEAD").decode().strip()!=base or git(repo,"status","--porcelain","--untracked-files=normal"):raise ValueError("Original changed; no merge")
    git(repo,"merge","--ff-only",commit)
    if git(repo,"rev-parse","HEAD").decode().strip()!=commit:raise RuntimeError("Merge not confirmed")
    return {"status":"merged","commit":commit,"pushed":False}
