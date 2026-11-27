"""Run install/uninstall QA on the current Windows machine without replacing an existing installation."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile
import winreg
from smoke_test import run_smoke

KEY=r"Software\Microsoft\Windows\CurrentVersion\Uninstall\{1B9F447F-A2B6-4CCF-BEB5-88E55D2AFD4A}_is1"

def installed():
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,KEY) as key:
            return winreg.QueryValueEx(key,"InstallLocation")[0]
    except FileNotFoundError:return None

def digest(p):
    if not p.is_file():return None
    with p.open("rb") as f:return hashlib.file_digest(f,"sha256").hexdigest()

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument("setup",type=Path);ap.add_argument("--temp-root",type=Path);a=ap.parse_args()
    if installed() is not None:raise SystemExit("existing YongLink installation; QA refused")
    setup=a.setup.resolve(strict=True)
    # Compare existing user data fingerprints without reading or exporting contents.
    data=Path(os.environ["LOCALAPPDATA"])/"YongLink"
    before={n:digest(data/n) for n in ("desktop-settings.json","usage.sqlite3")}
    with tempfile.TemporaryDirectory(prefix="YongLink Install QA 한글 ",dir=a.temp_root) as d:
        root=Path(d);stage=root/"YongLink QA"
        args=[str(setup),"/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART","/NOICONS","/TASKS=","/DIR="+str(stage),"/GROUP=YongLink QA","/LOG="+str(root/"setup.log")]
        p=subprocess.run(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=180)
        print("installer exit",p.returncode,flush=True)
        if p.returncode:raise RuntimeError("installer failed (ensure YongLink is closed)")
        reg=installed()
        if not reg or Path(reg).resolve()!=stage.resolve():raise RuntimeError("unexpected install registration")
        uninstall=stage/"unins000.exe"
        if not uninstall.is_file():raise RuntimeError("uninstaller missing")
        try:
            db=run_smoke(stage,root/"profile")
            sentinel=digest(db)
        finally:
            r=subprocess.run([str(uninstall),"/VERYSILENT","/SUPPRESSMSGBOXES","/NORESTART"],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=180)
            print("uninstaller exit",r.returncode,flush=True)
            if r.returncode:raise RuntimeError("uninstaller failed")
        assert not (stage/"YongLink.exe").exists() and installed() is None
        assert digest(db)==sentinel
        print("PASS install, installed GUI/IPC, uninstall registration removal, data retained",flush=True)
    assert before=={n:digest(data/n) for n in before}
    print("PASS existing user data unchanged",flush=True)
if __name__=="__main__":main()
