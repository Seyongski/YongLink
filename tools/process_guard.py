"""Local worker exclusion and best-effort process containment.
Windows job assignment occurs immediately after spawn, not atomically at creation.
No claim of a complete security sandbox or containment of pre-assignment children.
"""
from contextlib import contextmanager
import os
import time
from pathlib import Path

@contextmanager
def worker_lease(db_path):
    path=Path(str(db_path)+".worker.lock")
    with path.open("a+b") as f:
        if f.seek(0,os.SEEK_END)==0:
            f.write(b"0");f.flush()
        f.seek(0)
        if os.name=="nt":
            import msvcrt
            try:msvcrt.locking(f.fileno(),msvcrt.LK_NBLCK,1)
            except OSError as e:raise RuntimeError("execution worker already active") from e
            try:yield
            finally:
                f.seek(0);msvcrt.locking(f.fileno(),msvcrt.LK_UNLCK,1)
        else:
            import fcntl
            try:fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except OSError as e:raise RuntimeError("execution worker already active") from e
            try:yield
            finally:fcntl.flock(f,fcntl.LOCK_UN)

class WindowsJob:
    def __init__(self,p):
        self.handle=None
        if os.name!="nt":return
        import ctypes as c
        from ctypes import wintypes as w
        class Basic(c.Structure):
            _fields_=[("PerProcessUserTimeLimit",c.c_longlong),("PerJobUserTimeLimit",c.c_longlong),("LimitFlags",w.DWORD),
                      ("MinimumWorkingSetSize",c.c_size_t),("MaximumWorkingSetSize",c.c_size_t),("ActiveProcessLimit",w.DWORD),
                      ("Affinity",c.c_size_t),("PriorityClass",w.DWORD),("SchedulingClass",w.DWORD)]
        class Io(c.Structure):
            _fields_=[(name,c.c_ulonglong) for name in ("ReadOperationCount","WriteOperationCount","OtherOperationCount","ReadTransferCount","WriteTransferCount","OtherTransferCount")]
        class Extended(c.Structure):
            _fields_=[("BasicLimitInformation",Basic),("IoInfo",Io),("ProcessMemoryLimit",c.c_size_t),("JobMemoryLimit",c.c_size_t),("PeakProcessMemoryUsed",c.c_size_t),("PeakJobMemoryUsed",c.c_size_t)]
        class Accounting(c.Structure):
            _fields_=[("TotalUserTime",c.c_longlong),("TotalKernelTime",c.c_longlong),
                      ("ThisPeriodTotalUserTime",c.c_longlong),("ThisPeriodTotalKernelTime",c.c_longlong),
                      ("TotalPageFaultCount",w.DWORD),("TotalProcesses",w.DWORD),
                      ("ActiveProcesses",w.DWORD),("TotalTerminatedProcesses",w.DWORD)]
        self.accounting=Accounting
        self.ctypes=c
        k=c.WinDLL("kernel32",use_last_error=True)
        k.CreateJobObjectW.argtypes=[c.c_void_p,w.LPCWSTR];k.CreateJobObjectW.restype=w.HANDLE
        k.SetInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD];k.SetInformationJobObject.restype=w.BOOL
        k.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE];k.AssignProcessToJobObject.restype=w.BOOL
        k.TerminateJobObject.argtypes=[w.HANDLE,w.UINT];k.TerminateJobObject.restype=w.BOOL
        k.QueryInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.c_void_p];k.QueryInformationJobObject.restype=w.BOOL
        k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
        self.kernel=k
        h=k.CreateJobObjectW(None,None)
        if not h:raise OSError("Windows job creation failed")
        self.handle=h
        settings=Extended();settings.BasicLimitInformation.LimitFlags=0x2000
        if not k.SetInformationJobObject(h,9,c.byref(settings),c.sizeof(settings)) or not k.AssignProcessToJobObject(h,int(p._handle)):
            self.close();raise OSError("Windows job assignment failed")
    def terminate_and_wait(self,timeout=5):
        """Wait for job members to exit before releasing their working folder."""
        if not self.handle:return True
        try:
            self.kernel.TerminateJobObject(self.handle,1)
            until=time.monotonic()+timeout
            while True:
                data=self.accounting()
                if not self.kernel.QueryInformationJobObject(self.handle,1,self.ctypes.byref(data),self.ctypes.sizeof(data),None):return False
                if data.ActiveProcesses==0:return True
                if time.monotonic()>=until:return False
                time.sleep(.025)
        finally:self.close()
    def close(self):
        if self.handle:
            self.kernel.CloseHandle(self.handle);self.handle=None
