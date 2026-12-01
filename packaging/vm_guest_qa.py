"""T009-B guest gate. Run with the release's bundled Python inside the VM.
Refuses the physical host and obvious preinstalled development runtimes.
Does not sign into providers or copy credentials.
"""
import argparse
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import sys
import winreg

HERE=Path(__file__).resolve().parent
sys.path.insert(0,str(HERE))

def bios_identity():
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,r"HARDWARE\DESCRIPTION\System\BIOS") as k:
        values={}
        for name in ("SystemManufacturer","SystemProductName"):
            try: values[name]=str(winreg.QueryValueEx(k,name)[0])
            except FileNotFoundError: values[name]=""
    return values

def preflight():
    identity=bios_identity()
    vm=any(x in " ".join(identity.values()).lower() for x in ("virtualbox","innotek","vmware","virtual machine","qemu","kvm","parallels"))
    found=[]
    for name in ("python.exe","dotnet.exe","git.exe","codex.exe","agy.exe","bangs.exe","Bangstick.exe"):
        p=shutil.which(name)
        if not p:continue
        # Windows Store execution aliases are not a Python runtime.
        if name=="python.exe" and "windowsapps" in p.lower():continue
        if Path(p).resolve()==Path(sys.executable).resolve():continue
        found.append(name)
    for base in filter(None,(os.environ.get("ProgramFiles"),os.environ.get("ProgramFiles(x86)"))):
        for folder in ("dotnet/sdk","dotnet/shared/Microsoft.WindowsDesktop.App","Git"):
            if (Path(base)/folder).is_dir():found.append(folder)
    return {"bios":identity,"vm_identity_detected":vm,"development_tools_detected":sorted(set(found)),"eligible":vm and not found}

def main():
    p=argparse.ArgumentParser()
    p.add_argument("--preflight-only",action="store_true")
    p.add_argument("--setup",type=Path)
    p.add_argument("--report",type=Path)
    a=p.parse_args()
    result=preflight()
    print(json.dumps(result,ensure_ascii=False,indent=2),flush=True)
    if not result["eligible"]:
        print("BLOCKED: must run inside an isolated Windows VM without detected development tools.")
        return 2
    if a.preflight_only:return 0
    if a.setup is None or a.report is None:p.error("--setup and --report required")
    from installer_smoke import main as installer_main
    output=io.StringIO()
    old=sys.argv
    try:
        sys.argv=[str(HERE/"installer_smoke.py"),str(a.setup.resolve(strict=True))]
        with contextlib.redirect_stdout(output):
            installer_main()
        result["offline_install_smoke"]="passed"
    except Exception as e:
        result["offline_install_smoke"]="failed"
        result["error"]=type(e).__name__
    finally:
        sys.argv=old
        result["output"]=output.getvalue()
        a.report.write_text(json.dumps(result,ensure_ascii=False,indent=2)+"\n",encoding="utf-8")
    print(output.getvalue())
    return 0 if result["offline_install_smoke"]=="passed" else 1

if __name__=="__main__":sys.exit(main())
