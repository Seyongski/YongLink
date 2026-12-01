"""Phase B fixtures only. No provider process, real account or user DB."""
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import Mock, patch

from tools import tf02_executors as tf
from tools.activation_a03_executors import Binding, ObservedEventParser, Request
from tools.execution_manager import ExecutionManager, ProcessCleanupUncertain
from tools.provider_registry import ProviderRegistry
from tools.usage_manager import UsageManager


class Tf02(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.clock = Mock(return_value=1000.)
        self.gate = Mock(return_value=True)
        self.obs = tf.NativeObservations(metadata_gate=self.gate, clock=self.clock)
        self.profile = tf.NativeProfile("codex", "a"*64, "fixture.exe", "b"*64)
        self.cancel = threading.Event()
        self.req = Request("codex", "slot", "fixture-model", "text only", str(self.root), 10)
        self.bound = Binding(self.req.sha256, "c"*64, "exec", "collaboration",
                             "project", "graph", "task", "plan", 0, "attempt", "queue", "reservation")
        self.catalog = ProviderRegistry.load(Path(__file__).resolve().parents[1]/"providers/catalog.json")

    def test_catalog_exact_ids_and_account_metadata_not_entitlement(self):
        models = tf._models([{"model":"m1","displayName":"Label","hidden":False},
                             {"model":"m2","displayName":"Hidden","hidden":True}], codex=True)
        self.assertEqual(models, (("m1","Label"),))
        with self.assertRaises(ValueError):
            tf._models([{"model":"m1","displayName":"One"}, {"model":"m1","displayName":"Two"}], codex=True)
        self.assertEqual(tf._codex_account({"account":{"type":"chatgpt","email":"fixture@example.invalid","planType":"plus"}}),
                         ("chatgpt_subscription","plus"))
        self.assertEqual(tf._codex_account({"account":{"type":"apiKey"}}), ("api_key",None))
        self.assertEqual(tf._quota_windows({"rateLimitsByLimitId":{"codex":{"primary":{"usedPercent":25,"windowDurationMins":300,"resetsAt":10000}}}}),
                         (("codex","primary",25,300,10000),))

    def test_refresh_metadata_and_stale_profile_no_inference(self):
        with patch.object(tf,"profile",return_value=self.profile) as prof, patch.object(tf,"_codex_metadata",
                return_value=((("fixture-model","Fixture"),),"chatgpt_subscription","plus","official",())) as read:
            m = self.obs.refresh("codex","slot",self.root,cancel=self.cancel)
            self.assertEqual(m.models,(("fixture-model","Fixture"),))
            r = self.obs.readiness("codex","slot","fixture-model")
            self.assertTrue(r["listed"])
            self.assertFalse(r["eligible"])
            self.assertFalse(r["identity_verified"])
            self.assertFalse(r["tool_free_verified"])
            self.assertIsNone(r["hard_token_cap"])
            self.assertFalse(self.obs.observe(self.req,self.bound).verified)
            self.assertIn("default_model_is_not_exact",self.obs.readiness("codex","slot",None)["reasons"])
            prof.return_value = replace(self.profile, profile_id="d"*64)
            self.assertIsNone(self.obs.current("codex","slot"))
            prof.return_value = self.profile
            self.clock.return_value=1120.
            self.assertIsNone(self.obs.current("codex","slot"))
            read.assert_called_once()

    def test_probe_gate_revocation_and_cleanup_uncertainty(self):
        with patch.object(tf,"profile",return_value=self.profile), patch.object(tf,"_codex_metadata",
                return_value=((("fixture-model","Fixture"),),None,None,None,())) as read:
            self.gate.return_value=False
            with self.assertRaises(PermissionError):
                self.obs.refresh("codex","slot",self.root,cancel=self.cancel)
            read.assert_not_called()
            self.gate.return_value=True
            self.obs.refresh("codex","slot",self.root,cancel=self.cancel)
            self.gate.side_effect=[True,False]
            with self.assertRaises(PermissionError):
                self.obs.refresh("codex","slot",self.root,cancel=self.cancel)
            self.assertIsNone(self.obs.current("codex","slot"))
            self.gate.side_effect=None
            read.side_effect=ProcessCleanupUncertain
            with self.assertRaises(ProcessCleanupUncertain):
                self.obs.refresh("codex","slot",self.root,cancel=self.cancel)
            self.assertIsNone(self.obs.current("codex","slot"))

    def test_codex_pagination_and_optional_rpc_rejection(self):
        proc=Mock()
        proc.rpc.side_effect=[{},{"data":[{"model":"m1","displayName":"One"}],"nextCursor":"next"},
                              {"data":[{"model":"m2","displayName":"Two"}]},
                              tf.MetadataRejected(),tf.MetadataRejected()]
        context=Mock()
        context.__enter__=Mock(return_value=proc)
        context.__exit__=Mock(return_value=False)
        with patch.object(tf,"_MetadataProcess",return_value=context):
            models,auth,plan,source,windows=tf._codex_metadata(self.profile,str(self.root),1,self.cancel)
        self.assertEqual(models,(("m1","One"),("m2","Two")))
        self.assertEqual((auth,plan,source,windows),(None,None,None,()))
        self.assertEqual(proc.rpc.call_args_list[2].args,(3,"model/list",{"limit":100,"cursor":"next"}))
        self.assertEqual(proc.rpc.call_args_list[3].args,(100,"account/read",{"refreshToken":False}))

    def test_registration_existing_manager_and_closed_actual_route(self):
        usage=UsageManager(self.root/"usage.sqlite3",collector=Mock(side_effect=AssertionError("no quota call")))
        manager=ExecutionManager(usage,runner=Mock(side_effect=AssertionError("no inference")))
        authorize=Mock(return_value=True)
        @contextmanager
        def manual_gate(request, route):
            raise PermissionError("fixture global authority denied")
            yield
        observations=tf.install(manager,self.catalog,authorize=authorize,manual_gate=manual_gate,
                                metadata_gate=self.gate,clock=self.clock)
        self.assertIsInstance(observations,tf.NativeObservations)
        registry=manager.executor_registry
        self.assertFalse(next(x for x in registry.capabilities() if x["provider"]=="codex")["route_available"])
        self.assertFalse(next(x for x in registry.capabilities() if x["provider"]=="antigravity-cli")["route_available"])
        with self.assertRaises(PermissionError):
            registry.preflight(self.req,self.bound)
        result=registry.execute(self.req,self.bound,cancel=self.cancel,emit=Mock())
        self.assertFalse(result.invoked)
        self.assertFalse(result.terminal_verified)
        self.assertIsNone(result.actual_model)
        authorize.assert_not_called()
        with self.assertRaises(PermissionError):
            manager.run("codex","slot","fixture-model","hi",self.root,approved=True)
        manager.runner.assert_not_called()
        with self.assertRaises(RuntimeError):
            tf.install(manager,self.catalog,authorize=authorize,manual_gate=manual_gate,
                       metadata_gate=self.gate)

    def test_terminal_requested_model_not_proof(self):
        event={"type":"turn.completed","model":self.req.model,"account":self.req.account,"usage":{"input_tokens":3}}
        self.assertIsNone(tf.verify_native_terminal(self.req,self.bound,None,event,"completed"))
        self.assertIsNone(tf.verify_native_terminal(self.req,self.bound,None,
                            {"event":"result","result":{"status":"SUCCESS","model":self.req.model}},"completed"))

    def test_duplicate_and_truncated_terminal_output(self):
        parser=ObservedEventParser("codex","m")
        event={"type":"turn.completed","usage":{"input_tokens":3}}
        parser.feed(event); parser.feed(event)
        self.assertTrue(parser.policy_violation)
        self.assertIsNone(parser.final)
        parser=ObservedEventParser("antigravity-cli","m")
        self.assertIsNone(parser.feed({"event":"result","result":{"status":"SUCCESS","response":"a"*65537}}))
        self.assertTrue(parser.policy_violation)


if __name__=="__main__":
    unittest.main()
