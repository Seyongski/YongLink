"""Explicit desktop queue IPC. Local trusted UI is the approval boundary.
No plaintext request persistence, automatic dispatch, or automatic crash replay.
"""
import os
import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import threading

from .execution_queue import ExecutionQueue, ident, digest, request_digest, run_one, logical_stage
from .execution_manager import ExecutionManager
from .process_guard import worker_lease
from .usage_manager import UsageManager, default_db, now
from .t017_reference import read_reference

ACTIONS = {
    "queue_preview", "queue_enqueue", "queue_list", "queue_cancel",
    "queue_dispatch", "queue_recover", "queue_retry",
}


def public(row):
    # The lease is internal to the worker. No raw prompt/account secret in queue.
    return {k:v for k,v in row.items() if k != "lease"}


def checked_request(req,*,runtime=False):
    r = req["request"]
    sha = request_digest(r,runtime=runtime)
    p = Path(r["workspace"])
    if not p.is_absolute() or not p.is_dir():
        raise ValueError("approved workspace unavailable")
    if os.path.normcase(str(p.resolve(strict=True))) != os.path.normcase(str(p)):
        raise PermissionError("workspace must be canonical")
    return r, sha


def approved_request(req):
    r, sha = checked_request(req)
    if req.get("approved") is not True or req.get("request_sha256") != sha:
        raise PermissionError("exact request approval required")
    return r, sha


def read_execution(path, execution_id):
    # Recovery must not initialize or migrate the production usage database.
    if not execution_id or not path.is_file():
        return None
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro", uri=True, timeout=1)) as c:
        c.row_factory = sqlite3.Row
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_jobs'").fetchone():
            return None
        c.execute("BEGIN")
        r = c.execute("SELECT * FROM execution_jobs WHERE id=?", (execution_id,)).fetchone()
        if r is None:
            return None
        r = dict(r)
        if r["usage_id"]:
            task = c.execute("SELECT status,provider,account,model FROM tasks WHERE id=?", (r["usage_id"],)).fetchone()
            if task is None or any(task[k]!=r[k] for k in ("status","provider","account","model")):
                raise RuntimeError("accounting not reconciled")
        return r


def known_terminal(r):
    # Allow only outcomes whose execution path recorded a known cleanup/accounting
    # boundary. Unknown exception types fail closed (not just a timestamp/lease).
    return (r is not None and r["status"] in ("completed","failed","cancelled")
            and r["error"] in (None,"provider_failed_or_timeout","quota_preflight_unavailable","PreflightFailure")
            and (r["status"] != "completed" or bool(r["usage_id"])))


def recover(queue, job, usage_path):
    # Same lock order as run_one -> ExecutionManager.run.
    with worker_lease(queue.path), worker_lease(usage_path):
        row = queue.get(job)
        try:queue.runtime_get(job)
        except PermissionError:pass
        else:raise PermissionError("scoped collaboration recovery required")
        if row["state"] not in ("running","cancel_requested","interrupted"):
            raise RuntimeError("no interrupted active claim")
        if row["stage"] == "claimed":
            # No dispatch checkpoint committed, and neither worker holds the lease.
            return queue.finish(job,row["lease"],"interrupted")
        # A stale lease alone cannot prove child-process absence. Only a confirmed
        # terminal execution result is eligible for reconciliation, not a running row.
        result = read_execution(usage_path,row["execution_id"])
        if not known_terminal(result):
            raise RuntimeError("manual process/accounting reconciliation required")
        if row["state"] == "interrupted":
            return queue.reconcile_interrupted(job,row["execution_id"],result["status"],result["usage_id"])
        if row["stage"] == "dispatching":
            queue.checkpoint(job,row["lease"],"provider_returned")
        return queue.finish(job,row["lease"],result["status"],usage_id=result["usage_id"])


