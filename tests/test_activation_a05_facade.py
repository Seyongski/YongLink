"""Phase B only: isolated facade contract and real SQLite read projections."""
from contextlib import closing
import sqlite3
import tempfile
import unittest
from pathlib import Path
from tools.activation_a05_facade import RuntimeUIAdapter
from tools.t023_wiring_facade import READ, dispatch
from tools.t022_read import history


class ActivationFacadeTests(unittest.TestCase):
    def setUp(self):
        self.rev = 1
        self.calls = []
        self.caps = {k: True for k in READ | {"plan.request", "sandbox_verified"}}

    def envelope(self, request):
        self.calls.append(("read", request))
        return {"ok": True, "revision": self.rev, "data": {}}

    def command(self, action, request, digest):
        self.calls.append(("command", action, request, digest))
        return {"ok": False, "revision": self.rev, "data": {},
                "error": {"code": "blocked_approval", "message": "fixture", "retryable": False}}

    def adapter(self, **overrides):
        args = dict(revision=lambda: self.rev, capabilities=lambda: self.caps,
                    read_ports={k: self.envelope for k in READ},
                    select_port=lambda action, req: self.envelope(req),
                    command_port=self.command)
        args.update(overrides)
        return RuntimeUIAdapter(**args)

    def test_full_domain_required(self):
        with self.assertRaises(ValueError):
            self.adapter(read_ports={"project.list": self.envelope})

    def test_read_no_command_and_sandbox_flag(self):
        result = dispatch("project.list", {}, self.adapter())
        self.assertTrue(result["ok"])
        self.assertTrue(result["capabilities"]["sandbox_verified"])
        self.assertEqual(self.calls, [("read", {})])

    def test_private_approval_denied_without_command(self):
        r = dispatch("plan.request", {"expected_revision": 1, "request_id": "req",
                                      "payload": {"approved": True}}, self.adapter())
        self.assertFalse(r["ok"])
        self.assertEqual(self.calls, [])

    def test_changed_revision_read_fails_closed(self):
        def racing(req):
            result = self.envelope(req)
            self.rev += 1
            return result
        adapter = self.adapter(read_ports={k: racing for k in READ})
        self.assertFalse(dispatch("project.list", {}, adapter)["ok"])
        self.assertEqual(len(self.calls), 1)

    def test_exact_mutation_forwarded_and_not_retried(self):
        request = {"project_id": "p", "expected_revision": 0, "request_id": "req"}
        result = dispatch("plan.request", request, self.adapter())
        self.assertFalse(result["ok"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][2], request)
        self.assertEqual(len(self.calls[0][3]), 64)

    def test_command_exception_is_uncertain_not_invalid_request(self):
        def bad_command(action, request, digest):
            raise ValueError("potential post-commit failure")
        result = dispatch("plan.request", {"expected_revision": 1, "request_id": "req"},
                          self.adapter(command_port=bad_command))
        self.assertEqual(result["error"]["code"], "not_ready")
        self.assertFalse(any(result["capabilities"].values()))

    def test_normal_seven_not_hidden_by_collaboration_and_account_scope(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "fixture.sqlite"
            with closing(sqlite3.connect(path)) as c, c:
                c.execute("""CREATE TABLE tasks(id TEXT PRIMARY KEY, provider TEXT,
                          account TEXT, started_at TEXT, origin TEXT, usage TEXT, report TEXT)""")
                c.executemany("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)", [
                    (str(i), "codex", "own", f"{i:04}", "normal" if i < 10 else "collaboration",
                     None, None) for i in range(130)])
                c.execute("INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
                          ("foreign", "codex", "other", "9999", "normal", None, None))
            self.assertTrue(all(r["origin"] == "collaboration" for r in history(path, {"codex": "own"})))
            rows = history(path, {"codex": "own"}, normal_only=True)
            self.assertEqual([r["id"] for r in rows], [str(i) for i in range(9, 2, -1)])


if __name__ == "__main__":
    unittest.main()
