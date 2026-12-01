"""Repeatable offline Windows UI fixture benchmark. No AI calls or account access."""
import argparse
import ctypes
from ctypes import wintypes
import hashlib
import json
import math
from pathlib import Path
import platform
import shutil
import statistics
import subprocess
import tempfile
import datetime

class MemoryStatus(ctypes.Structure):
    _fields_=[("length",wintypes.DWORD),("load",wintypes.DWORD)]+[(k,ctypes.c_ulonglong) for k in ("total","available","page_total","page_available","virtual_total","virtual_available","extended")]

def host_snapshot():
    data={"windows":platform.version(),"gpu":None,"ram":None}
    if platform.system()=="Windows":
        m=MemoryStatus();m.length=ctypes.sizeof(m)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            data["ram"]={"total_bytes":m.total,"available_bytes":m.available}
    exe=shutil.which("nvidia-smi")
    if exe:
        try:
            r=subprocess.run([exe,"--query-gpu=name,memory.total,memory.used,utilization.gpu","--format=csv,noheader,nounits"],stdin=subprocess.DEVNULL,capture_output=True,text=True,timeout=5,check=True)
            data["gpu"]=[dict(zip(("name","total_mib","used_mib","utilization_percent"),[p.strip() for p in line.split(",")])) for line in r.stdout.splitlines() if len(line.split(","))==4]
        except (OSError,subprocess.SubprocessError):pass
    return data

METRICS = (
    "entry_to_first_render_ms", "process_to_first_render_ms",
    "first_working_set_bytes", "first_private_bytes", "idle_window_ms",
    "idle_cpu_percent", "idle_working_set_bytes", "idle_private_bytes",
    "navigation_median_ms", "navigation_p95_ms",
    "after_navigation_working_set_bytes", "after_navigation_private_bytes",
)

def fingerprint(exe):
    def sha(path):
        with path.open("rb") as f:
            return hashlib.file_digest(f,"sha256").hexdigest()
    return sha(exe),sha(exe.with_suffix(".dll"))

def validate_sample(row, reference=None):
    if not isinstance(row,dict) or row.get("schema")!=1 or row.get("scenario")!="isolated_fixture":
        raise ValueError("unexpected probe schema")
    if type(row.get("logical_processors")) is not int or row["logical_processors"]<1 or row.get("navigation_count")!=60 or not isinstance(row.get("runtime"),str):
        raise ValueError("unexpected probe conditions")
    for key in METRICS:
        value=row.get(key)
        if type(value) not in (int,float) or not math.isfinite(value) or value<0:
            raise ValueError("invalid metric: "+key)
    if row["idle_window_ms"]<=0 or row["navigation_p95_ms"]<row["navigation_median_ms"]:
        raise ValueError("invalid metric ordering")
    if reference and any(row[k]!=reference[k] for k in ("runtime","logical_processors","navigation_count")):
        raise ValueError("probe conditions changed")

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--exe",required=True,type=Path);p.add_argument("--output",required=True,type=Path)
    p.add_argument("--runs",type=int,default=5);p.add_argument("--label",default="baseline")
    a=p.parse_args()
    if not 3<=a.runs<=30:p.error("runs must be 3..30")
    if a.output.exists():p.error("output already exists")
    exe=a.exe.resolve(strict=True)
    digest,managed_digest=fingerprint(exe)
    before=host_snapshot();rows=[]
    with tempfile.TemporaryDirectory(prefix="yl-perf-") as tmp:
        for i in range(a.runs):
            out=Path(tmp)/f"run-{i}.json"
            subprocess.run([str(exe),"--perf-probe",str(out)],cwd=exe.parent,stdin=subprocess.DEVNULL,timeout=30,check=True)
            data=json.loads(out.read_text(encoding="utf-8"))
            validate_sample(data,rows[0] if rows else None)
            rows.append(data)
    if fingerprint(exe)!=(digest,managed_digest):raise ValueError("build changed during benchmark")
    keys=METRICS
    summary={k:{"median":statistics.median(r[k] for r in rows),"min":min(r[k] for r in rows),"max":max(r[k] for r in rows)} for k in keys}
    result={"schema":1,"label":a.label,"timestamp_utc":datetime.datetime.now(datetime.timezone.utc).isoformat(),"exe_sha256":digest,"managed_dll_sha256":managed_digest,"runs":rows,"host_before":before,"host_after":host_snapshot(),"summary":summary,"limitations":"Synthetic no-account UI fixture; warm OS cache not controlled; no provider inference, real idle timers, per-process GPU or soak measurement."}
    a.output.parent.mkdir(parents=True,exist_ok=True)
    with a.output.open("x",encoding="utf-8") as f:json.dump(result,f,indent=2)
    print(json.dumps(summary,indent=2))
if __name__=="__main__":main()
