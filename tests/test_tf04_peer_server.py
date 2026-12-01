"""Isolated WPF/TF01-03 peer harness, NOT a production full-domain implementation.
No native provider I/O; exact committed peer sources must be overlaid by test runner.
Run only as explicitly opted-in child of WPF fixture with an empty temp root.
"""
import contextlib
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import time
from unittest.mock import patch

def serve(root, canonical=None):
    from tools import activation_a03_executors as a
    from tools.execution_manager import ExecutionManager
    from tools.provider_registry import ProviderRegistry
    from tools.tf01_workflow import bootstrap, PlannerDomain
    from tools.tf03_service import PolicyService
    from tools.t023_wiring import STEPS
    from tools.activation_a05_facade import bind_runtime_ui
    from tools.t023_wiring_facade import READ, dispatch
    catalog = Path(__file__).resolve().parents[1] / "providers/catalog.json"
    exe = Path(sys.executable).resolve()
    with exe.open("rb") as f:
        binary = hashlib.file_digest(f, "sha256").hexdigest()
    now = time.time()
    cap = a.Capability("codex","fixture-slot","fixture-model","chatgpt_subscription",
        True,True,True,True,"subscription",True,True,True,"fixture-observation",
        int(now)+600,binary_sha256=binary,quota_unit="percent",
        no_paid_fallback_verified=True,request_limit=1,timeout_limit_seconds=10,
        no_hidden_retry_verified=True,provider_deadline_verified=True,qualification_id="fixture")
    stamp=lambda t:dt.datetime.fromtimestamp(t,dt.timezone.utc).isoformat()
    obs={"status":"cached","snapshot":{"provider":"codex","account":"fixture-slot",
        "snapshot_id":1,"observed_at":stamp(now),"buckets":[
        {"pool":"fixture","window":"primary","metric":"percent","remaining":75,
         "window_minutes":300,"reset_at":stamp(now+600)}]}}
    plan=json.dumps([{"id":"task","depends":[],"paths":[],"writer":"w","reviewer":"v"}])
    proof=object()
    class Executor:
        def readiness(self,*args): return {"eligible":args==cap.identity,"reasons":[]}
        def collector(self,*args): raise AssertionError("No native quota probe")
        def make_manager(self,usage,host):
            def terminal(req,binding,c,event,status):
                if status=="completed" and event.get("fixture_actual_model")==req.model and event.get("fixture_account")==req.account:
                    return a.CliTerminalEvidence(binding.execution_id,*req.identity,status,"synthetic-proof")
            def authorize(req,binding,c,phase):
                return (c==cap and binding.execution_id==host.authority.material(binding.attempt_id)["execution_id"]
                        and host.authority.lease() is not None and binding.request_sha256==req.sha256)
            registry=a.ExecutorRegistry(ProviderRegistry.load(catalog),observe=lambda *_:cap,
                authorize=authorize,cli_terminal_verifier=terminal)
            return ExecutionManager(usage,executor_registry=registry)
        def authorize_text(self,attempt,m): return attempt.stage=="plan" and a.Request(**m["request"]).identity==cap.identity
        def reconcile_global(self,host): return True  # explicitly synthetic shared-route proof
        def verify_absent(self,*args): return False
        def verify_terminal(self,attempt,r,m):
            return (r.get("process_absent") is True and r.get("adapter_evidence",{}).get("terminal_evidence_id")=="synthetic-proof"
                and r.get("request_sha256")==attempt.request_sha and r.get("execution_id")==m["execution_id"])
        def verify_output(self,attempt,r,result,m): return self.verify_terminal(attempt,r,m) and result.get("output_text")==plan
    executor=Executor()
    policy=PolicyService(executor,verify_workspace=lambda r:Path(r.workspace).resolve()==root,
        qualified_observation=lambda req:(cap,obs),verify_usage=None)
    if canonical is not None:
        # Explicit synthetic decision fixture; production broker must authenticate
        # the actual user decision. No native route or model call in this mode.
        from tools.tf01_domain import ConsentBroker
        decision=object()
        broker=ConsentBroker(lambda scope,sha,d:d is decision)
        host=bootstrap(root,policy=policy,executor=executor,human=broker.confirm,
                       create=canonical[3]=="create",start_loop=False)
        try:
            serve_canonical(host,root,canonical,broker,decision)
        finally:
            host.shutdown()
        return
    host=bootstrap(root,policy=policy,executor=executor,human=lambda scope,p:p is proof,create=True,start_loop=False)
    planner=PlannerDomain(host)
    # Fixture-only draft/revision/receipt broker, not a replacement for production DPAPI/CAS.
    db=sqlite3.connect(root/"fixture-ui.sqlite")
    db.execute("CREATE TABLE state(revision INTEGER NOT NULL, project TEXT)")
    db.execute("INSERT INTO state VALUES(0,NULL)")
    db.execute("CREATE TABLE receipts(id TEXT PRIMARY KEY,digest TEXT,data TEXT)")
    db.commit()
    pid="fixture-project"
    options=dict(mode="manual_step_v1",limits={"requests":1,"time_seconds":10},expires_at=int(now)+480)
    agents=[dict(provider_id="codex",account_slot="fixture-slot",model_id="fixture-model",label="Codex / fixture-model",eligible=True,dispatch_eligible=True),
            dict(provider_id="antigravity-cli",account_slot="fixture-slot",model_id="validator",label="Antigravity / validator",eligible=True,dispatch_eligible=False,reason_code="provider_not_qualified")]
    class Domain:
        def ui_revision(self): return db.execute("SELECT revision FROM state").fetchone()[0]
        def project(self):
            raw=db.execute("SELECT project FROM state").fetchone()[0]
            return json.loads(raw) if raw else None
        def envelope(self,data): return dict(ok=True,revision=self.ui_revision(),data=data)
        def ui_capabilities(self):
            return {k:True for k in {"project.list","project.get","project.select","project.save_draft","agents.list","budget.simulate","policy.prepare","policy.review","policy.approve","plan.request","plan.get","graph.get"}}
        def ui_scope(self):
            p=self.project()
            g=host.workflow.project_graph(pid) if p else None
            return dict(accounts={"codex":"fixture-slot","antigravity-cli":"fixture-slot"},projects=[p] if p else [],
                        graphs=[g] if g else [],complete_graph_scope=True)
        def ui_graph(self,p):
            assert p==pid
            return host.workflow.project_graph(p)
        def ui_queue_metadata(self,row): return {"allowed_actions":[]}
        def ui_select(self,action,request):
            assert request["project_id"]==pid
            return self.envelope({"project":self.project()})
        def read(self,action,req):
            p=self.project()
            if action=="project.list": return self.envelope({"projects":[p] if p else []})
            if action=="agents.list": return self.envelope({"agents":agents,"providers":agents})
            assert req["project_id"]==pid
            if action=="project.get": return self.envelope({"project":p})
            rid=p.get("prepared_plan_request_id")
            if action=="budget.simulate":
                return self.envelope(planner.preflight(pid,rid) if rid else dict(eligible=False,reason_codes=["policy_approval_current"],quota_state="unknown"))
            if action=="policy.review":
                assert req["payload"]["plan_request_id"]==rid
                return self.envelope(dict(planner.review(pid,rid,**options),**options))
            raise AssertionError("unsupported read")
        def ui_domain_reads(self):
            owned={"queue.list","queue.get","queue.log","work.summary","history.list","graph.get"}
            return {k:lambda req,k=k:self.read(k,req) for k in READ-owned}
        def ui_command(self,action,req,digest):
            rid=req["request_id"]
            old=db.execute("SELECT digest,data FROM receipts WHERE id=?",(rid,)).fetchone()
            if old:
                assert old[0]==digest
                return self.envelope(json.loads(old[1]))
            assert req["expected_revision"]==self.ui_revision()
            p=self.project()
            payload=req["payload"]
            if action=="project.save_draft":
                assert p is None and payload["profile"]=="text"
                p=dict(payload,id=pid,state="draft",graph_id=None)
            elif action=="policy.prepare":
                assert p and not p.get("prepared_plan_request_id") and payload=={"mode":"manual_step_v1"}
                # Derive exact material from saved roles, never trust caller grant.
                roles=p["roles"]; chosen=roles["planner"][0]
                assert chosen["provider_id"]=="codex" and chosen["model_id"]=="fixture-model"
                def role(r): return dict(provider=r["provider_id"],account=r["account_slot"],model=r["model_id"])
                config=dict(agents={"w":role(roles["worker"][0]),"v":role(roles["validator"][0])},
                    requests={"task":"b"*64},worker_aliases=["w"],validator_aliases=["v"],budget_ref="c"*64)
                prepared="fixture-plan-request"
                planner.prepare(pid,prepared,description=p["goal"],plan_config=config,
                    provider=chosen["provider_id"],account=chosen["account_slot"],model=chosen["model_id"],
                    workspace=str(root),timeout=10,token_target=100)
                p["prepared_plan_request_id"]=prepared
            elif action=="policy.approve":
                prepared=p["prepared_plan_request_id"]
                assert payload["plan_request_id"]==prepared
                assert all(payload[k]==v for k,v in options.items())
                planner.approve_policy(pid,prepared,proof=proof,policy_request_id=rid,**options,
                    review_sha256=payload["review_sha256"],expected_revision=payload["ledger_revision"])
                planner.ingest_verified(pid,prepared,observation_request_id="fixture-ingest",expected_revision=host.ledger.status()["revision"])
            elif action=="plan.request":
                assert rid==p["prepared_plan_request_id"] and payload=={"intent":"request_plan"}
                assert planner.preflight(pid,rid)["planner_confirmation_available"] is True
                host.set_enabled(True,0);host.lifecycle(pid,"start",0)
                expires=int(now)+420
                assert planner.confirmation_scope(pid,rid,expires)["purpose"]=="planner"
                planner.request(pid,rid,proof=proof,expires_at=expires)
                p["plan_request_id"]=rid
                events=[{"type":"item.completed","item":{"type":"agent_message","text":plan}},
                    {"type":"turn.completed","usage":{"input_tokens":3},"fixture_actual_model":"fixture-model","fixture_account":"fixture-slot"}]
                script=root/"fixture_transport.py"
                script.write_text("import json; [print(json.dumps(x),flush=True) for x in "+repr(events)+"]",encoding="utf-8")
                with patch.object(a,"build_command",return_value=([str(exe),"-B",str(script)],None)) as cmd, patch.object(a,"preflight"):
                    for i in range(len(STEPS)):
                        assert host.tick(),f"step {i}"
                    cmd.assert_called_once()
                status=planner.status(pid,rid)
                assert status["state"]=="completed",status
                assert status["actual_model"]=="fixture-model" and status["usage"]["observed_tokens"] is None
                assert host.workflow.project_graph(pid).ready()==[]
                with host.manager.usage.db() as usage:
                    assert usage.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]==1
                p.update(state="planned",graph_id=status["graph_id"])
                print("TF04: one actual local process / usage row / graph; synthetic provider I/O, no Worker",file=sys.stderr,flush=True)
            else:
                raise AssertionError("unsupported mutation")
            data={"project":p}
            with db:
                db.execute("UPDATE state SET revision=revision+1,project=?",(json.dumps(p),))
                db.execute("INSERT INTO receipts VALUES(?,?,?)",(rid,digest,json.dumps(data)))
            return self.envelope(data)
    domain=Domain()
    adapter=bind_runtime_ui(domain,queue=host.queue,usage_path=host.manager.usage.path,planner=planner)
    try:
        for line in sys.stdin:
            req=json.loads(line)
            try:
                # Keep provider diagnostic output off the stdio JSON channel.
                with contextlib.redirect_stdout(sys.stderr):
                    result=dispatch(req["action"],req["request"],adapter)
                print(json.dumps(result),flush=True)
            except Exception:
                import traceback
                traceback.print_exc(file=sys.stderr)
                raise
    finally:
        host.shutdown()
        db.close()

