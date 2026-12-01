"""Phase B only. Temporary Git, DPAPI and explicit fixture host; no account calls."""
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import Mock

from tools.activation_a04_development import (
    EvidenceStore, LocalDevelopment, stage_route, next_ready, parse_review,
    scoped_mcp_preview, IDENTITY,
)
from tools.t019_development import digest
from tools.worktree_review import git


class ContractTests(unittest.TestCase):
    def test_stage_routes_and_no_automatic_merge(self):
        self.assertEqual(stage_route("planner"), ("ai", "plan"))
        self.assertEqual(stage_route("implement", 1), ("ai", "repair"))
        self.assertEqual(stage_route("test"), ("local", "unit_test"))
        self.assertEqual(stage_route("merge"), ("human", "merge"))
        graph = Mock()
        graph.status.return_value = {"repairs": {}}
        graph._ready.return_value = [("__integration__", "merge")]
        self.assertEqual(next_ready(graph), [])
        with self.assertRaises(ValueError):
            stage_route("implement", 4)

    def test_validator_rejects_extra_duplicate_and_stale_fields(self):
        record = dict(candidate_id="c", diff_sha="a"*64, passed=True, findings=[])
        self.assertTrue(parse_review(json.dumps(record), "c", "a"*64))
        with self.assertRaises(ValueError):
            parse_review(json.dumps(record), "other", "a"*64)
        record["tests_passed"] = True
        with self.assertRaises(ValueError):
            parse_review(json.dumps(record), "c", "a"*64)
        with self.assertRaises(ValueError):
            parse_review('{"passed":true,"passed":false}', "c", "a"*64)

    def test_mcp_read_scope_and_terminal_denial(self):
        broker = Mock()
        broker.preview.return_value = dict(effect="read_file", args={"path":"a.py"})
        args = (broker, {"paths":["a.py"]}, "server", "read", {"path":"a.py"}, "root")
        self.assertEqual(scoped_mcp_preview(*args, job_id="job", authorize=lambda *a: True)["effect"], "read_file")
        for response in (dict(effect="terminal", args={"path":"a.py"}),
                         dict(effect="read_file", args={"path":"b.py"})):
            broker.preview.return_value = response
            with self.assertRaises(PermissionError):
                scoped_mcp_preview(*args, job_id="job", authorize=lambda *a: True)
        with self.assertRaises(PermissionError):
            scoped_mcp_preview(*args, job_id="job", authorize=lambda *a: False)


