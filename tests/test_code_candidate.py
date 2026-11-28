import hashlib
import tempfile
import unittest
from pathlib import Path
from tools.worktree_review import git, stage
from tools.code_candidate import generate, snapshot

class CodeCandidateTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.repo=self.root/"src";self.repo.mkdir()
        git(self.repo,"init")
        (self.repo/"a.py").write_bytes(b"VALUE=1\n")
        git(self.repo,"add","a.py")
        git(self.repo,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-m","base")
        self.base=git(self.repo,"rev-parse","HEAD").decode().strip()
    def test_generate_apply_isolated(self):
        r=generate(self.repo,self.base,[{"path":"a.py","old":"VALUE=1","new":"VALUE=2"}])
        self.assertEqual(r["sha256"],hashlib.sha256(r["patch"].encode()).hexdigest())
        patch=self.root/"candidate.patch";patch.write_bytes(r["patch"].encode())
        out=stage(self.repo,patch,approved=True,candidate_root=self.root,expected_sha256=r["sha256"])
        try:self.assertEqual((Path(out["candidate"])/"a.py").read_text(),"VALUE=2\n")
        finally:git(self.repo,"worktree","remove","--force",out["candidate"])
        self.assertEqual((self.repo/"a.py").read_text(),"VALUE=1\n")
    def test_snapshot(self):
        self.assertEqual(snapshot(self.repo,["a.py"])["files"],{"a.py":"VALUE=1\n"})
    def test_wrong_base_and_anchor(self):
        with self.assertRaises(ValueError):generate(self.repo,"bad",[{"path":"a.py","old":"VALUE=1","new":"VALUE=2"}])
        with self.assertRaises(ValueError):generate(self.repo,self.base,[{"path":"a.py","old":"absent","new":"VALUE=2"}])
    def test_disallowed_path(self):
        with self.assertRaises(ValueError):snapshot(self.repo,["../escape.py"])
        with self.assertRaises(ValueError):generate(self.repo,self.base,[{"path":"missing.py","old":"x","new":"y"}])
