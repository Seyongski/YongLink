import tempfile
from pathlib import Path
import unittest
from tools.worktree_review import git, stage, patch_paths, check_path

class WorktreeReviewTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.repo=self.root/"source"
        self.repo.mkdir()
        git(self.repo,"init")
        (self.repo/"hello.py").write_text("VALUE = 1\n",encoding="utf-8")
        git(self.repo,"add","hello.py")
        git(self.repo,"-c","user.name=Fixture","-c","user.email=fixture@example.invalid","commit","-m","fixture")
        self.patch=self.root/"change.patch"
        self.patch.write_bytes(b"diff --git a/hello.py b/hello.py\n--- a/hello.py\n+++ b/hello.py\n@@ -1 +1 @@\n-VALUE = 1\n+VALUE = 2\n")
    def test_stage_isolation(self):
        result=stage(self.repo,self.patch,approved=True,candidate_root=self.root)
        candidate=Path(result["candidate"])
        try:
            self.assertEqual((candidate/"hello.py").read_text(),"VALUE = 2\n")
            self.assertEqual((self.repo/"hello.py").read_text(),"VALUE = 1\n")
            self.assertFalse(git(self.repo,"status","--porcelain"))
            self.assertEqual(result["tests"],"not_run")
            self.assertFalse(result["merged"])
            self.assertEqual(result["files"],["hello.py"])
        finally:git(self.repo,"worktree","remove","--force",str(candidate))
    def test_approval_required(self):
        with self.assertRaises(PermissionError):stage(self.repo,self.patch,candidate_root=self.root)
    def test_dirty_source_rejected(self):
        (self.repo/"hello.py").write_text("dirty")
        with self.assertRaises(ValueError):stage(self.repo,self.patch,approved=True,candidate_root=self.root)
    def test_forbidden_paths_and_modes(self):
        for path in (b"../escape.py",b".git/config.py",b"CON.py",b"foo/.env.py",b"bin/test.py",b"C:/escape.py"):
            with self.assertRaises(ValueError):check_path(path)
        with self.assertRaises(ValueError):patch_paths(self.repo,b"diff --git a/hello.py b/hello.py\nold mode 100644\nnew mode 100755\n")
    def test_conflict_does_not_mutate_source(self):
        self.patch.write_bytes(self.patch.read_bytes().replace(b"-VALUE = 1",b"-VALUE = 9"))
        with self.assertRaises(RuntimeError):stage(self.repo,self.patch,approved=True,candidate_root=self.root)
        self.assertFalse(git(self.repo,"status","--porcelain"))
        self.assertEqual(len(git(self.repo,"worktree","list","--porcelain").split(b"worktree ")),2)
    def test_changed_patch_after_approval(self):
        with self.assertRaises(ValueError):stage(self.repo,self.patch,approved=True,candidate_root=self.root,expected_sha256="0"*64)
        self.assertFalse(git(self.repo,"status","--porcelain"))
