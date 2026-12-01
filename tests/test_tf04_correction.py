"""TF04 correction: real Windows DPAPI bytes and canonical receipt projections.
The projection domain double is not the production TF01 RuntimeDomain.
"""
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest

from tools.activation_a01_authority import Authority
from tools.t019_development import _graph_dpapi
from tools.tf04_legacy_catalog import read_legacy_catalog, validate_import_receipt
from tools.tf04_domain_projection import bind_domain_projections
from tools.t023_wiring import Blocked

P1, P2 = "1"*32, "2"*32
def legacy():
    return {"Version":2,"Projects":{
        P1:dict(id=P1,name="기존 프로젝트 A",goal="한글 목표",state="draft",revision=1,graph_id=None),
        P2:dict(id=P2,name="기존 프로젝트 B",goal="두 번째 목표",state="draft",revision=2,graph_id=None)},
        "Receipts":{"legacy-receipt-a":{"Digest":"A"*64,"ProjectId":P1},
                    "legacy-receipt-b":{"Digest":"B"*64,"ProjectId":P2}}}

@unittest.skipUnless(os.name=="nt","actual current-user Windows DPAPI")
class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="tf04-catalog-")
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)/"catalog.dpapi"
    def write(self, data):
        raw=data if isinstance(data,bytes) else json.dumps(data,ensure_ascii=False).encode()
        cipher=_graph_dpapi(raw,True)
        self.path.write_bytes(cipher)
        return hashlib.sha256(cipher).hexdigest()
    def test_encrypted_two_drafts_receipts_preserved(self):
        sha=self.write(legacy()); before=self.path.read_bytes()
        data=read_legacy_catalog(self.path,expected_sha256=sha)
        self.assertEqual(data["projects"],legacy()["Projects"])
        self.assertEqual(data["legacy_receipts"],legacy()["Receipts"])
        self.assertEqual(data["source_revision"],2)
        self.assertEqual(self.path.read_bytes(),before)
    def test_changed_cipher_or_wrong_hash_rejected(self):
        self.write(legacy())
        with self.assertRaises(ValueError):read_legacy_catalog(self.path,expected_sha256="0"*64)
    def test_bad_receipt_or_duplicate_json_rejected(self):
        data=legacy();data["Receipts"]["legacy-receipt-a"]["ProjectId"]="3"*32
        sha=self.write(data)
        with self.assertRaises(ValueError):read_legacy_catalog(self.path,expected_sha256=sha)
        sha=self.write(b'{"Version":1,"Version":2,"Projects":{},"Receipts":{}}')
        with self.assertRaises(ValueError):read_legacy_catalog(self.path,expected_sha256=sha)
    def test_exact_import_receipt_and_empty_fresh_profile(self):
        sha=self.write(legacy());data=read_legacy_catalog(self.path,expected_sha256=sha)
        receipt=dict(source_sha256=sha,source_revision=2,project_ids=[P1,P2],
                     receipt_ids=["legacy-receipt-a","legacy-receipt-b"],revision=3,committed=True)
        self.assertEqual(validate_import_receipt(data,receipt),receipt)
        for changed in (dict(project_ids=[P1]),dict(revision=1),dict(committed=False),dict(source_sha256="0"*64)):
            with self.assertRaises(RuntimeError):validate_import_receipt(data,dict(receipt,**changed))
        self.path.unlink()
        self.assertEqual(read_legacy_catalog(self.path,expected_sha256=hashlib.sha256(b"").hexdigest())["projects"],{})

