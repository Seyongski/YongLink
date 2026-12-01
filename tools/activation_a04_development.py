"""Activation A04: trusted local effects for the existing RuntimeGraph.

Host owns authorization, global lease, material resolution and actual containment.
No provider invocation or shell/MCP tool invocation here. Pending effects are
never automatically replayed. The private DB must not be exposed to guests.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3
import stat
import uuid

from . import t019_candidates as candidates, candidate_validation, activation_a04_isolation as isolation
from .worktree_review import git
from .t019_development import RuntimeGraph, digest, runtime_id, hexid, _graph_dpapi

STAGE_MAP = {
    "planner": ("ai", "plan"), "implement": ("ai", "implement"),
    "review": ("ai", "review"), "stage": ("local", "stage"),
    "test": ("local", "unit_test"), "integrate": ("local", "integrate"),
    "integration_review": ("local", "merge_review"),
    "integration_test": ("local", "integration_test"),
    "merge": ("human", "merge"),
}
IDENTITY = ("project_id", "graph_id", "task_id", "stage", "attempt_id",
            "request_digest", "base_sha")


def stage_route(stage, generation=0):
    if type(generation) is not int or not 0 <= generation <= 3:
        raise ValueError("stage generation")
    kind, canonical = STAGE_MAP[stage]
    return kind, "repair" if stage == "implement" and generation else canonical


def next_ready(graph):
    """No dispatch, no merge auto-enqueue. Host begins with graph CAS."""
    state = graph.status()
    return [(task, stage, stage_route(stage, state["repairs"].get(task, 0)))
            for task, stage in graph._ready(state) if stage != "merge"]


def ai_predecessor_binding(intent):
    """Translate graph generation, never invent a predecessor or hash a link."""
    generation = intent["repair"]
    kind, stage = stage_route(intent["stage"], generation)
    if kind != "ai":
        raise PermissionError("non-AI stage cannot be queued")
    prior = intent.get("predecessor")
    if prior is None:
        if generation and stage != "review":
            raise PermissionError("missing implementation predecessor")
        return {"stage":stage,"stage_generation":generation,"predecessor_receipt":None,
                "predecessor":None}
    if (prior["stage"] != intent["stage"] or prior["task_id"] != intent["task_id"]
            or prior["graph_id"] != intent["graph_id"] or prior["project_id"] != intent["project_id"]):
        raise PermissionError("predecessor graph scope mismatch")
    return {"stage":stage,"stage_generation":generation,
            "predecessor_receipt":hexid(prior["receipt_id"]),
            "predecessor":runtime_id(prior["queue_job_id"])}


def text_complete(graph):
    state = graph.status()
    return (state["scope"]["profile"] == "text" and state["approved"] is not None
            and state["active"] is None and not state.get("uncertain")
            and all(row["review"]["state"] == "passed" for row in state["rows"].values()))


def create_from_planner(store, trust, **kwargs):
    """Only verified host Planner intent/receipt and approved material refs."""
    return RuntimeGraph.create(store, trust, **kwargs)


def parse_review(text, candidate_id, diff_sha):
    """Strict Validator output; verdict is opinion, never local test evidence."""
    runtime_id(candidate_id)
    hexid(diff_sha)
    if type(text) is not str or len(text) > 8192:
        raise ValueError("review bound")
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate review field")
            result[key] = value
        return result
    obj = json.loads(text, object_pairs_hook=unique)
    if (type(obj) is not dict or set(obj) != {"candidate_id", "diff_sha", "passed", "findings"}
            or obj["candidate_id"] != candidate_id or obj["diff_sha"] != diff_sha
            or type(obj["passed"]) is not bool or type(obj["findings"]) is not list
            or len(obj["findings"]) > 20 or any(type(x) is not str or len(x) > 512
                                               for x in obj["findings"])):
        raise ValueError("review schema or identity")
    return obj["passed"]


def parse_text_review(text, output_sha256):
    hexid(output_sha256)
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("duplicate text review field")
            obj[key] = value
        return obj
    if type(text) is not str or not 0 < len(text) <= 8192:
        raise ValueError("text review bound")
    obj = json.loads(text, object_pairs_hook=unique)
    if (type(obj) is not dict or set(obj) != {"output_sha256", "passed", "findings"}
            or obj["output_sha256"] != output_sha256 or type(obj["passed"]) is not bool
            or type(obj["findings"]) is not list or len(obj["findings"]) > 20
            or any(type(v) is not str or len(v) > 512 for v in obj["findings"])):
        raise ValueError("text review schema/identity")
    return obj["passed"]


class EvidenceStore:
    """Private DPAPI store; distinct from graph, no DB transaction across effect."""
    def __init__(self, path):
        self.path = Path(path).resolve()
        self.uri = self.path.as_uri()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS a04_effects ("
                       "id TEXT PRIMARY KEY, intent TEXT NOT NULL, body BLOB)")
    def _db(self, write=False):
        return sqlite3.connect(self.uri + ("?mode=rw" if write else "?mode=ro"), uri=True)
    def begin(self, intent):
        key = runtime_id(intent["attempt_id"])
        with closing(self._db(True)) as db, db:
            # Existing pending intent is ambiguous even if effect never started.
            db.execute("INSERT INTO a04_effects VALUES (?,?,NULL)", (key, digest(intent)))
    def state(self, attempt_id):
        with closing(self._db()) as db:
            row = db.execute("SELECT body IS NOT NULL FROM a04_effects WHERE id=?",
                             (runtime_id(attempt_id),)).fetchone()
        return "absent" if row is None else "committed" if row[0] else "uncertain"

    def finish(self, intent, record):
        if (record.get("intent_digest") != digest(intent) or
                record.get("receipt", {}).get("attempt_id") != intent["attempt_id"]):
            raise PermissionError("effect record identity")
        if "evidence" in record["receipt"] and record["receipt"]["evidence"] != digest(record["material"]):
            raise PermissionError("effect evidence digest")
        raw = json.dumps(record, sort_keys=True, allow_nan=False).encode()
        if len(raw) > 1024 * 1024:
            raise ValueError("effect record bound")
        body = _graph_dpapi(raw, True)
        with closing(self._db(True)) as db, db:
            cur = db.execute("UPDATE a04_effects SET body=? WHERE id=? AND intent=? AND body IS NULL",
                             (body, intent["attempt_id"], digest(intent)))
            if cur.rowcount != 1:
                raise PermissionError("effect CAS")
    def read(self, attempt_id):
        with closing(self._db()) as db:
            row = db.execute("SELECT intent,body FROM a04_effects WHERE id=?",
                             (runtime_id(attempt_id),)).fetchone()
        if row is None or row[1] is None:
            return None
        obj = json.loads(_graph_dpapi(row[1], False))
        if obj["intent_digest"] != row[0] or obj["receipt"]["attempt_id"] != attempt_id:
            raise PermissionError("effect record identity")
        if "evidence" in obj["receipt"] and obj["receipt"]["evidence"] != digest(obj["material"]):
            raise PermissionError("effect evidence digest")
        return obj


class LocalDevelopment:
    """Host-only port. See A04 handoff for the mandatory host protocol.

    host.authorize_local(intent) must validate current grant, global lease,
    trusted repo, no concurrent repo mutation, private roots and exact profile.
    host.resolve_repo(ref) and roots are trusted host configuration, not AI.
    host.run_isolated(intent, prepared) must supervise actual OS containment,
    resource limits, exit and process absence; host.verify_isolation independently
    verifies it. No default implementation or executable-presence bypass.
    """
    def __init__(self, graph, evidence, host, candidate_root, validation_root):
        self.graph, self.evidence, self.host = graph, evidence, host
        self.candidate_root = Path(candidate_root).resolve(strict=True)
        self.validation_root = Path(validation_root).resolve(strict=True)
        if (self.candidate_root == self.validation_root or self.candidate_root in self.validation_root.parents
                or self.validation_root in self.candidate_root.parents):
            raise PermissionError("candidate and validation roots must be separate")

    def _authorize(self, intent):
        if self.graph.pending_intent() != intent or self.host.authorize_local(intent) is not True:
            raise PermissionError("current local intent/grant required")

    def _args(self, intent):
        if intent["profile"] == "text":
            raise PermissionError("text-only graph has no local repository effects")
        repo = Path(self.host.resolve_repo(intent["repo_ref"])).resolve(strict=True)
        # System Git installs often register inactive LFS/textconv drivers.
        # Reject repo-defined drivers and any active tracked-file driver
        # (including inherited attributes), before Git status or checkout.
        keys = git(repo, "config", "--local", "--name-only", "--list").lower().splitlines()
        if any(k.startswith(b"filter.") or (k.startswith(b"diff.") and k.endswith((b".command", b".textconv"))) for k in keys):
            raise PermissionError("external repository Git driver disabled")
        tracked = git(repo, "ls-tree", "-r", "-z", "--name-only", intent["base_sha"])
        for opts in ((), ("--cached",)):
            attrs = git(repo, "check-attr", *opts, "-z", "--stdin", "filter", "diff", input_bytes=tracked).split(b"\x00")
            if len(attrs[:-1]) % 3:
                raise PermissionError("invalid Git attribute response")
            for _, attr, value in zip(attrs[0::3], attrs[1::3], attrs[2::3]):
                safe = (b"unspecified", b"unset") if attr == b"filter" else (b"unspecified", b"unset", b"set")
                if value not in safe:
                    raise PermissionError("active Git filter or diff driver disabled")
        for root in (self.candidate_root, self.validation_root):
            if repo == root or repo in root.parents or root in repo.parents:
                raise PermissionError("private roots must be separate from repo")
        return (repo, intent["branch"], intent["base_sha"], intent["paths"])

    def _candidate(self, row):
        ref = row["stage"] if "stage" in row else row["integrate"]
        record = self.evidence.read(ref["attempt_id"])
        if (not record or record["receipt"]["receipt_id"] != ref["receipt_id"]
                or record["receipt"]["candidate_id"] != ref["candidate_id"]
                or record["receipt"]["diff_sha"] != ref["diff_sha"]):
            raise PermissionError("candidate evidence missing or changed")
        path = Path(record["material"]["candidate"]).resolve(strict=True)
        if self.candidate_root not in path.parents:
            raise PermissionError("candidate root escape")
        return ref, path

    def proposal(self, intent, text, settled_receipt):
        """Generate typed diff from verified Worker output; host stores patch privately.
        Host must independently bind output to actual settled execution receipt.
        """
        self._authorize(intent)
        if intent["stage"] != "implement" or self.host.verify_ai_output(intent, text, settled_receipt) is not True:
            raise ValueError("worker stage required")
        return candidates.propose(*self._args(intent), candidates.parse_edits(text))

    def text_result(self, intent, text, settled_receipt):
        """Host-only verified text material. No repository, command, or MCP access."""
        self._authorize(intent)
        if (intent["profile"] != "text" or intent["paths"] or intent["repo_ref"] is not None
                or intent["stage"] not in ("implement", "review")
                or type(text) is not str or not 0 < len(text) <= 16000
                or self.host.verify_ai_output(intent, text, settled_receipt) is not True):
            raise PermissionError("verified scoped text output required")
        sha = hashlib.sha256(text.encode()).hexdigest()
        if intent["stage"] == "implement":
            return {"output_sha256": sha}
        expected = intent["records"]["implement"]["output_sha256"]
        # Reuse strict reviewer schema with a dedicated text parser below.
        verdict = parse_text_review(text, expected)
        return {"output_sha256": sha, "reviewed_output_sha256": expected, "passed": verdict}

    def validator(self, intent, text, settled_receipt):
        self._authorize(intent)
        if intent["stage"] != "review" or self.host.verify_ai_output(intent, text, settled_receipt) is not True:
            raise PermissionError("verified Validator output required")
        ref, path = self._candidate(intent["records"])
        candidates.verify(*self._args(intent), path, ref["diff_sha"])
        return parse_review(text, ref["candidate_id"], ref["diff_sha"])

    def _safe_report(self, report):
        path = Path(report)
        resolved = path.resolve(strict=True)
        if self.validation_root not in resolved.parents or not resolved.is_file() or resolved.stat().st_nlink != 1:
            raise PermissionError("report outside validation root")
        for part in (path, *path.parents):
            if part == self.validation_root:
                break
            info = part.lstat()
            if part.is_symlink() or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise PermissionError("report reparse point")
        return resolved

    def recover(self, intent):
        record = self.evidence.read(intent["attempt_id"])
        if record and record["intent_digest"] == digest(intent):
            return record["receipt"]
        return None

    def verify_receipt(self, intent, receipt):
        return self.recover(intent) == receipt and receipt is not None

    def run(self, intent):
        self._authorize(intent)
        stage = intent["stage"]
        if stage_route(stage, intent["repair"])[0] == "ai":
            raise PermissionError("AI stage must use host execution path")
        old = self.recover(intent)
        if old is not None:
            return old
        args = self._args(intent)
        row = intent["records"]
        aggregate = intent["task_id"] == "__integration__"
        if stage in ("test", "integration_test", "merge"):
            capability = self.host.containment_capability(intent)
            isolation.require_capability(intent, capability)
            if self.host.verify_capability(intent, capability) is not True:
                raise PermissionError("actual containment unavailable")
        self.evidence.begin(intent)
        self._authorize(intent)
        material, fields = {}, {}
        passed = True
        if stage == "stage":
            expected = row["implement"]["proposal"]
            patch = self.host.resolve_patch(intent, expected)
            result = candidates.stage(*args, patch, expected_patch=expected,
                                      candidate_root=self.candidate_root)
            fields = dict(proposal=expected, candidate_id=uuid.uuid4().hex,
                          diff_sha=result["sha256"])
            material = {"candidate": result["candidate"]}
        elif stage == "integrate":
            children = []
            scope = self.graph.status()["scope"]["tasks"]
            for task, child in intent["dependencies"].items():
                ref, path = self._candidate(child)
                for name in ("review", "test"):
                    ev = child[name]
                    if (ev["state"] != "passed" or ev["candidate_id"] != ref["candidate_id"]
                            or ev["diff_sha"] != ref["diff_sha"]):
                        raise PermissionError("child evidence mismatch")
                test_record = self.evidence.read(child["test"]["attempt_id"])
                if (not test_record or test_record["receipt"]["receipt_id"] != child["test"]["receipt_id"]
                        or not test_record["receipt"]["passed"]):
                    raise PermissionError("independent child test missing")
                children.append((path, ref["diff_sha"], scope[task]["paths"]))
            result = candidates.integrate_candidates(*args, children, candidate_root=self.candidate_root)
            fields = dict(candidate_id=uuid.uuid4().hex, diff_sha=result["sha256"])
            material = {"candidate": result["candidate"]}
        else:
            ref, path = self._candidate(row)
            fields = {k: ref[k] for k in ("candidate_id", "diff_sha")}
            candidates.verify(*args, path, ref["diff_sha"], aggregate=aggregate)
            if stage in ("test", "integration_test"):
                # An independently verified capability, not sandbox_available().
                if self.host.verify_capability(intent, capability) is not True:
                    raise PermissionError("actual containment unavailable")
                prepared = candidates.prepare_validation(*args, path, ref["diff_sha"],
                    python_runtime=self.host.python_runtime, dotnet_runtime=self.host.dotnet_runtime,
                    profile=intent["profile"], root=self.validation_root,
                    containment_verified=True, aggregate=aggregate)
                # Full snapshot (not just changed paths) must be separately
                # approved as free of credentials and private user material.
                if self.host.verify_snapshot(intent, prepared, capability) is not True:
                    raise PermissionError("snapshot material not approved")
                self._authorize(intent)
                result = self.host.run_isolated(intent, prepared)
                if self.host.verify_isolation(intent, prepared, result) is not True:
                    raise PermissionError("independent isolation evidence unavailable")
                passed = isolation.verify_terminal_shape(intent, prepared, capability, result)
                material = {"isolation": result}
                if passed:
                    report = candidate_validation.review(args[0], path, args[2], self._safe_report(prepared["report"]))
                    if report["profile"] != intent["profile"] or report["report_sha256"] != result["report_sha256"]:
                        raise PermissionError("test profile mismatch")
                    material.update(report=prepared["report"], report_sha256=report["report_sha256"])
            elif stage == "integration_review":
                # Existing RuntimeGraph integration_review is local. Human review
                # must be independent; never create artificial AI usage.
                review = self.host.review_integration(intent, str(path))
                if self.host.verify_integration_review(intent, review) is not True:
                    raise PermissionError("independent integration review required")
                if type(review.get("passed")) is not bool:
                    raise ValueError("review verdict")
                passed, material = review["passed"], {"review": review}
            elif stage == "merge":
                test = row["integration_test"]
                saved = self.evidence.read(test["attempt_id"])
                if (not saved or saved["receipt"]["receipt_id"] != test["receipt_id"]
                        or not saved["receipt"]["passed"]
                        or any(saved["receipt"][k] != fields[k] for k in fields)):
                    raise PermissionError("exact integration test evidence required")
                m = saved["material"]
                if (m.get("isolation", {}).get("report_sha256") != m.get("report_sha256")
                        or m.get("isolation", {}).get("capability_sha256") != digest(capability)):
                    raise PermissionError("integration containment evidence changed")
                approval = self.host.verify_final_merge(intent, fields, saved)
                if approval is not True:
                    raise PermissionError("distinct exact human merge approval required")
                self._authorize(intent)
                result = candidates.merge_approved(*args, path, ref["diff_sha"],
                    report=self._safe_report(m["report"]), expected_report=m["report_sha256"], profile=intent["profile"],
                    human_reviewed=True, containment_verified=True, aggregate=True)
                material = {"commit": result["commit"]}
            else:
                raise ValueError("unknown local stage")
        receipt = {k: intent[k] for k in IDENTITY}
        receipt.update(kind="local", passed=passed, receipt_id=uuid.uuid4().hex,
                       evidence=digest(material), **fields)
        self.evidence.finish(intent, dict(intent_digest=digest(intent), receipt=receipt, material=material))
        return receipt


def scoped_mcp_preview(broker, intent, server, tool, args, root, *, job_id, authorize):
    """Read-only existing broker preview. No grant or terminal execution.

    Caller must resolve root from trusted intent/job and invoke via existing
    broker's exact one-use approval. Writes go through typed patch staging.
    Terminal execution is exclusively the fixed isolated test profile.
    """
    if intent.get("profile") == "text" or authorize(intent, job_id, root) is not True:
        raise PermissionError("MCP job binding denied")
    preview = broker.preview(job_id, server, tool, args, root)
    if preview.get("effect") != "read_file" or preview.get("args", {}).get("path") not in intent["paths"]:
        raise PermissionError("MCP path/effect outside task scope")
    return preview
