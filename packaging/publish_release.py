"""Create a draft release only after the exact local public gate passes.
Requires GitHub CLI (gh auth login). Does not publish a draft automatically.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]
REPO="Seyongski/YongLink"
def main():
    p=argparse.ArgumentParser()
    p.add_argument("--version",required=True)
    p.add_argument("--signtool",type=Path,required=True)
    p.add_argument("--qa-report",type=Path,required=True)
    p.add_argument("--notes",type=Path,required=True)
    p.add_argument("--public-commit",required=True,help="Exact reviewed commit in the public distribution repository")
    a=p.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+",a.version):p.error("stable version required")
    if not re.fullmatch(r"[0-9a-f]{40}",a.public_commit):p.error("exact public repository commit required")
    if not a.notes.is_file():p.error("reviewed release notes required")
    subprocess.run([sys.executable,str(ROOT/"packaging/release_gate.py"),"--version",a.version,"--signtool",str(a.signtool),"--qa-report",str(a.qa_report),"--public"],check=True,stdin=subprocess.DEVNULL)
    stem=f"YongLink-{a.version}-win-x64"; dist=ROOT/"dist"
    manifest=dist/(stem+"-release-manifest.json")
    m=json.loads(manifest.read_text(encoding="utf-8"))
    if not m["public_ready"] or m["channel"]!="stable":raise SystemExit("release is blocked")
    gh=shutil.which("gh")
    if not gh:raise SystemExit("Install official GitHub CLI and authenticate for draft upload")
    files=[dist/(stem+s) for s in ("-setup.exe","-portable.zip","-setup.exe.sha256","-portable.zip.sha256","-release-manifest.json")]
    if not all(f.is_file() for f in files):raise SystemExit("missing release assets")
    subprocess.run([gh,"release","create","v"+a.version,"--repo",REPO,"--target",a.public_commit,"--draft","--title","YongLink "+a.version,"--notes-file",str(a.notes.resolve()),*[str(f.resolve()) for f in files]],stdin=subprocess.DEVNULL,check=True)
    print("Draft created; review the public repository before publishing.")
if __name__=="__main__":main()
