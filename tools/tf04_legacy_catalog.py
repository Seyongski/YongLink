"""Private, explicit one-way import input for the canonical TF01 domain.

No new store, no provider IO, no automatic migration or authority. The original
C# DPAPI file is never changed. Caller must hold exclusive migration ownership,
use a trusted same-user encrypted copy, and commit through the canonical domain.
"""
import hashlib
import json
import re
from pathlib import Path
from .t019_development import _graph_dpapi
from .t023_wiring_facade import reject_private

PLAIN_LIMIT = 2 * 1024 * 1024
CIPHER_LIMIT = 3 * 1024 * 1024

def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate catalog key")
        result[key] = value
    return result

def _guid(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{32}", value) is not None

def read_legacy_catalog(path, *, expected_sha256):
    """Read encrypted catalog copy; preserve exact IDs, source revision and receipts.

    Digests are legacy C# uppercase SHA-256 over its original serialization;
    do not reinterpret them as current public command digests.
    """
    path = Path(path)
    if path.name != "catalog.dpapi":
        raise ValueError("explicit encrypted catalog copy required")
    if not path.exists() and expected_sha256 == hashlib.sha256(b"").hexdigest():
        return {"source_sha256":expected_sha256,"source_revision":0,"projects":{},"legacy_receipts":{}}
    with path.open("rb") as f:
        cipher = f.read(CIPHER_LIMIT + 1)
    sha = hashlib.sha256(cipher).hexdigest()
    if not 0 < len(cipher) <= CIPHER_LIMIT or sha != expected_sha256:
        raise ValueError("catalog copy identity or size")
    raw = _graph_dpapi(cipher, False)
    if not 0 < len(raw) <= PLAIN_LIMIT:
        raise ValueError("catalog plaintext bound")
    state = json.loads(raw, object_pairs_hook=_unique,
                       parse_constant=lambda _: (_ for _ in ()).throw(ValueError("invalid JSON")))
    if not isinstance(state, dict) or set(state) != {"Version","Projects","Receipts"}:
        raise ValueError("legacy catalog schema")
    rev, projects, receipts = (state[k] for k in ("Version","Projects","Receipts"))
    if (type(rev) is not int or not 0 <= rev < 2**63 or not isinstance(projects, dict)
            or not isinstance(receipts, dict) or len(projects)>100 or len(receipts)>4096):
        raise ValueError("legacy catalog bounds")
    for pid, project in projects.items():
        if (not _guid(pid) or not isinstance(project, dict) or project.get("id") != pid
                or project.get("state") != "draft" or project.get("graph_id") is not None
                or type(project.get("revision")) is not int or not 0 <= project["revision"] <= rev):
            raise ValueError("legacy draft identity")
        reject_private(project)
    for rid, receipt in receipts.items():
        if (not isinstance(rid,str) or not rid.strip() or len(rid)>128 or any(ord(c)<32 or 127<=ord(c)<=159 for c in rid) or not isinstance(receipt, dict) or set(receipt) != {"Digest","ProjectId"}
                or receipt["ProjectId"] not in projects
                or not isinstance(receipt["Digest"], str)
                or not re.fullmatch(r"[0-9A-F]{64}", receipt["Digest"])):
            raise ValueError("legacy receipt identity")
    return {"source_sha256":sha,"source_revision":rev,"projects":projects,"legacy_receipts":receipts}

def validate_import_receipt(data, receipt):
    """Validate a private durable canonical import receipt; never mint it."""
    expected = dict(source_sha256=data["source_sha256"],
                    source_revision=data["source_revision"],
                    project_ids=sorted(data["projects"]),
                    receipt_ids=sorted(data["legacy_receipts"]))
    if (not isinstance(receipt, dict) or any(receipt.get(k) != v for k,v in expected.items())
            or type(receipt.get("revision")) is not int or receipt["revision"] < data["source_revision"]
            or receipt.get("committed") is not True):
        raise RuntimeError("canonical import receipt unavailable; no fallback")
    return receipt


def import_legacy_catalog(path, *, expected_sha256, commit):
    """Explicit private migration, through the actual canonical domain transaction.

    commit(snapshot) must preserve all legacy IDs/receipts and return a durable
    exact receipt, reject conflicting import and handle same-source replay.
    """
    data = read_legacy_catalog(path, expected_sha256=expected_sha256)
    return validate_import_receipt(data, commit(data))


def bind_verified_runtime_domain(host, *, original_catalog, backup_catalog,
                                 expected_sha256, catalog_snapshot, workspace_for,
                                 take_consent, cutover_verified, timeout=30,
                                 policy_ttl=600):
    """Private TF01/TF04 production registration, not public IPC.

    The caller owns the same-user private channel and retired-writer proof.
    C# keeps its writer gate while this function runs. No provider IO, no host
    loop, no user-facing grant. Existing TF01 Authority owns the import/CAS.
    """
    from .tf01_domain import bind_production_domain
    from .t023_wiring_facade import READ
    original, backup = Path(original_catalog).resolve(), Path(backup_catalog).resolve()
    if original == backup or not callable(cutover_verified):
        raise ValueError("distinct retained backup and trusted cutover required")
    source = read_legacy_catalog(backup, expected_sha256=expected_sha256)
    if source != read_legacy_catalog(original, expected_sha256=expected_sha256):
        raise ValueError("legacy source and encrypted backup differ")
    marker = original.with_name(original.name + ".runtime-cutover")

    def verified(path):
        if Path(path).resolve() != original:
            return False
        try:
            with marker.open("rb") as f:
                if f.read(65) != expected_sha256.encode("ascii"):
                    return False
            return cutover_verified(original) is True
        except (OSError, ValueError):
            return False

    if not verified(original):
        raise PermissionError("legacy cutover ownership not verified")
    domain, adapter = bind_production_domain(
        host, catalog_snapshot=catalog_snapshot, workspace_for=workspace_for,
        take_consent=take_consent, legacy_catalog=original,
        expected_legacy_sha256=expected_sha256, cutover_verified=verified,
        timeout=timeout, policy_ttl=policy_ttl)
    receipt = validate_import_receipt(source, domain.import_receipt())
    rev = adapter.revision()
    # Receipt recovery must be a real registered read; a partial service must
    # not replace the legacy domain. Native dispatch may remain disabled.
    caps = adapter.capabilities()
    if not all(caps.get(k) is True for k in
               ("project.list","project.get","agents.list","command.get")):
        raise RuntimeError("complete canonical receipt/read domain unavailable")
    if rev != adapter.revision() or rev < receipt["revision"]:
        raise RuntimeError("registration revision changed")
    registration = dict(receipt, protocol=1, revision=rev,
                        catalog_committed=True, read_actions=sorted(READ))
    # Return only over private authenticated handshake, never handle_runtime.
    return domain, adapter, registration
