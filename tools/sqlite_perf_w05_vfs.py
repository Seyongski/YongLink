"""Fixture-only wrapper around the installed Windows SQLite VFS.
Delegates every operation to the same native VFS, no durability policy changes.
Only explicit URI connections use the registered non-default VFS.
"""
import ctypes as C
import os
from pathlib import Path
import sqlite3
import time

P=C.c_void_p; I=C.c_int; L=C.c_int64
class Vfs(C.Structure):
    _fields_=[('iVersion',I),('szOsFile',I),('mxPathname',I),('pNext',P),('zName',C.c_char_p),('pAppData',P)]+[(k,P) for k in ('xOpen','xDelete','xAccess','xFullPathname','xDlOpen','xDlError','xDlSym','xDlClose','xRandomness','xSleep','xCurrentTime','xGetLastError','xCurrentTimeInt64','xSetSystemCall','xGetSystemCall','xNextSystemCall')]
class IoMethods(C.Structure):
    _fields_=[('iVersion',I)]+[(k,P) for k in ('xClose','xRead','xWrite','xTruncate','xSync','xFileSize','xLock','xUnlock','xCheckReservedLock','xFileControl','xSectorSize','xDeviceCharacteristics','xShmMap','xShmLock','xShmBarrier','xShmUnmap','xFetch','xUnfetch')]
OPEN=C.CFUNCTYPE(I,P,P,P,I,C.POINTER(I))
SIGNATURES={'xClose':(P,), 'xRead':(P,P,I,L),'xWrite':(P,P,I,L),'xSync':(P,I),'xLock':(P,I),'xUnlock':(P,I)}

class FixtureVfs:
    def __init__(self):
        if os.name!='nt':raise RuntimeError('Windows fixture VFS required')
        import _sqlite3
        self.dll=C.CDLL(str(Path(_sqlite3.__file__).parent/'sqlite3.dll'))
        self.dll.sqlite3_libversion.restype=C.c_char_p
        if self.dll.sqlite3_libversion().decode()!=sqlite3.sqlite_version:raise RuntimeError('SQLite DLL mismatch')
        self.dll.sqlite3_vfs_find.argtypes=[C.c_char_p];self.dll.sqlite3_vfs_find.restype=P
        self.dll.sqlite3_vfs_register.argtypes=[C.POINTER(Vfs),I];self.dll.sqlite3_vfs_register.restype=I
        self.dll.sqlite3_vfs_unregister.argtypes=[C.POINTER(Vfs)];self.dll.sqlite3_vfs_unregister.restype=I
        self.native=self.dll.sqlite3_vfs_find(None);self.name=b'w05_fixture_profile'
        if not self.native or self.dll.sqlite3_vfs_find(self.name):raise RuntimeError('missing default or duplicate fixture VFS')
        orig=C.cast(self.native,C.POINTER(Vfs)).contents
        if orig.iVersion not in (1,2,3):raise RuntimeError('unsupported VFS version')
        self.vfs=Vfs();size={1:Vfs.xCurrentTimeInt64.offset,2:Vfs.xSetSystemCall.offset,3:C.sizeof(Vfs)}[orig.iVersion];C.memmove(C.byref(self.vfs),self.native,size)
        self.vfs.pNext=None;self.vfs.zName=self.name;self.files={};self.errors=[];self.metrics=None;self.phase='other';self.native_open=OPEN(orig.xOpen)
        self.callbacks={k:C.CFUNCTYPE(I,*args)(self._wrap(k,C.CFUNCTYPE(I,*args))) for k,args in SIGNATURES.items()}
        self.open_cb=OPEN(self._open);self.vfs.xOpen=C.cast(self.open_cb,P).value
        if self.dll.sqlite3_vfs_register(C.byref(self.vfs),0)!=0:raise RuntimeError('VFS registration failed')
        if self.dll.sqlite3_vfs_find(None)!=self.native:raise RuntimeError('default VFS unexpectedly changed')
    def _open(self,vfs,zname,file,flags,outflags):
        rc=self.native_open(self.native,zname,file,flags,outflags)
        if rc:return rc
        try:
            ptr=C.cast(file,C.POINTER(P));native=ptr[0];orig=C.cast(native,C.POINTER(IoMethods)).contents
            size={1:IoMethods.xShmMap.offset,2:IoMethods.xFetch.offset,3:C.sizeof(IoMethods)}[orig.iVersion]
            methods=IoMethods();C.memmove(C.byref(methods),native,size)
            funcs={k:C.CFUNCTYPE(I,*args)(getattr(orig,k)) for k,args in SIGNATURES.items()}
            kind='db' if flags&0x100 else 'journal' if flags&0x800 else 'wal' if flags&0x80000 else 'other'
            for k,callback in self.callbacks.items():setattr(methods,k,C.cast(callback,P).value)
            self.files[file]=(methods,funcs,kind);ptr[0]=C.addressof(methods);return 0
        except BaseException as e:
            self.errors.append(repr(e));return 10 # SQLITE_IOERR; fixture aborts
    def _wrap(self,key,typ):
        def call(file,*args):
            try:
                methods,funcs,kind=self.files[file];fn=funcs[key];t=time.perf_counter_ns();rc=fn(file,*args);elapsed=(time.perf_counter_ns()-t)/1e6
                if self.metrics is not None and key!='xClose':
                    prefix='vfs_'+self.phase+'_'+key[1:].lower()+'_'+kind
                    self.metrics[prefix+'_ms']=self.metrics.get(prefix+'_ms',0)+elapsed
                    self.metrics[prefix+'_calls']=self.metrics.get(prefix+'_calls',0)+1
                    if key in ('xRead','xWrite'):self.metrics[prefix+'_requested_bytes']=self.metrics.get(prefix+'_requested_bytes',0)+args[1]
                    if rc:self.metrics[prefix+'_nonzero']=self.metrics.get(prefix+'_nonzero',0)+1
                if key=='xClose':self.files.pop(file,None)
                return rc
            except BaseException as e:self.errors.append(repr(e));return 10
        return call
    def connect(self,path,**kwargs):
        return sqlite3.connect(Path(path).resolve().as_uri()+'?vfs='+self.name.decode(),uri=True,**kwargs)
    def close(self):
        if self.files:raise RuntimeError('fixture VFS connections still open')
        if self.dll.sqlite3_vfs_unregister(C.byref(self.vfs))!=0:raise RuntimeError('VFS unregister failed')
        if self.dll.sqlite3_vfs_find(None)!=self.native:raise RuntimeError('default VFS changed')
        if self.errors:raise RuntimeError('VFS callback errors: '+repr(self.errors))
