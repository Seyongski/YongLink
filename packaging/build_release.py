"""Build a reproducible standalone Windows x64 staging directory and portable ZIP.
Build dependencies are not copied from the host. Python archive pinned by official SHA256.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from signing import signing_args, signer

ROOT=Path(__file__).resolve().parents[1]
VERSION="0.1.0-alpha.3"
PY_VERSION="3.14.10"
PY_SHA="90905e64a840557d8c1bc4f5b74db3d7ee85e3ffb217611cac1c7813acea4159"
PY_URL=f"https://www.python.org/ftp/python/{PY_VERSION}/python-{PY_VERSION}-embed-amd64.zip"

def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def copy_runtime_notices(stage):
    """Copy exact published runtime-pack notices, not notices from an unrelated SDK."""
    deps=json.loads((stage/"YongLink.deps.json").read_text(encoding="utf-8-sig"))
    assets=json.loads((ROOT/"desktop/obj/project.assets.json").read_text(encoding="utf-8-sig"))
    runtime_versions={}
    for key in deps["libraries"]:
        if not key.startswith("runtimepack."):continue
        package,version=key[len("runtimepack."):].split("/",1)
        if package.lower() not in ("microsoft.netcore.app.runtime.win-x64","microsoft.windowsdesktop.app.runtime.win-x64","microsoft.aspnetcore.app.runtime.win-x64"):continue
        source=next((Path(folder)/package.lower()/version for folder in assets["packageFolders"] if (Path(folder)/package.lower()/version).is_dir()),None)
        if source is None:raise RuntimeError("runtime pack missing for notices")
        target=stage/"licenses"/package
        target.mkdir(parents=True,exist_ok=True)
        files=[p for p in source.iterdir() if p.is_file() and ("license" in p.name.lower() or "notice" in p.name.lower())]
        if not any("license" in p.name.lower() for p in files):raise RuntimeError("runtime pack license missing")
        if package.lower().startswith("microsoft.netcore") and not any("notice" in p.name.lower() for p in files):raise RuntimeError("core runtime third-party notice missing")
        for p in files:shutil.copy2(p,target/p.name)
        runtime_versions[package]=version
    if len(runtime_versions)!=3:raise RuntimeError("expected core, desktop and ASP.NET runtime packs")
    return runtime_versions

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--version",default=VERSION)
    signing_args(ap)
    a=ap.parse_args()
    sign=signer(a)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?",a.version):ap.error("invalid version")
    dist=ROOT/"dist"
    stage=dist/("YongLink-"+a.version+"-win-x64")
    if stage.exists():raise SystemExit(f"staging already exists; use a fresh version or remove only the old staging folder: {stage}")
    cache=dist/"downloads";cache.mkdir(parents=True,exist_ok=True)
    archive=cache/Path(PY_URL).name
    if not archive.exists():
        part=archive.with_suffix(".partial")
        with urllib.request.urlopen(PY_URL,timeout=60) as r,part.open("wb") as f:shutil.copyfileobj(r,f)
        if sha(part)!=PY_SHA:raise SystemExit("Python SHA256 mismatch")
        part.replace(archive)
    if sha(archive)!=PY_SHA:raise SystemExit("cached Python SHA256 mismatch")
    subprocess.run(["dotnet","publish",str(ROOT/"desktop/YongLink.Desktop.csproj"),"-c","Release","-r","win-x64","--self-contained","true","-p:PublishTrimmed=false","-p:PublishSingleFile=false","-p:DebugType=None","-p:DebugSymbols=false","-p:Version="+a.version,"-p:RuntimeFrameworkVersion=10.0.15","-o",str(stage),"--nologo"],check=True)
    runtime_versions=copy_runtime_notices(stage)
    if any(v!="10.0.15" for v in runtime_versions.values()):raise RuntimeError("unexpected runtime patch")
    if sign:
        for name in ("YongLink.dll","YongLink.exe"):sign(stage/name)
    py=stage/"runtime"/"python";py.mkdir(parents=True)
    with zipfile.ZipFile(archive) as z:
        for n in z.namelist():
            if Path(n).is_absolute() or ".." in Path(n).parts:raise ValueError("unsafe runtime path")
        z.extractall(py)
    # Explicit relative import root; never load global site packages or host PYTHONPATH.
    (py/"python314._pth").write_text("python314.zip\n.\n..\\..\n",encoding="ascii")
    shutil.copy2(ROOT/"packaging/PORTABLE_README.txt",stage/"START_HERE.txt")
    # No local user settings, DB, secrets, cache, or debug reports are released.
    for p in stage.rglob("*"):
        if p.is_file() and (p.suffix.lower() in (".db",".sqlite3",".log",".pdb",".pyc",".pem",".key") or p.name.lower() in ("auth.json","credentials.json","desktop-settings.json","self-test-result.txt","shortcut-result.txt")):
            raise ValueError(f"unexpected staged file: {p.name}")
    if not (stage/"YongLink.exe").is_file() or not (py/"python.exe").is_file():raise RuntimeError("missing runtime")
    metadata={"version":a.version,"architecture":"win-x64","python":PY_VERSION,"python_sha256":PY_SHA,"dotnet":"self-contained net10.0-windows","dotnet_runtime_packs":runtime_versions,"source_commit":subprocess.check_output(["git","rev-parse","HEAD"],cwd=ROOT,text=True,stdin=subprocess.DEVNULL).strip(),"source_has_uncommitted_changes":bool(subprocess.check_output(["git","status","--porcelain"],cwd=ROOT,text=True,stdin=subprocess.DEVNULL).strip())}
    (stage/"release-info.json").write_text(json.dumps(metadata,indent=2)+"\n",encoding="utf-8")
    out=dist/(stage.name+"-portable.zip")
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for p in sorted(stage.rglob("*")):
            if p.is_file():z.write(p,Path(stage.name)/p.relative_to(stage))
    (dist/(out.name+".sha256")).write_text(sha(out)+"  "+out.name+"\n",encoding="ascii")
    print("STAGE",stage,"ZIP",out.name,"bytes",out.stat().st_size,"sha256",sha(out),flush=True)
if __name__=="__main__":main()
