"""W03 synthetic fixture harness; never starts the installed app or providers."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import statistics
import subprocess
import sys

METRICS = ("settings_ms", "ui_constructed_ms", "first_render_ms",
           "discovery_completed_ms", "ready_ms", "first_visit_ms",
           "working_set_bytes", "private_bytes")
ROOT = Path(__file__).resolve().parents[1]


def order(pairs):
    if pairs < 11:
        raise ValueError("At least eleven pairs required (one initial plus ten repeats)")
    return [mode for i in range(pairs)
            for mode in (("before", "after") if i % 2 == 0 else ("after", "before"))]


def validate(sample, mode):
    if not isinstance(sample, dict) or sample.get("mode") != mode:
        raise ValueError("mode mismatch")
    for key in METRICS:
        value = sample.get(key)
        if type(value) not in (int, float) or not math.isfinite(value) or value < 0:
            raise ValueError("invalid metric: " + key)
    if not (sample["settings_ms"] <= sample["ui_constructed_ms"] <= sample["first_render_ms"]
            <= sample["discovery_completed_ms"] == sample["ready_ms"]):
        raise ValueError("invalid phase ordering")


def summarize(values):
    values = sorted(values)
    return dict(min=min(values), median=statistics.median(values),
                p95=values[math.ceil(.95 * len(values)) - 1], max=max(values))


def digest(path):
    with path.open("rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def build(run, dotnet):
    project = run / "fixture"
    project.mkdir()
    # Outside source tree. No edits to production csproj or startup entrypoint.
    for file in sorted((ROOT / "desktop").glob("Startup*.cs")):
        (project / file.name).write_bytes(file.read_bytes())
    (project / "Fixture.csproj").write_text(
        '<Project Sdk="Microsoft.NET.Sdk"><PropertyGroup>'
        '<OutputType>Exe</OutputType><TargetFramework>net10.0-windows</TargetFramework>'
        '<UseWPF>true</UseWPF><Nullable>enable</Nullable>'
        '</PropertyGroup></Project>', encoding="utf-8")
    (project / "Entry.cs").write_text(
        'using System; using System.Diagnostics; using YongLink; '
        'internal static class Entry { [STAThread] static void Main(string[] a) { '
        'long entry=Stopwatch.GetTimestamp(); if(a.Length==1 && a[0]=="self-test") '
        '{StartupProbeFixture.SelfTest();Console.WriteLine("PASS");return;} '
        'StartupProbeFixture.Run(a[0],a[1],a[2],entry); }}', encoding="utf-8")
    out = run / "bin"
    env = os.environ.copy()
    for key, name in (("DOTNET_CLI_HOME", "cli-home"), ("NUGET_HTTP_CACHE_PATH", "nuget-http"),
                      ("TMP", "temp"), ("TEMP", "temp")):
        target = run / name
        target.mkdir(exist_ok=True)
        env[key] = str(target)
    subprocess.run([dotnet, "publish", str(project / "Fixture.csproj"), "-c", "Release",
                    "-r", "win-x64", "--self-contained", "true",
                    "-p:RuntimeFrameworkVersion=10.0.15", "-o", str(out),
                    "--source", env["NUGET_PACKAGES"], "-p:NuGetAudit=false"],
                   env=env, stdin=subprocess.DEVNULL, check=True, timeout=180)
    return out / "Fixture.exe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--dotnet", default="dotnet")
    parser.add_argument("--self-test", action="store_true")
    parser.add_argument("--pairs", type=int, default=11)
    parser.add_argument("--approved-slot", help="Integrator-issued time slot identifier")
    args = parser.parse_args()
    run = args.run_dir.resolve()
    if run.is_relative_to(ROOT):
        parser.error("run-dir must be outside the source tree")
    if not args.self_test and not args.approved_slot:
        parser.error("Integrator approval and exclusive PC time slot required")
    if not args.self_test:
        schedule = order(args.pairs)
    # All workers must agree to honor this lock; it cannot detect non-cooperators.
    lock = Path("F:/YongLink-Benchmarks/T016/MEASUREMENT.lock")
    legacy_lock = lock.parent / ".measurement-lock"
    held = []
    try:
        if not args.self_test:
            lock.parent.mkdir(parents=True, exist_ok=True)
            legacy_lock.mkdir()
            held.append(legacy_lock)
            lock.mkdir()
            held.append(lock)
        run.mkdir(parents=True, exist_ok=False)
        exe = build(run, args.dotnet)
        subprocess.run([str(exe), "self-test"], stdin=subprocess.DEVNULL, check=True, timeout=30)
        if args.self_test:
            return
        settings = run / "settings.json"
        settings.write_text('{"Theme":"light","RefreshSeconds":60}', encoding="utf-8")
        fingerprints = {p.name: digest(p) for p in (exe, exe.with_suffix(".dll"))}
        result = {"slot": args.approved_slot, "fingerprints": fingerprints,
                  "conditions": "synthetic WPF; 1180x780; first pair separate; warm OS cache uncontrolled",
                  "samples": [], "failures": []}
        for i, mode in enumerate(schedule):
            path = run / f"{i:03d}-{mode}.json"
            try:
                subprocess.run([str(exe), mode, str(settings), str(path)], stdin=subprocess.DEVNULL, check=True, timeout=30)
                sample = json.loads(path.read_text(encoding="utf-8"))
                validate(sample, mode)
                sample["trial"] = i
                sample["group"] = "initial" if i < 2 else "repeat"
                result["samples"].append(sample)
            except (OSError, ValueError, subprocess.SubprocessError) as ex:
                result["failures"].append({"trial": i, "mode": mode, "error": type(ex).__name__})
        result["fingerprints_match"] = fingerprints == {
            p.name: digest(p) for p in (exe, exe.with_suffix(".dll"))}
        result["summary"] = {group: {mode: {
            key: summarize([s[key] for s in result["samples"]
                            if s["mode"] == mode and s["group"] == group])
            for key in METRICS} for mode in ("before", "after")
            if any(s["mode"] == mode and s["group"] == group for s in result["samples"])}
            for group in ("initial", "repeat")}
        with (run / "result.json").open("x", encoding="utf-8") as file:
            json.dump(result, file, indent=2, allow_nan=False)
        if result["failures"] or not result["fingerprints_match"]:
            sys.exit(1)
    finally:
        for owned in reversed(held):
            owned.rmdir()


if __name__ == "__main__":
    main()