def retry(queue, job, sha, usage_path):
    def verify(row,events):
        # Called inside the queue worker lease and transaction; lock order is fixed.
        with worker_lease(usage_path):
            stages = {e["stage"] for e in events}
            # A cancelled queued retry has no new execution ID; the previous
            # dispatched attempt was already verified before it was requeued.
            if row["state"] == "cancelled" and row["execution_id"] is None:
                return
            if "dispatching" in stages:
                result = read_execution(usage_path,row["execution_id"])
                if not known_terminal(result):
                    raise RuntimeError("ambiguous execution; retry blocked")
                if result["status"] == "completed":
                    raise RuntimeError("execution already completed; reconcile without replay")
    return queue.retry(job,sha,approved=True,confirmed_no_worker=True,verify=verify)


def handle_queue(req, send, *, usage=None, manager=None, cancel=None, queue=None, resolve_reference=read_reference):
    action = req["action"]
    if action not in ACTIONS:
        raise ValueError("unknown queue action")
    if action == "queue_preview":
        _,sha = checked_request(req)
        send("queue_preview",sha256=sha)
        return
    usage_path = Path(usage.path if usage is not None else default_db())
    if queue is None:
        root = usage_path.parent / "execution-queue"
        root.mkdir(parents=True,exist_ok=True)
        queue = ExecutionQueue(root / "execution-queue.sqlite3")
    if action == "queue_list":
        # Legacy UI must never offer manual mutations for collaboration attempts.
        send("queue_list",items=[public(r) for r in queue.list_jobs(legacy_only=True)])
        return
    job = ident(req["job_id"])
    try:queue.runtime_get(job)
    except (PermissionError,KeyError):pass
    else:raise PermissionError("collaboration attempt requires trusted runtime API")
    if action == "queue_cancel":
        send("queue_job",job=public(queue.cancel(job)))
        return
    if action == "queue_recover":
        if req.get("approved") is not True:
            raise PermissionError("explicit reconciliation approval required")
        send("queue_job",job=public(recover(queue,job,usage_path)))
        return
    r,sha = approved_request(req)
    ref = ident(req["request_ref"])
    if ref != job:
        raise PermissionError("request reference must equal stable queue job id")
    resolve_reference(usage_path.parent / "conversations" / "t017-queue",ref,sha,r)
    if action == "queue_enqueue":
        # Repeating the same registration after lost IPC acknowledgement is safe.
        try:
            row = queue.get(job)
        except KeyError:
            try:
                row = queue.enqueue(ref,sha,approved=True,job_id=job)
            except sqlite3.IntegrityError:
                row = queue.get(job)
        if row["request_ref"] != ref or row["request_sha256"] != sha:
            raise PermissionError("queue identity already bound")
    else:
        existing = queue.get(job)
        if existing["request_ref"] != ref or existing["request_sha256"] != sha:
            raise PermissionError("stored request changed")
        if action == "queue_retry":
            row = retry(queue,job,sha,usage_path)
        else:
            def before_claim():
                resolve_reference(usage_path.parent / "conversations" / "t017-queue",ref,sha,r)
                # Do not start a new queued provider while a prior attempt has
                # an unresolved cleanup/accounting boundary.
                for old in queue.unresolved():
                    if not known_terminal(read_execution(usage_path,old["execution_id"])):
                        raise RuntimeError("unresolved previous dispatch")
            manager = manager or ExecutionManager(usage or UsageManager())
            row = run_one(queue,job,r,manager,approved=True,cancel=cancel,
                          emit=lambda e:send("execution",event=e),
                          on_result=lambda result:send("report",job=result),
                          before_claim=before_claim)
    send("queue_job",job=public(row))


