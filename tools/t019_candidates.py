"""Scoped candidate adapter helpers. Never execute candidate code on the host."""
import hashlib
from pathlib import Path
import tempfile

from . import code_candidate, candidate_validation, worktree_review
from .t019_development import hexid


def _scope(repo, branch, base, paths, *, max_paths=5):
    root = Path(repo).resolve(strict=True)
    hexid(base, 40)
    if branch.casefold() in ("main", "master", "head") or not branch:
        raise PermissionError("protected branch")
    if worktree_review.git(root, "symbolic-ref", "--short", "HEAD").decode().strip() != branch:
        raise PermissionError("branch changed")
    if worktree_review.git(root, "rev-parse", "HEAD").decode().strip() != base:
        raise PermissionError("base changed")
    if worktree_review.git(root, "status", "--porcelain", "--untracked-files=normal"):
        raise PermissionError("source dirty")
    if not paths or len(paths) > max_paths or len({p.casefold() for p in paths}) != len(paths):
        raise ValueError("file scope")
    for p in paths:
        worktree_review.check_path(p.encode())
    return root


def propose(repo, branch, base, paths, edits):
    root = _scope(repo, branch, base, paths)
    if not isinstance(edits, list) or any(not isinstance(e, dict) or e.get("path") not in paths for e in edits):
        raise PermissionError("edit outside approval")
    result = code_candidate.generate(root, base, edits)
    if not set(result["files"]) <= set(paths):
        raise PermissionError("patch outside approval")
    return result


def stage(repo, branch, base, paths, patch, *, expected_patch, candidate_root, aggregate=False):
    root = _scope(repo, branch, base, paths, max_paths=30 if aggregate else 5)
    hexid(expected_patch)
    raw = patch.encode("utf-8")
    if hashlib.sha256(raw).hexdigest() != expected_patch:
        raise PermissionError("patch changed")
    if not set(worktree_review.patch_paths(root, raw)) <= set(paths):
        raise PermissionError("patch outside approval")
    # Trusted local temp storage only. Worktree is not a sandbox.
    with tempfile.TemporaryDirectory(prefix="YongLink-t019-patch-") as folder:
        p = Path(folder) / "candidate.patch"
        p.write_bytes(raw)
        result = worktree_review.stage(root, p, approved=True, expected_sha256=expected_patch,
                                       candidate_root=candidate_root)
    _, _, _, actual, files = candidate_validation.identity(root, result["candidate"], base)
    if not set(files) <= set(paths):
        raise PermissionError("actual diff outside approval")
    return dict(result, sha256=actual, proposal_sha256=expected_patch)


def verify(repo, branch, base, paths, candidate, expected_diff, *, aggregate=False):
    root = _scope(repo, branch, base, paths, max_paths=30 if aggregate else 5)
    hexid(expected_diff)
    _, _, diff, actual, files = candidate_validation.identity(root, candidate, base)
    if actual != expected_diff or not set(files) <= set(paths):
        raise PermissionError("candidate changed or outside scope")
    return diff


def prepare_validation(repo, branch, base, paths, candidate, expected_diff, *,
                       python_runtime, profile, dotnet_runtime=None, root=None,
                       containment_verified=False, aggregate=False):
    # This is only preparation. Even a present WindowsSandbox.exe is not proof
    # of isolation. The runtime owner must confirm the actual boundary.
    if containment_verified is not True or not candidate_validation.sandbox_available():
        raise PermissionError("sandbox unavailable or unverified")
    verify(repo, branch, base, paths, candidate, expected_diff, aggregate=aggregate)
    result = candidate_validation.prepare(repo, candidate, base, python_runtime,
                                          profile=profile, dotnet_runtime=dotnet_runtime, root=root)
    if result["sha256"] != expected_diff:
        raise PermissionError("validation candidate changed")
    return result


def merge_approved(repo, branch, base, paths, candidate, expected_diff, *,
                   report, expected_report, profile, human_reviewed=False,
                   containment_verified=False, aggregate=False):
    # Only call from a trusted local merge adapter after exact graph approval.
    # Guest output alone cannot satisfy the human review or containment checks.
    if human_reviewed is not True or containment_verified is not True:
        raise PermissionError("independent human evidence review required")
    hexid(expected_report)
    verify(repo, branch, base, paths, candidate, expected_diff, aggregate=aggregate)
    evidence = candidate_validation.review(repo, candidate, base, report)
    if evidence["profile"] != profile or evidence["report_sha256"] != expected_report:
        raise PermissionError("validation evidence changed")
    _scope(repo, branch, base, paths, max_paths=30 if aggregate else 5)
    return candidate_validation.merge(repo, candidate, base, report, approved=True,
                                      reviewed=True, expected_diff=expected_diff,
                                      expected_report=expected_report)


def parse_edits(text):
    """Strict model text to typed edits; no commands, tools or executable fields."""
    import json
    if not isinstance(text, str) or len(text) > 65536:
        raise ValueError("model response limit")
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError("duplicate JSON field")
            obj[k] = v
        return obj
    data = json.loads(text, object_pairs_hook=unique)
    if not isinstance(data, list) or not 1 <= len(data) <= 12:
        raise ValueError("edit count")
    for e in data:
        if type(e) is not dict or set(e) != {"path", "old", "new"} or any(type(v) is not str for v in e.values()):
            raise ValueError("edit schema")
    return data


def integrate_candidates(repo, branch, base, paths, children, *, candidate_root):
    """Compose verified disjoint actual diffs into a NEW detached candidate.

    Children must be resolved from the trusted RuntimeGraph passed stage/review/
    test receipts by R04, not supplied by a model. No test or merge is performed.
    Each tuple is (candidate path, exact diff SHA, approved task paths).
    """
    root = _scope(repo, branch, base, paths, max_paths=30)
    if not 1 <= len(children) <= 8:
        raise ValueError("child count")
    occupied, seen, patches = set(), set(), []
    for candidate, expected_diff, task_paths in children:
        local = Path(candidate).resolve(strict=True)
        if local in seen:
            raise PermissionError("duplicate candidate")
        seen.add(local)
        diff = verify(root, branch, base, task_paths, local, expected_diff)
        actual = set(worktree_review.patch_paths(root, diff))
        keys = {p.casefold() for p in actual}
        if keys & occupied or not actual <= set(paths):
            raise PermissionError("aggregate conflict or scope")
        occupied.update(keys)
        patches.append(diff)
    combined = b"".join(p if p.endswith(b"\n") else p + b"\n" for p in patches)
    if len(combined) > worktree_review.MAX_PATCH:
        raise ValueError("aggregate patch bound")
    return stage(root, branch, base, paths, combined.decode("utf-8"),
                 expected_patch=hashlib.sha256(combined).hexdigest(),
                 candidate_root=candidate_root, aggregate=True)
