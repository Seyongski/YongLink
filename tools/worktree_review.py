"""Apply an explicitly approved text patch in a detached Git worktree.

This is a change-review boundary, not a sandbox. Only use a trusted local
repository (checkout may invoke configured Git filters). Never run code or
merge into the source branch. A candidate is retained for manual review.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import subprocess
import tempfile

MAX_PATCH = 256 * 1024
MAX_FILES = 30
SAFE_EXT = {".cs", ".py", ".cpp", ".h", ".hpp", ".c", ".js", ".ts", ".tsx", ".md", ".txt", ".json", ".xaml", ".css", ".html"}
FORBIDDEN_PARTS = {".git", ".github", ".gitmodules", ".gitattributes", ".gitconfig", ".env", "node_modules", "runtime", "bin", "obj", "dist"}
SAFE_NAME = re.compile(r"[A-Za-z0-9_. /-]+\Z")

def git(root, *args, input_bytes=None, timeout=30):
    # Avoid inherited repository/index overrides and shell invocation.
    env = {k:v for k,v in os.environ.items() if not k.upper().startswith("GIT_")}
    with tempfile.TemporaryDirectory(prefix="YongLink-no-hooks-") as hooks:
        p = subprocess.run(["git","-c","core.hooksPath="+hooks,
                        "-c","core.fsmonitor=false","-c","submodule.recurse=false","-C",str(root),*args],
                       input=input_bytes, stdin=subprocess.DEVNULL if input_bytes is None else None, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout, env=env)
    if p.returncode:
        raise RuntimeError("Git command failed: "+args[0])
    if len(p.stdout)>4*1024*1024:raise ValueError("Git response too large")
    return p.stdout

def check_path(raw):
    name=raw.decode("utf-8","strict")
    p=PurePosixPath(name)
    parts=p.parts
    if (not parts or p.is_absolute() or "\\" in name or not SAFE_NAME.fullmatch(name)
            or any(x in (".","..") or x.lower() in FORBIDDEN_PARTS or x.startswith(".") or x.endswith((".", " ")) for x in parts)
            or p.suffix.lower() not in SAFE_EXT
            or any(re.fullmatch(r"(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?",x) for x in parts)):
        raise ValueError("Unsupported patch path")
    return name

def patch_paths(root, data):
    if not isinstance(data,bytes) or not data or len(data)>MAX_PATCH or b"\x00" in data:
        raise ValueError("Patch size/type")
    data.decode("utf-8","strict")
    # Deliberately support edits to existing regular text files only. No
    # additions, deletions, renames, permission changes, binary or submodules.
    if re.search(rb"(?m)^(?:GIT binary patch|Binary files |new file mode |deleted file mode |old mode |new mode |rename (?:from|to) |copy (?:from|to) |similarity index |dissimilarity index )",data):
        raise ValueError("Only regular text edits are supported")
    raw=git(root,"apply","--numstat","-z","-",input_bytes=data)
    names=[]
    for row in raw.split(b"\x00"):
        if not row:continue
        parts=row.split(b"\t",2)
        if len(parts)!=3 or not parts[0].isdigit() or not parts[1].isdigit():raise ValueError("Unsupported patch format")
        names.append(check_path(parts[2]))
    if not names or len(names)>MAX_FILES or len({x.casefold() for x in names})!=len(names):
        raise ValueError("Patch file count or collision")
    for name in names:
        entry=git(root,"ls-tree","-z","HEAD","--",name).split(b"\x00")[0]
        if not entry.startswith(b"100644 blob ") or entry.split(b"\t",1)[-1].decode("utf-8")!=name:
            raise ValueError("Patch must edit tracked regular files")
    return sorted(names)

def stage(repo, patch, *, approved=False, candidate_root=None, expected_sha256=None):
    if approved is not True:raise PermissionError("Explicit patch approval required")
    repo=Path(repo).resolve(strict=True)
    root=Path(os.fsdecode(git(repo,"rev-parse","--show-toplevel").strip())).resolve(strict=True)
    if root!=repo:raise ValueError("Choose repository root")
    if git(root,"status","--porcelain","--untracked-files=normal"):raise ValueError("Source repository must be clean")
    base=git(root,"rev-parse","HEAD").decode("ascii").strip()
    patch=Path(patch)
    if patch.stat().st_size>MAX_PATCH:raise ValueError("Patch size")
    data=patch.read_bytes()
    if expected_sha256 is not None and hashlib.sha256(data).hexdigest()!=expected_sha256:raise ValueError("Patch changed after approval")
    names=patch_paths(root,data)
    # The destination is created outside the source repository by us.
    parent=Path(candidate_root or tempfile.gettempdir()).resolve(strict=True)
    if parent==root or root in parent.parents:raise ValueError("Candidate must be outside repository")
    folder=Path(tempfile.mkdtemp(prefix="YongLink-review-",dir=parent))
    candidate=folder/"worktree"
    created=False
    try:
        git(root,"worktree","add","--detach",str(candidate),base);created=True
        for name in names:
            path=candidate/name
            if path.is_symlink() or not path.is_file() or candidate.resolve() not in path.resolve().parents or any(x.is_symlink() for x in path.parents if x!=candidate.parent):
                raise ValueError("Unsafe candidate path")
        git(candidate,"apply","--check","-",input_bytes=data)
        git(candidate,"apply","-",input_bytes=data)
        changed=sorted(os.fsdecode(x) for x in git(candidate,"diff","--name-only","-z").split(b"\x00") if x)
        if changed!=names or git(candidate,"diff","--cached","--name-only") or git(candidate,"ls-files","--others","--exclude-standard"):
            raise RuntimeError("Unexpected changes")
        git(candidate,"diff","--check")
        if git(root,"rev-parse","HEAD").decode("ascii").strip()!=base or git(root,"status","--porcelain","--untracked-files=normal"):
            raise RuntimeError("Source changed during review")
        return {"base":base,"candidate":str(candidate),"files":names,"status":"staged_for_review","tests":"not_run","merged":False}
    except Exception:
        # Only delete worktree created by this call, never the original repo.
        if created:
            try:git(root,"worktree","remove","--force",str(candidate))
            except Exception:pass
        try:folder.rmdir()
        except OSError:pass
        raise

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo",required=True)
    p.add_argument("--patch",required=True)
    p.add_argument("--approve",action="store_true")
    a=p.parse_args()
    try:
        result=stage(a.repo,a.patch,approved=a.approve)
        print(json.dumps(result,ensure_ascii=False))
    except Exception as e:
        print(json.dumps({"status":"failed","error":type(e).__name__}))
        return 2
    return 0

if __name__=="__main__":raise SystemExit(main())