# T023 trusted adapter API. Deliberately not registered as a public IPC action.
# The orchestrator owns authorization, reference provisioning, reservation and graph CAS.
def enqueue_runtime(queue,usage_path,job_id,request,scope,*,request_id,authorize,resolve_reference=read_reference,priority=0,predecessor=None,expected_revision=None):
    request,sha=checked_request({"request":dict(request)},runtime=True)
    root=Path(usage_path).parent / "conversations" / "t017-queue"
    ident(job_id)
    resolve_reference(root,job_id,sha,request)
    def verify(operation,evidence):
        if "stage_generation" in scope and predecessor is not None:
            # Exact local receipt from the preceding terminal attempt, plus
            # independent host authorization of generation and fresh approval.
            # The prior attempt belongs to a different grant. Read its local
            # receipt internally only within the exact logical task scope;
            # current Host authorization still must approve the new enqueue.
            def same_predecessor(op,row):
                return (op=="receipt" and row["queue_job_id"]==predecessor
                    and all(row[k]==evidence[k] for k in ("project_id","graph_id","task_id"))
                    and logical_stage(row["stage"])==logical_stage(evidence["stage"]))
            prior=runtime_receipt(queue,predecessor,usage_path,authorize=same_predecessor)
            if prior["receipt_id"]!=scope.get("predecessor_receipt") or prior["revision"]!=expected_revision:
                raise PermissionError("predecessor receipt changed")
        return authorize(operation,dict(evidence,provider=request["provider"],account=request["account"],model=request["model"],workspace=request["workspace"]))
    return queue.runtime_enqueue(job_id,job_id,sha,scope,request_id=request_id,authorize=verify,priority=priority,predecessor=predecessor,expected_revision=expected_revision)


def dispatch_runtime(queue,job_id,request,manager,*,request_id,expected_revision,reservation_id,execution_id,authorize,start_reserved=None,resolve_reference=read_reference,cancel=None,emit=None,on_result=None):
    if not isinstance(manager,ExecutionManager):raise TypeError("trusted execution manager required")
    request,sha=checked_request({"request":dict(request)},runtime=True)
    for value in (job_id,request_id,reservation_id,execution_id):ident(value)
    root=Path(manager.usage.path).parent / "conversations" / "t017-queue"
    replay=queue.runtime_dispatch_replay(job_id,request_id,expected_revision,reservation_id,execution_id)
    if replay is not None:
        if replay["request_sha256"]!=sha or authorize("dispatch_replay",replay) is not True:raise PermissionError("dispatch replay scope")
        return replay
    if not callable(start_reserved):raise PermissionError("trusted scheduler start required")
    cancel=cancel if cancel is not None else threading.Event()
    def before_claim():
        row=queue.runtime_get(job_id)
        if row["revision"]!=expected_revision or row["request_sha256"]!=sha or row["state"]!="queued":raise RuntimeError("stale attempt")
        if row.get("stage_generation") is not None:
            if manager.executor_registry is None:raise PermissionError("activation executor not configured")
            if request["model"] is None:raise PermissionError("exact activation model required")
            if row["stage"] not in ("plan","implement","review","repair"):
                raise PermissionError("local stage must not enter AI adapter")
        elif request["provider"]=="chatgpt":
            raise PermissionError("ChatGPT requires generation and trusted executor")
        # Never pass raw request text into public state; trusted callback receives
        # only the binding, exact request hash and provider/account/model/workspace.
        evidence=dict(row, reservation_id=reservation_id,execution_id=execution_id,
                      provider=request["provider"],account=request["account"],model=request["model"],workspace=request["workspace"])
        if authorize("dispatch",evidence) is not True:raise PermissionError("approved plan and current reservation required")
        resolve_reference(root,job_id,sha,request)
        for old in queue.unresolved():
            if not known_terminal(read_execution(Path(manager.usage.path),old["execution_id"])):raise RuntimeError("unresolved previous dispatch")
    def after_claim(row):
        evidence=dict(row,provider=request["provider"],account=request["account"],model=request["model"],workspace=request["workspace"])
        if authorize("start",evidence) is not True:raise PermissionError("current launch authorization required")
        reply=start_reserved(evidence)
        # Exact RuntimeLedger.start reply. A replay is evidence, never a launch permit.
        if not isinstance(reply,dict) or reply.get("result")!=execution_id or reply.get("replayed") is not False or type(reply.get("revision")) is not int:
            raise RuntimeError("scheduler start missing, changed or replayed")
    def before_provider():
        row=queue.runtime_get(job_id)
        if row["state"] not in ("running","cancel_requested") or row["execution_id"]!=execution_id or row["reservation_id"]!=reservation_id or row["queue_stage"]!="dispatching":return False
        evidence=dict(row,provider=request["provider"],account=request["account"],model=request["model"],workspace=request["workspace"])
        if row["state"]=="cancel_requested":
            # run_one's watcher signals the same cancellation event, but do not
            # wait on the next poll to deny a revoked/stop-requested launch.
            cancel.set()
            return True # ExecutionManager observes the cancellation before invoking its runner.
        return authorize("launch",evidence) is True
    run_one(queue,job_id,request,manager,approved=True,cancel=cancel,emit=emit,on_result=on_result,
            before_claim=before_claim,after_claim=after_claim,before_provider=before_provider,runtime=(expected_revision,reservation_id,request_id,execution_id))
    return queue.runtime_get(job_id)


