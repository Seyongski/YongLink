"""Explicit isolated merged-source harness ONLY; no actual provider or sandbox test.
Use R04 disposable copy of exact tested R01/R02/R03 sources. Do not run on user DB.
"""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import uuid
from unittest.mock import patch

from tools.t023_wiring import Attempt, Journal, STEPS, fingerprint
from tools.t023_wiring_peers import PeerPorts
from tools.t023_wiring_read import runtime_summary


@unittest.skipUnless(os.environ.get("T023_R04_PEER_FIXTURE") == "1", "explicit disposable peer harness")
class PeerHarness(unittest.TestCase):
    def test_planner_worker_validator_and_local_integration(self):
        from tools.execution_queue import ExecutionQueue, request_digest
        from tools.execution_manager import ExecutionManager
        from tools.usage_manager import UsageManager, now
        from tools.t017_dispatch import runtime_receipt
        from tools.t020_scheduler import RuntimeLedger
        from tools.t019_development import RuntimeStore, RuntimeGraph, Agent, digest
        from tools import t019_candidates as candidates
        from tools.worktree_review import git

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / "repo"
            repo.mkdir()
            git(repo, "init", "-b", "fixture/r04")
            git(repo, "config", "user.name", "R04 Fixture")
            git(repo, "config", "user.email", "r04@fixture.invalid")
            (repo / "a.py").write_bytes(b"value = 1\n")
            git(repo, "add", "a.py")
            git(repo, "commit", "-m", "fixture base")
            base = git(repo, "rev-parse", "HEAD").decode().strip()
            queue_root = root / "execution-queue"
            queue_root.mkdir()
            queue = ExecutionQueue(queue_root / "execution-queue.sqlite3")
            def collector(provider):
                if provider=="antigravity-cli":
                    return {"status":"ok","observed_at":now(),"groups":[{"name":"fixture","buckets":[{"id":"fixture-validator","window":"weekly","remaining_percent":90,"reset_at":"2099-12-04T14:35:16Z"}]}]}
                bucket = {"limitId":"codex","primary":{"usedPercent":10,"windowDurationMins":300,"resetsAt":4070000000},
                          "secondary":{"usedPercent":20,"windowDurationMins":10080,"resetsAt":4070000000},
                          "credits":{"hasCredits":False,"unlimited":False,"balance":"0"}}
                return {"status":"ok","observedAt":now(),"rateLimits":bucket,"rateLimitsByLimitId":{"codex":bucket}}
            usage = UsageManager(root / "usage.sqlite3", collector)
            calls = []
            def runner(args, stdin, cwd, timeout, cancel, parser, emit):
                calls.append(host.current.stage)
                if parser.provider=="codex":
                    emit(parser.feed({"type":"turn.completed","usage":{"input_tokens":3,"output_tokens":2}}))
                else:
                    emit(parser.feed({"event":"result","result":{"status":"SUCCESS","usage":{"input_tokens":3,"output_tokens":2},"response":"fixture validation"}}))
                return "completed"
            manager = ExecutionManager(usage, runner, lambda *args: None)
            proof = object()
            clock = [2000000000]
            ledger = RuntimeLedger(root / "t023-runtime-scheduler.sqlite3",
                lambda op,scope,evidence: evidence is proof, create=True, clock=lambda:clock[0])
            seq = [0]
            def ledger_args():
                seq[0] += 1
                return dict(request_id="fixture-admin-"+str(seq[0]),expected_revision=ledger.status()["revision"],evidence=proof)
            ledger.campaign("p", {"requests":10,"tokens":1000}, "a"*64, **ledger_args())
            def fresh_quota(provider,account):
                clock[0] += 1
                stamp = lambda off: dt.datetime.fromtimestamp(clock[0]+off,dt.timezone.utc).isoformat()
                observation = {"status":"cached","snapshot":{"provider":provider,"account":account,
                    "snapshot_id":seq[0]+1,"observed_at":stamp(0),"buckets":[
                    {"pool":"fixture-"+account,"window":"primary","metric":"requests",
                     "remaining":10,"window_minutes":5,"reset_at":stamp(120)}]}}
                ledger.ingest(provider,account,observation,**ledger_args())

            plan_text = json.dumps([{"id":"a","depends":[],"paths":["a.py"],"writer":"w","reviewer":"v"}])
            planner = dict(project_id="p",graph_id="g",task_id="planner",stage="planner",
                attempt_id=uuid.uuid4().hex,request_digest="d"*64,base_sha=base)
            store = RuntimeStore(root/"graph.db")
            class Host:
                current = None
                graph = None
                intent = planner
                materialized = {}
                verified = {}
                proposal = None
                staged = None
                combined = None
                plan_grant = None
                results = {}
                def authorized(self, attempt):
                    return attempt == self.current
                def ready(self):
                    return [self.current] if self.current else []
                def reconcile_global(self):
                    active = ledger.recovery_record()
                    return active is None or (self.current and active["spec"]["attempt_id"] == self.current.attempt_id)
                def authorize_queue(self, attempt, op, evidence):
                    return attempt == self.current and evidence.get("attempt_id",attempt.attempt_id)==attempt.attempt_id
                def ledger_evidence(self, attempt, operation):
                    if attempt != self.current: raise PermissionError("fixture attempt")
                    return proof
                def material(self, attempt):
                    return self.materialized[attempt.attempt_id]
                def resolve_reference(self, *args):
                    # Fixture-only resolver. Actual C# DPAPI tested independently.
                    return None
                def cancel_event(self, attempt):
                    return threading.Event()
                def on_result(self, attempt):
                    return lambda result: self.results.__setitem__(attempt.attempt_id, result)
                def verify_terminal(self, attempt, r):
                    return attempt == self.current and r["process_absent"] and r["request_sha256"]==attempt.request_sha
                def verified_observed(self, attempt, r):
                    # Fixture tokens are NOT official provider measurements.
                    return None
                def recover_evidence(self, attempt, phase, links):
                    return None
                def authorize(self, action, payload, approval_ref):
                    # Fixture-only authority; never exposed through production.
                    return approval_ref==digest([action,payload]) or (action=="dispatch" and approval_ref==self.plan_grant)
                def verify_receipt(self, intent, receipt):
                    return self.verified.get(receipt["receipt_id"]) == receipt
                def make_attempt(self, intent, stage, account):
                    self.intent = intent
                    provider = "antigravity-cli" if stage=="review" else "codex"
                    req = dict(provider=provider,account=account,model="fixture-model",
                        prompt="synthetic "+stage,workspace=str(repo.resolve()),timeout=30)
                    sha = request_digest(req)
                    a = Attempt("p","g",intent["task_id"],stage,intent["attempt_id"],sha)
                    spec = dict(project_id="p",graph_id="g",task_id=a.task_id,stage=stage,
                        attempt_id=a.attempt_id,queue_job_id=uuid.uuid4().hex,request_sha256=sha,
                        approval_sha256="b"*64,campaign_approval_sha256="a"*64,
                        provider=provider,account=account,model="fixture-model",subscription_only=True,
                        caps={"requests":1,"tokens":100},quota_costs={"requests":1},priority=0,not_before=0)
                    scope = {k:spec[k] for k in ("project_id","graph_id","task_id","stage","attempt_id")}
                    scope["approval_digest"]=spec["approval_sha256"]
                    self.materialized[a.attempt_id]=dict(request=req,spec=spec,scope=scope,execution_id=uuid.uuid4().hex)
                    self.current=a
                    fresh_quota(provider,account)
                def graph_op(self, action):
                    return dict(request_id=uuid.uuid4().hex,expected_version=self.graph.status()["version"])
                def apply_graph(self, attempt, links):
                    self.assert_settled(attempt,links)
                    r = runtime_receipt(queue,links["queue_job_id"],usage.path,authorize=lambda *a:True)
                    self.verify_terminal(attempt,r)
                    p = self.intent
                    rec = {k:p[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","request_digest","base_sha")}
                    rec.update({k:r[k] for k in ("receipt_id","queue_job_id","execution_id","usage_id","reservation_id")})
                    rec.update(passed=r["terminal_state"]=="completed",evidence=r["receipt_id"])
                    if attempt.stage=="plan":
                        rec["output_sha256"]=hashlib.sha256(plan_text.encode()).hexdigest()
                        self.verified[rec["receipt_id"]]=rec
                        self.graph=RuntimeGraph.create(store,self,project_id="p",graph_id="g",planner_text=plan_text,
                            agents={"w":Agent("codex","worker","fixture-model"),"v":Agent("antigravity-cli","validator","fixture-model")},
                            requests={"a":"c"*64},allowed_paths=["a.py"],repo_ref="f"*64,branch="fixture/r04",
                            base=base,profile="python",budget_ref="a"*64,planner_receipt=rec,planner_intent=p,
                            worker_aliases=["w"],validator_aliases=["v"])
                    else:
                        if attempt.stage=="implement":
                            self.proposal=candidates.propose(repo,"fixture/r04",base,["a.py"],
                                [{"path":"a.py","old":"value = 1","new":"value = 2"}])
                            rec["proposal"]=self.proposal["sha256"]
                        if attempt.stage=="review":
                            rec.update(candidate_id=self.staged["id"],diff_sha=self.staged["sha256"])
                        self.verified[rec["receipt_id"]]=rec
                        self.graph.complete(rec,**self.graph_op("complete"))
                    self.current=None
                    return r["receipt_id"]
                def assert_settled(self, attempt, links):
                    assert ledger.recovery_record() is None
                    assert any(j["id"]==attempt.attempt_id and j["state"]=="completed" for j in ledger.status()["jobs"])
                    assert usage.get_task(links["usage_id"])["origin"]=="collaboration"
                def local_stage(self, task, stage, **extra):
                    p=self.graph.begin(task,stage,**self.graph_op("begin"))
                    rec={k:p[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","request_digest","base_sha")}
                    rec.update(passed=True,kind="local",receipt_id=uuid.uuid4().hex,evidence="e"*64,**extra)
                    # Local test/review evidence is fixture-only, not sandbox execution.
                    self.verified[rec["receipt_id"]]=rec
                    self.graph.complete(rec,**self.graph_op("complete"))
            host=Host()
            journal=Journal(root/"journal.sqlite3",PeerPorts(queue,ledger,manager,host))
            journal.initialize()
            def drain():
                for _ in STEPS:
                    self.assertTrue(journal.advance())
                self.assertFalse(journal.advance())
            owned=[]
            try:
                with patch("tools.execution_manager.resolve_codex",return_value="fixture.exe"), patch("tools.execution_manager.resolve_agy",return_value="fixture.exe"):
                    host.make_attempt(planner,"plan","planner")
                    drain()
                    self.assertEqual(host.graph.ready(),[])
                    host.plan_grant=digest(["plan",host.graph.approval_preview()])
                    host.graph.approve(approval_ref=host.plan_grant,**host.graph_op("approve"))
                    p=host.graph.begin("a","implement",**host.graph_op("begin"))
                    host.make_attempt(p,"implement","worker")
                    drain()
                    staged=candidates.stage(repo,"fixture/r04",base,["a.py"],host.proposal["patch"],
                                            expected_patch=host.proposal["sha256"],candidate_root=root)
                    owned.append(staged["candidate"])
                    host.staged=dict(staged,id=uuid.uuid4().hex)
                    host.local_stage("a","stage",candidate_id=host.staged["id"],diff_sha=staged["sha256"],proposal=host.proposal["sha256"])
                    p=host.graph.begin("a","review",**host.graph_op("begin"))
                    host.make_attempt(p,"review","validator")
                    drain()
                    host.local_stage("a","test",candidate_id=host.staged["id"],diff_sha=staged["sha256"])
                    combined=candidates.integrate_candidates(repo,"fixture/r04",base,["a.py"],
                                [(staged["candidate"],staged["sha256"],["a.py"])],candidate_root=root)
                    owned.append(combined["candidate"])
                    cid=uuid.uuid4().hex
                    host.local_stage("__integration__","integrate",candidate_id=cid,diff_sha=combined["sha256"])
                    for stage in ("integration_review","integration_test"):
                        host.local_stage("__integration__",stage,candidate_id=cid,diff_sha=combined["sha256"])
                    self.assertEqual(host.graph.ready(),[("__integration__","merge")])
                    with self.assertRaises(PermissionError):
                        host.graph.begin("__integration__","merge",approval_ref="0"*64,**host.graph_op("merge"))
                    self.assertEqual(calls,["plan","implement","review"])
                    self.assertEqual(git(repo,"rev-parse","HEAD").decode().strip(),base)
                    self.assertFalse(git(repo,"status","--porcelain"))
                    for i in range(9):
                        usage.record_chatgpt("siwc-"+"1"*64,"fixture-model",now(),"completed",{"input_tokens":1,"output_tokens":1},context={"origin":"normal"})
                    usage.record_chatgpt("siwc-"+"1"*64,"fixture-model",now(),"completed",{"input_tokens":1,"output_tokens":1})
                    summary,history,rows=runtime_summary(usage.path,{"codex":"worker","chatgpt":"siwc-"+"1"*64},
                        [host.graph],[{"id":"p"}],queue,complete_graph_scope=True)
                    self.assertEqual(len(summary["recent_normal"]),7)
                    self.assertEqual(summary["unknown_origin_count"],1)
                    self.assertEqual(summary["counts"]["completed"],1)
                    self.assertEqual(len(rows),3)
                    self.assertTrue(all(r["state"]=="completed" for r in rows))
                    self.assertEqual(ledger.status()["projects"]["p"]["remaining"]["tokens"],700)
                    self.assertTrue(all(r["kind"]=="normal" for r in summary["recent_normal"]))
                    print("ACTUAL SQLite queue/usage/ledger/journal, DPAPI graph, temporary Git candidate; synthetic transport/authority/test receipts; merge denied")
            finally:
                for candidate in reversed(owned):
                    git(repo,"worktree","remove","--force",str(candidate))
