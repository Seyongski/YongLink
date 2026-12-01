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

def windows_known_folders():
    """Current process token's OS profile roots, not a guessed other user.

    Diagnostics only: never select these roots automatically if the managed
    process environment differs. No account files or credentials are read.
    """
    if os.name != "nt":
        return {}
    import ctypes as c
    from ctypes import wintypes as w
    import uuid
    class GUID(c.Structure):
        _fields_ = [("Data1", w.DWORD), ("Data2", w.WORD),
                    ("Data3", w.WORD), ("Data4", c.c_ubyte * 8)]
    shell = c.WinDLL("shell32")
    ole = c.WinDLL("ole32")
    shell.SHGetKnownFolderPath.argtypes = [c.POINTER(GUID), w.DWORD, w.HANDLE, c.POINTER(c.c_void_p)]
    shell.SHGetKnownFolderPath.restype = c.c_long
    ole.CoTaskMemFree.argtypes = [c.c_void_p]
    ole.CoTaskMemFree.restype = None
    result = {}
    for key, value in (
        ("USERPROFILE", "5E6C858F-0E22-4760-9AFE-EA3317B67173"),
        ("LOCALAPPDATA", "F1B32785-6FBA-4FCF-9D55-7B8E7F157091"),
    ):
        ptr = c.c_void_p()
        guid = GUID.from_buffer_copy(uuid.UUID(value).bytes_le)
        try:
            # KF_FLAG_DONT_VERIFY: no folder creation or account/profile switch.
            if shell.SHGetKnownFolderPath(c.byref(guid), 0x4000, None, c.byref(ptr)) == 0 and ptr.value:
                result[key] = c.wstring_at(ptr.value)
        finally:
            if ptr.value:
                ole.CoTaskMemFree(ptr)
    return result


def profile_diagnostics(provider, *, environ=None, known=None, which=shutil.which):
    """Private desktop/Host diagnostics; never use a candidate as a grant."""
    env = os.environ if environ is None else environ
    known = windows_known_folders() if known is None else known
    resolver = {"codex": resolve_codex, "antigravity-cli": resolve_agy}.get(provider)
    if resolver is None:
        raise ValueError("unsupported provider")
    resolved = resolver(env, which)
    roots = {k: env.get(k) for k in ("USERPROFILE", "LOCALAPPDATA")}
    matches = {k: bool(v and roots[k] and os.path.normcase(os.path.abspath(v)) ==
                      os.path.normcase(os.path.abspath(roots[k])))
               for k, v in known.items() if k in roots}
    # Only inspect standard executable paths in the current OS token profile.
    # Do not run these candidates or change the provider home/environment.
    local = known.get("LOCALAPPDATA")
    rels = ("Programs/OpenAI/Codex/bin/codex.exe", "Programs/OpenAI/Codex/codex.exe",
            "Microsoft/WinGet/Links/codex.exe") if provider == "codex" else ("agy/bin/agy.exe",)
    candidates = tuple(str(Path(local)/r) for r in rels if local and (Path(local)/r).is_file())
    return {"provider": provider, "resolved": resolved,
            "known_folder_matches": matches, "os_profile_candidates": candidates,
            "reason": ("resolved_current_environment" if resolved else
                       "os_profile_candidate_requires_explicit_selection" if candidates else
                       "native_cli_unresolved")}
