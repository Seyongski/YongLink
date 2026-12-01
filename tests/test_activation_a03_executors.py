"""Phase B source fixtures only: no real credentials, services or user DB."""
import hashlib
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import time
import sys
import os
import unittest
from unittest.mock import Mock, patch

from tools import activation_a03_executors as a
from tools.execution_queue import request_digest
from tools.provider_registry import ProviderRegistry


class ActivationExecutors(unittest.TestCase):
    def setUp(self):
        self.catalog = ProviderRegistry.load(Path(__file__).resolve().parents[1] / "providers/catalog.json")
        self.request = a.Request("chatgpt", "siwc-" + "a"*64, "fixture-model", "fixture", "text-only", 30)
        self.binding = a.Binding(self.request.sha256, "b"*64, "execution", "collaboration",
                                 "project", "graph", "task", "plan", 0, "attempt", "queue", "reservation")
        self.cap = a.Capability(*self.request.identity, "eligible_subscription",
                                True, True, True, True, "subscription", True, True, True,
                                "observation", 200, no_paid_fallback_verified=True,
                                request_limit=1, timeout_limit_seconds=60, no_hidden_retry_verified=True,
                                provider_deadline_verified=True, qualification_id="fixture-qualification")
        self.cancel = threading.Event()
        self.observe = Mock(return_value=self.cap)
        self.auth = Mock(return_value=True)
        self.transport = Mock(side_effect=self.completed)
        self.cli_verifier = Mock(return_value=None)
        self.registry = a.ExecutorRegistry(self.catalog, observe=self.observe, authorize=self.auth,
                                          chatgpt_transport=self.transport, cli_terminal_verifier=self.cli_verifier, clock=lambda: 100)

    def completed(self, req, binding, cancel, emit):
        emit({"type": "text_delta", "text": "fixture"})
        return a.Receipt(binding, req.identity, "completed", True, True, req.model,
                         "official_siwc_responses", (("total_tokens", 4),), terminal_evidence_id="fixture-terminal")

    def execute(self, req=None, binding=None):
        return self.registry.execute(req or self.request, binding or self.binding,
                                     cancel=self.cancel, emit=lambda _: None)

    def test_existing_digest_and_exact_model(self):
        req = replace(self.request, provider="codex", account="fixture-account", workspace="fixture")
        self.assertEqual(req.sha256, request_digest(vars(req)))
        with self.assertRaises(ValueError):
            replace(req, model=None)
        with self.assertRaises(ValueError):
            replace(req, timeout=True)
        for stage in ("unit_test", "integration_test", "integrate", "merge_review"):
            with self.assertRaises(ValueError):
                replace(self.binding, stage=stage)
        for generation in (True, 1, 4):
            with self.assertRaises(ValueError):
                replace(self.binding, stage_generation=generation)
        with self.assertRaises(ValueError):
            replace(self.request, account="fake")
        self.assertEqual(replace(self.binding,stage="repair",stage_generation=1).stage_generation,1)

    def test_exact_chatgpt_roles_and_usage(self):
        for stage in ("plan", "implement", "review"):
            b = replace(self.binding, stage=stage)
            r = self.execute(binding=b)
            self.assertEqual(r.binding, b)
            self.assertEqual(r.status, "completed")
            self.assertTrue(r.terminal_verified)
            self.assertEqual(dict(r.tokens)["total_tokens"], 4)
            self.assertIsNone(dict(r.tokens)["input_tokens"])
        self.assertEqual(self.transport.call_count, 3)

    def test_mismatch_expiry_and_paid_rejected(self):
        for cap in (replace(self.cap, account="other"),
                    replace(self.cap, model="other"),
                    replace(self.cap, expires_at=100),
                    replace(self.cap, billing="api"),
                    replace(self.cap, identity_verified=False),
                    replace(self.cap, isolation_verified=False),
                    replace(self.cap, entitlement_verified=False),
                    replace(self.cap, no_paid_fallback_verified=False),
                    replace(self.cap, hard_token_cap=100),
                    replace(self.cap, request_limit=None),
                    replace(self.cap, timeout_limit_seconds=5),
                    replace(self.cap, no_hidden_retry_verified=False),
                    replace(self.cap, provider_deadline_verified=False),
                    replace(self.cap, expires_at=110)):
            self.observe.return_value = cap
            self.assertEqual(self.execute().status, "interrupted")
        self.transport.assert_not_called()
        self.assertEqual(self.execute(req=replace(self.request, prompt="changed")).status, "interrupted")

    def test_revocation_after_preflight(self):
        self.auth.side_effect = [True, False]
        self.assertFalse(self.execute().invoked)
        self.transport.assert_not_called()

    def test_cancel_before_dispatch(self):
        self.cancel.set()
        r = self.execute()
        self.assertEqual(r.status, "cancelled")
        self.assertFalse(r.invoked)
        self.transport.assert_not_called()

    def test_cancel_during_transport_no_terminal(self):
        def interrupted(req, binding, cancel, emit):
            self.cancel.set()
            self.assertTrue(cancel.is_set())
            return a.Receipt(binding, req.identity, "cancelled", True, False, None, None, ())
        self.transport.side_effect = interrupted
        r = self.execute()
        self.assertEqual(r.status, "interrupted")
        self.assertTrue(r.invoked)
        self.assertFalse(r.terminal_verified)

    def test_response_identity_mismatch_and_exception(self):
        self.transport.side_effect = lambda req,b,c,e: replace(self.completed(req,b,c,e), actual_model="other")
        self.assertEqual(self.execute().status, "interrupted")
        self.transport.side_effect = TimeoutError
        r = self.execute()
        self.assertTrue(r.invoked)
        self.assertFalse(r.terminal_verified)
        self.assertEqual(self.transport.call_count, 2)

    def test_unqualified_and_missing_transport(self):
        for provider in ("gemini-cli", "claude-code", "unregistered"):
            req = replace(self.request, provider=provider)
            b = replace(self.binding, request_sha256=req.sha256)
            self.assertEqual(self.execute(req,b).status,"interrupted")
        missing = a.ExecutorRegistry(self.catalog, observe=self.observe, authorize=self.auth)
        self.assertFalse(next(c for c in missing.capabilities() if c["provider"]=="chatgpt")["route_available"])
        self.transport.assert_not_called()

    def test_normal_and_collaboration_use_same_authorizer(self):
        b = a.Binding(self.request.sha256, "b"*64, "normal-execution", "normal")
        self.assertEqual(self.execute(binding=b).status, "completed")
        self.assertEqual(self.execute().status, "completed")
        self.assertEqual([c.args[1].origin for c in self.auth.call_args_list],
                         ["normal","normal","collaboration","collaboration"])
        self.assertEqual([c.args[3] for c in self.auth.call_args_list],
                         ["preflight","launch","preflight","launch"])

    def test_cli_reuses_existing_runner_no_false_model_proof(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"fixture.exe"
            exe.write_bytes(b"fixture not executable")
            req = replace(self.request, provider="codex", account="fixture", workspace=tmp)
            b = replace(self.binding, request_sha256=req.sha256)
            self.observe.return_value = replace(self.cap, provider="codex", account="fixture",
                       auth_mode="chatgpt_subscription", binary_sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
            def runner(args, stdin, workspace, timeout, cancel, parser, emit):
                parser.feed({"type":"turn.completed","usage":{"input_tokens":3}})
                return "completed"
            with patch.object(a,"build_command",return_value=([str(exe),"exec"],req.prompt)), \
                 patch.object(a,"preflight") as pre, patch.object(a,"run_process",side_effect=runner) as run:
                r = self.execute(req,b)
                pre.assert_called_once()
                run.assert_called_once()
                self.assertEqual(r.transport_status,"completed")
                self.assertEqual(r.status,"interrupted")
                self.assertIsNone(r.actual_model)
                self.assertEqual(dict(r.tokens)["input_tokens"],3)
                self.assertIsNone(dict(r.tokens)["total_tokens"])
                self.observe.return_value=replace(self.observe.return_value,binary_sha256="0"*64)
                self.assertFalse(self.execute(req,b).invoked)
                run.assert_called_once()

    def test_host_busy_denial_applies_to_both_origins(self):
        self.auth.return_value = False
        self.assertEqual(self.execute().status, "interrupted")
        normal = a.Binding(self.request.sha256, "b"*64, "normal-execution", "normal")
        self.assertEqual(self.execute(binding=normal).status, "interrupted")
        self.transport.assert_not_called()

    def test_cli_verified_fixture_and_antigravity_route(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = Path(tmp)/"agy.exe"
            exe.write_bytes(b"fixture not executable")
            req = replace(self.request, provider="antigravity-cli", account="fixture", workspace=tmp)
            b = replace(self.binding, request_sha256=req.sha256)
            self.observe.return_value = replace(self.cap, provider=req.provider, account=req.account,
                       auth_mode="google_account", binary_sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
            def runner(args, stdin, workspace, timeout, cancel, parser, emit):
                parser.feed({"event":"result","result":{"status":"SUCCESS","response":"fixture","usage":{"total_tokens":3}}})
                return "completed"
            self.cli_verifier.return_value = a.CliTerminalEvidence(b.execution_id, *req.identity, "completed", "fixture-evidence")
            with patch.object(a,"build_command",return_value=([str(exe),"--mode","plan"],None)), \
                 patch.object(a,"preflight"), patch.object(a,"run_process",side_effect=runner):
                self.assertEqual(self.execute(req,b).status,"completed")
                self.cli_verifier.return_value = replace(self.cli_verifier.return_value, actual_model="other")
                self.assertEqual(self.execute(req,b).status,"interrupted")

    def test_terminal_evidence_and_capability_digest(self):
        self.assertNotEqual(self.cap.sha256, replace(self.cap, no_hidden_retry_verified=False).sha256)
        self.transport.side_effect = lambda r,b,c,e: replace(self.completed(r,b,c,e), terminal_evidence_id=None)
        self.assertEqual(self.execute().status, "interrupted")
        self.transport.reset_mock()
        self.observe.side_effect=[self.cap,replace(self.cap,qualification_id="changed")]
        self.assertEqual(self.execute().status,"interrupted")
        self.transport.assert_not_called()

    @unittest.skipUnless(os.name=="nt", "Windows guarded local process fixture")
    def test_real_guarded_cli_stream_timeout_cancel(self):
        # Only the local Python executable and fixed fixture code are launched.
        # Verifier and account evidence are explicitly synthetic; no provider access.
        with tempfile.TemporaryDirectory() as tmp:
            exe=Path(sys.executable).resolve()
            req=replace(self.request,provider="codex",account="fixture",workspace=tmp,timeout=5)
            b=replace(self.binding,request_sha256=req.sha256)
            self.observe.return_value=replace(self.cap,provider=req.provider,account=req.account,
                auth_mode="chatgpt_subscription",binary_sha256=hashlib.sha256(exe.read_bytes()).hexdigest())
            self.cli_verifier.return_value=a.CliTerminalEvidence(b.execution_id,*req.identity,"completed","local-fixture")
            prefix="import json,time;print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'fixture'}}),flush=True);"
            final="print(json.dumps({'type':'turn.completed','usage':{'input_tokens':3}}),flush=True)"
            for mode,code in (("complete",prefix+final),("cancel",prefix+"time.sleep(30)"),("timeout",prefix+"time.sleep(30)")):
                self.cancel.clear()
                events=[]
                def emit(ev):
                    events.append(ev)
                    if mode=="cancel" and ev.get("type")=="message":self.cancel.set()
                start=time.monotonic()
                with patch.object(a,"build_command",return_value=([str(exe),"-c",code],None)),patch.object(a,"preflight"):
                    r=self.registry.execute(req,b,cancel=self.cancel,emit=emit)
                elapsed=time.monotonic()-start
                print(f"A03_LOCAL mode={mode} elapsed_seconds={elapsed:.3f} status={r.status} transport={r.transport_status}",flush=True)
                self.assertTrue(any(e.get("text")=="fixture" for e in events))
                self.assertEqual(r.status,"completed" if mode=="complete" else "interrupted")
                if mode=="timeout":self.assertIn(r.transport_status,("failed","cancelled"))
                else:self.assertEqual(r.transport_status,{"complete":"completed","cancel":"cancelled"}[mode])
                if mode!="complete":self.assertFalse(r.terminal_verified)

    def test_real_local_lease_exclusion_fixture(self):
        from tools.process_guard import worker_lease
        with tempfile.TemporaryDirectory() as tmp:
            lease=Path(tmp)/"fixture.db"
            normal=a.Binding(self.request.sha256,"b"*64,"normal-execution","normal")
            def gated(req,binding,cap,phase):
                try:
                    with worker_lease(lease):return True
                except RuntimeError:return False
            self.auth.side_effect=gated
            with worker_lease(lease):
                self.assertEqual(self.execute(binding=normal).status,"interrupted")
                self.assertEqual(self.execute().status,"interrupted")
            self.transport.assert_not_called()
            self.assertEqual(self.execute(binding=normal).status,"completed")

if __name__ == "__main__":
    unittest.main()
