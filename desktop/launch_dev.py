"""Launch an already built development UI using the current Python interpreter."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

if __name__ == "__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--output",type=Path,default=Path(__file__).resolve().parent/"bin"/"t008-logos")
    p.add_argument("--agy",type=Path)
    p.add_argument("--shortcut",action="store_true")
    p.add_argument("--shortcut-dir",type=Path)
    a=p.parse_args()
    exe=a.output.resolve()/"YongLink.exe"
    if not exe.is_file():
        p.error("Build the WPF desktop project first.")
    env=dict(os.environ,YONGLINK_PYTHON_EXE=sys.executable)
    if a.agy:
        if not a.agy.is_file():p.error("Antigravity CLI path not found.")
        env["YONGLINK_AGY_EXE"]=str(a.agy.resolve())
    if a.shortcut:
        args=[str(exe),"--create-shortcut"]
        if a.shortcut_dir:args+=["--shortcut-dir",str(a.shortcut_dir.resolve())]
        r=subprocess.run(args,env=env,timeout=20)
        print((exe.parent/"shortcut-result.txt").read_text(encoding="utf-8"))
        sys.exit(r.returncode)
    process=subprocess.Popen([str(exe)],cwd=str(exe.parent),env=env,stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
        creationflags=subprocess.DETACHED_PROCESS|subprocess.CREATE_NEW_PROCESS_GROUP)
    print("YongLink PID",process.pid)
