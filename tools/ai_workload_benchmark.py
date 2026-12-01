"""Isolated W06 verification and paired benchmark; no provider calls.

Use --verify-only for correctness without timing. Timed runs require an explicit
Integrator slot and cooperation from all other workers (the lock alone cannot
detect measurements outside this harness).
"""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import statistics
import subprocess
from datetime import datetime, timezone

BASE = "47468ac809b2efa500df93e76d02c01ea5ebe615"
ROOT = Path(__file__).resolve().parents[1]
SOURCES = ("ConversationStore.cs", "CollaborationStore.cs")
PROJECT = """<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>
<OutputType>Exe</OutputType><TargetFramework>net10.0</TargetFramework>
<Nullable>enable</Nullable><RuntimeFrameworkVersion>10.0.15</RuntimeFrameworkVersion>
<AssemblyName>Workload</AssemblyName></PropertyGroup></Project>"""
ENTRY = """using System;
using System.Text.Json;
using YongLink;
AiWorkloadFixture.Verify();
if(args.Length==0){Console.WriteLine("PASS: W06 fixture");return;}
Console.WriteLine(JsonSerializer.Serialize(AiWorkloadFixture.Measure(int.Parse(args[0]))));
namespace YongLink {
    // Explicitly fail closed: this console does not test persistence or DPAPI.
    internal static class ChatGptService {
        internal static byte[] Dpapi(byte[] data,bool protect,int limit)=>throw new NotSupportedException();
    }
}
"""


