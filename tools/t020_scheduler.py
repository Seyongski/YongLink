"""Durable T020 planner. Trusted host inputs only; no execution or quota probes.

One explicit ledger per approved scheduling campaign. Existing execution runtime
is serial. A parallel-capability registry is a future integration gate, not a
flag accepted from a caller/model. The legacy in-memory Scheduler stays usable.
"""
from contextlib import contextmanager
from dataclasses import asdict
import datetime as dt
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .ai_scheduler import Scheduler, Slot, Quota, Work, UNITS

ACTIVE = {"reserved", "running", "cancel_requested"}
TERMINAL = {"completed", "failed", "cancelled", "interrupted"}
ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,95}\Z")
HEX = re.compile(r"[0-9a-f]{64}\Z")
MAX_JOBS = 4096
MAX_INT = 2**63-1


def ident(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError("identifier")
    return value


def digest(value):
    if not isinstance(value, str) or not HEX.fullmatch(value):
        raise ValueError("digest")
    return value


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(canonical(value).encode("utf-8")).hexdigest()


def seconds(value):
    if not isinstance(value, str):
        raise ValueError("official timestamp")
    date = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if date.tzinfo is None:
        raise ValueError("timezone")
    return date.timestamp()


def amount(value):
    if type(value) is not int or not 0 <= value <= MAX_INT:
        raise ValueError("absolute amount")
    return value


class Ledger:
    def __init__(self, path, slots, limits, *, ttl=60, create=False, clock=time.time):
        self.path = Path(path).resolve()
        if self.path.name.lower() != "t020-reservations.sqlite3" or not self.path.parent.is_dir():
            raise ValueError("dedicated ledger path required")
        self.clock = clock
        slots = tuple(slots)
        self.planner = Scheduler(slots, max_parallel=1, ttl=ttl, clock=clock)
        self.slots = self.planner.slots
        self.ttl = ttl
        if type(limits) is not dict or not limits or not set(limits) <= set(UNITS):
            raise ValueError("explicit campaign budget")
        self.limits = {u: amount(v) for u, v in limits.items()}
        # All models of an account share one conservative quota identity. No
        # alias may silently duplicate capacity. Cross-account pool mapping is
        # deferred until an official identity can be established.
        self.owners = {}
        accounts = {}
        for s in slots:
            owner = (s.provider, s.account)
            if accounts.setdefault(owner, s.pool) != s.pool or self.owners.setdefault(s.pool, owner) != owner:
                raise ValueError("ambiguous pool mapping")
        self.config = fingerprint({"slots": [asdict(s) for s in sorted(slots, key=lambda x:x.id)],
                                   "limits": self.limits, "ttl": ttl, "max_parallel": 1})
        if create:
            # Never adopt or overwrite a DB; reopening requires explicit create=False.
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with self._connection() as c:
                c.execute("CREATE TABLE t020_state(id INTEGER PRIMARY KEY CHECK(id=1), config TEXT NOT NULL, payload TEXT NOT NULL)")
                c.execute("INSERT INTO t020_state VALUES(1,?,?)",
                          (self.config, canonical({"jobs": {}, "quota": {}, "invalid": {}, "charged": {}})))
                c.execute("PRAGMA user_version=1")
        with self._read_state():
            pass

    @contextmanager
    def _connection(self):
        c = sqlite3.connect(self.path.as_uri()+"?mode=rw", uri=True, timeout=5, isolation_level=None)
        try:
            c.execute("PRAGMA synchronous=FULL")
            c.execute("BEGIN IMMEDIATE")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    @contextmanager
    def _state(self):
        with self._connection() as c:
            version = c.execute("PRAGMA user_version").fetchone()[0]
            tables = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if version != 1 or tables != {"t020_state"}:
                raise ValueError("unexpected ledger schema")
            row = c.execute("SELECT config,payload FROM t020_state WHERE id=1").fetchone()
            if not row or row[0] != self.config:
                raise ValueError("ledger configuration changed")
            state = json.loads(row[1])
            before = canonical(state)
            yield state
            after = canonical(state)
            if after != before:
                c.execute("UPDATE t020_state SET payload=? WHERE id=1", (after,))

    @contextmanager
    def _read_state(self):
        c = sqlite3.connect(self.path.as_uri()+"?mode=ro", uri=True, timeout=5)
        try:
            tables = {x[0] for x in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if c.execute("PRAGMA user_version").fetchone()[0] != 1 or tables != {"t020_state"}:
                raise ValueError("unexpected ledger schema")
            row = c.execute("SELECT config,payload FROM t020_state WHERE id=1").fetchone()
            if not row or row[0] != self.config:
                raise ValueError("ledger configuration changed")
            yield json.loads(row[1])
        finally:
            c.close()

    def _now(self):
        t = self.clock()
        if type(t) not in (int,float) or not math.isfinite(t) or t <= 0:
            raise ValueError("clock")
        return t

    def ingest_usage(self, usage, pool):
        """Read existing UsageManager cache, never perform live refresh."""
        provider, account = self.owners[pool]
        return self.ingest(pool, usage.scheduler_observation(provider, account))

    def ingest(self, pool, observation):
        """Trusted normalized UsageManager result; fail closed for unsupported
        units, incomplete windows, stale observations and identity mismatches.
        Existing percentage buckets remain advisory. A future official adapter
        must supply absolute integer remaining values for ALL applicable windows.
        """
        provider, account = self.owners[pool]
        current = self._now()
        with self._state() as state:
            old = state["quota"].get(pool)
            # Any failed/ambiguous observation invalidates previously usable capacity.
            try:
                if observation["status"] not in ("fresh", "cached"):
                    raise ValueError("unavailable")
                snap = observation["snapshot"]
                if (snap["provider"], snap["account"]) != (provider, account):
                    raise ValueError("identity")
                sid = amount(snap["snapshot_id"])
                observed = seconds(snap["observed_at"])
                if sid == 0 or not 0 <= current-observed <= self.ttl:
                    raise ValueError("stale")
                buckets = snap["buckets"]
                if type(buckets) is not list or not 1 <= len(buckets) <= 64:
                    raise ValueError("windows")
                unit = self.planner.pools[pool]
                windows = []
                seen = set()
                for b in buckets:
                    # Conservatively require the entire account snapshot to be
                    # comparable. Never select an apparently generous subset.
                    key = (ident(b["pool"]), ident(b["window"]))
                    if key in seen or b["metric"] != unit:
                        raise ValueError("advisory or ambiguous window")
                    seen.add(key)
                    reset = seconds(b["reset_at"])
                    duration = amount(b["window_minutes"])
                    if not duration or not observed <= current < reset:
                        raise ValueError("expired window")
                    windows.append({"pool": key[0], "window": key[1], "reset": reset,
                                    "duration": duration, "remaining": amount(b["remaining"])})
                windows.sort(key=lambda w:(w["pool"],w["window"]))
                q = {"snapshot_id": sid, "observed": observed, "windows": windows,
                     "remaining": min(w["remaining"] for w in windows), "unit": unit,
                     "provider": provider, "account": account}
                if observed <= state["invalid"].get(pool,0):
                    raise ValueError("fresh observation required")
                if old and (sid < old["snapshot_id"] or observed < old["observed"] or
                            ((sid == old["snapshot_id"] or observed == old["observed"]) and q != old)):
                    raise ValueError("observation regression")
                # Changing window/pool definitions needs explicit new campaign
                # mapping. A normal reset with the same keys remains allowed.
                if old and [(w["pool"],w["window"],w["duration"]) for w in old["windows"]] != [(w["pool"],w["window"],w["duration"]) for w in windows]:
                    raise ValueError("pool mapping changed")
            except (KeyError, TypeError, ValueError, OverflowError, OSError, AttributeError):
                state["invalid"][pool] = max(current, state["invalid"].get(pool,0))
                return False
            state["quota"][pool] = q
            return True

    def submit(self, work, request_sha256, *, not_before=0, expected_sha256, approved=False):
        self.planner._work(work)
        amount(work.cost); amount(work.budget)
        digest(request_sha256)
        if type(not_before) not in (int,float) or not math.isfinite(not_before) or not_before < 0:
            raise ValueError("schedule time")
        spec = {"work": asdict(work), "request_sha256": request_sha256, "not_before": not_before}
        if approved is not True or fingerprint(spec) != expected_sha256:
            raise PermissionError("exact schedule approval")
        with self._state() as state:
            jobs = state["jobs"]
            if work.id in jobs or len(jobs) >= MAX_JOBS:
                raise ValueError("duplicate job or ledger limit")
            jobs[work.id] = dict(spec, state="queued", created=self._now())
        return work.id

    def _preview(self, state):
        current = self._now()
        if any(j["state"] in ACTIVE for j in state["jobs"].values()):
            return None
        planner = Scheduler(self.slots.values(), max_parallel=1, ttl=self.ttl, clock=lambda:current)
        for pool, q in state["quota"].items():
            if (0 <= current-q["observed"] <= self.ttl and q["observed"] > state["invalid"].get(pool,0) and
                    all(current < w["reset"] for w in q["windows"])):
                planner.update(Quota(pool, q["unit"], q["remaining"], q["observed"], True))
        jobs = sorted(state["jobs"].values(), key=lambda j:(-j["work"]["priority"], j["created"], j["work"]["id"]))
        for j in jobs:
            if j["state"] != "queued" or j["not_before"] > current:
                continue
            raw = j["work"]
            remaining = self.limits.get(raw["unit"],0)-state["charged"].get(raw["unit"],0)
            if raw["cost"] > remaining:
                continue
            w = Work(**dict(raw, allowed_slots=tuple(raw["allowed_slots"])))
            plan = planner.choose([w])
            if plan:
                slot = self.slots[plan["slot"]]
                return dict(plan, provider=slot.provider, account=slot.account, model=slot.model,
                            request_sha256=j["request_sha256"], schedule_sha256=fingerprint({"work":raw,"request_sha256":j["request_sha256"],"not_before":j["not_before"]}),
                            observation_sha256=fingerprint(state["quota"][slot.pool]),
                            campaign_remaining=remaining, runtime_max_parallel=1, config=self.config)
        return None

    def preview(self):
        with self._read_state() as state:
            return self._preview(state)

    def reserve(self, *, expected_sha256, approved=False):
        if approved is not True:
            raise PermissionError("reservation approval")
        with self._state() as state:
            plan = self._preview(state)
            if plan is None or fingerprint(plan) != expected_sha256:
                raise PermissionError("capacity or selection changed")
            token = uuid.uuid4().hex
            j = state["jobs"][plan["job"]]
            j.update(state="reserved", token=token, plan=plan)
            # Charge approved worst-case bound once; never infer actual usage
            # or refund ambiguous cost. Campaign budget is a conservative cap.
            u = plan["unit"]
            state["charged"][u] = state["charged"].get(u,0)+plan["cost"]
            return token, plan

    @staticmethod
    def _owned(state, job, token):
        j = state["jobs"][ident(job)]
        if j["state"] not in ACTIVE or not isinstance(token,str) or j.get("token") != token:
            raise PermissionError("stale reservation")
        return j

    def start(self, job, token, *, execution_id, request_sha256, expected_sha256, approved=False):
        """Bind a trusted T017 attempt BEFORE any provider execution."""
        ident(execution_id)
        with self._state() as state:
            j = self._owned(state, job, token)
            p = j["plan"]
            q = state["quota"].get(p["pool"])
            t = self._now()
            if (approved is not True or j["state"] != "reserved" or
                    request_sha256 != j["request_sha256"] or fingerprint(p) != expected_sha256 or
                    not q or fingerprint(q) != p["observation_sha256"] or
                    not 0 <= t-q["observed"] <= self.ttl or q["observed"] <= state["invalid"].get(p["pool"],0) or
                    any(t >= w["reset"] for w in q["windows"]) or
                    any(x.get("execution_id") == execution_id for x in state["jobs"].values())):
                raise PermissionError("dispatch binding or capacity changed")
            j.update(state="running", execution_id=execution_id)
            return dict(p)

    def _terminal(self, state, j, status, usage_id=None):
        if "plan" in j:
            pool = j["plan"]["pool"]
            state["invalid"][pool] = max(self._now(),state["invalid"].get(pool,0))
        j.update(state=status, usage_id=usage_id, token=None)
        return status

    def cancel(self, job):
        with self._state() as state:
            j = state["jobs"][ident(job)]
            if j["state"] in ("queued","reserved"):
                return self._terminal(state,j,"cancelled")
            if j["state"] == "running":
                j["state"] = "cancel_requested"
            return j["state"]

    def finish(self, job, token, *, execution_id, status, confirmed_no_worker=False, usage_id=None):
        if status not in TERMINAL or confirmed_no_worker is not True:
            raise PermissionError("trusted terminal evidence required")
        ident(execution_id)
        if usage_id is not None:
            ident(usage_id)
        if status == "completed" and usage_id is None:
            raise ValueError("completion requires usage reference")
        with self._state() as state:
            j = self._owned(state,job,token)
            if j["state"] not in ("running","cancel_requested") or j.get("execution_id") != execution_id:
                raise PermissionError("attempt mismatch")
            return self._terminal(state,j,status,usage_id)

    def recover(self, job, token, *, execution_id, confirmed_no_worker=False):
        # No timeout-based replay; caller independently verifies absence.
        return self.finish(job,token,execution_id=execution_id,status="interrupted",
                           confirmed_no_worker=confirmed_no_worker)

    def status(self):
        """Redacted local UI payload, no token, prompt, or account identifiers."""
        with self._read_state() as state:
            jobs = state["jobs"]
            return {"runtime_max_parallel":1, "budget_remaining":{u:v-state["charged"].get(u,0) for u,v in self.limits.items()},
                    "jobs":[{"id":i,"state":j["state"],"priority":j["work"]["priority"],
                             "unit":j["work"]["unit"],"cost":j["work"]["cost"],"not_before":j["not_before"]}
                            for i,j in sorted(jobs.items())],
                    "quota":[{"pool":p,"unit":self.planner.pools[p],"usable":bool(q and
                              0 <= self._now()-q["observed"] <= self.ttl and q["observed"] > state["invalid"].get(p,0)
                              and all(self._now()<w["reset"] for w in q["windows"]))}
                             for p in sorted(self.owners) for q in [state["quota"].get(p)]]}


# T023: one explicitly provisioned runtime ledger for ALL collaboration projects.
# Legacy Ledger above is retained for T020 compatibility, not a dispatch authority.
# The trusted host must inject the same canonical path and verifier in every
# orchestrator, and coordinate the existing manual execution gate (R01/LEAD).
class RuntimeLedger:
    """Transactional campaign/reservation journal; no provider or process calls.

    verify(operation, scope, evidence) must validate trusted host authorization,
    current graph/dependency state, account binding, runtime hard limits or
    receipt/cleanup evidence as appropriate. Never expose it to UI or model code.
    All verification is local, bounded and non-reentrant; no other store locks.
    For activation specs, verifier must check versioned campaign and per-step grants,
    exact provider/account/model, verified subscription entitlement, no paid fallback,
    scope/expiry, capability digest and actual enforceability of every hard cap.
    A digest or subscription_only flag alone is not entitlement evidence. Verify
    every ingest against complete official windows and actual account/pool binding;
    every launch against current revocation/authority and adapter runtime limits.
    Receipt verification must attest actual dispatch count/time, no paid route,
    verified process absence and accounting certainty; unknown tokens may be omitted
    only when no hard token cap was authorized. Reject local graph stages.
    """
    STAGES = {"plan", "implement", "review", "unit_test", "repair",
              "integrate", "integration_test", "merge_review"}
    CAPS = {"requests", "tokens", "cost_micros"}
    LIMITED_MODES = {"limited_subscription_v1", "manual_step_v1"}
    AI_STAGES = {"plan", "implement", "review", "repair", "merge_review"}
    MAX_RECORDS = 32768

    def __init__(self, path, verify, *, create=False, ttl=60, clock=time.time, activation_verify=None):
        self.path = Path(path).resolve()
        if self.path.name != "t023-runtime-scheduler.sqlite3" or not self.path.parent.is_dir():
            raise ValueError("dedicated global runtime ledger required")
        if not callable(verify) or type(ttl) is not int or not 1 <= ttl <= 300:
            raise ValueError("trusted verifier and ttl required")
        if activation_verify is not None and not callable(activation_verify):
            raise ValueError("trusted activation verifier required")
        self.verify = verify
        self.activation_verify = activation_verify
        self.clock = clock
        self.ttl = ttl
        if create:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with self._db(write=True) as c:
                c.execute("CREATE TABLE runtime_state(id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL)")
                c.execute("INSERT INTO runtime_state VALUES(1,?)", (canonical({
                    "revision": 0, "ttl": ttl, "projects": {}, "observations": {},
                    "jobs": {}, "commands": {}, "active": None, "invalid": {},
                    "pool_owners": {}, "account_pools": {}, "blocked_accounts": {}, "advisory": {}
                }),))
                c.execute("PRAGMA user_version=2")
        with self._db() as c:
            self._load(c)

    @contextmanager
    def _db(self, *, write=False):
        c = sqlite3.connect(self.path.as_uri() + ("?mode=rw" if write else "?mode=ro"),
                            uri=True, timeout=5, isolation_level=None)
        try:
            if write:
                c.execute("PRAGMA synchronous=FULL")
            c.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()

    def _load(self, c):
        tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        if c.execute("PRAGMA user_version").fetchone()[0] != 2 or tables != {"runtime_state"}:
            raise ValueError("unsupported runtime schema")
        row = c.execute("SELECT payload FROM runtime_state WHERE id=1").fetchone()
        if row is None:
            raise ValueError("missing runtime state")
        s = json.loads(row[0])
        if s["ttl"] != self.ttl:
            raise ValueError("runtime configuration mismatch")
        return s

    def _now(self):
        t = self.clock()
        if type(t) not in (int, float) or not math.isfinite(t) or t <= 0:
            raise ValueError("clock")
        return t

    def _authorized(self, op, scope, evidence):
        # Copy scope: verifier cannot mutate persisted data. No bool approval.
        verifier = self.activation_verify if op.startswith("activation_v1:") else self.verify
        if verifier is None or isinstance(evidence, bool) or evidence is None or verifier(
                op, json.loads(canonical(scope)), evidence) is not True:
            raise PermissionError("trusted evidence required: " + op)

    def _mutate(self, op, data, request_id, expected_revision, evidence, change):
        ident(request_id)
        amount(expected_revision)
        key = fingerprint({"operation": op, "data": data, "revision": expected_revision})
        with self._db(write=True) as c:
            s = self._load(c)
            scope = {"data": data, "request_id": request_id, "expected_revision": expected_revision}
            aid = data.get("attempt_id") or data.get("spec", {}).get("attempt_id")
            if aid in s["jobs"]:
                scope["stored_attempt"] = s["jobs"][aid]
            pid = data.get("project_id") or data.get("spec", {}).get("project_id")
            if aid in s["jobs"]:
                pid = s["jobs"][aid]["spec"]["project_id"]
            if pid in s["projects"]:
                scope["campaign"] = s["projects"][pid]
            d = s["jobs"][aid]["spec"] if aid in s["jobs"] else data.get("spec", data)
            if "activation" in d:
                scope["official_advisory"] = s.get("percent_observations", {}).get(
                    self._account(d["provider"], d["account"]))
                predecessor = d["activation"].get("predecessor_receipt")
                if predecessor is not None:
                    scope["predecessor_attempt"] = next(
                        (x for x in s["jobs"].values() if x.get("receipt_id") == predecessor), None)
            prior = s["commands"].get(request_id)
            if prior:
                if prior["digest"] != key:
                    raise ValueError("conflicting request replay")
                activation = (data.get("policy") is not None or data.get("activation") is not None
                              or scope.get("campaign", {}).get("policy") is not None)
                self._authorized(("activation_v1:replay:" if activation else "replay:") + op,
                                 scope, evidence)
                return dict(prior["result"], replayed=True)
            if expected_revision != s["revision"]:
                raise ValueError("stale revision")
            if len(s["commands"]) >= self.MAX_RECORDS:
                raise ValueError("journal full; maintenance required")
            activation = (data.get("policy") is not None or data.get("activation") is not None
                          or scope.get("campaign", {}).get("policy") is not None)
            if activation:
                self._authorized("activation_v1:" + op, scope, evidence)
            else:
                self._authorized(op, scope, evidence)
            result = change(s)
            s["revision"] += 1
            reply = {"revision": s["revision"], "result": result, "replayed": False}
            s["commands"][request_id] = {"digest": key, "result": reply}
            c.execute("UPDATE runtime_state SET payload=? WHERE id=1", (canonical(s),))
            return reply

    @classmethod
    def _caps(cls, caps):
        if type(caps) is not dict or not {"requests", "tokens"} <= caps.keys() or not caps.keys() <= cls.CAPS:
            raise ValueError("explicit request and token caps required")
        return {k: amount(v) for k, v in caps.items()}

    @staticmethod
    def _account(provider, account):
        return canonical([ident(provider), ident(account)])

    @classmethod
    def _limited_caps(cls, caps):
        if (type(caps) is not dict or not {"requests", "time_seconds"} <= caps.keys()
                or not caps.keys() <= {"requests", "time_seconds", "tokens"}):
            raise ValueError("request/time caps required; optional enforceable token cap only")
        result = {k: amount(v) for k, v in caps.items()}
        if not all(result.values()):
            raise ValueError("positive caps required")
        return result

    @classmethod
    def _policy(cls, policy):
        if (type(policy) is not dict or set(policy) != {"mode", "scope_sha256", "expires_at"}
                or policy["mode"] not in cls.LIMITED_MODES):
            raise ValueError("versioned explicit policy required")
        return {"mode": policy["mode"], "scope_sha256": digest(policy["scope_sha256"]),
                "expires_at": amount(policy["expires_at"])}

    @staticmethod
    def _mode(p):
        return p.get("policy", {}).get("mode", "strict_auto")

    def campaign(self, project_id, limits, approval_sha256, *, request_id, expected_revision, evidence, policy=None):
        data = {"project_id": ident(project_id),
                "limits": self._caps(limits) if policy is None else self._limited_caps(limits),
                "approval_sha256": digest(approval_sha256)}
        if policy is not None:
            data["policy"] = self._policy(policy)
            if data["policy"]["expires_at"] <= self._now():
                raise PermissionError("expired policy")
        def change(s):
            if project_id in s["projects"] or len(s["projects"]) >= MAX_JOBS:
                raise ValueError("existing campaign or campaign limit")
            s["projects"][project_id] = dict(data, charged={}, observed={}, unknown_attempts=0,
                                              overrun=False, paused=False)
            return project_id
        return self._mutate("campaign", data, request_id, expected_revision, evidence, change)

    def pause(self, project_id, paused, *, request_id, expected_revision, evidence):
        ident(project_id)
        if type(paused) is not bool:
            raise ValueError("pause flag")
        def change(s):
            s["projects"][project_id]["paused"] = paused
            return paused
        return self._mutate("pause", {"project_id": project_id, "paused": paused},
                            request_id, expected_revision, evidence, change)

    def ingest_usage(self, usage, provider, account, *, request_id, expected_revision, evidence):
        """Existing cache only. Percent/unknown is advisory, never absolute.
        Account slot labels alone do not establish official account identity.
        """
        obs = usage.scheduler_observation(provider, account)
        return self.ingest(provider, account, obs, request_id=request_id,
                           expected_revision=expected_revision, evidence=evidence)

    def normalize_observation(self, provider, account, observation):
        """Trusted adapter must attest account/pool completeness and no paid fallback.
        Absolute schema: snapshot.account, provider, snapshot_id, observed_at,
        buckets[{pool,window,metric,remaining,reset_at,window_minutes}].
        All applicable windows must be supplied. Only normalized fields persisted.
        """
        self._account(provider, account)
        q = None
        advisory = []
        percent = None
        reason = "unknown"
        try:
            snap = observation["snapshot"]
            if observation["status"] not in ("fresh", "cached"):
                raise ValueError("stale")
            if (snap["provider"], snap["account"]) != (provider, account):
                raise ValueError("identity")
            sid = amount(snap["snapshot_id"])
            observed = seconds(snap["observed_at"])
            if not sid:
                raise ValueError("stale")
            if not isinstance(snap["buckets"], list) or not 1 <= len(snap["buckets"]) <= 64:
                raise ValueError("windows")
            windows = {}
            if any(b.get("metric") == "percent" for b in snap["buckets"]):
                for b in snap["buckets"]:
                    if b.get("metric") != "percent":
                        continue
                    val = b.get("remaining")
                    if type(val) not in (int,float) or not math.isfinite(val) or not 0 <= val <= 100:
                        val = None
                    duration = b.get("window_minutes")
                    if type(duration) is not int or not 0 < duration <= MAX_INT:
                        duration = None
                    advisory.append({"pool": ident(b["pool"]), "window": ident(b["window"]),
                                     "duration": duration, "remaining_percent": val, "observed": observed,
                                     "reset": seconds(b["reset_at"]) if b.get("reset_at") else None})
                # Only complete, unmixed, uniquely identified windows can be used
                # as fresh advisory evidence for explicitly limited policies.
                keys = [(w["pool"], w["window"]) for w in advisory]
                if (len(advisory) == len(snap["buckets"]) == len(set(keys))
                        and all(w["reset"] is not None and observed < w["reset"]
                                and w["remaining_percent"] is not None for w in advisory)):
                    percent = {"snapshot_id": sid, "observed": observed,
                               "windows": sorted(advisory,key=lambda w:(w["pool"],w["window"]))}
                raise ValueError("percent_only")
            for b in snap["buckets"]:
                pool, window, unit = ident(b["pool"]), ident(b["window"]), b["metric"]
                if unit == "percent":
                    raise ValueError("percent_only")
                if unit not in UNITS:
                    raise ValueError("unknown_unit")
                key = canonical([pool, window, unit])
                reset = seconds(b["reset_at"])
                duration = amount(b["window_minutes"])
                if key in windows or not duration or not observed < reset:
                    raise ValueError("ambiguous_or_expired")
                windows[key] = {"pool": pool, "window": window, "unit": unit,
                                "reset": reset, "duration": duration, "remaining": amount(b["remaining"])}
            q = {"snapshot_id": sid, "observed": observed, "windows": windows}
            reason = "absolute"
        except (KeyError, TypeError, ValueError, OverflowError, OSError, AttributeError) as exc:
            reason = str(exc) if str(exc) in {"stale", "identity", "windows", "percent_only",
                       "unknown_unit", "ambiguous_or_expired"} else "unknown"
        data = {"provider": provider, "account": account, "quota": q, "reason": reason, "advisory": advisory}
        if percent is not None:
            data["percent_snapshot"] = percent
        return data

    def ingest(self, provider, account, observation, *, request_id, expected_revision, evidence):
        a = self._account(provider, account)
        data = self.normalize_observation(provider, account, observation)
        q, reason, advisory = data["quota"], data["reason"], data["advisory"]
        percent = data.get("percent_snapshot")
        def change(s):
            now = self._now()
            s["advisory"][a] = advisory
            old = s["observations"].get(a)
            blocked = reason
            percent_cache = s.setdefault("percent_observations", {})
            percent_invalid = s.setdefault("percent_invalid", {})
            if percent is not None and s["blocked_accounts"].get(a) != "ambiguous_shared_pool":
                pools = {canonical([provider, w["pool"]]) for w in percent["windows"]}
                old_percent = percent_cache.get(a)
                old_abs = s["observations"].get(a)
                prior = max((x for x in (old_percent, old_abs) if x is not None),
                            key=lambda x: x["observed"], default=None)
                # Account aliases sharing a provider pool are conservatively blocked.
                collisions = [s["pool_owners"][p] for p in pools
                              if p in s["pool_owners"] and s["pool_owners"][p] != a]
                mapping = sorted((w["pool"], w["window"], w["duration"]) for w in percent["windows"])
                if collisions:
                    for owner in collisions:
                        s["blocked_accounts"][owner] = "ambiguous_shared_pool"
                        s["invalid"][owner] = max(now, s["invalid"].get(owner, 0))
                        percent_invalid[owner] = max(now, percent_invalid.get(owner, 0))
                    blocked = "ambiguous_shared_pool"
                elif (old_percent and mapping != sorted((w["pool"], w["window"], w.get("duration")) for w in old_percent["windows"])):
                    blocked = "pool_mapping_changed"
                elif (not 0 <= now-percent["observed"] <= self.ttl
                      or any(now >= w["reset"] for w in percent["windows"])
                      or percent["observed"] <= percent_invalid.get(a, 0)
                      or (prior and (percent["snapshot_id"] < prior["snapshot_id"]
                                     or percent["observed"] < prior["observed"]
                                     or ((percent["snapshot_id"] == prior["snapshot_id"]
                                          or percent["observed"] == prior["observed"]) and percent != prior)))):
                    blocked = "stale_or_conflicting"
                else:
                    percent_cache[a] = percent
                    for pool in pools:
                        s["pool_owners"][pool] = a
                    s["blocked_accounts"][a] = "percent_only"
                    s["invalid"][a] = max(now, s["invalid"].get(a, 0))
                    return "percent_only"
            # Any failed/changed or absolute observation invalidates limited
            # advisory evidence until a genuinely newer percent snapshot arrives.
            percent_invalid[a] = max(now, percent_invalid.get(a, 0))
            if q is not None:
                pools = {canonical([provider, w["pool"]]) for w in q["windows"].values()}
                mapping = {k: w["duration"] for k,w in q["windows"].items()}
                if not 0 <= now-q["observed"] <= self.ttl or any(now >= w["reset"] for w in q["windows"].values()):
                    blocked = "stale"
                elif any(s["pool_owners"].get(p, a) != a for p in pools):
                    # Cross-account aliases cannot independently spend shared capacity.
                    for p in pools:
                        owner = s["pool_owners"].get(p)
                        if owner is not None and owner != a:
                            s["blocked_accounts"][owner] = "ambiguous_shared_pool"
                            s["invalid"][owner] = max(now, s["invalid"].get(owner, 0))
                    blocked = "ambiguous_shared_pool"
                elif a in s["account_pools"] and s["account_pools"][a] != mapping:
                    blocked = "pool_mapping_changed"
                elif q["observed"] <= s["invalid"].get(a, 0) or (old and (
                    q["snapshot_id"] < old["snapshot_id"] or q["observed"] < old["observed"] or
                    ((q["snapshot_id"] == old["snapshot_id"] or q["observed"] == old["observed"]) and q != old))):
                    blocked = "stale_or_conflicting"
                elif s["blocked_accounts"].get(a) == "ambiguous_shared_pool":
                    blocked = "ambiguous_shared_pool"
                else:
                    s["observations"][a] = q
                    s["account_pools"][a] = mapping
                    for p in pools:
                        s["pool_owners"][p] = a
                    s["blocked_accounts"].pop(a, None)
                    return "absolute"
            if s["blocked_accounts"].get(a) == "ambiguous_shared_pool":
                blocked = "ambiguous_shared_pool"
            s["blocked_accounts"][a] = blocked
            s["invalid"][a] = max(now, s["invalid"].get(a, 0))
            return blocked
        return self._mutate("ingest", data, request_id, expected_revision, evidence, change)

    def _normalize_attempt(self, spec):
        required = {"project_id", "graph_id", "task_id", "stage", "attempt_id", "queue_job_id",
                    "request_sha256", "approval_sha256", "campaign_approval_sha256",
                    "provider", "account", "model", "subscription_only",
                    "caps", "quota_costs", "priority", "not_before"}
        if type(spec) is not dict or set(spec) not in (required, required | {"activation"}):
            raise ValueError("exact attempt spec")
        d = json.loads(canonical(spec))
        for k in ("project_id", "graph_id", "task_id", "attempt_id", "queue_job_id",
                  "provider", "account", "model"):
            ident(d[k])
        for k in ("request_sha256", "approval_sha256", "campaign_approval_sha256"):
            digest(d[k])
        if d["subscription_only"] is not True:
            raise PermissionError("subscription-only routing required")
        if d["stage"] not in self.STAGES or type(d["priority"]) is not int or not -10 <= d["priority"] <= 10:
            raise ValueError("stage or priority")
        if type(d["not_before"]) not in (int,float) or not math.isfinite(d["not_before"]) or d["not_before"] < 0:
            raise ValueError("schedule time")
        activation = d.get("activation")
        if "activation" in d:
            base_fields = {"scope_sha256", "capability_sha256", "expires_at", "token_target", "stage_generation"}
            if (type(activation) is not dict or set(activation) not in
                    (base_fields, base_fields | {"predecessor_receipt"})
                    or d["stage"] not in self.AI_STAGES):
                raise ValueError("exact AI activation binding")
            digest(activation["scope_sha256"])
            digest(activation["capability_sha256"])
            amount(activation["expires_at"])
            if amount(activation["stage_generation"]) > 3:
                raise ValueError("stage generation outside bounded repair contract")
            if activation.get("predecessor_receipt") is not None:
                digest(activation["predecessor_receipt"])
            if "predecessor_receipt" in activation:
                generation = activation["stage_generation"]
                if (d["stage"] == "repair" and generation == 0 or
                        d["stage"] == "implement" and generation != 0):
                    raise ValueError("canonical generation stage")
            if activation["token_target"] is not None:
                amount(activation["token_target"])
            d["caps"] = self._limited_caps(d["caps"])
            if d["caps"]["requests"] != 1 or d["quota_costs"] != {}:
                raise ValueError("one request; percent has no absolute quota cost")
        else:
            d["caps"] = self._caps(d["caps"])
            if d["caps"]["requests"] != 1 or not d["caps"]["tokens"]:
                raise ValueError("one attempt and positive hard token cap")
            qc = d["quota_costs"]
            if type(qc) is not dict or not qc or not qc.keys() <= set(UNITS):
                raise ValueError("explicit quota costs")
            for u,v in qc.items():
                if not amount(v) or (u in d["caps"] and v != d["caps"][u]):
                    raise ValueError("quota cost mismatch")
        return d

    def _stage_enqueue(self, s, d):
        activation = d.get("activation")
        p = s["projects"][d["project_id"]]
        if p["approval_sha256"] != d["campaign_approval_sha256"] or set(p["limits"]) != set(d["caps"]):
            raise PermissionError("campaign binding")
        if self._mode(p) in self.LIMITED_MODES:
            if (activation is None or activation["scope_sha256"] != p["policy"]["scope_sha256"]
                    or not self._now() < activation["expires_at"] <= p["policy"]["expires_at"]
                    or (self._mode(p) == "manual_step_v1"
                        and d["approval_sha256"] == p["approval_sha256"])):
                raise PermissionError("separate current scope/step approval required")
            def logical(stage):
                return "implement" if stage in ("implement","repair") else stage
            previous = [x for x in s["jobs"].values() if
                        all(x["spec"][k] == d[k] for k in ("project_id","graph_id","task_id"))
                        and logical(x["spec"]["stage"]) == logical(d["stage"])]
            predecessor = activation.get("predecessor_receipt")
            generation = activation["stage_generation"]
            if predecessor is None:
                if previous:
                    raise ValueError("logical stage already registered; exact predecessor required")
                # Legacy Phase A shape remains readable for existing fixtures.
                # Production integration must pass explicit predecessor_receipt,
                # including None for first attempt, and Host verifies graph map.
                if ("predecessor_receipt" in activation and generation != 0
                        and d["stage"] != "review"):
                    raise ValueError("initial generation scope")
            else:
                if len(previous) >= 4:
                    raise ValueError("logical attempt limit")
                prior = next((x for x in previous if x.get("receipt_id") == predecessor), None)
                if (prior is None or any("activation" not in x["spec"] for x in previous)
                        or any(x["state"] not in ("completed","failed","cancelled") for x in previous)
                        or any(x["spec"]["approval_sha256"] == d["approval_sha256"] for x in previous)
                        or any(x["spec"]["activation"].get("predecessor_receipt") == predecessor for x in previous)
                        or (prior.get("execution_id") is not None and prior.get("observed") is None)):
                    raise PermissionError("verified settled predecessor and fresh approval required")
                prior_generation = prior["spec"]["activation"]["stage_generation"]
                if prior_generation != max(x["spec"]["activation"]["stage_generation"] for x in previous):
                    raise PermissionError("stale predecessor generation")
                if generation == prior_generation:
                    if (prior["state"] not in ("failed","cancelled") or any(
                            x["state"] == "completed" and
                            x["spec"]["activation"]["stage_generation"] == generation for x in previous)):
                        raise PermissionError("same generation already completed")
                elif (generation <= prior_generation or
                      (d["stage"] != "review" and generation != prior_generation+1)):
                    raise PermissionError("repair generation must be newer")
            if (self._mode(p) == "manual_step_v1" and any(
                    x["spec"]["approval_sha256"] == d["approval_sha256"] for x in s["jobs"].values())):
                raise PermissionError("manual step approval already used")
        elif activation is not None:
            raise PermissionError("strict campaign cannot use limited activation")
        if len(s["jobs"]) >= MAX_JOBS or any(
            x["spec"]["attempt_id"] == d["attempt_id"] or x["spec"]["queue_job_id"] == d["queue_job_id"]
            for x in s["jobs"].values()):
            raise ValueError("duplicate attempt or queue job")
        s["jobs"][d["attempt_id"]] = {"spec": d, "state": "queued", "created": self._now()}
        return d["attempt_id"]

    def enqueue(self, spec, *, request_id, expected_revision, evidence):
        d = self._normalize_attempt(spec)
        return self._mutate("enqueue", d, request_id, expected_revision, evidence,
                            lambda s: self._stage_enqueue(s, d))

    def priority(self, attempt_id, priority, *, request_id, expected_revision, evidence):
        ident(attempt_id)
        if type(priority) is not int or not -10 <= priority <= 10:
            raise ValueError("priority")
        def change(s):
            j = s["jobs"][attempt_id]
            if j["state"] != "queued":
                raise PermissionError("priority only before reservation")
            j["spec"]["priority"] = priority
            return priority
        return self._mutate("priority", {"attempt_id": attempt_id, "priority": priority},
                            request_id, expected_revision, evidence, change)

    def _quota_ok(self, s, d):
        a = self._account(d["provider"], d["account"])
        now = self._now()
        if "activation" in d:
            p = s["projects"][d["project_id"]]
            if not now < min(p["policy"]["expires_at"], d["activation"]["expires_at"]):
                return None
            q = s.get("percent_observations", {}).get(a)
            if (not q or s["blocked_accounts"].get(a) != "percent_only"
                    or not 0 <= now-q["observed"] <= self.ttl
                    or q["observed"] <= s.get("percent_invalid", {}).get(a, 0)
                    or any(now >= w["reset"] or w["remaining_percent"] <= 0 for w in q["windows"])):
                return None
            return q
        q = s["observations"].get(a)
        if not q or a in s["blocked_accounts"] or not 0 <= now-q["observed"] <= self.ttl or q["observed"] <= s["invalid"].get(a, 0):
            return None
        windows = q["windows"].values()
        if {w["unit"] for w in windows} != set(d["quota_costs"]) or any(
            now >= w["reset"] or w["remaining"] < d["quota_costs"][w["unit"]] for w in windows):
            return None
        return q

    def _quota_diagnostic(self, s, d):
        a = self._account(d["provider"], d["account"])
        limited = "activation" in d
        now = self._now()
        blocked = s["blocked_accounts"].get(a)
        q = (s.get("percent_observations", {}) if limited else s["observations"]).get(a)
        invalid = (s.get("percent_invalid", {}) if limited else s["invalid"]).get(a, 0)
        if blocked == "percent_only" and not limited:
            return "percent_only", "absolute_quota_required"
        if blocked not in (None, "percent_only"):
            return "blocked", blocked
        if not q:
            return "unknown", "incomplete_percent_windows" if blocked == "percent_only" else "quota_missing"
        windows = q["windows"] if limited else list(q["windows"].values())
        if not 0 <= now-q["observed"] <= self.ttl or q["observed"] <= invalid or any(now >= w["reset"] for w in windows):
            return "stale", "fresh_observation_required"
        if limited:
            if blocked != "percent_only" or not windows:
                return "unknown", "complete_percent_windows_required"
            if any(w["remaining_percent"] <= 0 for w in windows):
                return "exhausted", "percent_exhausted"
            return "fresh", None
        if {w["unit"] for w in windows} != set(d["quota_costs"]):
            return "blocked", "absolute_units_mismatch"
        if any(w["remaining"] < d["quota_costs"][w["unit"]] for w in windows):
            return "exhausted", "absolute_capacity_insufficient"
        return "fresh", None

    def simulate_policy(self, spec, *, facts, evidence, campaign=None):
        """Private Host read port; NOT a grant, reservation or public IPC input.

        facts are Host diagnostics, not authority. The existing trusted verifier
        must attest the entire exact scope (including negative facts), current
        human approval, provider evidence and observation identity as applicable.
        A prospective campaign is checked in a disposable in-memory state only.
        No writes, quota refresh, network, subprocess or dispatch.
        """
        gates = ("workspace_verified", "mode_supported", "policy_verified",
                 "policy_approval_current", "entitlement_verified",
                 "no_paid_fallback", "enforceable_limits_verified")
        dto = dict.fromkeys(gates, False)
        dto.update(eligible=False, policy_mode="unknown", quota_state="unknown",
                   reason_codes=[], quota_summary="quota_missing", official_quota=None,
                   project_budget=None, token_target=None, hard_caps=None,
                   ledger_revision=None, simulation_only=True)
        reasons = dto["reason_codes"]
        with self._db() as c:
            s = self._load(c)
            dto["ledger_revision"] = s["revision"]
            try:
                d = self._normalize_attempt(spec)
                limited = "activation" in d
                dto["hard_caps"] = d["caps"]
                dto["token_target"] = d.get("activation", {}).get("token_target")
                if limited and "predecessor_receipt" not in d["activation"]:
                    raise ValueError("explicit predecessor binding required")
                p = s["projects"].get(d["project_id"])
                if campaign is not None:
                    if p is not None or type(campaign) is not dict or set(campaign) != {"limits", "approval_sha256", "policy"}:
                        raise ValueError("prospective campaign binding")
                    policy = None if campaign["policy"] is None else self._policy(campaign["policy"])
                    p = {"project_id": d["project_id"],
                         "limits": self._caps(campaign["limits"]) if policy is None else self._limited_caps(campaign["limits"]),
                         "approval_sha256": digest(campaign["approval_sha256"]),
                         "charged": {}, "observed": {}, "unknown_attempts": 0,
                         "overrun": False, "paused": False}
                    if policy is not None:
                        p["policy"] = policy
                    if len(s["projects"]) >= MAX_JOBS:
                        raise ValueError("campaign limit")
                    s["projects"][d["project_id"]] = p
                if p is None:
                    reasons.append("campaign_missing")
                    dto["quota_summary"] = "campaign_missing"
                    return dto
                mode = self._mode(p)
                dto["policy_mode"] = {"strict_auto":"strict", "limited_subscription_v1":"limited",
                                      "manual_step_v1":"manual"}[mode]
                dto["ledger_policy_mode"] = mode
                dto["project_budget"] = {"limits": p["limits"], "charged": p["charged"],
                    "remaining": {k:max(0,v-p["charged"].get(k,0)) for k,v in p["limits"].items()},
                    "observed": p["observed"], "accounting_blocked": p.get("accounting_blocked",False),
                    "prospective": campaign is not None}
                # Exactly the same duplicate/approval/generation checks as enqueue.
                self._stage_enqueue(s, d)
            except (KeyError, TypeError, ValueError, PermissionError, OverflowError):
                reasons.append("invalid_or_conflicting_attempt_campaign")
                dto["quota_summary"] = "attempt_campaign_not_verified"
                return dto
            qstate, qreason = self._quota_diagnostic(s, d)
            dto["quota_state"] = qstate
            dto["quota_summary"] = qreason or ("fresh_percent_advisory" if limited else "fresh_absolute")
            if qreason:
                reasons.append(qreason)
            a = self._account(d["provider"], d["account"])
            q = (s.get("percent_observations", {}) if limited else s["observations"]).get(a)
            if q and qstate in ("fresh","exhausted"):
                windows = q["windows"] if limited else list(q["windows"].values())
                dto["official_quota"] = {"unit": "percent" if limited else "absolute",
                    "observed": q["observed"], "windows": [
                        {"window": "window-" + str(index),
                         "unit": "percent" if limited else w["unit"],
                         **({"remaining_percent": w["remaining_percent"]} if limited else
                            {"remaining": w["remaining"]}),
                         "reset": w["reset"], "window_minutes": w["duration"]}
                        for index, w in enumerate(windows, 1)]}
            reason = self._reason(s, s["jobs"][d["attempt_id"]])
            if reason != "eligible" and not (qreason and reason.startswith("blocked_quota")):
                reasons.append(reason)
            if reason == "eligible":
                rank = lambda j: (-j["spec"]["priority"], j["created"], j["spec"]["attempt_id"])
                current = s["jobs"][d["attempt_id"]]
                if any(j is not current and j["state"] == "queued" and self._reason(s,j) == "eligible"
                       and rank(j) < rank(current) for j in s["jobs"].values()):
                    reasons.append("higher_priority_attempt")
            if type(facts) is not dict or set(facts) != set(gates) or any(type(v) is not bool for v in facts.values()):
                reasons.append("host_policy_facts_missing")
                return dto
            scope = {"data": d, "campaign": p, "prospective_campaign": campaign is not None,
                     "revision": s["revision"], "policy_facts": dict(facts),
                     "official_observation": q, "quota_state": qstate}
            if limited:
                scope["official_advisory"] = q
                predecessor = d["activation"]["predecessor_receipt"]
                if predecessor is not None:
                    scope["predecessor_attempt"] = next(
                        (j for j in s["jobs"].values() if j.get("receipt_id") == predecessor), None)
            try:
                self._authorized("activation_v1:simulate" if limited else "simulate", scope, evidence)
            except PermissionError:
                reasons.append("host_policy_evidence_unverified")
                return dto
            dto.update(facts)
            reasons.extend(k for k in gates if not facts[k])
            dto["eligible"] = not reasons and qstate == "fresh"
            return dto

    def _reason(self, s, j):
        d = j["spec"]
        p = s["projects"][d["project_id"]]
        if s["active"] is not None:
            return "global_active"
        if any(x["overrun"] for x in s["projects"].values()):
            return "global_budget_overrun"
        if any(x.get("accounting_blocked") for x in s["projects"].values()):
            return "global_accounting_uncertain"
        if "activation" in d and self.activation_verify is None:
            return "activation_verifier_unavailable"
        if "activation" in d and self._now() >= min(p["policy"]["expires_at"], d["activation"]["expires_at"]):
            return "policy_or_capability_expired"
        if p["paused"] or p["overrun"]:
            return "campaign_blocked"
        if d["not_before"] > self._now():
            return "scheduled"
        if any(p["charged"].get(k,0)+v > p["limits"][k] for k,v in d["caps"].items()):
            return "blocked_budget"
        if self._quota_ok(s, d) is None:
            if "activation" in d:
                a = self._account(d["provider"], d["account"])
                reason = s["blocked_accounts"].get(a)
                q = s.get("percent_observations", {}).get(a)
                if reason not in (None,"percent_only"):
                    return "blocked_quota:" + reason
                if q and any(w["remaining_percent"] <= 0 for w in q["windows"]):
                    return "blocked_quota:exhausted_percent"
                return "blocked_quota:missing_or_stale_advisory"
            return "blocked_quota"
        if "activation" in d and self._now()+d["caps"]["time_seconds"] > min(
                p["policy"]["expires_at"], d["activation"]["expires_at"]):
            return "insufficient_approval_time"
        return "eligible"

    def preview(self):
        with self._db() as c:
            s = self._load(c)
            for j in sorted(s["jobs"].values(), key=lambda x: (-x["spec"]["priority"], x["created"], x["spec"]["attempt_id"])):
                if j["state"] == "queued" and self._reason(s,j) == "eligible":
                    d = j["spec"]
                    return {"revision": s["revision"], "spec": d,
                            "quota_sha256": fingerprint(self._quota_ok(s,d))}
            return None

    def reserve(self, plan, *, request_id, expected_revision, evidence):
        # Exact preview binds account/model, dependency-approved attempt and cap.
        if type(plan) is not dict or set(plan) != {"revision", "spec", "quota_sha256"}:
            raise ValueError("exact reservation preview")
        plan = json.loads(canonical(plan))
        amount(plan["revision"])
        digest(plan["quota_sha256"])
        def change(s):
            d = plan["spec"]
            j = s["jobs"][d["attempt_id"]]
            if plan["revision"] != expected_revision or j["spec"] != d or j["state"] != "queued" or self._reason(s,j) != "eligible":
                raise PermissionError("reservation changed")
            if fingerprint(self._quota_ok(s,d)) != plan["quota_sha256"]:
                raise PermissionError("quota changed")
            # Do not bypass a higher-priority eligible attempt.
            for x in s["jobs"].values():
                if x["state"] == "queued" and self._reason(s,x) == "eligible" and (
                    -x["spec"]["priority"], x["created"], x["spec"]["attempt_id"]) < (
                    -d["priority"], j["created"], d["attempt_id"]):
                    raise PermissionError("priority changed")
            rid = uuid.uuid4().hex
            j.update(state="reserved", reservation_id=rid, quota_sha256=plan["quota_sha256"])
            s["active"] = d["attempt_id"]
            p = s["projects"][d["project_id"]]
            for k,v in d["caps"].items():
                p["charged"][k] = p["charged"].get(k,0)+v
            return rid
        return self._mutate("reserve", plan, request_id, expected_revision, evidence, change)

    @staticmethod
    def _active_job(s, attempt_id, reservation_id):
        j = s["jobs"][ident(attempt_id)]
        if s["active"] != attempt_id or j.get("reservation_id") != ident(reservation_id):
            raise PermissionError("reservation mismatch")
        return j

    def _activation_launch_ok(self, s, d):
        if "activation" not in d:
            return True
        p = s["projects"][d["project_id"]]
        return (not any(x.get("accounting_blocked") or x["overrun"] for x in s["projects"].values())
                and self._now()+d["caps"]["time_seconds"] <= min(
                    p["policy"]["expires_at"], d["activation"]["expires_at"]))

    def start(self, attempt_id, reservation_id, execution_id, request_sha256, *,
              request_id, expected_revision, evidence):
        data = {"attempt_id": ident(attempt_id), "reservation_id": ident(reservation_id),
                "execution_id": ident(execution_id), "request_sha256": digest(request_sha256)}
        def change(s):
            j = self._active_job(s, attempt_id, reservation_id)
            d = j["spec"]
            p = s["projects"][d["project_id"]]
            q = self._quota_ok(s,d)
            if j["state"] != "reserved" or d["request_sha256"] != request_sha256 or p["paused"] or p["overrun"] or not self._activation_launch_ok(s,d) or not q or fingerprint(q) != j["quota_sha256"] or any(
                    x.get("execution_id") == execution_id for x in s["jobs"].values()):
                raise PermissionError("start binding or capacity changed")
            j.update(state="running", execution_id=execution_id)
            return execution_id
        return self._mutate("start", data, request_id, expected_revision, evidence, change)

    def check_launch(self, attempt_id, reservation_id, execution_id, request_sha256, *, evidence):
        """Read-only recheck immediately before R01 runner under its worker leases.

        Not a claim, launch permission token or substitute for R01's cancel gate.
        Host must verify exact active runtime ownership and current policy again.
        """
        data = {"attempt_id": ident(attempt_id), "reservation_id": ident(reservation_id),
                "execution_id": ident(execution_id), "request_sha256": digest(request_sha256)}
        with self._db() as c:
            s = self._load(c)
            j = self._active_job(s, attempt_id, reservation_id)
            d = j["spec"]
            p = s["projects"][d["project_id"]]
            q = self._quota_ok(s,d)
            if (j["state"] != "running" or j["execution_id"] != execution_id
                    or d["request_sha256"] != request_sha256 or p["paused"]
                    or any(x["overrun"] for x in s["projects"].values())
                    or not self._activation_launch_ok(s,d)
                    or not q or fingerprint(q) != j["quota_sha256"]):
                raise PermissionError("launch binding or capacity changed")
            self._authorized("activation_v1:launch" if "activation" in d else "launch",
                             {"data": data, "stored_attempt": j,
                                      "campaign": p, "revision": s["revision"],
                                      **({"official_advisory": q} if "activation" in d else {})}, evidence)
            return True

    def cancel(self, attempt_id, *, request_id, expected_revision, evidence):
        ident(attempt_id)
        def change(s):
            j = s["jobs"][attempt_id]
            if j["state"] == "queued":
                j["state"] = "cancelled"
            elif j["state"] in ("reserved", "running"):
                j["state"] = "cancel_requested"
            return j["state"]
        return self._mutate("cancel", {"attempt_id": attempt_id}, request_id, expected_revision, evidence, change)

    @classmethod
    def _observed(cls, observed):
        if (type(observed) is not dict or "requests" not in observed
                or not observed.keys() <= cls.CAPS | {"time_seconds"}):
            raise ValueError("observed receipt units")
        return {k: amount(v) for k,v in observed.items()}

    def finish(self, attempt_id, reservation_id, execution_id, status, receipt_id, usage_id, observed, *,
               request_id, expected_revision, evidence):
        # Verifier must attest receipt + independently verified absence, including
        # reserved/no-spawn release. Unknown cleanup must NEVER call finish.
        if status not in TERMINAL:
            raise ValueError("terminal state")
        data = {"attempt_id": ident(attempt_id), "reservation_id": ident(reservation_id),
                "execution_id": ident(execution_id) if execution_id is not None else None,
                "status": status, "receipt_id": ident(receipt_id),
                "usage_id": ident(usage_id) if usage_id is not None else None,
                "observed": self._observed(observed) if observed is not None else None}
        def change(s):
            j = self._active_job(s, attempt_id, reservation_id)
            if j.get("execution_id") != execution_id or j["state"] not in ACTIVE | {"quarantined"}:
                raise PermissionError("execution mismatch")
            if execution_id is None and (status not in {"cancelled","interrupted"} or usage_id is not None or observed is not None):
                raise ValueError("no-spawn release only")
            if status == "completed" and usage_id is None:
                raise ValueError("completion requires usage id")
            if observed is not None and usage_id is None:
                raise ValueError("observed usage requires reference")
            if any(x.get("receipt_id") == receipt_id or (usage_id is not None and x.get("usage_id") == usage_id) for x in s["jobs"].values()):
                raise ValueError("duplicate receipt or usage")
            d = j["spec"]
            p = s["projects"][d["project_id"]]
            limited = "activation" in d
            if observed is not None:
                allowed = set(d["caps"]) | ({"tokens"} if limited else set())
                if not set(d["caps"]) <= set(observed) <= allowed:
                    raise ValueError("incomplete usage; use unknown")
            if observed is None and execution_id is not None:
                p["unknown_attempts"] += 1
                if limited:
                    # Uncertain dispatch/accounting cannot authorize another paid-risk
                    # execution. No automatic clearance on restart or quota reset.
                    p["accounting_blocked"] = True
            if observed is not None:
                for k,v in observed.items():
                    p["observed"][k] = p["observed"].get(k,0)+v
                    if k in d["caps"] and v > d["caps"][k]:
                        p["overrun"] = True
                        p["charged"][k] += v-d["caps"][k]
                if limited and "tokens" not in observed:
                    p["token_unknown_attempts"] = p.get("token_unknown_attempts",0)+1
            # Never refund reserved upper bounds, even on cancellation. Require
            # fresh account quota after every release; no silent replay.
            a = self._account(d["provider"],d["account"])
            s["invalid"][a] = max(self._now(),s["invalid"].get(a,0))
            pi = s.setdefault("percent_invalid", {})
            pi[a] = max(self._now(), pi.get(a,0))
            j.update(state=status, receipt_id=receipt_id, usage_id=usage_id, observed=observed)
            s["active"] = None
            return status
        return self._mutate("finish", data, request_id, expected_revision, evidence, change)

    def reconcile_usage(self, attempt_id, receipt_id, usage_id, observed, *,
                        request_id, expected_revision, evidence):
        """Explicit verified late accounting for a terminal limited attempt.
        Never replay execution, refund reservation, or change original receipt.
        Verifier attests exact same terminal/usage identity and no paid route.
        """
        data = {"attempt_id": ident(attempt_id), "receipt_id": ident(receipt_id),
                "usage_id": ident(usage_id), "observed": self._observed(observed)}
        def change(s):
            j = s["jobs"][attempt_id]
            d = j["spec"]
            if ("activation" not in d or j["state"] not in TERMINAL
                    or not j.get("execution_id") or j.get("receipt_id") != receipt_id
                    or j.get("observed") is not None or j.get("usage_id") not in (None, usage_id)
                    or any(x is not j and x.get("usage_id") == usage_id for x in s["jobs"].values())):
                raise PermissionError("late settlement binding")
            values = data["observed"]
            if not set(d["caps"]) <= set(values) <= set(d["caps"]) | {"tokens"}:
                raise ValueError("incomplete receipt")
            p = s["projects"][d["project_id"]]
            for k,v in values.items():
                p["observed"][k] = p["observed"].get(k,0)+v
                if k in d["caps"] and v > d["caps"][k]:
                    p["overrun"] = True
                    p["charged"][k] += v-d["caps"][k]
            if "tokens" not in values:
                p["token_unknown_attempts"] = p.get("token_unknown_attempts",0)+1
            j.update(observed=values, usage_id=usage_id, late_settled=True)
            p["accounting_blocked"] = any(
                x["spec"]["project_id"] == d["project_id"] and "activation" in x["spec"]
                and x["state"] in TERMINAL and x.get("execution_id") is not None
                and x.get("observed") is None for x in s["jobs"].values())
            # Historical unknown_attempts is intentionally not decremented.
            a = self._account(d["provider"],d["account"])
            pi = s.setdefault("percent_invalid", {})
            pi[a] = max(self._now(), pi.get(a,0))
            s["invalid"][a] = max(self._now(), s["invalid"].get(a,0))
            return "settled"
        return self._mutate("reconcile_usage", data, request_id, expected_revision, evidence, change)

    def quarantine(self, attempt_id, reservation_id, *, request_id, expected_revision, evidence):
        data = {"attempt_id": ident(attempt_id), "reservation_id": ident(reservation_id)}
        def change(s):
            j = self._active_job(s, attempt_id, reservation_id)
            j["state"] = "quarantined"
            return "quarantined"
        return self._mutate("quarantine", data, request_id, expected_revision, evidence, change)

    def recovery_record(self):
        """Trusted internal restart reconciliation only; never call from UI.
        Active reservation persists until exact verified finish; no timeout replay.
        """
        with self._db() as c:
            s = self._load(c)
            return None if s["active"] is None else s["jobs"][s["active"]]

    def policy_snapshot(self, project_id, *, attempt_id=None, command_id=None, spec=None):
        """Private exact binding read. Never expose to IPC or use as a grant."""
        ident(project_id)
        with self._db() as c:
            s = self._load(c)
            j = s["jobs"].get(attempt_id) if attempt_id is not None else None
            if j is not None and j["spec"]["project_id"] != project_id:
                raise PermissionError("attempt project mismatch")
            return {"revision": s["revision"], "campaign": s["projects"].get(project_id),
                    "job": j, "active": s["active"],
                    "command": s["commands"].get(command_id) if command_id is not None else None,
                    "quota": self._quota_ok(s, spec) if spec is not None and project_id in s["projects"] else None}

    def status(self):
        """Read-only redacted T022-compatible projection; no lease or account IDs."""
        with self._db() as c:
            s = self._load(c)
            projects = {pid: {"remaining": {k: max(0,v-p["charged"].get(k,0)) for k,v in p["limits"].items()},
                              "observed": p["observed"], "unknown_attempts": p["unknown_attempts"],
                              "paused": p["paused"], "overrun": p["overrun"],
                              "policy_mode": self._mode(p), "hard_limits": p["limits"],
                              "charged": p["charged"],
                              "active_reserved": (s["jobs"][s["active"]]["spec"]["caps"]
                                                  if s["active"] is not None and
                                                  s["jobs"][s["active"]]["spec"]["project_id"] == pid else {}),
                              "accounting_blocked": p.get("accounting_blocked",False),
                              "token_unknown_attempts": p.get("token_unknown_attempts",0)}
                        for pid,p in s["projects"].items()}
            quotas = []
            aliases = {a: i+1 for i,a in enumerate(sorted(set(s["observations"]) | set(s["blocked_accounts"])))}
            for a,q in sorted(s["observations"].items()):
                for index,w in enumerate(q["windows"].values(),1):
                    usable = (a not in s["blocked_accounts"] and q["observed"] > s["invalid"].get(a,0)
                              and 0 <= self._now()-q["observed"] <= self.ttl
                              and all(self._now() < x["reset"] for x in q["windows"].values()))
                    quotas.append({"pool": "account-"+str(aliases[a])+"/window-"+str(index),
                                   "provider": json.loads(a)[0], "unit": w["unit"], "usable": usable,
                                   "remaining": w["remaining"] if usable else None, "reset": w["reset"], "observed": q["observed"],
                                   "reason": s["blocked_accounts"].get(a, "absolute" if usable else "stale")})
            for a,reason in sorted(s["blocked_accounts"].items()):
                if s["advisory"].get(a):
                    for index,w in enumerate(s["advisory"][a],1):
                        fresh = (0 <= self._now()-w["observed"] <= self.ttl and
                                 (w["reset"] is None or self._now() < w["reset"]))
                        quotas.append({"pool": "account-"+str(aliases[a])+"/advisory-"+str(index),
                                       "provider": json.loads(a)[0], "unit": "percent",
                                       "usable": False, "reason": reason if fresh else "stale_percent",
                                       "remaining_percent": w["remaining_percent"] if fresh else None,
                                       "limited_advisory": bool(reason == "percent_only" and fresh and
                                           s.get("percent_observations", {}).get(a, {}).get("observed",0)
                                           > s.get("percent_invalid", {}).get(a,0) and
                                           all(x["remaining_percent"] > 0 and self._now() < x["reset"]
                                               for x in s.get("percent_observations",{}).get(a,{}).get("windows",[]))),
                                       "observed": w["observed"], "reset": w["reset"],
                                       "window_minutes": w.get("duration")})
                elif a not in s["observations"]:
                    quotas.append({"pool": "account-"+str(aliases[a])+"/unavailable",
                                   "provider": json.loads(a)[0], "unit": "unknown",
                                   "usable": False, "reason": reason})
            return {"revision": s["revision"], "runtime_max_parallel": 1,
                    "budget_remaining": {}, "projects": projects, "quota": quotas,
                    "active": s["active"] is not None,
                    "jobs": [{"id": aid, "state": j["state"], "priority": j["spec"]["priority"],
                              "unit": "tokens" if "tokens" in j["spec"]["caps"] else "time_seconds",
                              "cost": j["spec"]["caps"].get("tokens", j["spec"]["caps"].get("time_seconds")),
                              "policy_mode": self._mode(s["projects"][j["spec"]["project_id"]]),
                              "hard_caps": j["spec"]["caps"],
                              "token_target": j["spec"].get("activation",{}).get("token_target"),
                              "reserved": s["active"] == aid,
                              "observed": j.get("observed"),
                              "not_before": j["spec"]["not_before"],
                              "reason": self._reason(s,j) if j["state"]=="queued" else j["state"]}
                             for aid,j in sorted(s["jobs"].items())]}
