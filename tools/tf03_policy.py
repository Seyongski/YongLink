"""Private TF01/TF04 integration port over the existing RuntimeLedger.

No credential/probe calls, grants, writes, provider dispatch or alternate ledger.
A Capability object alone is not trusted: Host's existing verifier must attest
the exact simulation scope and current provider/approval evidence.
"""
import math

from .activation_a03_executors import Capability, ROUTES, ID, SHA

REMEDIATION = {
    "campaign_missing": "Create or review the exact approved project campaign.",
    "invalid_or_conflicting_attempt_campaign": "Review exact campaign, attempt IDs, generation, predecessor and approval scope.",
    "host_policy_facts_missing": "Register the concrete Host policy read port.",
    "host_policy_evidence_unverified": "Verify current scoped human approval and exact provider evidence through Host.",
    "workspace_verified": "Verify the selected workspace and graph scope in Host.",
    "mode_supported": "Qualify the exact provider/model route for the selected policy; do not switch automatically.",
    "policy_verified": "Verify the selected versioned campaign policy and scope.",
    "policy_approval_current": "Obtain explicit current approval for the exact request and bounds.",
    "entitlement_verified": "Verify exact account identity, subscription entitlement and route.",
    "no_paid_fallback": "Prove that API, credit and other paid fallback are disabled.",
    "enforceable_limits_verified": "Prove one request, no hidden retry, tool-free isolation and enforced deadline; token target is advisory.",
    "absolute_quota_required": "Obtain verified absolute remaining quota and hard caps for strict mode; no percent conversion.",
    "quota_missing": "Obtain complete official account-scoped observation under shared authority.",
    "incomplete_percent_windows": "Obtain all applicable official quota windows, remaining percentages and reset times.",
    "complete_percent_windows_required": "Verify complete native percentage windows for the selected route.",
    "fresh_observation_required": "Refresh verified official observation after terminal settlement or expiration.",
    "percent_exhausted": "Wait for official reset and obtain fresh observation; do not reset the project budget.",
    "absolute_units_mismatch": "Verify all official absolute units against exact attempt costs.",
    "absolute_capacity_insufficient": "Reduce approved attempt bounds or wait for verified official capacity.",
    "global_active": "Wait for the active reservation to settle with verified process absence.",
    "global_budget_overrun": "Review verified overrun and reconcile before any new dispatch.",
    "global_accounting_uncertain": "Reconcile exact terminal receipt and usage; never replay.",
    "activation_verifier_unavailable": "Register Host.verify_ledger as the activation verifier on the canonical ledger.",
    "policy_or_capability_expired": "Renew verified capability and explicit scoped approval.",
    "campaign_blocked": "Review paused or blocked campaign through Host.",
    "scheduled": "Wait until the approved schedule permits dispatch.",
    "blocked_budget": "Review remaining project request/time/hard-token budget; no quota conversion.",
    "insufficient_approval_time": "Approve a bounded interval that fits the capability and approval expiry.",
    "higher_priority_attempt": "Respect the existing serial ledger priority.",
    "ambiguous_shared_pool": "Resolve verified account aliases and official pool ownership; do not bypass the ledger.",
    "pool_mapping_changed": "Reconcile official pool/window mapping before another dispatch.",
    "stale_or_conflicting": "Obtain a newer consistent observation from the exact account.",
}


def capability_facts(spec, capability, *, route_available, workspace_verified,
                     policy_verified, approval_current, now):
    """Map TF02 Capability without promoting labels, percentages or estimates.

    Caller supplies independently verified workspace/policy/approval diagnostics.
    Positive flags are usable only after RuntimeLedger's trusted scope verifier.
    Current TF02 transports explicitly reject hard token caps.
    """
    facts = dict(workspace_verified=workspace_verified is True,
                 policy_verified=policy_verified is True,
                 policy_approval_current=approval_current is True,
                 mode_supported=False, entitlement_verified=False,
                 no_paid_fallback=False, enforceable_limits_verified=False)
    if not isinstance(capability, Capability) or not isinstance(spec, dict):
        return facts
    c = capability
    activation = spec.get("activation")
    caps = spec.get("caps")
    route = ROUTES.get(c.provider)
    exact = (route is not None and route[1] is not None and c.auth_mode == route[1]
             and c.identity == tuple(spec.get(k) for k in ("provider", "account", "model"))
             and all(v is True for v in (c.authenticated, c.listed, c.runnable,
                                        c.verified, c.identity_verified))
             and isinstance(c.expires_at, (int, float)) and not isinstance(c.expires_at, bool)
             and math.isfinite(c.expires_at) and now < c.expires_at
             and isinstance(c.observation_id, str) and ID.fullmatch(c.observation_id) is not None
             and isinstance(c.qualification_id, str) and ID.fullmatch(c.qualification_id) is not None
             and (c.provider == "chatgpt" or isinstance(c.binary_sha256, str)
                  and SHA.fullmatch(c.binary_sha256) is not None))
    if not exact:
        return facts
    facts["entitlement_verified"] = c.billing == "subscription" and c.entitlement_verified is True
    facts["no_paid_fallback"] = c.no_paid_fallback_verified is True
    if not isinstance(activation, dict) or not isinstance(caps, dict):
        # No current TF02 route proves strict hard token caps.
        return facts
    try:
        bound = activation.get("capability_sha256") == c.sha256
    except (TypeError, ValueError, OverflowError):
        return facts
    duration = caps.get("time_seconds")
    expiry = activation.get("expires_at")
    facts["mode_supported"] = bool(route_available is True and bound and
        c.provider in ("codex", "antigravity-cli") and c.quota_unit == "percent"
        and type(expiry) is int and now < expiry <= c.expires_at)
    facts["enforceable_limits_verified"] = bool(
        facts["mode_supported"] and c.isolation_verified is True
        and c.no_hidden_retry_verified is True and c.provider_deadline_verified is True
        and type(c.request_limit) is int and c.request_limit == 1
        and type(caps.get("requests")) is int and caps["requests"] == 1
        and type(duration) is int and 5 <= duration <= 900
        and type(c.timeout_limit_seconds) is int and duration <= c.timeout_limit_seconds <= 900
        and now + duration <= min(expiry, c.expires_at)
        and "tokens" not in caps and c.hard_token_cap is None)
    return facts


def simulate_host_policy(ledger, spec, *, capability, route_available,
                         workspace_verified, policy_verified, approval_current,
                         evidence, campaign=None):
    """Concrete private budget.simulate port; return redacted DTO, no side effect.

    TF01 must supply evidence binding the exact capability, independently sourced
    observation, current approval, workspace, request and project campaign. The
    verifier independently recomputes facts and rejects caller-supplied authority.
    """
    facts = capability_facts(spec, capability, route_available=route_available,
        workspace_verified=workspace_verified, policy_verified=policy_verified,
        approval_current=approval_current, now=ledger._now())
    dto = ledger.simulate_policy(spec, facts=facts, evidence=evidence, campaign=campaign)
    dto["reason"] = dto["reason_codes"][0] if dto["reason_codes"] else None
    dto["remediation"] = [
        {"code": code, "action": REMEDIATION.get(code, "Review verified official evidence and Host policy before retrying.")}
        for code in dto["reason_codes"]]
    return dto
