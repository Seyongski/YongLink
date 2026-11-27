"""Read-only Defender custom scans, bound to exact release artifacts.
No exclusion, security policy changes or automatic remediation.
"""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from datetime import datetime, timezone

ROOT=Path(__file__).resolve().parents[1]
def sha(p):
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--version",required=True)
    p.add_argument("--defender",type=Path,required=True)
    p.add_argument("--output",type=Path,required=True)
    a=p.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[A-Za-z0-9.-]+)?",a.version):p.error("invalid version")
    exe=a.defender.resolve(strict=True)
    stem="YongLink-"+a.version+"-win-x64"
    dist=ROOT/"dist"; stage=dist/stem
    artifacts=[dist/(stem+"-setup.exe"),dist/(stem+"-portable.zip")]
    if not stage.is_dir() or not all(f.is_file() for f in artifacts):raise SystemExit("complete release required")
    results=[]
    for f in [stage,*artifacts]:
        r=subprocess.run([str(exe),"-Scan","-ScanType","3","-File",str(f.resolve()),"-DisableRemediation"],stdin=subprocess.DEVNULL,capture_output=True,timeout=600)
        s=(r.stdout+r.stderr).decode("utf-8",errors="replace")
        # Explicit clean result, not merely process exit 0.
        clean=r.returncode==0 and "found no threats" in s.lower()
        results.append({"name":f.name,"exit":r.returncode,"clean":clean})
        print(f.name,"exit",r.returncode,"explicit clean result",clean,flush=True)
    result={"version":a.version,"scan_utc":datetime.now(timezone.utc).isoformat(),"artifact_sha256":{f.name:sha(f) for f in artifacts},"scan_results":results,"defender_scan":all(x["clean"] for x in results)}
    a.output.write_text(json.dumps(result,indent=2)+"\n",encoding="utf-8")
    return 0 if result["defender_scan"] else 2
if __name__=="__main__":raise SystemExit(main())
