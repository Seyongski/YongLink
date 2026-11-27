from pathlib import Path
import sys
import os
import time
import tempfile
import threading
import unittest
from tools.execution_manager import EventParser, run_process

class StabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
    def run_fixture(self,code,cancel=None,timeout=5):
        p=EventParser("codex",None)
        return run_process([sys.executable,"-c",code],None,self.tmp.name,timeout,cancel or threading.Event(),p,lambda _:None)
    def test_oversize_event_stops(self):
        self.assertEqual(self.run_fixture("print('x'*1100000,flush=True)"),"failed")
    def test_cancelled_before_spawn(self):
        c=threading.Event();c.set()
        marker=Path(self.tmp.name)/"spawned"
        self.assertEqual(self.run_fixture("from pathlib import Path;Path('spawned').touch()",c),"cancelled")
        self.assertFalse(marker.exists())
    def test_terminal_event_nonzero_exit(self):
        self.assertEqual(self.run_fixture("print('{\"type\":\"turn.completed\"}',flush=True);raise SystemExit(2)"),"failed")
    def test_worker_lease_exclusion(self):
        from tools.process_guard import worker_lease
        p=Path(self.tmp.name)/"db"
        with worker_lease(p):
            with self.assertRaises(RuntimeError):
                with worker_lease(p):pass
        with worker_lease(p):pass
    @unittest.skipUnless(os.name=="nt","Windows job-object test")
    def test_descendant_terminated_after_parent_exit(self):
        # Child inherits the job after the parent is assigned; it should never
        # reach its delayed marker even after parent successfully exits.
        child="import time;from pathlib import Path;Path('child-started').touch();time.sleep(2);Path('child-survived').touch()"
        code="import subprocess,sys,time;time.sleep(.3);subprocess.Popen([sys.executable,'-c',"+repr(child)+"],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL);time.sleep(.5);print('{\"type\":\"turn.completed\"}',flush=True)"
        self.assertEqual(self.run_fixture(code),"completed")
        self.assertTrue((Path(self.tmp.name)/"child-started").exists())
        time.sleep(2.2)
        self.assertFalse((Path(self.tmp.name)/"child-survived").exists())
