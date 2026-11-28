"""Generate a reviewable patch from constrained AI text edits.
No execution of AI-provided code. No source repository mutation.
"""
import difflib
import hashlib
import json
from pathlib import Path
import os
import tempfile
from .worktree_review import git, check_path, patch_paths, MAX_PATCH

def generate(repo, revision, edits):
    root=Path(repo).resolve(strict=True)
    if Path(os.fsdecode(git(root,"rev-parse","--show-toplevel").strip())).resolve()!=root:
        raise ValueError("Repository root required")
    if git(root,"status","--porcelain","--untracked-files=normal"):
        raise ValueError("Clean repository required")
    base=git(root,"rev-parse","HEAD").decode().strip()
    if revision!=base:raise ValueError("Source revision changed")
    if not isinstance(edits,list) or not 1<=len(edits)<=12:raise ValueError("Edit count")
    originals={};modified={}
    for e in edits:
        if not isinstance(e,dict) or set(e)!={"path","old","new"} or not all(isinstance(v,str) for v in e.values()):raise ValueError("Edit schema")
        name=check_path(e["path"].encode("utf-8"))
        if " " in name:raise ValueError("Space in path unsupported for generation")
        if any(name.casefold()==x.casefold() and name!=x for x in originals):raise ValueError("Case collision")
        if name not in originals:
            entry=git(root,"ls-tree","-z",base,"--",name).split(b"\x00")[0]
            if not entry.startswith(b"100644 blob ") or entry.split(b"\t",1)[-1].decode()!=name:raise ValueError("Tracked regular file required")
            raw=git(root,"show",base+":"+name)
            if len(raw)>128*1024 or b"\x00" in raw or b"\r" in raw or not raw.endswith(b"\n"):raise ValueError("Only bounded LF UTF-8 text supported")
            originals[name]=modified[name]=raw.decode("utf-8","strict")
        old,new=e["old"],e["new"]
        if not old or old==new or "\x00" in old+new or "\r" in old+new or len(old)+len(new)>32768 or modified[name].count(old)!=1:raise ValueError("Ambiguous or invalid edit")
        modified[name]=modified[name].replace(old,new,1)
        if not modified[name].endswith("\n"):raise ValueError("Final newline required")
    chunks=[]
    for name in sorted(originals):
        diff="".join(difflib.unified_diff(originals[name].splitlines(keepends=True),modified[name].splitlines(keepends=True),fromfile="a/"+name,tofile="b/"+name))
        if diff:chunks.append("diff --git a/"+name+" b/"+name+"\n"+diff)
    patch="".join(chunks).encode("utf-8")
    if not patch or len(patch)>MAX_PATCH:raise ValueError("Patch limit")
    names=patch_paths(root,patch)
    git(root,"apply","--check","-",input_bytes=patch)
    if git(root,"rev-parse","HEAD").decode().strip()!=base or git(root,"status","--porcelain","--untracked-files=normal"):raise ValueError("Source changed")
    return {"base":base,"patch":patch.decode(),"sha256":hashlib.sha256(patch).hexdigest(),"files":names}

def snapshot(repo, paths):
    root=Path(repo).resolve(strict=True)
    if Path(os.fsdecode(git(root,"rev-parse","--show-toplevel").strip())).resolve()!=root or git(root,"status","--porcelain","--untracked-files=normal"):raise ValueError("Clean repository root required")
    base=git(root,"rev-parse","HEAD").decode().strip()
    if not isinstance(paths,list) or not 1<=len(paths)<=5 or len(set(paths))!=len(paths):raise ValueError("File count")
    result={}
    for name in paths:
        if not isinstance(name,str):raise ValueError("Path")
        check_path(name.encode())
        entry=git(root,"ls-tree","-z",base,"--",name).split(b"\x00")[0]
        if not entry.startswith(b"100644 blob ") or entry.split(b"\t",1)[-1].decode()!=name:raise ValueError("Tracked regular file required")
        data=git(root,"show",base+":"+name)
        if len(data)>6000 or b"\x00" in data or b"\r" in data or not data.endswith(b"\n"):raise ValueError("Only bounded LF text")
        result[name]=data.decode("utf-8","strict")
    if sum(len(x) for x in result.values())>5500:raise ValueError("Combined input limit")
    return {"base":base,"files":result}
