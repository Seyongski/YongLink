"""Persistent private T022 domain. Existing Authority is the single writer.

Catalog migration is explicit and retains the original encrypted catalog as an
immutable backup. No public IPC proof, implicit provider I/O or fixture default.
"""
import copy
from contextlib import nullcontext
import hashlib
import json
import math
import re
from pathlib import Path
import threading
import time
import uuid

from .activation_a01_authority import canonical
from .t023_wiring import Blocked, fingerprint, identity
from .tf01_workflow import PlannerDomain, HostCommands


class RuntimeDomain:
    """One instance for an initialized Host; LEAD owns authenticated transport.

    catalog_snapshot() -> {accounts: {provider: slot}, agents: [safe DTOs]}
    workspace_for(project_id) -> canonical independently verified text workspace
    take_consent(scope, command_digest) -> private one-use exact-command proof recognized by Host.confirm_human.
    This must consume a previously authenticated exact human decision, not show
    a blocking dialog or synthesize approval from an IPC request.
    """
    def __init__(self, host, *, catalog_snapshot, workspace_for, take_consent,
                 legacy_catalog, cutover_verified, expected_legacy_sha256, timeout=30, policy_ttl=600):
        if not all(callable(x) for x in (catalog_snapshot, workspace_for, take_consent,
                                         cutover_verified)):
            raise TypeError("private domain ports required")
        if type(timeout) is not int or not 5 <= timeout <= 120 or type(policy_ttl) is not int or not timeout < policy_ttl <= 3600:
            raise ValueError("bounded policy")
        self.host, self.planner = host, PlannerDomain(host)
        self.auth = host.authority
        self.catalog_snapshot, self.workspace_for, self.take_consent = catalog_snapshot, workspace_for, take_consent
        self.timeout,self.ttl = timeout,policy_ttl
        self._lock=threading.RLock()
        self.selected=None
        self.legacy=Path(legacy_catalog).resolve()
        if self.legacy.name!="catalog.dpapi" or not re.fullmatch(r"[0-9a-f]{64}",expected_legacy_sha256):
            raise ValueError("explicit retained encrypted catalog identity required")
        self.legacy_sha=expected_legacy_sha256
        self.cutover_verified=cutover_verified
        with host.execution_gate():
            self._initialize()
            self._check_cutover()
        # New TF03 graph policy explicitly accepts this private resolver. The
        # integrated Phase B service has no task_text port and stays M1-only.
        if hasattr(host.workflow.policy,"task_text"):
            host.workflow.policy.task_text=self.task_text
        self.reconcile_commands()

    def _initialize(self):
        # LEAD verifies exclusive retired legacy writer, consistent backup and
        # same canonical profile. Merely possessing a file is not permission.
        if self.cutover_verified(self.legacy) is not True:
            raise PermissionError("exclusive catalog cutover not verified")
        with self.auth.tx() as db:
            db.execute("CREATE TABLE IF NOT EXISTS ui_catalog(id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, stamp TEXT NOT NULL, legacy_sha TEXT NOT NULL, body BLOB NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS ui_commands(id TEXT PRIMARY KEY, digest TEXT NOT NULL, body BLOB NOT NULL)")
            existing=db.execute("SELECT legacy_sha FROM ui_catalog").fetchone()
            if existing:
                if existing[0]!=self.legacy_sha:
                    raise Blocked("conflicting catalog import")
                return
            raw=self._legacy_bytes()
            if hashlib.sha256(raw).hexdigest()!=self.legacy_sha:
                raise Blocked("legacy catalog identity mismatch")
            from .t019_development import _graph_dpapi
            plain=_graph_dpapi(raw,False) if raw else b'{"Version":0,"Projects":{},"Receipts":{}}'
            if len(plain)>2*1024*1024:
                raise ValueError("legacy catalog plaintext bound")
            def unique(pairs):
                out={}
                for key,value in pairs:
                    if key in out:raise ValueError("duplicate legacy key")
                    out[key]=value
                return out
            old=json.loads(plain,object_pairs_hook=unique,parse_constant=lambda _:(_ for _ in ()).throw(ValueError("legacy JSON constant")))
            if set(old)!={"Version","Projects","Receipts"} or type(old["Version"]) is not int or not 0<=old["Version"]<2**63-1 or not isinstance(old["Projects"],dict) or not isinstance(old["Receipts"],dict) or len(old["Projects"])>100 or len(old["Receipts"])>4096:
                raise Blocked("legacy catalog schema")
            from .t023_wiring_facade import reject_private
            for pid,p in old["Projects"].items():
                if (not re.fullmatch(r"[0-9a-f]{32}",pid) or not isinstance(p,dict) or p.get("id")!=pid
                        or p.get("state")!="draft" or p.get("graph_id") is not None
                        or type(p.get("revision")) is not int or not 0<=p["revision"]<=old["Version"]):
                    raise Blocked("legacy project identity")
                reject_private(p)
            for rid,r in old["Receipts"].items():
                if (not isinstance(rid,str) or not rid.strip() or len(rid)>128 or any(ord(c)<32 or 127<=ord(c)<=159 for c in rid)
                        or set(r)!={"Digest","ProjectId"} or r["ProjectId"] not in old["Projects"]
                        or not re.fullmatch(r"[0-9A-F]{64}",r["Digest"])):
                    raise Blocked("legacy receipt identity")
            # Preserve original project fields/IDs/receipts; old hash algorithm
            # is different. Legacy IDs are reserved, never silently replayed.
            body={"projects":old["Projects"],"legacy_receipts":old["Receipts"],"options":{},
                  "import_receipt":{"source_sha256":self.legacy_sha,"source_revision":old["Version"],
                                    "project_ids":sorted(old["Projects"]),"receipt_ids":sorted(old["Receipts"])}}
            db.execute("INSERT INTO ui_catalog VALUES(1,?,?,?,?)",
                       (old["Version"],"",hashlib.sha256(raw or b"").hexdigest(),self.auth.seal(body)))

    def _legacy_bytes(self):
        if not self.legacy.exists():
            return b""
        with self.legacy.open("rb") as f:
            raw=f.read(3*1024*1024+1)
        if not 0<len(raw)<=3*1024*1024:
            raise ValueError("legacy ciphertext bound")
        return raw

    def import_receipt(self):
        self._check_cutover()
        rev,_,body=self._state()
        return dict(body["import_receipt"],revision=rev,committed=True)

    def _check_cutover(self):
        if self.cutover_verified(self.legacy) is not True:
            raise Blocked("legacy writer exclusion lost")
        # Retained source must not change after cutover. Do not import twice.
        with self.auth.tx() as db:
            old=db.execute("SELECT legacy_sha FROM ui_catalog WHERE id=1").fetchone()[0]
        raw=self._legacy_bytes()
        if old!=self.legacy_sha or hashlib.sha256(raw).hexdigest()!=old:
            raise Blocked("legacy catalog changed after cutover")

    def _state(self):
        with self.auth.tx() as db:
            r=db.execute("SELECT revision,stamp,body FROM ui_catalog WHERE id=1").fetchone()
        return r[0],r[1],self.auth.unseal(r[2])

    def _catalog(self):
        c=copy.deepcopy(self.catalog_snapshot())
        if set(c)!={"accounts","agents"} or not isinstance(c["accounts"],dict) or not isinstance(c["agents"],list):
            raise Blocked("trusted catalog schema")
        seen=set()
        for a in c["agents"]:
            k=self._key(a)
            if k in seen or c["accounts"].get(k[0])!=k[1]:
                raise Blocked("catalog account identity")
            seen.add(k)
            # Only safe typed fields from the trusted linked catalog.
            if set(a)-{"provider_id","account_slot","model_id","label","eligible","reason","reason_code","dispatch_eligible"}:
                raise Blocked("catalog private field")
            ready=(self.host.workflow.executor.readiness(*k) if k[0] in ("codex","antigravity-cli") and k[2]
                   else {"eligible":False,"reasons":["exact_native_model_required"]})
            a["dispatch_eligible"]=ready.get("eligible") is True and a.get("eligible") is True
            if not a["dispatch_eligible"]:
                a["reason_code"]=(ready.get("reasons") or ["provider_not_qualified"])[0]
        return c

    @staticmethod
    def _key(a):
        return (identity(a["provider_id"]),identity(a["account_slot"]),
                identity(a["model_id"]) if a.get("model_id") else None)

    def _visible(self,p,c):
        roles=p.get("roles",{})
        return all(c["accounts"].get(a.get("provider_id"))==a.get("account_slot")
                   for items in roles.values() for a in items)

    def _project(self,pid,body=None,c=None):
        body=body if body is not None else self._state()[2]
        c=c if c is not None else self._catalog()
        p=body["projects"].get(pid)
        if p is None or not self._visible(p,c):
            raise PermissionError("project scope")
        p=copy.deepcopy(p)
        proposal=self.auth.planner_request(pid)
        if proposal:
            rid=proposal["request_id"]
            p["prepared_plan_request_id"]=rid
            if self.host.journal.planner_for_project(pid) or self.auth.has_planner_material(pid):
                p["plan_request_id"]=rid
                st=self.planner.status(pid,rid)
                p["graph_id"]=st["graph_id"]
                p["state"]="planned" if st["state"]=="completed" else st["state"]
                p["budget"]=dict(p.get("budget",{}),observed_tokens=st["usage"]["observed_tokens"])
        return p

    def _stamp(self,body,c):
        # One monotonic persisted revision, not a sum of local revisions.
        # Include authoritative state changes even after process restart.
        with self.auth.tx() as db:
            control=db.execute("SELECT enabled,revision FROM control").fetchall()
            projects=db.execute("SELECT id,state,revision FROM projects ORDER BY id").fetchall()
            grants=db.execute("SELECT ref,revoked FROM grants ORDER BY ref").fetchall()
            proposals=db.execute("SELECT project,request_id,digest FROM planner_requests ORDER BY project").fetchall()
            materials=db.execute("SELECT attempt,digest FROM materials ORDER BY attempt").fetchall()
            results=db.execute("SELECT attempt,digest FROM results ORDER BY attempt").fetchall()
        with self.host.journal._tx() as db:
            journal=db.execute("SELECT attempt_id,step,pending,links FROM attempts ORDER BY attempt_id").fetchall()
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.host.workflow.store.uri+"?mode=ro",uri=True)) as db:
            graphs=db.execute("SELECT project,id,version FROM runtime_graph_v2 ORDER BY project").fetchall()
        # The queue/usage read projection can change before Journal completes
        # its next step. Include durable queue event high-water mark and actual
        # bounded usage/history state, not timestamps or a sum of revisions.
        with self.host.queue.read() as db:
            qstamp=tuple(db.execute("SELECT COUNT(*),COALESCE(MAX(seq),0) FROM queue_events").fetchone())
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(Path(self.host.manager.usage.path).resolve().as_uri()+"?mode=ro",uri=True)) as db:
            ustamp=tuple(db.execute("SELECT COUNT(*),COALESCE(MAX(rowid),0),COUNT(ended_at),COALESCE(MAX(ended_at),'') FROM tasks").fetchone())
            running=db.execute("SELECT id,status,before_id,after_id FROM tasks WHERE status='running' ORDER BY id").fetchall()
        return fingerprint([body,c,control,projects,grants,proposals,materials,results,journal,graphs,
                            qstamp,ustamp,running,self.host.ledger.status()["revision"]])

    def ui_revision(self):
        with self._lock:
            self._check_cutover()
            rev,old,body=self._state()
            stamp=self._stamp(body,self._catalog())
            if stamp==old:
                return rev
            with self.auth.tx() as db:
                if db.execute("UPDATE ui_catalog SET revision=revision+1,stamp=? WHERE id=1 AND revision=? AND stamp=?",
                              (stamp,rev,old)).rowcount!=1:
                    raise Blocked("domain revision changed")
            return rev+1

    def _envelope(self,data):
        return {"ok":True,"revision":self.ui_revision(),"data":data}

    def ui_scope(self):
        c=self._catalog()
        body=self._state()[2]
        projects=[self._project(pid,body,c) for pid,p in body["projects"].items() if self._visible(p,c)]
        graphs=[g for p in projects if (g:=self.host.workflow.project_graph(p["id"])) is not None]
        from contextlib import closing
        import sqlite3
        with closing(sqlite3.connect(self.host.workflow.store.uri+"?mode=ro",uri=True)) as db:
            all_graphs={r[0] for r in db.execute("SELECT project FROM runtime_graph_v2")}
        return dict(accounts=c["accounts"],projects=projects,graphs=graphs,
                    complete_graph_scope=all_graphs<={p["id"] for p in projects})

    def task_text(self,pid,task,sha):
        p=self._state()[2]["projects"].get(pid)
        proposal=self.auth.planner_request(pid)
        if p is None or proposal is None or task!="task":
            raise Blocked("immutable task descriptor missing")
        text=p["goal"]
        if (not isinstance(text,str) or not 0<len(text)<=3000
                or hashlib.sha256(text.encode("utf-8")).hexdigest()!=sha
                or proposal["material"]["plan_config"]["requests"].get(task)!=sha):
            raise Blocked("task text digest mismatch")
        return text

    def ui_graph(self,pid):
        self._project(pid)
        g=self.host.workflow.project_graph(pid)
        if g is None:
            raise Blocked("graph unavailable")
        return g

    def ui_queue_metadata(self,row):
        p=self._project(row["project_id"])
        record=self.host.journal.record(row["attempt_id"])
        if record is None:
            return {"allowed_actions":[]}
        a,step,pending,links=record
        m=self.host.material(a)
        if (a.project_id!=row["project_id"] or a.task_id!=row["task_id"]
                or m["spec"]["queue_job_id"]!=row["job_id"]):
            raise Blocked("queue metadata identity")
        actions=[]
        if step<6 and self.host.authority.project(a.project_id)[0] in ("running","paused"):
            if row["state"]=="queued":actions=["queue.cancel"]
            elif row["state"]=="running":actions=["queue.stop"]
        return dict(project_name=p["name"],role={"plan":"planner","implement":"worker","review":"validator"}.get(a.stage),
                    provider_id=m["request"]["provider"],model_id=m["request"]["model"],allowed_actions=actions,
                    observed_tokens=None,reason="requested model; actual usage only from verified receipt")

    def ui_capabilities(self):
        # Command availability is not approval/eligibility. Native path remains
        # blocked by policy; graph mutation is not advertised until M2 contract.
        caps=dict.fromkeys(("project.list","project.get","project.select","task.select",
            "project.save_draft","agents.list","budget.simulate","policy.prepare","policy.review",
            "policy.approve","policy.revoke","plan.get","plan.request","graph.get","queue.list",
            "queue.get","queue.log","queue.stop","queue.cancel","history.list","work.summary",
            "scheduler.get"),True)
        opts=self._state()[2]["options"]
        caps["plan.approve_start"]=(hasattr(self.host.workflow.policy,"task_text")
            and any(v.get("allow_graph") is True for v in opts.values())
            and any(self._graph_scope(p["id"]) is not None for p in self.ui_scope()["projects"]))
        return caps

    def _graph_scope(self,pid):
        try:
            g=self.host.workflow.project_graph(pid)
            if g is None or g.status()["approved"] is not None:
                return None
            opts=self._state()[2]["options"][pid]
            if opts.get("allow_graph") is not True:
                return None
            scope=dict(purpose="plan",project_id=pid,binding=g.approval_preview(),expires_at=opts["expires_at"])
            if self.host.workflow.authorize_graph("plan",scope["binding"],scope) is not True:
                return None
            return scope
        except (Blocked,PermissionError,KeyError,ValueError,RuntimeError):
            return None

    def ui_select(self,action,request):
        pid=request.get("project_id")
        p=self._project(pid)
        if action=="project.select":
            self.selected=pid
            return self._envelope({"project":p})
        tid=identity(request["task_id"])
        if tid not in {t["task_id"] for t in self.ui_graph(pid).public_status()["tasks"]}:
            raise PermissionError("task scope")
        return self._envelope({"project_id":pid,"task_id":tid})

    def _read(self,action,req):
        pid=req.get("project_id") or self.selected
        if action=="project.list":
            return self._envelope({"projects":self.ui_scope()["projects"]})
        if action=="agents.list":
            c=self._catalog()
            return self._envelope({"agents":c["agents"],"providers":[{"provider_id":p,"account_slot":s} for p,s in c["accounts"].items()]})
        if action=="budget.simulate" and pid is None:
            estimate=self._draft(req.get("payload") or {}, "preview",self.ui_revision())["budget"]
            return self._envelope(dict(eligible=False,reason_codes=["saved_project_required"],quota_state="unknown",budget=estimate))
        p=self._project(pid)
        rid=p.get("prepared_plan_request_id")
        if action=="project.get":
            return self._envelope({"project":p})
        if action=="plan.get":
            response=self.planner.plan_read(req,revision=self.ui_revision,visible=lambda v:v==pid)
            data=response["data"]
            data["reviewed"]=data.get("state")=="completed"
            data["allowed_actions"]=["plan.approve_start"] if data["reviewed"] and self._graph_scope(pid) else []
            return response
        if action=="budget.simulate":
            estimate=p.get("budget",{})
            if req.get("payload"):
                proposed=self._draft(req["payload"],pid,self.ui_revision())
                saved=self._state()[2]["projects"][pid]
                def descriptor(v):
                    return ([v.get(k) or "" for k in ("name","goal","workspace","base_branch","base_sha","mode")],
                            v.get("profile") or "code",
                            {k:[self._key(a) for a in v["roles"][k]] for k in ("planner","worker","validator")},
                            {k:v["budget"].get(k) for k in ("attempt_limit","token_target","planner_attempts","worker_attempts","validator_attempts","reserve_attempts","estimated_input_per_attempt","estimated_output_per_attempt","input_rate_usd","output_rate_usd")})
                if descriptor(proposed)!=descriptor(saved):
                    return self._envelope(dict(eligible=False,reason_codes=["saved_project_changed"],quota_state="unknown",budget=proposed["budget"]))
            data=self.planner.preflight(pid,rid) if rid else dict(eligible=False,reason_codes=["policy_approval_current"],quota_state="unknown")
            return self._envelope(dict(data,budget=estimate))
        if action=="policy.review":
            if not rid or (req.get("payload") or {}).get("plan_request_id")!=rid:
                raise Blocked("policy request identity")
            opts=self._state()[2]["options"][pid]
            return self._envelope(dict(self.planner.review(pid,rid,**opts),**opts))
        if action=="scheduler.get":
            snap=self.host.ledger.status()
            # Only current project aggregate; never expose other project jobs.
            return self._envelope({"configured":True,"runtime_max_parallel":1,"project_id":pid,
                                   "budget_remaining":snap.get("projects",{}).get(pid),"eligible":False})
        if action=="candidate.list":
            return self._envelope({"items":[]})
        raise Blocked("candidate isolation unavailable")

    def ui_domain_reads(self):
        from .t023_wiring_facade import READ
        owned={"queue.list","queue.get","queue.log","work.summary","history.list","graph.get"}
        return {k:lambda req,k=k:self._read(k,req) for k in READ-owned}

    def _draft(self,payload,pid,rev):
        # Explicit allowlist; persist catalog identities, not caller eligibility.
        p={}
        for k,n in (("name",160),("goal",4000)):
            v=payload.get(k)
            if not isinstance(v,str) or not v.strip() or len(v)>n or "\0" in v:
                raise ValueError("draft text")
            p[k]=v.strip()
        profile=payload.get("profile") or "code"
        if profile not in ("text","code","python","dotnet"):
            raise ValueError("draft profile")
        if profile=="text" and any(payload.get(k) for k in ("workspace","base_branch","base_sha")):
            raise PermissionError("text-only workspace fields")
        if profile!="text":
            for k,limit in (("workspace",1024),("base_branch",200),("base_sha",64)):
                value=payload.get(k) or ""
                if not isinstance(value,str) or len(value)>limit or "\0" in value:
                    raise ValueError("legacy draft field")
            if payload.get("workspace") and not Path(payload["workspace"]).is_absolute():
                raise ValueError("legacy workspace")
            if payload.get("base_sha") and not re.fullmatch(r"[0-9a-fA-F]{40}|[0-9a-fA-F]{64}",payload["base_sha"]):
                raise ValueError("legacy SHA")
        if payload.get("mode") not in ("review","dag","dynamic"):
            raise ValueError("draft mode")
        c=self._catalog()
        available={self._key(a):a for a in c["agents"]}
        roles={}
        for role in ("planner","worker","validator"):
            keys=[self._key(a) for a in payload["roles"][role]]
            if len(keys)>16 or len(set(keys))!=len(keys) or any(k not in available for k in keys):
                raise ValueError("draft role catalog identity")
            roles[role]=[copy.deepcopy(available[k]) for k in keys]
        b={}
        for k in ("attempt_limit","token_target","planner_attempts","worker_attempts","validator_attempts","reserve_attempts","estimated_input_per_attempt","estimated_output_per_attempt"):
            v=payload["budget"].get(k)
            if v is not None and (type(v) is not int or not 0<=v<=100000000):
                raise ValueError("budget")
            b[k]=v
        if not b["attempt_limit"] or b["attempt_limit"]>10000:
            raise ValueError("attempt limit")
        for k in ("input_rate_usd","output_rate_usd"):
            v=payload["budget"].get(k)
            if v is not None and (type(v) not in (float,int) or not math.isfinite(v) or not 0<=v<=1000000):
                raise ValueError("rate")
            b[k]=v
        total=planned=reserved=cost=None
        counts=[b[k] for k in ("planner_attempts","worker_attempts","validator_attempts","reserve_attempts")]
        if all(type(v) is int for v in counts) and all(v>0 for v in counts[:3]) and all(b[k] is not None for k in ("estimated_input_per_attempt","estimated_output_per_attempt")):
            total=sum(counts)
            if total>10000:
                raise ValueError("total attempts")
            per=b["estimated_input_per_attempt"]+b["estimated_output_per_attempt"]
            planned=per*(total-counts[3]); reserved=per*counts[3]
            if b["input_rate_usd"] is not None and b["output_rate_usd"] is not None:
                cost=(b["estimated_input_per_attempt"]*b["input_rate_usd"]+b["estimated_output_per_attempt"]*b["output_rate_usd"])*total/1000000
        b.update(estimated_attempts=total,planned_tokens=planned,reserve_tokens=reserved,estimated_cost=cost,
                 within_target=total is not None and b["token_target"] is not None and total<=b["attempt_limit"] and planned+reserved<=b["token_target"],
                 observed_tokens=None,observed_attempts=0,unknown_attempts=0)
        p.update(id=pid,profile=profile,workspace=payload.get("workspace") or "",base_branch=payload.get("base_branch") or "",
                 base_sha=payload.get("base_sha") or "",mode=payload["mode"],
                 roles=roles,budget=b,state="draft",graph_id=None,revision=rev)
        return p

    def _persist(self,body,rid,digest,entry):
        if len(canonical(body).encode("utf-8"))>2*1024*1024:
            raise Blocked("canonical catalog size limit")
        with self.auth.tx() as db:
            old=db.execute("SELECT digest FROM ui_commands WHERE id=?",(rid,)).fetchone()
            if old is not None and old[0]!=digest:
                raise Blocked("command identity conflict")
            if old is None and db.execute("SELECT COUNT(*) FROM ui_commands").fetchone()[0]>=8192:
                raise Blocked("command receipt capacity")
            db.execute("UPDATE ui_catalog SET body=?,revision=revision+1,stamp='' WHERE id=1",(self.auth.seal(body),))
            db.execute("INSERT INTO ui_commands VALUES(?,?,?) ON CONFLICT(id) DO UPDATE SET body=excluded.body",
                       (rid,digest,self.auth.seal(entry)))

    def _receipt(self,rid,digest):
        with self.auth.tx() as db:
            row=db.execute("SELECT digest,body FROM ui_commands WHERE id=?",(rid,)).fetchone()
        if row:
            if row[0]!=digest:
                raise Blocked("request id conflict")
            return self.auth.unseal(row[1])
        return None

    def _pending_for_project(self,pid):
        with self.auth.tx() as db:
            rows=db.execute("SELECT body FROM ui_commands").fetchall()
        return any((e:=self.auth.unseal(row[0]))["project_id"]==pid and e["state"]=="pending" for row in rows)

    def reconcile_commands(self):
        """Startup/explicit recovery: commit positive receipts only, no replay."""
        with self._lock,self.host.execution_gate():
            self._check_cutover()
            with self.auth.tx() as db:
                rows=db.execute("SELECT id,digest,body FROM ui_commands ORDER BY rowid").fetchall()
            recovered=[]
            for rid,sha,raw in rows:
                entry=self.auth.unseal(raw)
                if entry["state"]!="pending":
                    continue
                body=self._state()[2]
                try:
                    if self._reconcile(entry,body):
                        entry["state"]="committed"
                        self._persist(body,rid,sha,entry)
                        recovered.append(rid)
                except (Blocked,PermissionError,KeyError,TypeError,ValueError,RuntimeError):
                    pass # leave exact unresolved intent visible, never reauthorize
            return recovered

    def command_status(self,pid,rid,sha):
        """Private authenticated exact receipt lookup; no new command effect."""
        self._project(pid)
        entry=self._receipt(identity(rid),sha)
        if entry is None or entry["project_id"]!=pid:
            raise Blocked("command receipt scope")
        return self._envelope(dict(project_id=pid,request_id=rid,state=entry["state"],action=entry["action"]))

    def _reconcile(self,entry,body):
        """Read positive durable effect only; never issue a new grant on replay."""
        pid=entry["project_id"]
        action=entry["action"]
        p=body["projects"].get(pid)
        if action=="policy.prepare":
            proposal=self.auth.planner_request(pid)
            if (proposal and proposal["request_id"]==entry["plan_request_id"]
                    and proposal["descriptor_sha256"]==entry["descriptor_sha256"]):
                body["options"][pid]=entry["options"]
                return True
        elif action=="policy.approve":
            m=self.planner._proposal(pid,entry["plan_request_id"])
            approved=self.host.workflow.policy._approved(m,historical=True)
            if approved and approved[2]==entry["scope"]["binding"]:
                return True
        elif action=="plan.request":
            proposal=self.auth.planner_request(pid,entry["plan_request_id"])
            row=self.host.journal.planner_for_project(pid)
            if row and row[0]==self.planner._attempt(proposal["material"]):
                m=self.host.material(row[0])
                return (m.get("request_id")==entry["plan_request_id"]
                        and self.auth.grant(m["grant_ref"],current=False)==entry["scope"])
        elif action=="plan.approve_start":
            g=self.host.workflow.project_graph(pid)
            if g is None:
                return False
            state=g.status()
            ref=state["approved"]
            return bool(ref and self.auth.grant(ref,current=False)==entry["scope"] and entry["request_id"] in state["operations"])
        elif action=="policy.revoke":
            campaign=self.host.ledger.policy_snapshot(pid)["campaign"]
            if campaign and campaign["approval_sha256"]==entry.get("policy_ref"):
                with self.auth.tx() as db:
                    row=db.execute("SELECT revoked FROM grants WHERE ref=?",(entry["policy_ref"],)).fetchone()
                return bool(row and row[0]==1 and self.host.authority.project(pid)[0] in ("new","stopping","finished"))
        elif action in ("queue.stop","queue.cancel"):
            state=self.host.authority.project(pid)[0]
            row=self.host.journal.record(entry["attempt_id"])
            return bool(row and row[0].project_id==pid and
                        (state=="stopping" or (state=="finished" and row[3].get("terminal_state")=="cancelled")))
        return False

    def consent_scope(self,action,req):
        """Private broker preview only. No grant, no UI-issued proof."""
        with self._lock,self.host.execution_gate():
            if req["expected_revision"]!=self.ui_revision():
                raise Blocked("stale consent revision")
            pid=req["project_id"]; p=self._project(pid)
            rid=p["prepared_plan_request_id"]
            opts=self._state()[2]["options"][pid]
            if action=="policy.approve":
                m=self.planner._proposal(pid,rid)
                preview=self.planner.review(pid,rid,**opts)
                payload=req["payload"]
                if payload.get("plan_request_id")!=rid or any(payload.get(k)!=v for k,v in opts.items()) or payload.get("review_sha256")!=preview["review_sha256"] or payload.get("ledger_revision")!=preview["ledger_revision"]:
                    raise Blocked("policy scope changed")
                return dict(purpose="policy",project_id=pid,binding=self.host.workflow.policy._review_binding(m,**opts),expires_at=opts["expires_at"])
            if action=="plan.request" and req["request_id"]==rid and req["payload"]=={"intent":"request_plan"}:
                return self.planner.confirmation_scope(pid,rid,opts["expires_at"])
            if action=="plan.approve_start":
                scope=self._graph_scope(pid)
                if scope and req["payload"]=={"graph_id":scope["binding"]["graph_id"],"plan_sha":scope["binding"]["plan_digest"]}:
                    return scope
            raise Blocked("consent scope unavailable")

    def ui_command(self,action,req,digest):
        rid=identity(req["request_id"])
        if digest!=fingerprint([action,req]):
            raise Blocked("command digest mismatch")
        pid=req.get("project_id")
        payload=req.get("payload") or {}
        gate=nullcontext() if action in ("queue.stop","queue.cancel","policy.revoke") else self.host._domain_gate()
        with self._lock,gate:
            self._check_cutover()
            rev=self.ui_revision()
            _,_,body=self._state()
            if rid in body["legacy_receipts"]:
                raise Blocked("reserved legacy request id; use existing project")
            prior=self._receipt(rid,digest)
            if prior:
                self._project(prior["project_id"],body)
                if prior["state"]=="pending":
                    if not self._reconcile(prior,body):
                        raise Blocked("uncertain command; no replay")
                    prior["state"]="committed"
                    self._persist(body,rid,digest,prior)
                return self._envelope({"project":self._project(prior["project_id"],body),"replayed":True})
            if req["expected_revision"]!=rev:
                raise Blocked("stale domain revision")
            if action=="project.save_draft":
                if pid is None:
                    pid=uuid.uuid4().hex
                else:
                    self._project(pid,body)
                    if self.auth.planner_request(pid) or self._pending_for_project(pid):
                        raise Blocked("prepared or uncertain draft frozen")
                if len(body["projects"])>=100 and pid not in body["projects"]:
                    raise Blocked("catalog capacity")
                body["projects"][pid]=self._draft(payload,pid,rev+1)
                self._persist(body,rid,digest,dict(action=action,project_id=pid,state="committed"))
                return self._envelope({"project":self._project(pid,body)})
            p=self._project(pid,body)
            if self._pending_for_project(pid) and action not in ("queue.stop","queue.cancel","policy.revoke"):
                raise Blocked("unresolved prior command; no new effect")
            entry=dict(action=action,project_id=pid,state="pending")
            planid=p.get("prepared_plan_request_id")
            if action=="policy.prepare":
                if planid or p.get("profile")!="text":
                    raise Blocked("already prepared or nontext")
                mode=payload.get("mode")
                if mode not in ("manual_step_v1","limited_subscription_v1"):
                    raise ValueError("policy mode")
                planid=uuid.uuid4().hex
                opts=dict(mode=mode,limits={"requests":1,"time_seconds":self.timeout},expires_at=int(time.time())+self.ttl)
                if payload.get("allow_graph") is True:
                    if not hasattr(self.host.workflow.policy,"task_text") or mode!="limited_subscription_v1" or p["budget"]["attempt_limit"]<3 or len(p["goal"])>3000:
                        raise Blocked("explicit bounded graph policy unavailable")
                    opts.update(allow_graph=True,limits={"requests":3,"time_seconds":3*self.timeout})
                entry.update(plan_request_id=planid,options=opts)
                roles=p["roles"]
                if len(roles["planner"])!=1 or not roles["worker"] or not roles["validator"]:
                    raise Blocked("complete exact role configuration required")
                available={self._key(a) for a in self._catalog()["agents"]}
                for values in roles.values():
                    for v in values:
                        k=self._key(v)
                        if k not in available or not k[2] or k[0] not in ("codex","antigravity-cli"):
                            raise Blocked("exact native role identity required")
                if {a["provider_id"] for a in roles["worker"]}&{a["provider_id"] for a in roles["validator"]}:
                    raise Blocked("independent Worker/Validator providers required")
                def role(v):
                    return dict(provider=v["provider_id"],account=v["account_slot"],model=v["model_id"])
                workers={"w"+(str(i) if i else ""):role(v) for i,v in enumerate(roles["worker"])}
                validators={"v"+(str(i) if i else ""):role(v) for i,v in enumerate(roles["validator"])}
                cfg=dict(agents={**workers,**validators},
                         requests={"task":hashlib.sha256(p["goal"].encode("utf-8")).hexdigest()},
                         worker_aliases=list(workers),validator_aliases=list(validators),budget_ref=fingerprint(p["budget"]))
                from .tf01_workflow import TextWorkflow
                workspace=str(self.workspace_for(pid))
                target=p["budget"].get("token_target")
                request=dict(**role(roles["planner"][0]),prompt=TextWorkflow.planner_prompt(p["goal"],cfg),
                             workspace=workspace,timeout=self.timeout)
                entry["descriptor_sha256"]=fingerprint([request,cfg,target])
                self._persist(body,rid,digest,entry)
                self.planner.prepare(pid,planid,description=p["goal"],plan_config=cfg,
                    workspace=workspace,timeout=self.timeout,token_target=target,**role(roles["planner"][0]))
                body["options"][pid]=opts
            elif action=="policy.approve":
                if not planid or payload.get("plan_request_id")!=planid:
                    raise Blocked("policy identity")
                opts=body["options"][pid]
                if any(payload.get(k)!=v for k,v in opts.items()):
                    raise Blocked("policy scope changed")
                m=self.planner._proposal(pid,planid)
                preview=self.planner.review(pid,planid,**opts)
                if payload.get("review_sha256")!=preview["review_sha256"] or payload.get("ledger_revision")!=preview["ledger_revision"]:
                    raise Blocked("policy review changed")
                scope=dict(purpose="policy",project_id=pid,binding=self.host.workflow.policy._review_binding(m,**opts),expires_at=opts["expires_at"])
                proof=self.take_consent(scope,digest)
                entry.update(plan_request_id=planid,scope=scope)
                self._persist(body,rid,digest,entry)
                self.planner.approve_policy(pid,planid,proof=proof,policy_request_id=rid,**opts,
                    review_sha256=preview["review_sha256"],expected_revision=preview["ledger_revision"])
            elif action=="plan.request":
                if rid!=planid or payload!={"intent":"request_plan"}:
                    raise Blocked("Planner identity")
                expiry=body["options"][pid]["expires_at"]
                scope=self.planner.confirmation_scope(pid,rid,expiry)
                proof=self.take_consent(scope,digest)
                entry.update(plan_request_id=planid,scope=scope)
                self._persist(body,rid,digest,entry)
                # Global enable and project lifecycle are separate LEAD controls.
                self.planner.request(pid,rid,proof=proof,expires_at=expiry)
            elif action=="plan.approve_start":
                scope=self._graph_scope(pid)
                if scope is None or payload!={"graph_id":scope["binding"]["graph_id"],"plan_sha":scope["binding"]["plan_digest"]}:
                    raise Blocked("graph approval not qualified")
                proof=self.take_consent(scope,digest)
                entry.update(scope=scope,request_id=rid)
                self._persist(body,rid,digest,entry)
                HostCommands(self.host).approve_plan(pid,proof,scope["expires_at"],
                    request_id=rid,expected_version=scope["binding"]["version"])
            elif action in ("queue.stop","queue.cancel","policy.revoke"):
                if not planid:
                    raise Blocked("no prepared request")
                # Scoped stop only. Never accept a caller supplied grant ID.
                m=self.planner._proposal(pid,planid)
                if action.startswith("queue."):
                    job=req.get("job_id") or payload.get("job_id")
                    if req.get("job_id") is not None and payload.get("job_id") is not None and req["job_id"]!=payload["job_id"]:
                        raise Blocked("conflicting queue identity")
                    identity(job)
                    if "plan_request_id" in payload:
                        # TF04 Plan view can stop a durably registered Planner
                        # before the queue row exists. Allocated ID alone is not
                        # proof: bind exact saved proposal and actual journal.
                        record=self.host.journal.planner_for_project(pid)
                        if (action!="queue.cancel" or payload["plan_request_id"]!=planid
                                or record is None or record[1]>=6
                                or record[0]!=self.planner._attempt(m)
                                or req.get("attempt_id")!=record[0].attempt_id
                                or req.get("task_id") not in (None,record[0].task_id)
                                or self.host.material(record[0]).get("request_id")!=planid
                                or self.host.material(record[0])["spec"]["queue_job_id"]!=job
                                or self.host.authority.project(pid)[0] not in ("running","paused")):
                            raise Blocked("Planner cancel identity or state")
                        entry.update(job_id=job,attempt_id=record[0].attempt_id)
                    else:
                        row=self.host.queue.runtime_get(job)
                        record=self.host.journal.record(row["attempt_id"])
                        if (row["project_id"]!=pid or req.get("task_id")!=row["task_id"] or req.get("attempt_id")!=row["attempt_id"]
                                or record is None or record[1]>=6 or action not in self.ui_queue_metadata(dict(row,job_id=job))["allowed_actions"]):
                            raise Blocked("queue identity or state")
                        entry.update(job_id=job,attempt_id=row["attempt_id"])
                entry.update(plan_request_id=planid)
                if action=="policy.revoke":
                    if payload.get("plan_request_id")!=planid:
                        raise Blocked("policy revoke identity")
                    campaign=self.host.ledger.policy_snapshot(pid)["campaign"]
                    if not campaign:
                        raise Blocked("no policy approval")
                    entry["policy_ref"]=campaign["approval_sha256"]
                self._persist(body,rid,digest,entry)
                if action=="policy.revoke":
                    self.host.revoke(entry["policy_ref"])
                state,version=self.host.authority.project(pid)
                if state in ("running","paused"):
                    self.host.lifecycle(pid,"stop",version)
                elif state not in ("stopping","finished") and not (action=="policy.revoke" and state=="new"):
                    raise Blocked("no active lifecycle")
            else:
                raise PermissionError("operation not enabled")
            entry["state"]="committed"
            self._persist(body,rid,digest,entry)
            return self._envelope({"project":self._project(pid,body)})


