import tempfile
from pathlib import Path
import unittest
from tools.provider_paths import resolve_codex

class ProviderPathTests(unittest.TestCase):
    def test_native_install_without_path(self):
        with tempfile.TemporaryDirectory(prefix="provider paths ") as d:
            exe=Path(d)/"Programs/OpenAI/Codex/bin/codex.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            self.assertEqual(resolve_codex({"LOCALAPPDATA":d},lambda _:None),str(exe))
    def test_explicit_native_path(self):
        with tempfile.TemporaryDirectory() as d:
            exe=Path(d)/"codex.exe"
            exe.touch()
            self.assertEqual(resolve_codex({"YONGLINK_CODEX_EXE":str(exe)},lambda _:None),str(exe))
    def test_missing_override(self):
        self.assertIsNone(resolve_codex({"YONGLINK_CODEX_EXE":"not-a-real.exe"},lambda _:"codex.exe"))
    def test_missing_provider(self):
        self.assertIsNone(resolve_codex({},lambda _:None))
