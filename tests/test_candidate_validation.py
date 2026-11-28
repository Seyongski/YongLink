import json
import tempfile
import unittest
from pathlib import Path
from tools.worktree_review import git,stage
from tools.code_candidate import generate
from tools.candidate_validation import identity,prepare,review,merge

class ValidationTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.repo=self.root/"src";self.repo.mkdir()
        git(self.repo,"init")
        git(self.repo,"config","user.name","Fixture")
        git(self.repo,"config","user.email","fixture@example.invalid")
        (self.repo/"a.py").write_bytes(b"VALUE=1\n")
        git(self.repo,"add","a.py");git(self.repo,"commit","-m","base")
        self.base=git(self.repo,"rev-parse","HEAD").decode().strip()
        result=generate(self.repo,self.base,[{"path":"a.py","old":"VALUE=1","new":"VALUE=2"}])
        p=self.root/"change.patch";p.write_bytes(result["patch"].encode())
        r=stage(self.repo,p,approved=True,candidate_root=self.root)
        self.candidate=Path(r["candidate"])
        self.addCleanup(lambda:git(self.repo,"worktree","remove","--force",str(self.candidate)))
        self.digest=identity(self.repo,self.candidate,self.base)[3]
        self.report=self.root/"fixture-report.json"
        self.report.write_text(json.dumps({"base":self.base,"sha256":self.digest,"profile":"python","passed":True,"steps":[{"index":0,"exit":0},{"index":1,"exit":0}]}))
    def test_prepare_config_only(self):
        py=self.root/"trusted-runtime-fixture";py.mkdir();(py/"python.exe").touch()
        r=prepare(self.repo,self.candidate,self.base,py,root=self.root)
        self.assertEqual(r["status"],"prepared_not_run")
        cfg=Path(r["config"]).read_text()
        self.assertIn("<Networking>Disable</Networking>",cfg)
        self.assertIn("<ClipboardRedirection>Disable</ClipboardRedirection>",cfg)
        self.assertEqual(cfg.count("<ReadOnly>true</ReadOnly>"),2)
        self.assertEqual(cfg.count("<ReadOnly>false</ReadOnly>"),1)
        self.assertFalse(Path(r["report"]).exists())
    def test_approved_fixture_merge(self):
        r=review(self.repo,self.candidate,self.base,self.report)
        out=merge(self.repo,self.candidate,self.base,self.report,approved=True,reviewed=True,expected_diff=r["sha256"],expected_report=r["report_sha256"])
        self.assertEqual(out["status"],"merged")
        self.assertFalse(out["pushed"])
        self.assertEqual((self.repo/"a.py").read_text(),"VALUE=2\n")
    def test_approval_and_evidence(self):
        r=review(self.repo,self.candidate,self.base,self.report)
        with self.assertRaises(PermissionError):merge(self.repo,self.candidate,self.base,self.report,approved=False,reviewed=True,expected_diff=r["sha256"],expected_report=r["report_sha256"])
        with self.assertRaises(ValueError):merge(self.repo,self.candidate,self.base,self.report,approved=True,reviewed=True,expected_diff=r["sha256"],expected_report="0"*64)
        self.assertEqual((self.repo/"a.py").read_text(),"VALUE=1\n")
    def test_changed_candidate_and_failed_report(self):
        d=json.loads(self.report.read_text());d["passed"]=False;self.report.write_text(json.dumps(d))
        with self.assertRaises(ValueError):review(self.repo,self.candidate,self.base,self.report)
        d["passed"]=True;self.report.write_text(json.dumps(d))
        (self.candidate/"a.py").write_bytes(b"VALUE=3\n")
        with self.assertRaises(ValueError):review(self.repo,self.candidate,self.base,self.report)
