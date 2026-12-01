"""Phase B only. Temporary SQLite/DPAPI; no provider, user database or repo."""
import os
from pathlib import Path
from types import SimpleNamespace
import tempfile
import unittest

from tools.activation_a01_authority import Authority
from tools.activation_a01_host import RuntimeHost
from tools.t023_wiring import Attempt, Blocked, Journal, STEPS


@unittest.skipUnless(os.name == "nt", "Windows DPAPI and OS locking required")
class AuthorityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.now = 100
        self.a = Authority(self.root / "a.sqlite", clock=lambda: self.now)
        self.a.initialize()
        self.proof = object()
        self.scope = dict(purpose="manual", project_id="p",
                          binding=dict(provider="codex", account="a", model="m"),
                          expires_at=200)

    def issue(self):
        return self.a.issue(self.scope, self.proof,
                            confirm=lambda scope, proof: proof is self.proof and scope == self.scope)

    def test_explicit_proof_expiry_and_revocation(self):
        with self.assertRaises(PermissionError):
            self.a.issue(self.scope, True, confirm=lambda *_: True)
        ref = self.issue()
        self.assertEqual(self.a.grant(ref), self.scope)
        self.now = 200
        with self.assertRaises(Blocked):
            self.a.grant(ref)
        self.assertEqual(self.a.grant(ref, current=False), self.scope)
        self.now = 101
        self.a.revoke(ref)
        with self.assertRaises(Blocked):
            self.a.grant(ref)

    def test_immutable_dpapi_material_and_result(self):
        m = {"prompt": "sensitive-fixture-not-plaintext"}
        self.a.put_material("a", m)
        self.a.put_material("a", m)
        self.a.put_result("a", m)
        self.assertEqual(self.a.material("a"), m)
        self.assertEqual(self.a.result("a"), m)
        with self.assertRaises(Blocked):
            self.a.put_material("a", {"prompt": "different"})
        with self.assertRaises(Blocked):
            self.a.put_result("a", {"prompt": "different"})
        self.assertNotIn(m["prompt"].encode(), self.a.path.read_bytes())

    def test_lifecycle_cas_and_persistent_exclusion(self):
        self.assertEqual(self.a.transition("p", "start", 0), 1)
        with self.assertRaises(Blocked):
            self.a.transition("p", "pause", 0)
        self.a.transition("p", "pause", 1)
        self.a.transition("p", "resume", 2)
        self.a.transition("p", "stop", 3)
        self.a.transition("p", "finish", 4)
        with self.assertRaises(Blocked):
            self.a.acquire(self.scope)
        self.a.set_enabled(True, 0)
        owner = self.a.acquire(self.scope)
        other = Authority(self.a.path)
        with self.assertRaises(Blocked):
            other.acquire(self.scope)
        with self.assertRaises(Blocked):
            other.recover_lease(owner, lambda *_: False)
        other.recover_lease(owner, lambda *_: True)  # isolated fixture proof
        self.assertIsNone(self.a.lease())

    def test_singleton_and_manual_route_exclusion(self):
        class FixtureWorkflow:
            def confirm_human(self, scope, proof):
                return proof is self.proof
            def reconcile_global(self, host):
                return True
            def verify_absent(self, owner, binding, host):
                return True  # no worker exists in this fixture
        w = FixtureWorkflow()
        w.proof = self.proof
        manager = SimpleNamespace(usage=SimpleNamespace(path=self.root / "usage.sqlite"))
        host = RuntimeHost(self.root / "host", None, None, manager, w, clock=lambda: self.now)
        host.initialize()
        self.addCleanup(host.shutdown)
        other = RuntimeHost(self.root / "host", None, None, manager, w)
        with self.assertRaises(OSError):
            other.initialize()
        ref = host.issue_grant(self.scope, self.proof)
        host.set_enabled(True, 0)
        with host.manual_lease(self.scope["binding"], ref) as owner:
            self.assertTrue(host.manual_launch_allowed(self.scope["binding"], ref, owner))
            with self.assertRaises(Blocked):
                host.tick()
            host.revoke(ref)
            self.assertFalse(host.manual_launch_allowed(self.scope["binding"], ref, owner))
        self.assertIsNone(host.authority.lease())


class JournalFaultTests(unittest.TestCase):
    def test_pending_effect_never_replayed(self):
        a = Attempt("p", "g", "t", "plan", "a", "a"*64)
        class Ports:
            calls = 0
            def authorized(self, attempt): return True
            def ready(self): return [a]
            def reconcile_global(self): return True
            def enqueue(self, attempt, links):
                self.calls += 1
                raise RuntimeError("crash after intent")
            def recover(self, attempt, phase, links): return None
        with tempfile.TemporaryDirectory() as tmp:
            ports = Ports()
            j = Journal(Path(tmp)/"j.sqlite", ports)
            j.initialize()
            with self.assertRaises(RuntimeError):
                j.advance()
            self.assertTrue(j.in_progress())
            j2 = Journal(j.path, ports)
            with self.assertRaises(Blocked):
                j2.reconcile()
            with self.assertRaises(Blocked):
                j2.advance()
            self.assertEqual(ports.calls, 1)

    def test_settlement_continues_after_expiry(self):
        a = Attempt("p", "g", "t", "plan", "a", "a"*64)
        class Ports:
            valid = True
            def authorized(self, attempt): return self.valid
            def ready(self): return [a] if self.valid else []
            def reconcile_global(self): return True
            def __getattr__(self, phase):
                def effect(attempt, links):
                    keys = dict(STEPS)[phase]
                    fields = {k:k for k in keys}
                    if phase == "execute":
                        fields.update(kind="execution", terminal_state="completed",
                                      process_absent=True, execution_id=links["prepared_execution_id"])
                        self.valid = False
                    if phase == "settle":
                        fields["process_absent"] = True
                    return dict(links, attempt_id=attempt.attempt_id, request_sha=attempt.request_sha, **fields)
                return effect
        with tempfile.TemporaryDirectory() as tmp:
            j = Journal(Path(tmp)/"j.sqlite", Ports())
            j.initialize()
            for _ in STEPS:
                self.assertTrue(j.advance())
            self.assertFalse(j.in_progress())
