import json
import tempfile
import unittest
from pathlib import Path
from tools.gemini_compat import readiness, resolve

class GeminiCompatibilityTests(unittest.TestCase):
    def test_missing_and_no_personal_subscription(self):
        r=readiness({},lambda _:None)
        self.assertFalse(r["node_installed"])
        self.assertFalse(r["cli_installed"])
        self.assertFalse(r["personal_subscription_supported"])
        self.assertFalse(r["execution_enabled"])
    def test_key_presence_only(self):
        r=readiness({"GEMINI_API_KEY":"synthetic-key"},lambda _:None)
        self.assertTrue(r["api_key_configured"])
        self.assertNotIn("synthetic-key",json.dumps(r))
        self.assertFalse(r["execution_enabled"])
    def test_official_npm_entry_and_path_escape(self):
        with tempfile.TemporaryDirectory() as root:
            p=Path(root)/"npm/node_modules/@google/gemini-cli"
            p.mkdir(parents=True)
            (p/"index.js").write_text("")
            manifest=p/"package.json"
            manifest.write_text(json.dumps({"name":"@google/gemini-cli","version":"fixture","bin":{"gemini":"index.js"}}))
            env={"APPDATA":root}
            self.assertEqual(resolve(env,lambda n:"node.exe" if n=="node.exe" else None)[2],"fixture")
            manifest.write_text(json.dumps({"name":"@google/gemini-cli","bin":"../outside.js"}))
            (p.parent/"outside.js").write_text("")
            self.assertIsNone(resolve(env,lambda _:None)[1])