def serve_canonical(host,root,canonical,broker,decision):
    """Correction-only actual canonical domain, no fixture UI store.

    Fixture owns the private retired-writer/consent checks and synthetic quota.
    Only run on corrected integrated source under isolated WPF test startup.
    """
    from tools.tf04_legacy_catalog import bind_verified_runtime_domain
    from tools.t023_wiring import fingerprint
    from tools.t023_wiring_facade import dispatch
    original,backup,sha,mode=canonical
    original,backup=Path(original).resolve(),Path(backup).resolve()
    if "tf04-canonical" not in str(original).lower() or "tf04-canonical" not in str(backup).lower():
        raise AssertionError("canonical fixture profile required")
    a,b="1"*32,"2"*32
    agents=[dict(provider_id="codex",account_slot="fixture-slot",model_id="fixture-model",label="Codex / fixture-model",eligible=True),
            dict(provider_id="antigravity-cli",account_slot="fixture-slot",model_id="validator",label="Antigravity / validator",eligible=True)]
    if mode=="create":
        host.set_enabled(True,0)
        host.lifecycle(b,"start",0)
    domain,adapter,manifest=bind_verified_runtime_domain(host,
        original_catalog=original,backup_catalog=backup,expected_sha256=sha,
        catalog_snapshot=lambda:dict(accounts={"codex":"fixture-slot","antigravity-cli":"fixture-slot"},agents=agents),
        workspace_for=lambda _:root,take_consent=broker.take,
        cutover_verified=lambda p:p==original,timeout=10,policy_ttl=480)
    print(json.dumps({"registration":manifest}),flush=True)
    for line in sys.stdin:
        wire=json.loads(line)
        action,req=wire["action"],wire["request"]
        pid=req.get("project_id")
        with contextlib.redirect_stdout(sys.stderr):
            if action in ("policy.approve","plan.request"):
                scope=domain.consent_scope(action,req)
                broker.accept(scope,decision,command_digest=fingerprint([action,req]))
            result=dispatch(action,req,adapter)
            if result.get("ok") is True and action=="policy.approve" and pid==b:
                rid=result["data"]["project"]["prepared_plan_request_id"]
                # Fixture-only verified synthetic observation, no remote probe.
                domain.planner.ingest_verified(pid,rid,observation_request_id="canonical-ingest",
                    expected_revision=host.ledger.status()["revision"])
                result["revision"]=domain.ui_revision()
            if result.get("ok") is True and action=="queue.cancel":
                assert host.tick(),"registered pre-enqueue cancel not settled"
                assert domain.planner.status(pid,req["payload"]["plan_request_id"])["state"]=="cancelled"
                result["revision"]=domain.ui_revision()
        print(json.dumps(result),flush=True)
    # The new correction fixture never executes the model transport.
    with host.manager.usage.db() as db:
        assert db.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]==0
    assert original.read_bytes()==backup.read_bytes()
    print("TF04 canonical domain: zero provider/usage rows; legacy ciphertext retained",file=sys.stderr,flush=True)


if __name__=="__main__":
    if os.environ.get("TF04_PEER_FIXTURE")!="1" or len(sys.argv) not in (2,7):
        raise SystemExit("Explicit disposable fixture opt-in required")
    root=Path(sys.argv[1]).resolve()
    if len(sys.argv)==7:
        if (os.environ.get("TF04_CANONICAL_FIXTURE")!="1" or sys.argv[2]!="--canonical"
                or sys.argv[6] not in ("create","reopen") or "tf04-canonical" not in root.name.lower()
                or not root.is_dir() or (sys.argv[6]=="create" and any(root.iterdir()))):
            raise SystemExit("Explicit isolated canonical fixture required")
        serve(root,tuple(sys.argv[3:7]))
    else:
        if not root.is_dir() or any(root.iterdir()) or "tf04" not in root.name.lower():
            raise SystemExit("Empty dedicated TF04 fixture root required")
        serve(root)
