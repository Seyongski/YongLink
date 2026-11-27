"""Create a distribution manifest and fail closed for a public release.

This tool never uploads or signs files. Sign the application before packaging,
then sign the installer; regenerate final artifact checksums after signing.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import zipfile

ROOT=Path(__file__).resolve().parents[1]
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("--version",required=True)
    ap.add_argument("--signtool",type=Path)
    ap.add_argument("--public",action="store_true")
    ap.add_argument("--qa-report",type=Path,help="Reviewed release-specific JSON evidence")
    a=ap.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?",a.version):ap.error("invalid version")
    stem=f"YongLink-{a.version}-win-x64"
    dist=ROOT/"dist"; stage=dist/stem
    metadata=json.loads((stage/"release-info.json").read_text(encoding="utf-8"))
    if metadata["version"]!=a.version or metadata["source_has_uncommitted_changes"]:raise SystemExit("release requires exact committed source")
    files=[dist/(stem+"-setup.exe"),dist/(stem+"-portable.zip")]
    artifacts=[]
    for p in files:
        h=sha(p)
        if Path(str(p)+".sha256").read_text(encoding="ascii").split()[0]!=h:raise SystemExit("artifact checksum mismatch")
        artifacts.append({"name":p.name,"bytes":p.stat().st_size,"sha256":h})
    with zipfile.ZipFile(files[1]) as z:
        exe=stage/"YongLink.exe"
        if hashlib.sha256(z.read(stem+"/YongLink.exe")).hexdigest()!=sha(exe):raise SystemExit("portable executable differs from stage")
        if hashlib.sha256(z.read(stem+"/YongLink.dll")).hexdigest()!=sha(stage/"YongLink.dll"):raise SystemExit("portable app DLL differs from stage")
        if json.loads(z.read(stem+"/release-info.json"))!=metadata:raise SystemExit("portable metadata mismatch")
        if z.testzip() is not None:raise SystemExit("portable ZIP corrupted")
    signatures={}
    for p in (stage/"YongLink.exe",stage/"YongLink.dll",files[0]):
        signatures[p.name]=bool(a.signtool and a.signtool.is_file() and subprocess.run([str(a.signtool.resolve()),"verify","/pa","/tw","/all",str(p)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0)
    qa={}
    if a.qa_report:qa=json.loads(a.qa_report.read_text(encoding="utf-8"))
    qa_match=qa.get("source_commit")==metadata["source_commit"] and qa.get("version")==a.version and qa.get("artifact_sha256")=={x["name"]:x["sha256"] for x in artifacts}
    gates={k:bool(qa_match and qa.get(k) is True) for k in ("backend_regression","package_smoke","clean_windows_install_reinstall_uninstall","provider_live_auth","security_review","redistribution_review","defender_scan")}
    gates["signatures_verified"]=all(signatures.values())
    ready=all(gates.values())
    manifest={"version":a.version,"channel":"stable" if ready and "-" not in a.version else "preview","source_commit":metadata["source_commit"],"runtime":metadata,"artifacts":artifacts,"signatures":signatures,"gates":gates,"public_ready":ready}
    out=dist/(stem+"-release-manifest.json")
    out.write_text(json.dumps(manifest,indent=2)+"\n",encoding="utf-8")
    print("Manifest:",out.name,"public_ready:",ready,"blocked:",[k for k,v in gates.items() if not v],flush=True)
    return 2 if a.public and not ready else 0
if __name__=="__main__":raise SystemExit(main())