@unittest.skipUnless(os.name == "nt", "current-user DPAPI fixture")
class DurableLocalTests(unittest.TestCase):
    def test_pending_never_replayed_and_completed_receipt_recovered(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "effects.db"
            store = EvidenceStore(path)
            intent = {"attempt_id":"attempt"}
            self.assertEqual(store.state("attempt"),"absent")
            store.begin(intent)
            self.assertEqual(store.state("attempt"),"uncertain")
            self.assertIsNone(EvidenceStore(path).read("attempt"))
            with self.assertRaises(sqlite3.IntegrityError):
                EvidenceStore(path).begin(intent)
            record = dict(intent_digest=digest(intent), receipt=dict(attempt_id="attempt"),
                          material={"secret_fixture":"private_marker"})
            store.finish(intent, record)
            self.assertEqual(store.state("attempt"),"committed")
            self.assertEqual(EvidenceStore(path).read("attempt"), record)
            self.assertNotIn(b"private_marker", path.read_bytes())
            with self.assertRaises(PermissionError):
                store.finish(intent, record)

    def test_actual_staged_candidate_no_original_edit_and_unverified_test_blocked(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            repo, cr, vr = [root / n for n in ("repo","candidates","validation")]
            for path in (repo, cr, vr):
                path.mkdir()
            git(repo, "init", "-b", "feature/a04-fixture")
            git(repo, "config", "user.email", "fixture@example.invalid")
            git(repo, "config", "user.name", "fixture")
            (repo/"a.py").write_bytes(b"value = 1\n")
            git(repo, "add", "a.py")
            git(repo, "commit", "-m", "fixture")
            base = git(repo, "rev-parse", "HEAD").decode().strip()
            graph, host = Mock(), Mock()
            host.authorize_local.return_value = True
            host.verify_ai_output.return_value = True
            host.resolve_repo.return_value = repo
            host.verify_capability.return_value = False
            effects = EvidenceStore(root/"effects.db")
            local = LocalDevelopment(graph, effects, host, cr, vr)
            intent = dict(project_id="p", graph_id="g", task_id="a", stage="implement",
                          attempt_id="worker", request_digest="a"*64, base_sha=base,
                          repo_ref="b"*64, branch="feature/a04-fixture", paths=["a.py"],
                          repair=0, records={}, profile="python")
            graph.pending_intent.return_value = intent
            edits = [{"path":"a.py","old":"value = 1","new":"value = 2"}]
            proposal = local.proposal(intent, json.dumps(edits), {})
            edits[0]["path"] = "b.py"
            with self.assertRaises(PermissionError):
                local.proposal(intent, json.dumps(edits), {})
            stage = dict(intent, stage="stage", attempt_id="staging",
                         records={"implement":{"proposal":proposal["sha256"]}})
            host.resolve_patch.return_value = proposal["patch"]
            graph.pending_intent.return_value = stage
            receipt = local.run(stage)
            record = effects.read("staging")
            candidate = Path(record["material"]["candidate"])
            try:
                self.assertTrue(receipt["passed"])
                self.assertEqual(local.run(stage), receipt)
                self.assertEqual((repo/"a.py").read_bytes(), b"value = 1\n")
                self.assertEqual((candidate/"a.py").read_bytes().replace(b"\r\n",b"\n"), b"value = 2\n")
                test = dict(intent, stage="test", attempt_id="test",
                            records={"stage":receipt})
                graph.pending_intent.return_value = test
                with self.assertRaises(PermissionError):
                    local.run(test)
                host.run_isolated.assert_not_called()
                self.assertIsNone(effects.read("test"))
                with self.assertRaises(PermissionError):
                    local.run(stage)
            finally:
                git(repo, "worktree", "remove", "--force", str(candidate))


class PhaseBContractTests(unittest.TestCase):
    def test_containment_terminal_contract_rejects_untrusted_or_over_limit(self):
        from tools.activation_a04_isolation import require_capability, verify_terminal_shape
        from unittest.mock import patch
        intent = {"profile":"python","base_sha":"a"*40}
        cap = dict(backend="windows_sandbox",probe_id="probe",policy_sha256="1"*64,profile="python",
                   network_disabled=True,credentials_absent=True,read_only_input=True,
                   bounded_output=True,bounded_resources=True,max_output_bytes=1000,max_seconds=10,
                   max_memory_bytes=10000,max_processes=2,max_storage_bytes=20000)
        with patch("tools.activation_a04_isolation.probe", return_value={"windows_sandbox_present":False}):
            with self.assertRaises(PermissionError):
                require_capability(intent,cap)
        # Schema fixture only; not OS attestation.
        with patch("tools.activation_a04_isolation.probe", return_value={"windows_sandbox_present":True}):
            self.assertEqual(require_capability(intent,cap),digest(cap))
            with self.assertRaises(PermissionError):
                require_capability(intent,dict(cap,network_disabled=False))
        prepared = {"snapshot_sha256":"2"*64,"sha256":"3"*64}
        result = dict(run_id="run",capability_sha256=digest(cap),snapshot_sha256="2"*64,
                      base_sha="a"*40,diff_sha="3"*64,profile="python",passed=True,
                      process_absent=True,network_disabled=True,credentials_absent=True,
                      limits_enforced=True,output_bytes=50,elapsed_ms=200,evidence_sha256="4"*64,
                      report_sha256="5"*64,exit_codes=[0,0])
        self.assertTrue(verify_terminal_shape(intent,prepared,cap,result))
        for changes in ({"process_absent":False},{"output_bytes":1001},{"snapshot_sha256":"6"*64},
                        {"exit_codes":[0,1]},{"credentials_absent":False},{"limits_enforced":False}):
            with self.assertRaises(PermissionError):
                verify_terminal_shape(intent,prepared,cap,dict(result,**changes))

    def test_generation_mapping_requires_actual_predecessor(self):
        from tools.activation_a04_development import ai_predecessor_binding
        intent = dict(project_id="p",graph_id="g",task_id="a",stage="implement",repair=1)
        with self.assertRaises(PermissionError):
            ai_predecessor_binding(intent)
        prior = dict(project_id="p",graph_id="g",task_id="a",stage="implement",
                     receipt_id="a"*64,queue_job_id="job")
        result = ai_predecessor_binding(dict(intent,predecessor=prior))
        self.assertEqual(result,dict(stage="repair",stage_generation=1,
                                     predecessor_receipt="a"*64,predecessor="job"))
        with self.assertRaises(PermissionError):
            ai_predecessor_binding(dict(intent,predecessor=dict(prior,task_id="b")))
        self.assertIsNone(ai_predecessor_binding(dict(intent,stage="review"))["predecessor_receipt"])


@unittest.skipUnless(os.name == "nt", "current-user DPAPI")
class TextGraphTests(unittest.TestCase):
    def test_text_dag_repair_and_restart_no_git_no_local_stages(self):
        import hashlib
        from tools.t019_development import Agent, RuntimeGraph, RuntimeStore
        from tools.activation_a04_development import text_complete, create_from_planner
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = RuntimeStore(root/"graph.db")
            trust = Mock()
            trust.authorize.return_value = True
            trust.verify_receipt.return_value = True
            plan = [{"id":i,"depends":d,"paths":[],"writer":"w","reviewer":"v"}
                    for i,d in (("a",[]),("b",["a"]))]
            planner = dict(project_id="p",graph_id="g",task_id="planner",stage="planner",
                           attempt_id="planner",request_digest="d"*64,base_sha=None)
            def create(rows, **overrides):
                text=json.dumps(rows)
                receipt=dict(planner,passed=True,evidence="e"*64,receipt_id="planner-receipt",
                             usage_id="planner-usage",queue_job_id="planner-job",execution_id="planner-exec",
                             reservation_id="planner-res",output_sha256=hashlib.sha256(text.encode()).hexdigest())
                args=dict(project_id="p",graph_id="g",planner_text=text,
                          agents={"w":Agent("p1","a1","m1"),"v":Agent("p2","a2","m2")},
                          requests={"a":"1"*64,"b":"2"*64},allowed_paths=[],repo_ref=None,
                          branch=None,base=None,profile="text",budget_ref="b"*64,
                          planner_receipt=receipt,planner_intent=planner,worker_aliases=["w"],validator_aliases=["v"])
                args.update(overrides)
                return create_from_planner(store,trust,**args)
            with self.assertRaises(PermissionError):
                create(plan,repo_ref="a"*64)
            with self.assertRaises(PermissionError):
                create([dict(plan[0],paths=["a.py"]),plan[1]])
            with self.assertRaises(ValueError):
                create([dict(plan[0],depends=["b"]),plan[1]])
            g=create(plan)
            seq=0
            def op():
                nonlocal seq
                seq+=1
                return dict(request_id="r"+str(seq),expected_version=g.status()["version"])
            g.approve(approval_ref="a"*64,**op())
            self.assertEqual(g.ready(),[("a","implement")])
            cr,vr=root/"candidate",root/"validation"
            cr.mkdir();vr.mkdir()
            host=Mock();host.authorize_local.return_value=True;host.verify_ai_output.return_value=True
            local=LocalDevelopment(g,EvidenceStore(root/"effects.db"),host,cr,vr)
            def complete(intent, material, passed=True):
                r={k:intent[k] for k in IDENTITY}
                r.update(passed=passed,evidence="e"*64,receipt_id=hashlib.sha256(intent["attempt_id"].encode()).hexdigest(),
                         **{k:k+"-"+intent["attempt_id"] for k in ("queue_job_id","execution_id","usage_id","reservation_id")})
                r.update(material)
                g.complete(r,**op())
            def worker(task,text):
                p=g.begin(task,"implement",**op())
                with self.assertRaises(PermissionError):
                    local.run(p)
                with self.assertRaises(PermissionError):
                    local.proposal(p,json.dumps([{"path":"a.py","old":"a","new":"b"}]),{})
                fields=local.text_result(p,text,{})
                complete(p,fields)
                return fields["output_sha256"]
            def review(task,sha,passed=True):
                p=g.begin(task,"review",**op())
                with self.assertRaises(ValueError):
                    local.text_result(p,json.dumps(dict(output_sha256="0"*64,passed=True,findings=[])),{})
                fields=local.text_result(p,json.dumps(dict(output_sha256=sha,passed=passed,findings=[])),{})
                complete(p,fields,passed)
            a=worker("a","first text")
            review("a",a,False)
            self.assertEqual(g.ready(),[])
            g.repair("a",approval_ref="b"*64,**op())
            self.assertEqual(next_ready(g),[("a","implement",("ai","repair"))])
            a=worker("a","repaired text")
            review("a",a)
            self.assertEqual(g.ready(),[("b","implement")])
            b=worker("b","dependent text")
            review("b",b)
            self.assertTrue(text_complete(g))
            self.assertEqual(g.ready(),[])
            self.assertEqual(g.status()["integration"],{})
            self.assertTrue(text_complete(RuntimeGraph(RuntimeStore(root/"graph.db"),trust,"g")))
            host.resolve_repo.assert_not_called()
            host.run_isolated.assert_not_called()
            self.assertEqual(list(cr.iterdir()),[])
            self.assertEqual(list(vr.iterdir()),[])


@unittest.skipUnless(os.name == "nt", "current-user DPAPI")
class GitSafetyTests(unittest.TestCase):
    def test_local_driver_denied_before_git_checkout_and_snapshot_hardlink_rejected(self):
        from tools import candidate_validation, t019_candidates
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            repo,cr,vr,py=[root/n for n in ("repo","candidate","validation","runtime")]
            for path in (repo,cr,vr,py):
                path.mkdir()
            (py/"python.exe").touch()
            git(repo,"init","-b","feature/a04-security")
            git(repo,"config","user.email","fixture@example.invalid")
            git(repo,"config","user.name","fixture")
            (repo/"a.py").write_bytes(b"value = 1\n")
            (repo/"b.py").write_bytes(b"other = 1\n")
            git(repo,"add","a.py","b.py")
            git(repo,"commit","-m","fixture")
            base=git(repo,"rev-parse","HEAD").decode().strip()
            graph,host=Mock(),Mock()
            host.authorize_local.return_value=True
            host.verify_ai_output.return_value=True
            host.resolve_repo.return_value=repo
            local=LocalDevelopment(graph,EvidenceStore(root/"effects.db"),host,cr,vr)
            intent=dict(stage="implement",profile="python",repo_ref="a"*64,
                        branch="feature/a04-security",base_sha=base,paths=["a.py"])
            graph.pending_intent.return_value=intent
            edits=[dict(path="a.py",old="value = 1",new="value = 2")]
            # A nonexistent driver is never invoked; the config itself is denied.
            git(repo,"config","filter.fixture.clean","a04-never-execute")
            with self.assertRaises(PermissionError):
                local.proposal(intent,json.dumps(edits),{})
            git(repo,"config","--unset","filter.fixture.clean")
            proposal=local.proposal(intent,json.dumps(edits),{})
            result=t019_candidates.stage(repo,"feature/a04-security",base,["a.py"],proposal["patch"],
                                         expected_patch=proposal["sha256"],candidate_root=cr)
            candidate=Path(result["candidate"])
            try:
                prep=candidate_validation.prepare(repo,candidate,base,py,root=vr)
                self.assertEqual(prep["snapshot_files"],2)
                import hashlib
                raw=(Path(prep["config"]).parent/"input"/"manifest.json").read_bytes()
                self.assertEqual(hashlib.sha256(raw).hexdigest(),prep["snapshot_sha256"])
                # Hardlink is unchanged content, but must not enter sandbox snapshot.
                (candidate/"b.py").unlink()
                os.link(repo/"b.py",candidate/"b.py")
                with self.assertRaises(ValueError):
                    candidate_validation.prepare(repo,candidate,base,py,root=vr)
            finally:
                git(repo,"worktree","remove","--force",str(candidate))