def command(args, **kwargs):
    return subprocess.check_output(args, cwd=ROOT, stdin=subprocess.DEVNULL, stderr=subprocess.PIPE, **kwargs)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def build(directory, baseline, source):
    directory.mkdir()
    for name in SOURCES:
        data = (command(["git", "show", f"{BASE}:desktop/{name}"])
                if baseline else (ROOT / "desktop" / name).read_bytes())
        (directory / name).write_bytes(data)
    (directory / "AiWorkloadFixture.cs").write_bytes(
        (ROOT / "desktop/AiWorkloadFixture.cs").read_bytes())
    (directory / "Workload.csproj").write_text(PROJECT, encoding="utf-8")
    (directory / "Program.cs").write_text(ENTRY, encoding="utf-8")
    env = dict(os.environ)
    env.update(DOTNET_CLI_TELEMETRY_OPTOUT="1", DOTNET_CLI_WORKLOAD_UPDATE_NOTIFY_DISABLE="true")
    for key, name in (("DOTNET_CLI_HOME", "dotnet-home"),
                      ("NUGET_PACKAGES", "packages"),
                      ("NUGET_HTTP_CACHE_PATH", "nuget-http"),
                      ("TEMP", "tmp"), ("TMP", "tmp")):
        path = directory / name
        path.mkdir(exist_ok=True)
        env[key] = str(path)
    with (directory / "build.log").open("wb") as log:
        subprocess.run(["dotnet", "publish", str(directory / "Workload.csproj"),
                        "-c", "Release", "-r", "win-x64", "--self-contained", "true",
                        "--source", str(source), "-p:NuGetAudit=false",
                        "-p:UseSharedCompilation=false", "-o", str(directory / "out")],
                       cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=180)
    exe = directory / "out/Workload.exe"
    files = [exe, directory / "out/Workload.dll",
             *(directory / name for name in SOURCES),
             directory / "AiWorkloadFixture.cs", directory / "Program.cs",
             directory / "Workload.csproj", directory / "out/Workload.runtimeconfig.json"]
    return exe, {str(p.relative_to(directory)): sha(p) for p in files}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True,
                        help="New dedicated local run directory, outside tracked source")
    parser.add_argument("--package-source", type=Path, required=True,
                        help="Existing local NuGet package source; no network restore")
    parser.add_argument("--verify-only", action="store_true")
    parser.add_argument("--slot-approved", action="store_true",
                        help="Only use during Integrator-approved exclusive measurement slot")
    parser.add_argument("--lock", type=Path,
                        help="Integrator-coordinated shared exclusive lock directory")
    parser.add_argument("--trials", type=int, default=10)
    parser.add_argument("--iterations", type=int, default=1000)
    args = parser.parse_args()
    if not args.verify_only and (not args.slot_approved or args.lock is None):
        parser.error("Timed measurement requires Integrator slot approval and shared lock")
    if not 10 <= args.trials <= 30 or not 1 <= args.iterations <= 10000:
        parser.error("trials 10..30; iterations 1..10000")
    if command(["git", "rev-parse", "refs/tags/t016-split-base^{commit}"]).decode().strip() != BASE:
        parser.error("BASE mismatch")
    subprocess.run(["git", "merge-base", "--is-ancestor", BASE, "HEAD"], cwd=ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, check=True)
    if command(["git", "branch", "--show-current"]).decode().strip() != "t016/w06":
        parser.error("Wrong branch")
    if not args.package_source.is_dir():
        parser.error("Local package source missing")
    out = args.output.resolve()
    out.mkdir(parents=True, exist_ok=False)
    lock = None
    acquired = False
    report = {"base": BASE, "mode": "correctness-only" if args.verify_only else "timed",
              "at_utc": datetime.now(timezone.utc).isoformat(),
              "system": platform.system(), "release": platform.release(),
              "logical_cpus": os.cpu_count(), "runtime": "10.0.15",
              "fingerprints": {}, "official_tokens": None, "raw": [], "errors": [],
              "limits": "Synthetic pure stores only; no provider, DPAPI, scheduler, UI, or GPU. Host load/cache/temperature not controlled."}
    try:
        if not args.verify_only:
            lock = args.lock.resolve()
            lock.mkdir()  # fails if any cooperating worker holds it
            acquired = True
        builds = {k: build(out / k, k == "before", args.package_source.resolve())
                  for k in ("before", "after")}
        for k, (exe, _) in builds.items():
            result = command([str(exe)], timeout=60).decode().strip()
            if result != "PASS: W06 fixture":
                raise RuntimeError(f"{k} verification failed")
            print(k, result, flush=True)
        report["fingerprints"] = {k: v[1] for k, v in builds.items()}
        if not args.verify_only:
            for trial in range(args.trials):
                order = ("before", "after") if trial % 2 == 0 else ("after", "before")
                pair = {}
                for k in order:
                    values = json.loads(command([str(builds[k][0]), str(args.iterations)], timeout=120))
                    for row in values:
                        if any(not math.isfinite(row[m]) or row[m] < 0
                               for m in ("elapsed_ms", "allocated_bytes")):
                            raise RuntimeError("invalid metric")
                    pair[k] = values
                    report["raw"].append({"trial": trial, "variant": k, "values": values})
                for a, b in zip(pair["before"], pair["after"], strict=True):
                    if {k:v for k,v in a.items() if k not in ("elapsed_ms", "allocated_bytes")} != {k:v for k,v in b.items() if k not in ("elapsed_ms", "allocated_bytes")}:
                        raise RuntimeError("fixture outputs differ")
            summary = {}
            for variant in builds:
                scenarios = {r["scenario"] for x in report["raw"] for r in x["values"]}
                for scenario in scenarios:
                    rows = [r for x in report["raw"] if x["variant"] == variant for r in x["values"] if r["scenario"] == scenario]
                    summary[f"{variant}/{scenario}"] = {}
                    for metric in ("elapsed_ms", "allocated_bytes"):
                        values = sorted(r[metric] for r in rows)
                        summary[f"{variant}/{scenario}"][metric] = dict(
                            min=values[0], median=statistics.median(values),
                            p95=values[math.ceil(.95*len(values))-1], max=values[-1])
            report["summary"] = summary
        for k, (_, fingerprints) in builds.items():
            if any(sha(out / k / f) != expected for f, expected in fingerprints.items()):
                raise RuntimeError("build fingerprint changed")
    except Exception as error:
        # Preserve completed raw trials without copying commands or environment values.
        report["errors"].append(type(error).__name__)
        raise
    finally:
        try:
            (out / "report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        finally:
            if lock is not None and acquired:
                lock.rmdir()



if __name__ == "__main__":
    main()