def bind_production_domain(host, **kwargs):
    """Actual TF04 facade registration; LEAD supplies private ports/cutover."""
    from .activation_a05_facade import bind_runtime_ui
    domain=RuntimeDomain(host,**kwargs)
    adapter=bind_runtime_ui(domain,queue=host.queue,usage_path=host.manager.usage.path)
    return domain,adapter


class ConsentBroker:
    """Private in-memory challenge/decision handoff, no replay after restart.

    verify_decision(scope, command_digest, decision) MUST validate an authenticated human
    confirmation from the LEAD's trusted private UI channel. No bool accepted.
    Persisted authority grant/command receipt, not this object, survives restart.
    """
    def __init__(self,verify_decision):
        if not callable(verify_decision):
            raise TypeError("authenticated decision verifier required")
        self.verify_decision=verify_decision
        self._lock=threading.Lock()
        self._ready={}
        self._issued={}

    def accept(self,scope,decision,*,command_digest):
        if (not isinstance(command_digest,str) or not re.fullmatch(r"[0-9a-f]{64}",command_digest)
                or decision is None or isinstance(decision,bool) or scope["expires_at"]<=time.time()
                or self.verify_decision(copy.deepcopy(scope),command_digest,decision) is not True):
            raise PermissionError("authenticated exact decision required")
        sha=fingerprint(scope)
        key=(sha,command_digest)
        with self._lock:
            if key in self._ready or sha in self._issued.values():
                raise Blocked("consent already pending")
            if len(self._ready)+len(self._issued)>=128:
                raise Blocked("consent capacity")
            self._ready[key]=object()

    def take(self,scope,command_digest):
        sha=fingerprint(scope)
        with self._lock:
            proof=self._ready.pop((sha,command_digest),None)
            if proof is None or scope["expires_at"]<=time.time():
                raise PermissionError("exact consent absent")
            self._issued[proof]=sha
            return proof

    def confirm(self,scope,proof):
        with self._lock:
            if proof not in self._issued:
                return False
            sha=self._issued.pop(proof)
        return sha==fingerprint(scope) and scope["expires_at"]>time.time()
