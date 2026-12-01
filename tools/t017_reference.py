"""Read a bounded current-user DPAPI queue conversation reference.
Only a fixed local profile directory and canonical opaque GUID are accepted.
The plaintext exists only in the short-lived trusted IPC process.
"""
import ctypes
import json
import os
from pathlib import Path
import re

MAX_BYTES = 1024 * 1024


def decrypt_dpapi(encrypted):
    if os.name != "nt":
        raise PermissionError("Windows DPAPI required")
    from ctypes import wintypes as w

    class Blob(ctypes.Structure):
        _fields_ = [("size",w.DWORD),("data",ctypes.c_void_p)]

    crypt = ctypes.WinDLL("crypt32",use_last_error=True)
    kernel = ctypes.WinDLL("kernel32",use_last_error=True)
    crypt.CryptUnprotectData.argtypes = [ctypes.POINTER(Blob),ctypes.c_void_p,
        ctypes.c_void_p,ctypes.c_void_p,ctypes.c_void_p,w.DWORD,ctypes.POINTER(Blob)]
    crypt.CryptUnprotectData.restype = w.BOOL
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    kernel.LocalFree.restype = ctypes.c_void_p
    buf = ctypes.create_string_buffer(encrypted)
    inp = Blob(len(encrypted),ctypes.addressof(buf))
    out = Blob()
    try:
        if not crypt.CryptUnprotectData(ctypes.byref(inp),None,None,None,None,1,ctypes.byref(out)):
            raise PermissionError("DPAPI reference unavailable")
        if not 0 < out.size <= MAX_BYTES or not out.data:
            raise ValueError("invalid DPAPI reference size")
        return bytearray(ctypes.string_at(out.data,out.size))
    finally:
        ctypes.memset(buf,0,len(buf))
        if out.data:
            ctypes.memset(out.data,0,out.size)
            kernel.LocalFree(out.data)


def read_reference(root, ref, sha, request, *, decrypt=decrypt_dpapi):
    if not isinstance(ref,str) or not re.fullmatch(r"[0-9a-f]{32}",ref):
        raise ValueError("invalid conversation reference")
    path = Path(root) / (ref+".dpapi")
    with path.open("rb") as f:
        encrypted = f.read(MAX_BYTES+1)
    if not 0 < len(encrypted) <= MAX_BYTES:
        raise ValueError("invalid encrypted reference size")
    raw = decrypt(encrypted)
    try:
        record = json.loads(raw)
        session = record["Conversation"]
        turns = session["Turns"]
        if (record["Id"] != ref or session["Id"] != ref or record["Sha"] != sha or
                record["Request"] != request or session["Provider"] != request["provider"] or
                session["Account"] != request["account"] or session["Workspace"] != request["workspace"] or
                len(turns) != 1 or turns[0]["Id"] != record["TurnId"] or
                turns[0]["Request"] != request["prompt"] or turns[0]["Status"] != "queued"):
            raise PermissionError("encrypted request reference changed")
    finally:
        if isinstance(raw,bytearray):
            raw[:] = b"\x00"*len(raw)
