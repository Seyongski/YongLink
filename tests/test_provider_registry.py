import json
import unittest
from pathlib import Path
from tools.provider_registry import ProviderRegistry

class ProviderRegistryTests(unittest.TestCase):
    def setUp(self):
        self.doc = json.loads((Path(__file__).resolve().parents[1]/"providers/catalog.json").read_text(encoding="utf-8"))
        self.registry = ProviderRegistry(self.doc)

    def test_priority(self):
        self.assertEqual([e["id"] for e in self.registry.list()],["codex","antigravity-cli","gemini-cli","chatgpt"])

    def test_retirement_preserves_history(self):
        self.doc["providers"][2]["lifecycle"]="retired"
        r=ProviderRegistry(self.doc)
        self.assertNotIn("gemini-cli",[e["id"] for e in r.list()])
        self.assertIn("gemini-cli",[e["id"] for e in r.list(True)])

    def test_future_provider(self):
        entry=dict(self.doc["providers"][0],id="future-ai",name="Future AI",company="Other",adapter="future_adapter",execution_probe="pending")
        self.registry.register(entry)
        self.assertIn("future-ai",[e["id"] for e in self.registry.list()])
        self.assertFalse(self.registry.execution_ready("future-ai",{"future_adapter"},True))

    def test_duplicate(self):
        with self.assertRaises(ValueError): self.registry.register(self.doc["providers"][0])

    def test_unknown_version(self):
        with self.assertRaises(ValueError): ProviderRegistry(dict(self.doc,schema_version=2))

    def test_no_unverified_execution(self):
        self.doc["providers"][0]["execution_probe"]="pending"
        r=ProviderRegistry(self.doc)
        self.assertFalse(r.execution_ready("codex",{"codex_app_server"},True))
        self.assertFalse(self.registry.execution_ready("claude-code",{"claude_cli"},True))

    def test_auth_and_adapter_required(self):
        self.doc["providers"][0]["execution_probe"]="verified"
        r=ProviderRegistry(self.doc)
        self.assertFalse(r.execution_ready("codex",set(),True))
        self.assertFalse(r.execution_ready("codex",{"codex_app_server"},False))
        self.assertTrue(r.execution_ready("codex",{"codex_app_server"},True))

    def test_no_personal_gemini_login(self):
        g=next(e for e in self.registry.list() if e["id"]=="gemini-cli")
        self.assertNotIn("google_account",g["auth_modes"])
        self.assertEqual(g["successor"],"antigravity-cli")