@unittest.skipUnless(os.name=="nt","actual current-user Windows DPAPI")
class ProjectionTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(prefix="tf04-projection-")
        self.addCleanup(self.tmp.cleanup)
        self.auth=Authority(Path(self.tmp.name)/"authority.sqlite3")
        self.auth.initialize()
        with self.auth.tx() as db:
            db.execute("CREATE TABLE ui_commands(id TEXT PRIMARY KEY,digest TEXT NOT NULL,body BLOB NOT NULL)")
            for rid,pid,state in (("pending-a",P1,"pending"),("done-b",P2,"committed")):
                db.execute("INSERT INTO ui_commands VALUES(?,?,?)",(rid,"a"*64,self.auth.seal(dict(project_id=pid,action="policy.approve",state=state))))
        auth=self.auth
        class Domain:
            rev=4
            auth=None
            def __init__(self):
                self.auth=auth
                self.host=SimpleNamespace(authority=auth,ledger=SimpleNamespace(policy_snapshot=lambda _:{"campaign":None}),
                    journal=SimpleNamespace(planner_for_project=lambda _:None))
                self.visible=[P1,P2]
                self.reads=0
            def import_receipt(self):return {"committed":True}
            def ui_revision(self):return self.rev
            def ui_scope(self):return {"projects":[{"id":p} for p in self.visible]}
            def ui_capabilities(self):return {"policy.revoke":False,"queue.cancel":False}
            def command_status(self,pid,rid,sha):
                self.reads+=1
                with auth.tx() as db:r=db.execute("SELECT digest,body FROM ui_commands WHERE id=?",(rid,)).fetchone()
                entry=auth.unseal(r[1])
                if sha!=r[0] or entry["project_id"]!=pid:raise Blocked("receipt scope")
                return self.env(dict(project_id=pid,request_id=rid,state=entry["state"],action=entry["action"]))
            def env(self,data):return dict(ok=True,revision=self.rev,data=data)
        self.domain=Domain()
        self.ports,self.caps=bind_domain_projections(self.domain,{
            "project.get":lambda req:self.domain.env({"project":{"id":req["project_id"]}}),
            "budget.simulate":lambda req:self.domain.env({}),
            "policy.review":lambda req:self.domain.env({}),
            "plan.get":lambda req:self.domain.env({"project_id":req["project_id"],"state":"unknown"})})
    def test_pending_restart_projection_and_committed_lookup(self):
        a=self.ports["project.get"]({"project_id":P1})["data"]["project"]
        self.assertEqual(a["unresolved_command"],{"request_id":"pending-a","action":"policy.approve"})
        self.assertIsNone(self.ports["project.get"]({"project_id":P2})["data"]["project"]["unresolved_command"])
        res=self.ports["command.get"]({"project_id":P2,"payload":{"request_id":"done-b","action":"policy.approve"}})
        self.assertEqual(res["data"]["state"],"committed")
        self.assertTrue(self.caps()["command.get"])
        self.assertFalse(self.caps()["queue.cancel"])
    def test_cross_project_and_unknown_receipt_rejected(self):
        for rid,action in (("done-b","policy.approve"),("missing","policy.approve"),("pending-a","policy.revoke")):
            with self.assertRaises(Blocked):
                self.ports["command.get"]({"project_id":P1,"payload":{"request_id":rid,"action":action}})
        self.domain.visible=[P2]
        with self.assertRaises(Blocked):self.ports["project.get"]({"project_id":P1})
    def test_revision_invalidates_pending_projection(self):
        self.assertEqual(self.ports["project.get"]({"project_id":P1})["data"]["project"]["unresolved_command_count"],1)
        with self.auth.tx() as db:
            db.execute("UPDATE ui_commands SET body=? WHERE id='pending-a'",
                (self.auth.seal(dict(project_id=P1,action="policy.approve",state="committed")),))
        self.domain.rev+=1
        self.assertIsNone(self.ports["project.get"]({"project_id":P1})["data"]["project"]["unresolved_command"])
        self.assertEqual(self.ports["command.get"]({"project_id":P1,"payload":{"request_id":"pending-a","action":"policy.approve"}})["data"]["state"],"committed")

    def test_cancel_projection_requires_exact_registered_planner(self):
        domain=self.domain
        attempt=SimpleNamespace(project_id=P1,attempt_id="attempt-a",task_id="planner")
        domain.host.journal.planner_for_project=lambda _:None
        domain.auth.project=lambda _:("running",1)
        domain.host.material=lambda _:{"request_id":"plan-a","spec":{"queue_job_id":"job-a"}}
        domain.ui_capabilities=lambda:{"policy.revoke":False,"queue.cancel":True,"queue.stop":True}
        row={"queue_job_id":"job-a","project_id":P1,"attempt_id":"attempt-a","task_id":"planner","state":"queued"}
        def missing(_):raise PermissionError("not persisted")
        domain.host.queue=SimpleNamespace(runtime_get=missing)
        domain.ui_queue_metadata=lambda r:{"allowed_actions":["queue.cancel"] if r["state"]=="queued" else ["queue.stop"]}
        def plan(req):return domain.env(dict(project_id=P1,request_id="plan-a",attempt_id="attempt-a",queue_job_id="job-a",state="running"))
        raw=dict(self.ports,**{"plan.get":plan})
        reads,_=bind_domain_projections(domain,raw)
        req={"project_id":P1}
        self.assertNotIn("allowed_actions",reads["plan.get"](req)["data"])
        domain.host.journal.planner_for_project=lambda _:[attempt,1]
        self.assertEqual(reads["plan.get"](req)["data"]["allowed_actions"],["queue.cancel"])
        domain.host.queue.runtime_get=lambda _:dict(row,project_id=P2)
        self.assertNotIn("allowed_actions",reads["plan.get"](req)["data"])
        domain.host.queue.runtime_get=lambda _:dict(row)
        self.assertEqual(reads["plan.get"](req)["data"]["allowed_actions"],["queue.cancel"])
        self.assertEqual(reads["plan.get"](req)["data"]["task_id"],"planner")
        row["state"]="running"
        self.assertEqual(reads["plan.get"](req)["data"]["allowed_actions"],["queue.cancel"])
        domain.auth.project=lambda _:("finished",2)
        self.assertNotIn("allowed_actions",reads["plan.get"](req)["data"])

if __name__=="__main__":
    if len(sys.argv)==4 and sys.argv[1]=="--verify-csharp-copy":
        path=Path(sys.argv[2]).resolve()
        if os.environ.get("TF04_PEER_FIXTURE")!="1" or "tf04-draft-compat" not in str(path).lower():
            raise SystemExit("fixture-only encrypted copy")
        data=read_legacy_catalog(path,expected_sha256=sys.argv[3])
        assert data["projects"]==legacy()["Projects"],"C# draft roundtrip"
        assert data["legacy_receipts"]==legacy()["Receipts"],"C# receipt roundtrip"
        assert data["source_revision"]==2
        print("PASS C# DPAPI ciphertext -> Python exact two-project/receipt roundtrip",flush=True)
    else:
        unittest.main()
