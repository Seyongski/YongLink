"""Fail-closed containment contract, not an OS launcher or attestation.

The Windows Sandbox preparation in candidate_validation is still manual.
This module deliberately cannot mark executable presence, WSL or a guest
report as verified isolation. Host must supply an independently proven
supervisor, and no production supervisor is registered in this workstream.
"""
import os
from pathlib import Path
import shutil
from .t019_development import hexid, digest, runtime_id


def probe():
    exe = Path(os.environ.get("WINDIR", "C:/Windows")) / "System32" / "WindowsSandbox.exe"
    return dict(windows_sandbox_present=os.name == "nt" and exe.is_file(),
                wsl_present=shutil.which("wsl.exe") is not None,
                docker_present=shutil.which("docker") is not None,
                verified=False)


def require_capability(intent, capability):
    if not probe()["windows_sandbox_present"]:
        raise PermissionError("Windows Sandbox executable unavailable; no verified alternative")
    if type(capability) is not dict or set(capability) != {
        "backend", "probe_id", "policy_sha256", "profile", "network_disabled",
        "credentials_absent", "read_only_input", "bounded_output", "bounded_resources",
        "max_output_bytes", "max_seconds", "max_memory_bytes", "max_processes", "max_storage_bytes"
    }:
        raise PermissionError("verified containment capability contract required")
    if capability["backend"] != "windows_sandbox" or capability["profile"] != intent["profile"]:
        raise PermissionError("containment backend/profile mismatch")
    runtime_id(capability["probe_id"])
    hexid(capability["policy_sha256"])
    for key in ("network_disabled", "credentials_absent", "read_only_input", "bounded_output", "bounded_resources"):
        if capability[key] is not True:
            raise PermissionError("containment property not verified")
    for key, maximum in (("max_output_bytes", 4*1024*1024), ("max_seconds", 600),
                         ("max_memory_bytes", 8*1024**3), ("max_processes", 128),
                         ("max_storage_bytes", 4*1024**3)):
        if type(capability[key]) is not int or not 0 < capability[key] <= maximum:
            raise PermissionError("containment limit invalid")
    # Schema alone is not proof; verify_capability must independently verify
    # the actual probe and enforcement before any launch.
    return digest(capability)


def verify_terminal_shape(intent, prepared, capability, result):
    if type(result) is not dict or set(result) != {
        "run_id", "capability_sha256", "snapshot_sha256", "base_sha", "diff_sha",
        "profile", "passed", "process_absent", "network_disabled", "credentials_absent",
        "limits_enforced", "output_bytes", "elapsed_ms", "evidence_sha256",
        "report_sha256", "exit_codes"
    }:
        raise PermissionError("independent terminal evidence contract required")
    runtime_id(result["run_id"])
    hexid(result["evidence_sha256"])
    for key in ("process_absent", "network_disabled", "credentials_absent", "limits_enforced"):
        if result[key] is not True:
            raise PermissionError("unverified terminal containment")
    if (result["capability_sha256"] != digest(capability) or
        result["snapshot_sha256"] != prepared["snapshot_sha256"] or
        result["base_sha"] != intent["base_sha"] or result["diff_sha"] != prepared["sha256"] or
        result["profile"] != intent["profile"] or type(result["passed"]) is not bool):
        raise PermissionError("terminal evidence identity mismatch")
    if (type(result["output_bytes"]) is not int or not 0 <= result["output_bytes"] <= capability["max_output_bytes"]
        or type(result["elapsed_ms"]) is not int or not 0 <= result["elapsed_ms"] <= capability["max_seconds"]*1000):
        raise PermissionError("terminal limits exceeded")
    codes = result["exit_codes"]
    if type(codes) is not list or not 1 <= len(codes) <= 2 or any(type(c) is not int for c in codes):
        raise PermissionError("invalid trusted exit codes")
    if result["passed"] != (codes == [0, 0]):
        raise PermissionError("inconsistent terminal result")
    if result["passed"]:
        hexid(result["report_sha256"])
    elif result["report_sha256"] is not None:
        hexid(result["report_sha256"])
    return result["passed"]
