"""R05 Round2 isolated A/B. Only synthetic pure stores, no production I/O or provider.
Run under the explicitly authorized serial slot with both locks.
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import sys
import subprocess
from datetime import datetime, timezone

ROOT = Path(__file__).resolve().parents[1]
BASE = "13096a6c700f83a4d5372241d310ef4f632d925b"
LOCK_ROOT = Path("F:/YongLink-Benchmarks/T016")
RUN_ROOT = LOCK_ROOT / "Round2/Integration"
PROJECT = """<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>
<OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>
<Nullable>enable</Nullable><RuntimeFrameworkVersion>10.0.15</RuntimeFrameworkVersion>
<AssemblyName>Workload</AssemblyName></PropertyGroup></Project>"""
ENTRY = r'''
using System;
using System.Linq;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Text.Json;
using YongLink;
using Plan=YongLink.CollaborationStore.Plan;
using Agent=YongLink.CollaborationStore.Agent;
AiWorkloadFixture.Verify();
if(args.Length==0){Console.WriteLine("PASS");return;}
int iterations=int.Parse(args[0]);
bool candidate=args[1]=="after";
int warmup=int.Parse(args[2]);
var selected=args.Skip(3).ToHashSet(StringComparer.Ordinal);
var a=new Agent("chatgpt","fixture-a","fixture","A");
var b=new Agent("antigravity-cli","fixture-b","fixture","B");
Plan Graph(int n,bool budget){
    var nodes=new List<CollaborationStore.GraphNode>{new("draft","design",Array.Empty<int>(),"write"),new("review","review",new[]{0},"review")};
    for(int i=2;i<n-1;i++)nodes.Add(new("task"+i,"test",Array.Empty<int>(),"write"));
    nodes.Add(new("join","join",Enumerable.Range(1,n-2).ToArray(),"join"));
    return CollaborationStore.CreateDynamic("fixture 한글",JsonSerializer.Serialize(nodes),a,b,12,0,budget?new(2,4):null,budget?new(1,2):null,budget?1m:null);
}
var session=ConversationStore.Create("codex","fixture","fixture");
var full=session with{Turns=Enumerable.Range(0,500).Select(i=>new ConversationStore.Turn(i.ToString(),"request "+i,"answer "+i,"completed",DateTimeOffset.UnixEpoch)).ToList()};
var rejected=session with{Turns=new(){new("x","request",new string('x',65536),"completed",DateTimeOffset.UnixEpoch)}};
var cases=new List<(string Name,Func<int> Work)>();
cases.Add(("context-empty",()=>ConversationStore.Build(session,"next").Prompt.Length));
cases.Add(("context-500",()=>ConversationStore.Build(full,"next").Prompt.Length));
cases.Add(("context-oversized",()=>ConversationStore.Build(rejected,"next").Prompt.Length));
foreach(int n in Enumerable.Range(3,6)){
    foreach(bool budget in new[]{false,true}){
        var p=Graph(n,budget);
        p.Steps[0]=p.Steps[0] with{Status="completed",Text="quoted draft 한글 \"\\\n",Attempts=1,ObservedTokens=5};
        string label=n+(budget?"-budget":"");
        cases.Add(("ready-"+label,()=>{var ready=CollaborationStore.Ready(p);return ready.Sum()+ready.Length;}));
        cases.Add(("prompt-"+label,()=>CollaborationStore.Prompt(p,1).Length));
    }
}
var over=Graph(4,false);over.Steps[0]=over.Steps[0] with{Status="completed",Text=new string('x',65536)};
cases.Add(("dynamic-oversized",()=>{try{_=CollaborationStore.Prompt(over,1);throw new Exception("accepted");}catch(InvalidDataException){return -1;}}));
var fixedPlan=CollaborationStore.Create("fixture",a,b,"review");
fixedPlan.Steps[0]=fixedPlan.Steps[0] with{Status="completed",Text=new string('x',65536)};
cases.Add(("fixed-oversized",()=>{try{_=CollaborationStore.Prompt(fixedPlan,1);throw new Exception("accepted");}catch(InvalidDataException){return -1;}}));
var fixedShort=CollaborationStore.Create("fixture",a,b,"review");
fixedShort.Steps[0]=fixedShort.Steps[0] with{Status="completed",Text="quoted draft 한글"};
cases.Add(("fixed-short",()=>CollaborationStore.Prompt(fixedShort,1).Length));
using var process=Process.GetCurrentProcess();
var results=new List<object>();
if(selected.Count>0&&selected.Any(name=>!cases.Any(c=>c.Name==name)))throw new ArgumentException("unknown scenario");
foreach(var c in cases){
    if(selected.Count>0&&!selected.Contains(c.Name))continue;
    long warm=0;
    int warmCount=c.Name.EndsWith("oversized")?Math.Min(warmup,250):warmup;
    for(int j=0;j<warmCount;j++)warm+=c.Work();
    int count=c.Name.EndsWith("oversized")?Math.Min(iterations,250):iterations;
    var cpu=process.TotalProcessorTime;
    long bytes=GC.GetAllocatedBytesForCurrentThread(),start=Stopwatch.GetTimestamp(),checksum=0;
    for(int i=0;i<count;i++)checksum+=c.Work();
    double ms=Stopwatch.GetElapsedTime(start).TotalMilliseconds;
    long allocated=GC.GetAllocatedBytesForCurrentThread()-bytes;
    double cpuMs=(process.TotalProcessorTime-cpu).TotalMilliseconds;
    results.Add(new{scenario=c.Name,iterations=count,elapsed_ms=ms,allocated_bytes=allocated,cpu_ms=cpuMs,checksum,official_tokens=(long?)null});
}
Console.WriteLine(JsonSerializer.Serialize(results));
namespace YongLink{
 internal static class ChatGptService{
  internal static byte[] Dpapi(byte[] data,bool protect,int limit)=>throw new NotSupportedException("Pure fixture only");
 }
}
'''

def run(args, **kwargs):
    return subprocess.check_output(args, cwd=ROOT, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)

def git(*args):
    return run(["git", *args]).decode().strip()

def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()

def build(path, variant, package_source):
    path.mkdir()
    for name in ("ConversationStore.cs", "CollaborationStore.cs"):
        data = run(["git", "show", f"{BASE}:desktop/{name}"]) if variant == "before" else (ROOT / "desktop" / name).read_bytes()
        (path / name).write_bytes(data)
    for name in ("AiWorkloadFixture.cs",):
        (path / name).write_bytes((ROOT / "desktop" / name).read_bytes())
    (path / "Workload.csproj").write_text(PROJECT, encoding="utf-8")
    (path / "Program.cs").write_text(ENTRY, encoding="utf-8")
    env = dict(os.environ)
    for key, name in (("DOTNET_CLI_HOME","home"),("NUGET_PACKAGES","packages"),("NUGET_HTTP_CACHE_PATH","http"),("TEMP","temp"),("TMP","temp")):
        p=path/name
        p.mkdir(exist_ok=True)
        env[key]=str(p)
    env.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true")
    with (path/"build.log").open("wb") as log:
        subprocess.run(["dotnet","publish",str(path/"Workload.csproj"),"-c","Release","-r","win-x64","--self-contained","true","--source",str(package_source),"-p:NuGetAudit=false","-p:UseSharedCompilation=false","-o",str(path/"out")],cwd=path,env=env,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,check=True,timeout=240)
    files=list(path.glob("*.cs"))+[path/"Workload.csproj",path/"out/Workload.exe",path/"out/Workload.dll",path/"out/Workload.runtimeconfig.json"]
    return path/"out/Workload.exe", {str(x.relative_to(path)):sha(x) for x in files}

def stats(values):
    values=sorted(values)
    return dict(min=values[0],p50=statistics.median(values),p95=values[math.ceil(.95*len(values))-1],p99=values[math.ceil(.99*len(values))-1],max=values[-1])

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",type=Path,required=True)
    parser.add_argument("--package-source",type=Path,required=True)
    parser.add_argument("--slot-approved",action="store_true",required=True)
    parser.add_argument("--trials",type=int,default=30)
    parser.add_argument("--iterations",type=int,default=2000)
    parser.add_argument("--warmup",type=int,default=128)
    parser.add_argument("--scenario",action="append",default=[])
    args=parser.parse_args()
    if not 10<=args.trials<=100 or not 1<=args.iterations<=10000 or not 1<=args.warmup<=10000: parser.error("invalid sample count")
    if git("branch","--show-current")!="t016/round2/trial-r05-handoff" or git("rev-parse","refs/tags/t016-round2-base^{commit}")!="52604fd04a959ea6c8e4b9f491d31910c46c5ae3": parser.error("branch or base mismatch")
    run(["git","merge-base","--is-ancestor",BASE,"HEAD"])
    out=args.output.resolve()
    if not out.is_relative_to(RUN_ROOT.resolve()) or not args.package_source.is_dir(): parser.error("output or package path")
    out.mkdir(parents=True,exist_ok=False)
    acquired=[]
    report=dict(command=sys.argv,driver_sha256=sha(Path(__file__)),base=BASE,head=git("rev-parse","HEAD"),source_dirty=git("status","--porcelain"),started_utc=datetime.now(timezone.utc).isoformat(),platform=platform.platform(),logical_cpus=os.cpu_count(),runtime="10.0.15",trials=args.trials,iterations=args.iterations,warmup=args.warmup,scenarios=args.scenario,official_tokens=None,raw=[],errors=[],limits="Pure synthetic store operations; CPU process time coarse, not AI transport, DPAPI, UI or GPU; external load/cache/temperature not controlled.")
    try:
        for name in (".measurement-lock","MEASUREMENT.lock"):
            lock=LOCK_ROOT/name
            lock.mkdir()
            acquired.append(lock)
        (out/"owner.json").write_text(json.dumps(dict(pid=os.getpid(),slot="Integration/R05-handoff",started=report["started_utc"])),encoding="utf-8")
        builds={k:build(out/k,k,args.package_source.resolve()) for k in ("before","after")}
        report["fingerprints"]={k:v[1] for k,v in builds.items()}
        for k,(exe,_) in builds.items():
            if run([str(exe)],timeout=60).decode().strip()!="PASS": raise RuntimeError("verification failed")
        for i in range(args.trials):
            pair={}
            for k in (("before","after") if i%2==0 else ("after","before")):
                rows=json.loads(run([str(builds[k][0]),str(args.iterations),k,str(args.warmup),*args.scenario],timeout=120))
                for row in rows:
                    if any(not math.isfinite(row[m]) or row[m]<0 for m in ("elapsed_ms","allocated_bytes","cpu_ms")): raise RuntimeError("invalid metric")
                pair[k]=rows
                report["raw"].append(dict(trial=i,variant=k,rows=rows))
            for a,b in zip(pair["before"],pair["after"],strict=True):
                if {k:v for k,v in a.items() if k not in ("elapsed_ms","allocated_bytes","cpu_ms")}!={k:v for k,v in b.items() if k not in ("elapsed_ms","allocated_bytes","cpu_ms")}: raise RuntimeError("fixture parity")
            print("pair",i+1,flush=True)
        summary={}
        for scenario in (x["scenario"] for x in report["raw"][0]["rows"]):
            pairs={k:[next(row for row in x["rows"] if row["scenario"]==scenario) for x in report["raw"] if x["variant"]==k] for k in builds}
            summary[scenario]={m:dict(before=stats([x[m] for x in pairs["before"]]),after=stats([x[m] for x in pairs["after"]]),paired_delta=stats([b[m]-a[m] for a,b in zip(pairs["before"],pairs["after"])]),improved=sum(b[m]<a[m] for a,b in zip(pairs["before"],pairs["after"]))) for m in ("elapsed_ms","allocated_bytes","cpu_ms")}
        report["summary"]=summary
        for k,(_,fingerprints) in builds.items():
            if any(sha(out/k/f)!=expected for f,expected in fingerprints.items()): raise RuntimeError("fingerprint changed")
    except Exception as error:
        report["errors"].append(repr(error))
        raise
    finally:
        report["finished_utc"]=datetime.now(timezone.utc).isoformat()
        try:
            (out/"report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        finally:
            for lock in reversed(acquired): lock.rmdir()

if __name__=="__main__":
    main()
