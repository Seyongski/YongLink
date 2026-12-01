"""Trusted temporary Git fixtures; no candidate execution, no real project."""
from pathlib import Path
import tempfile
import unittest

from tools import t019_candidates as candidate
from tools.worktree_review import git


class ScopedCandidateTests(unittest.TestCase):
    def test_separate_worktree_scope_and_changed_diff(self):
        with tempfile.TemporaryDirectory(prefix="t019-fixture-") as temp:
            root = Path(temp) / "repo"
            root.mkdir()
            git(root, "init", "-b", "feature/fixture")
            git(root, "config", "user.email", "fixture@example.invalid")
            git(root, "config", "user.name", "fixture")
            (root / "a.py").write_bytes(b"value = 1\n")
            (root / "b.py").write_bytes(b"value = 2\n")
            git(root, "add", "a.py", "b.py")
            git(root, "commit", "-m", "fixture")
            base = git(root, "rev-parse", "HEAD").decode().strip()
            edit = [{"path": "a.py", "old": "value = 1", "new": "value = 3"}]
            proposal = candidate.propose(root, "feature/fixture", base, ["a.py"], edit)
            with self.assertRaises(PermissionError):
                candidate.propose(root, "feature/fixture", base, ["b.py"], edit)
            with self.assertRaises(PermissionError):
                candidate.propose(root, "main", base, ["a.py"], edit)
            with self.assertRaises(PermissionError):
                candidate.stage(root, "feature/fixture", base, ["a.py"], proposal["patch"],
                                expected_patch="a"*64, candidate_root=temp)
            result = candidate.stage(root, "feature/fixture", base, ["a.py"], proposal["patch"],
                                     expected_patch=proposal["sha256"], candidate_root=temp)
            worktree = Path(result["candidate"])
            try:
                self.assertEqual((root / "a.py").read_bytes(), b"value = 1\n")
                self.assertFalse(git(root, "status", "--porcelain"))
                candidate.verify(root, "feature/fixture", base, ["a.py"], worktree, result["sha256"])
                with self.assertRaises(PermissionError):
                    candidate.prepare_validation(root, "feature/fixture", base, ["a.py"],
                                                 worktree, result["sha256"], python_runtime=temp,
                                                 profile="python")
                with self.assertRaises(PermissionError):
                    candidate.merge_approved(root, "feature/fixture", base, ["a.py"],
                                             worktree, result["sha256"], report="unused",
                                             expected_report="a"*64, profile="python")
                (worktree / "a.py").write_bytes(b"value = 4\n")
                with self.assertRaises(PermissionError):
                    candidate.verify(root, "feature/fixture", base, ["a.py"], worktree, result["sha256"])
            finally:
                git(root, "worktree", "remove", "--force", str(worktree))
