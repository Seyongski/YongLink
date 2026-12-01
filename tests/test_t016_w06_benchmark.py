"""Fast harness-policy regression: no build, provider or timed workload."""
import contextlib
import io
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import ai_workload_benchmark as bench


class WorkloadBenchmarkPolicy(unittest.TestCase):
    def test_timing_requires_slot_and_lock(self):
        with patch.object(sys, "argv", ["benchmark", "--output", "unused",
                                        "--package-source", "unused"]), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as error:
                bench.main()
            self.assertEqual(error.exception.code, 2)

    def test_busy_lock_not_removed_and_no_build(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            lock = root / "busy"
            lock.mkdir()
            args = ["benchmark", "--output", str(root / "out"),
                    "--package-source", str(root), "--slot-approved", "--lock", str(lock)]
            with patch.object(sys, "argv", args), patch.object(bench, "command", side_effect=[(bench.BASE+"\n").encode(), b"t016/w06\n"]), patch.object(bench.subprocess, "run"), patch.object(bench, "build") as build:
                with self.assertRaises(FileExistsError):
                    bench.main()
                build.assert_not_called()
            self.assertTrue(lock.is_dir())
            self.assertIn("FileExistsError", (root/"out"/"report.json").read_text())

    def test_verify_only_never_times_or_locks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            args = ["benchmark", "--verify-only", "--output", str(root/"out"),
                    "--package-source", str(root)]
            with patch.object(sys, "argv", args), patch.object(bench, "command", side_effect=[(bench.BASE+"\n").encode(), b"t016/w06\n", b"PASS: W06 fixture", b"PASS: W06 fixture"]) as cmd, patch.object(bench.subprocess, "run"), patch.object(bench, "build", return_value=(root/"fake.exe", {})):
                bench.main()
            self.assertEqual(cmd.call_count, 4)
            self.assertIn('"raw": []', (root/"out"/"report.json").read_text())
