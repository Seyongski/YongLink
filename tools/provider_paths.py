"""Resolve provider executables from per-machine configuration, PATH and OS directories."""
import os
from pathlib import Path
import shutil

def resolve_agy(environ=None, which=shutil.which):
    env = os.environ if environ is None else environ
    explicit = env.get("YONGLINK_AGY_EXE")
    if explicit:
        p = Path(explicit).expanduser()
        return str(p) if p.is_file() else None
    for name in ("agy.exe", "agy"):
        found = which(name)
        if found:
            return found
    for key in ("LOCALAPPDATA", "USERPROFILE"):
        root = env.get(key)
        if root:
            base = Path(root) if key == "LOCALAPPDATA" else Path(root)/"AppData"/"Local"
            p = base/"agy"/"bin"/"agy.exe"
            if p.is_file():
                return str(p)
    return None

def resolve_codex(environ=None, which=shutil.which):
    """Find the official native executable even when Windows PATH is not refreshed."""
    env = os.environ if environ is None else environ
    explicit = env.get("YONGLINK_CODEX_EXE")
    if explicit:
        p = Path(explicit).expanduser()
        return str(p) if p.is_file() else None
    for name in ("codex.exe", "codex"):
        found = which(name)
        if found:
            # Windows batch/npm shims cannot safely be invoked as native argv.
            if os.name != "nt" or Path(found).suffix.lower() == ".exe":
                return found
    roots=[]
    if env.get("LOCALAPPDATA"): roots.append(Path(env["LOCALAPPDATA"]))
    if env.get("USERPROFILE"): roots.append(Path(env["USERPROFILE"])/"AppData"/"Local")
    for root in roots:
        for rel in ("Programs/OpenAI/Codex/bin/codex.exe","Programs/OpenAI/Codex/codex.exe","Microsoft/WinGet/Links/codex.exe"):
            p=root/rel
            if p.is_file(): return str(p)
    return None