def _reconcile_completed_finalization(row,path,verify_finalization):
    """Repair a historical split commit, only with independent Host proof.

    No provider call, no replay, no failed/cancelled error inference. Both
    worker leases must already be held and Host owns the global recovery gate.
    """
    if not callable(verify_finalization) or not path.is_file():return False
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=1)) as c:
        c.row_factory=sqlite3.Row
        c.execute("BEGIN")
        if not c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='execution_jobs'").fetchone():return False
        r=c.execute("SELECT * FROM execution_jobs WHERE id=?",(row["execution_id"],)).fetchone()
        if r is None or r["status"]!="finalizing" or not r["usage_id"]:return False
        task=c.execute("SELECT * FROM tasks WHERE id=?",(r["usage_id"],)).fetchone()
        if task is None or task["status"]!="completed" or not task["ended_at"] or not task["usage"] or not task["report"]:return False
        if task["origin"]!="collaboration" or any(task[k]!=row[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","reservation_id","execution_id","queue_job_id")):
            return False
        if any(task[k]!=r[k] for k in ("provider","account","model")):return False
        execution=dict(r)
        usage=UsageManager._task_report(task)
    # No transaction across peer verification. A trusted callback checks
    # process absence and accounting, not UI confirmation or timestamp.
    if verify_finalization(dict(queue=row,execution=execution,usage=usage)) is not True:return False
    with closing(sqlite3.connect(path,timeout=5)) as c,c:
        c.execute("BEGIN IMMEDIATE")
        cur=c.execute("""UPDATE execution_jobs SET status='completed',error=NULL,updated_at=?
             WHERE id=? AND usage_id=? AND status='finalizing' AND updated_at=?
             AND EXISTS(SELECT 1 FROM tasks t WHERE t.id=? AND t.status='completed' AND t.ended_at=?)""",
             (now(),execution["id"],execution["usage_id"],execution["updated_at"],usage["id"],usage["ended_at"]))
        if cur.rowcount!=1:raise RuntimeError("finalization recovery CAS changed")
    return True

def recover_runtime(queue,job_id,usage_path,*,request_id,expected_revision,authorize,verify_finalization=None):
    usage_path=Path(usage_path)
    with worker_lease(queue.path),worker_lease(usage_path):
        row=queue.runtime_get(job_id)
        if callable(verify_finalization) and row["revision"]==expected_revision and row["state"] in ("running","cancel_requested","interrupted"):
            if authorize("recover",dict(row,expected_revision=expected_revision)) is not True:
                raise PermissionError("trusted recovery required")
            _reconcile_completed_finalization(row,usage_path,verify_finalization)
        result=read_execution(usage_path,row["execution_id"])
        if result is None and row["execution_id"] is not None and row["queue_stage"] in ("claimed","terminal"):
            return queue.runtime_reconcile(job_id,dict(execution_id=row["execution_id"],usage_id=None,status="cancelled",kind="not_dispatched"),request_id=request_id,expected_revision=expected_revision,authorize=authorize)
        if not known_terminal(result) or not result["usage_id"]:raise RuntimeError("no verified process/accounting receipt; quarantine retained")
        with closing(sqlite3.connect(usage_path.resolve().as_uri()+"?mode=ro",uri=True)) as c:
            c.row_factory=sqlite3.Row
            usage=c.execute("SELECT * FROM tasks WHERE id=?",(result["usage_id"],)).fetchone()
            if usage is None or any(usage[k]!=row[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","reservation_id","execution_id")) or usage["queue_job_id"]!=job_id or usage["origin"]!="collaboration":raise RuntimeError("receipt scope mismatch")
            if any(usage[k]!=result[k] for k in ("provider","account","model","status")):
                raise RuntimeError("terminal usage scope mismatch")
        return queue.runtime_reconcile(job_id,dict(execution_id=result["id"],usage_id=result["usage_id"],status=result["status"]),request_id=request_id,expected_revision=expected_revision,authorize=authorize)


def runtime_receipt(queue,job_id,usage_path,*,authorize):
    """Read-only exact terminal receipt for scheduler/graph; never invent tokens.
    Not-dispatched is supported only for a cancelled attempt with no checkpoint.
    A receipt is local trusted evidence, not an OS isolation or provider identity attestation.
    """
    row=queue.runtime_get(job_id)
    if authorize("receipt",row) is not True:raise PermissionError("receipt scope")
    if row["state"] not in ("completed","failed","cancelled"):raise RuntimeError("attempt not reconciled")
    receipt={k:row[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","queue_job_id","execution_id","usage_id","reservation_id","request_sha256","approval_digest")}
    if row.get("stage_generation") is not None:
        receipt.update(stage_generation=row["stage_generation"],predecessor_receipt=row["predecessor_receipt"])
    receipt.update(status=row["state"],terminal_state=row["state"],revision=row["revision"],kind="execution",usage=None,accounting="unknown")
    path=Path(usage_path)
    if row["usage_id"] is None:
        with closing(sqlite3.connect(queue.path.resolve().as_uri()+"?mode=ro",uri=True)) as c:
            dispatched=c.execute("SELECT 1 FROM queue_events WHERE job_id=? AND stage='dispatching'",(job_id,)).fetchone()
        if row["state"]!="cancelled" or dispatched or read_execution(path,row["execution_id"]) is not None:raise RuntimeError("missing terminal receipt")
        receipt.update(kind="not_dispatched",accounting="not_dispatched")
    else:
        result=read_execution(path,row["execution_id"])
        if not known_terminal(result) or result["usage_id"]!=row["usage_id"] or result["status"]!=row["state"]:raise RuntimeError("terminal evidence mismatch")
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as c:
            c.row_factory=sqlite3.Row
            record=c.execute("SELECT * FROM tasks WHERE id=?",(row["usage_id"],)).fetchone()
            if record is None:raise RuntimeError("missing usage")
            record=UsageManager._task_report(record)
        if record.get("origin")!="collaboration" or any(record.get(k)!=receipt[k] for k in ("project_id","graph_id","task_id","stage","attempt_id","queue_job_id","execution_id","reservation_id")) or record["status"]!=row["state"]:raise RuntimeError("usage receipt identity mismatch")
        if any(record[k]!=result[k] for k in ("provider","account","model")):raise RuntimeError("usage provider scope mismatch")
        receipt.update(provider=record["provider"],account=record["account"],model=record["model"],usage=record["usage"],error=result["error"])
        adapter_evidence=(record.get("report") or {}).get("adapter_evidence")
        if adapter_evidence is not None:
            if (adapter_evidence["stage_generation"]!=row.get("stage_generation") or
                adapter_evidence["request_sha256"]!=row["request_sha256"] or
                adapter_evidence["approval_sha256"]!=row["approval_digest"]):
                raise RuntimeError("adapter evidence scope mismatch")
            if adapter_evidence["registry_called"] and adapter_evidence["terminal_verified"] is not True:
                raise RuntimeError("adapter terminal evidence uncertain")
            receipt["adapter_evidence"]=adapter_evidence
        tokens=(record["usage"] or {}).get("tokens",{})
        receipt["accounting"]="official_fields_present" if (record["usage"] or {}).get("source") in ("official_codex_events","official_headless_json","official_siwc_responses") and any(v is not None for v in tokens.values()) else "unknown"
    # Local verified terminal/no-dispatch boundary; R03 still independently
    # checks exact evidence and provenance. Fixture receipts are not live proof.
    receipt["process_absent"]=True
    receipt["receipt_id"]=hashlib.sha256(json.dumps(receipt,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()
    return receipt
