"""Local worker exclusion and best-effort process containment.
ExecutionManager launches suspended on Windows and assigns before resume.
This helper does not itself create suspended processes or establish a security sandbox.
"""
from contextlib import contextmanager
import os
import time
from pathlib import Path

@contextmanager
def _windows_byte_lease(f):
    """Lock the existing first byte, even at EOF; no sentinel writes.

    LockFile is immediate for a synchronous handle and interoperates with
    the previous CRT byte-range lock. Keep the stable file, never truncate,
    rename or unlink it. Map only Win32 ERROR_LOCK_VIOLATION to contention.
    """
    import ctypes as c
    from ctypes import wintypes as w
    import msvcrt
    k = c.WinDLL("kernel32", use_last_error=True)
    args = [w.HANDLE, w.DWORD, w.DWORD, w.DWORD, w.DWORD]
    lock, unlock = k.LockFile, k.UnlockFile
    lock.argtypes = unlock.argtypes = args
    lock.restype = unlock.restype = w.BOOL
    handle = msvcrt.get_osfhandle(f.fileno())
    if not lock(handle, 0, 0, 1, 0):
        error = c.get_last_error()
        if error == 33:  # ERROR_LOCK_VIOLATION, not ACCESS_DENIED
            raise RuntimeError("execution worker already active") from c.WinError(error)
        raise c.WinError(error)
    try:
        yield
    finally:
        if not unlock(handle, 0, 0, 1, 0):
            raise c.WinError(c.get_last_error())


@contextmanager
def worker_lease(db_path):
    path = Path(str(db_path) + ".worker.lock")
    # O_CREAT without truncation; no write is needed before acquiring an
    # exclusive lock. Another process may already own byte 0 of an empty file.
    with path.open("a+b", buffering=0) as f:
        if os.name == "nt":
            with _windows_byte_lease(f):
                yield
        else:
            import errno
            import fcntl
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as e:
                if e.errno not in (errno.EAGAIN, errno.EWOULDBLOCK):
                    raise
                raise RuntimeError("execution worker already active") from e
            try:
                yield
            finally:
                fcntl.flock(f, fcntl.LOCK_UN)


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
        self.extended=Extended
        self.ctypes=c
        k=c.WinDLL("kernel32",use_last_error=True)
        k.CreateJobObjectW.argtypes=[c.c_void_p,w.LPCWSTR];k.CreateJobObjectW.restype=w.HANDLE
        k.SetInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD];k.SetInformationJobObject.restype=w.BOOL
        k.AssignProcessToJobObject.argtypes=[w.HANDLE,w.HANDLE];k.AssignProcessToJobObject.restype=w.BOOL
        k.TerminateJobObject.argtypes=[w.HANDLE,w.UINT];k.TerminateJobObject.restype=w.BOOL
        k.QueryInformationJobObject.argtypes=[w.HANDLE,c.c_int,c.c_void_p,w.DWORD,c.c_void_p];k.QueryInformationJobObject.restype=w.BOOL
        k.CloseHandle.argtypes=[w.HANDLE];k.CloseHandle.restype=w.BOOL
        k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];k.OpenProcess.restype=w.HANDLE
        k.IsProcessInJob.argtypes=[w.HANDLE,w.HANDLE,c.POINTER(w.BOOL)];k.IsProcessInJob.restype=w.BOOL
        k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];k.WaitForSingleObject.restype=w.DWORD
        self.kernel=k
        h=k.CreateJobObjectW(None,None)
        if not h:raise OSError("Windows job creation failed")
        self.handle=h
        settings=Extended();settings.BasicLimitInformation.LimitFlags=0x2000
        if not k.SetInformationJobObject(h,9,c.byref(settings),c.sizeof(settings)) or not k.AssignProcessToJobObject(h,int(p._handle)):
            self.close();raise OSError("Windows job assignment failed")
    def accounting_snapshot(self):
        if not self.handle:return None
        data=self.accounting()
        if not self.kernel.QueryInformationJobObject(self.handle,1,self.ctypes.byref(data),self.ctypes.sizeof(data),None):return None
        return (int(data.TotalUserTime+data.TotalKernelTime),int(data.TotalProcesses),int(data.ActiveProcesses))
    def peak_commit_bytes(self):
        if not self.handle:return None
        data=self.extended()
        if not self.kernel.QueryInformationJobObject(self.handle,9,self.ctypes.byref(data),self.ctypes.sizeof(data),None):return None
        return int(data.PeakJobMemoryUsed)
    def _termination_handles(self):
        """Pin verified active member handles until the bounded cleanup finishes."""
        from ctypes import wintypes as w
        from .process_telemetry import PidList, MAX_MEMBERS
        c=self.ctypes
        data=PidList()
        if not self.kernel.QueryInformationJobObject(self.handle,3,c.byref(data),c.sizeof(data),None):
            return [],False
        if data.listed>MAX_MEMBERS or data.assigned!=data.listed:return [],False
        # If the list raced a child exit, conservatively report incomplete
        # evidence rather than treating an inaccessible member as absent.
        handles=[]
        complete=True
        try:
            for pid in set(data.pids[:data.listed]):
                h=self.kernel.OpenProcess(0x101000,False,pid)
                if not h:
                    complete=False
                    continue
                member=w.BOOL()
                if self.kernel.IsProcessInJob(h,self.handle,c.byref(member)) and member.value:
                    handles.append(h)
                else:
                    self.kernel.CloseHandle(h)
                    complete=False
            return handles,complete
        except BaseException:
            for h in handles:self.kernel.CloseHandle(h)
            raise
    def terminate_and_wait(self,timeout=5,*,before_close=None):
        """Wait for job members to exit before releasing their working folder."""
        if not self.handle:return True
        handles=[]
        try:
            handles,complete=self._termination_handles()
            terminated=bool(self.kernel.TerminateJobObject(self.handle,1))
            until=time.monotonic()+timeout
            while True:
                data=self.accounting()
                if not self.kernel.QueryInformationJobObject(self.handle,1,self.ctypes.byref(data),self.ctypes.sizeof(data),None):return False
                if data.ActiveProcesses==0:
                    # ActiveProcesses may reach zero before a terminating member
                    # finishes releasing its current-directory and pipe handles.
                    for h in handles:
                        remaining=max(0,int((until-time.monotonic())*1000))
                        if self.kernel.WaitForSingleObject(h,remaining)!=0:return False
                    return complete and terminated
                if time.monotonic()>=until:return False
                time.sleep(.025)
        finally:
            try:
                for h in handles:self.kernel.CloseHandle(h)
                if before_close is not None:before_close()
            finally:self.close()
    def close(self):
        if self.handle:
            if not self.kernel.CloseHandle(self.handle):
                raise OSError("Windows job handle close failed")
            self.handle=None
