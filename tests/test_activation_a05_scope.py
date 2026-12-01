"""Actual isolated DPAPI graph, SQLite queue/usage; authority is test-only."""
import hashlib
import json
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path

from tools.activation_a05_facade import RuntimeUIAdapter, scoped_read_ports, scheduler_project_view
from tools.t023_wiring_facade import READ, dispatch
from tools.execution_queue import ExecutionQueue
from tools.usage_manager import UsageManager
from tools.t019_development import Agent, RuntimeGraph, RuntimeStore, digest


class Trust:
    plan = None
    def authorize(self, action, payload, approval_ref):
        return approval_ref == digest([action, payload]) or (action == "dispatch" and approval_ref == self.plan)
    def verify_receipt(self, intent, receipt):
        return receipt.get("evidence") == "e"*64


class ScopedTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "actual DPAPI graph")
    def test_actual_scoped_projections_and_no_read_effect(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            trust = Trust()
            store = RuntimeStore(root/"graph.db")
            plan = json.dumps([dict(id="a", depends=[], paths=["a.py"], writer="w", reviewer="v")])
            intent = dict(project_id="p", graph_id="g", task_id="planner", stage="planner",
                          attempt_id="p-attempt", request_digest="d"*64, base_sha="a"*40)
            receipt = dict(intent, passed=True, evidence="e"*64, usage_id="p-usage",
                           queue_job_id="p-job", execution_id="p-exec", reservation_id="p-res",
                           receipt_id="p-receipt", output_sha256=hashlib.sha256(plan.encode()).hexdigest())
            graph = RuntimeGraph.create(store, trust, project_id="p", graph_id="g",
                planner_text=plan, agents={"w": Agent("provider1","slot1","model1"),
                                           "v": Agent("provider2","slot2","model2")},
                requests={"a":"d"*64}, allowed_paths=["a.py"], repo_ref="f"*64,
                branch="feature/fixture", base="a"*40, profile="python", budget_ref="b"*64,
                planner_receipt=receipt, planner_intent=intent, worker_aliases=["w"],
                validator_aliases=["v"], repair_limit=1)
            trust.plan = digest(["plan", graph.approval_preview()])
            graph.approve(approval_ref=trust.plan,request_id="approve",expected_version=graph.status()["version"])
            attempt = graph.begin("a","implement",request_id="begin",expected_version=graph.status()["version"])
            q = ExecutionQueue(root/"execution-queue.sqlite3")
            job = "a"*32
            scope = dict(project_id="p",graph_id="g",task_id="a",stage="implement",
                         attempt_id=attempt["attempt_id"],approval_digest="b"*64)
            q.runtime_enqueue(job, job, "c"*64,scope,request_id="q1",authorize=lambda *_: True)
            other = "b"*32
            q.runtime_enqueue(other, other, "d"*64,dict(scope,project_id="foreign",attempt_id="foreign-attempt"),
                              request_id="q2",authorize=lambda *_: True)
            usage_path = root/"usage.db"
            UsageManager(usage_path,collector=lambda *_: self.fail("provider call"))
            with closing(sqlite3.connect(usage_path)) as c, c:
                for i in range(10):
                    c.execute("INSERT INTO tasks(id,provider,account,model,started_at,status,origin) VALUES(?,?,?,?,?,?,?)",
                              (str(i),"codex","own","fixture",f"{i:04}","completed","normal"))
                for i in range(110):
                    c.execute("INSERT INTO tasks(id,provider,account,started_at,status,origin,project_id) VALUES(?,?,?,?,?,?,?)",
                              (f"foreign-{i}","codex","own",f"z{i:04}","completed","collaboration","foreign"))
                c.execute("INSERT INTO tasks(id,provider,account,started_at,status,origin,project_id) VALUES('mine','codex','own','y','completed','collaboration','p')")
            def env(data): return dict(ok=True,revision=7,data=data)
            owned={"queue.list","queue.get","queue.log","work.summary","history.list","graph.get"}
            domain={k:lambda _: env({}) for k in READ-owned}
            domain["plan.get"]=lambda _:env(dict(graph_id="g",plan_sha=graph.public_status()["plan_digest"],
                                                   reviewed=True,allowed_actions=["plan.approve_start"]))
            ports=scoped_read_ports(revision=lambda:7,scope=lambda:dict(accounts={"codex":"own"},
                projects=[{"id":"p"}],graphs=[graph],complete_graph_scope=True),queue=q,usage_path=usage_path,
                graph_for=lambda _:graph,domain_reads=domain,
                queue_metadata=lambda _:dict(allowed_actions=["queue.cancel"], provider_id="fixture"))
            adapter=RuntimeUIAdapter(revision=lambda:7,capabilities=lambda:{k:True for k in READ},
                read_ports=ports,select_port=lambda *_:self.fail("selection"),command_port=lambda *_:self.fail("mutation"))
            def read(action, req):
                result=dispatch(action,req,adapter)
                self.assertTrue(result["ok"],result)
                return result["data"]
            before=(q.runtime_get(job),graph.public_status(),usage_path.read_bytes())
            items=read("queue.list",{})["items"]
            self.assertEqual([r["job_id"] for r in items],[job])
            req=dict(project_id="p",task_id="a",attempt_id=scope["attempt_id"],payload={"job_id":job})
            self.assertEqual(read("queue.get",req)["item"]["state"],"queued")
            log=read("queue.log",req)
            self.assertTrue(log["redacted"]); self.assertFalse(log["transcript_available"])
            self.assertEqual(len(log["entries"]),1)
            self.assertFalse(dispatch("queue.get",dict(req,attempt_id="wrong"),adapter)["ok"])
            self.assertFalse(dispatch("queue.get",dict(req,job_id=other),adapter)["ok"])
            self.assertFalse(dispatch("queue.list",{"project_id":"foreign"},adapter)["ok"])
            g=read("graph.get",{"project_id":"p"})
            self.assertEqual(g["tasks"][0]["state"],"queued")
            self.assertEqual(g["allowed_actions"],[])
            summary=read("work.summary",{})
            self.assertEqual(len(summary["recent_normal"]),7)
            self.assertEqual(summary["counts"]["waiting"],1)
            self.assertEqual([r["id"] for r in read("history.list",{"project_id":"p"})["items"]],["mine"])
            self.assertEqual(before,(q.runtime_get(job),graph.public_status(),usage_path.read_bytes()))

    def test_a02_dto_separates_budget_from_cap(self):
        # Exact A02 status shape, synthetic values only. No entitlement proof.
        s=dict(runtime_max_parallel=1,active=True,projects={"p":dict(policy_mode="limited_subscription_v1",
            hard_limits={"requests":4},observed={"requests":1},active_reserved={"requests":1},
            unknown_attempts=0,token_unknown_attempts=1)},jobs=[dict(id="a",hard_caps={"tokens":50},token_target=100)])
        r=scheduler_project_view(s,"p",visible_projects={"p"},attempt_id="a",attempt_project="p")
        self.assertEqual(r["policy_mode"],"limited_subscription_v1")
        self.assertEqual(r["ledger_attempt_token_cap"],50)
        self.assertIsNone(r["hard_token_cap"])
        self.assertIsNone(r["observed_tokens"])
        self.assertEqual(r["token_target"],100)
        self.assertFalse(r["hard_token_cap_enforced"])
        self.assertEqual(scheduler_project_view(s,"p",visible_projects={"p"},attempt_id="a",attempt_project="foreign",verified_token_cap=50)["hard_token_cap"],None)
        self.assertTrue(scheduler_project_view(s,"p",visible_projects={"p"},attempt_id="a",attempt_project="p",verified_token_cap=50)["hard_token_cap_enforced"])


if __name__ == "__main__":
    unittest.main()
