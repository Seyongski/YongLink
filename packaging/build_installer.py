"""Compile the per-user installer from a standalone staging directory."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
from signing import signing_args, signer

ROOT=Path(__file__).resolve().parents[1]
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--version",default="0.1.0-alpha.1")
    p.add_argument("--compiler",type=Path,required=True)
    signing_args(p)
    a=p.parse_args()
    sign=signer(a)
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?",a.version):p.error("invalid version")
    dist=ROOT/"dist"
    stage=dist/f"YongLink-{a.version}-win-x64"
    if not (stage/"runtime/python/python.exe").is_file() or not (stage/"release-info.json").is_file():p.error("complete stage required")
    if not a.compiler.is_file():p.error("ISCC not found")
    subprocess.run([str(a.compiler.resolve()),f"/DStageDir={stage}",f"/DReleaseVersion={a.version}",f"/DOutputDir={dist}",str(ROOT/"packaging/YongLink.iss")],stdin=subprocess.DEVNULL,check=True)
    out=dist/f"YongLink-{a.version}-win-x64-setup.exe"
    if sign:sign(out)
    with out.open("rb") as f:sha=hashlib.file_digest(f,"sha256").hexdigest()
    (dist/(out.name+".sha256")).write_text(sha+"  "+out.name+"\n",encoding="ascii")
    print("INSTALLER",out.name,out.stat().st_size,sha,flush=True)
if __name__=="__main__":main()
