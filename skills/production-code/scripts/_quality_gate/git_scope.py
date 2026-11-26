from __future__ import annotations

import subprocess
from pathlib import Path

from hooks.lib.repo_identity import RepoIdentityError, resolve_repo_identity
from hooks.lib.state_store import _active_candidate_tree


def git_read(repo: Path, args: list[str]) -> tuple[str, str]:
    """Output and the failure reason ("" on success). One place runs Git and
    interprets its exit status, so failure-reporting and absence-tolerating
    callers cannot drift."""
    res = subprocess.run(
        ["git", *args],
        cwd=repo,
        encoding="utf-8",
        # Path bytes need not be valid UTF-8, and a lossy decode makes the blob
        # unaddressable. surrogateescape round-trips back through the argument
        # encoding, so a path Git reports can always be read again.
        errors="surrogateescape",
        # No git child here consumes stdin, and mktree would otherwise block on
        # an inherited open terminal the first time a repository has no HEAD.
        stdin=subprocess.DEVNULL,
        capture_output=True,
    )
    if res.returncode != 0:
        return "", res.stderr.strip() or str(res.returncode)
    return res.stdout, ""


def _parse_diff(raw: str) -> dict[str, object]:
    """Each changed path's base and candidate blob, the new-to-old rename map,
    its line counts and the patch, from one -z transport: --raw records, then
    --numstat records, then, after an empty field, the patch.

    A rename record names the old then the new path. Entries, hunks and counts
    key on the new path; the base text lives at the old one, which is what keeps
    a pure rename from reading as new content. Git writes "-" counts for a file
    it treats as binary: such a path is recorded as binary, with no counts invented.
    """
    blobs, renamed, counts, binary, special = {}, {}, {}, set(), set()
    fields = iter(raw.split("\0"))
    for field in fields:
        if field.startswith(":"):
            old_mode, new_mode, old, new, status = field[1:].split()
            source = next(fields)
            path = next(fields) if status.startswith("R") else source
            for side, mode, name in ((0, old_mode, source), (1, new_mode, path)):
                if mode in {"160000", "040000"}:
                    special.add((side, name))
            if "040000" not in (old_mode, new_mode):
                blobs[path] = old, new
                if source != path:
                    renamed[path] = source
        elif not field:
            break
        else:
            added, deleted, path = field.split("\t", 2)
            if not path:
                next(fields, "")
                path = next(fields, "")
            if "-" in (added, deleted):
                binary.add(path)
            else:
                counts[path] = int(added), int(deleted)
    return {"blobs": blobs, "renamed": renamed, "counts": counts, "binary": binary, "special": special,
            "raw_diff": "\0".join(fields)}


def _resolve_base(repo: Path, base_ref: str | None, git_paths: tuple[str, ...]) -> tuple[str, str, list[str], dict[str, str]]:
    """The one base commit for the comparison: (sha, source, errors, the
    caller's git paths resolved by the same rev-parse). The caller Adapter
    selects the base; this module captures the commit it was given. Choosing a
    different one here would drop the very difference the caller asked about."""
    source = "caller" if base_ref else "HEAD"
    out, failure = git_read(repo, ["rev-parse", *(arg for path in git_paths for arg in ("--git-path", path)),
                                   "--verify", f"{base_ref or 'HEAD'}^{{commit}}"])
    if not failure:
        *located, sha = out.splitlines()
        return sha, source, [], dict(zip(git_paths, located))
    if base_ref:
        return "", source, [f"base-ref not found: {base_ref}"], {}
    empty, failure = git_read(repo, ["mktree"])
    return ("", source, ["cannot resolve an empty base tree"], {}) if failure else (empty.strip(), source, [], {})


def _capture_worktree(repo: Path, identity) -> tuple[str, list[str]]:
    """Capture the worktree as one tree OID, or report why it was unstable."""
    try:
        return _active_candidate_tree(identity or resolve_repo_identity(repo)), []
    except (OSError, RepoIdentityError) as exc:
        return "", [str(exc)]


def _diff_scope(repo: Path, base: str, tree: str) -> tuple[dict[str, object], list[str]]:
    """The evaluated diff from one Git call, plus the reads that failed to produce it.

    The diff belongs to the gate, not to repository configuration: an external
    driver or textconv filter could empty the textual patch, so both are off. A
    non-zero exit becomes a recorded gap rather than an empty string that reads
    as "no change". An unreadable blob fails the patch and counts while the
    tree-level records still read, so the records alone are read again. Rename
    detection and its search budget are pinned with -M -l1000 so evaluation does
    not depend on repository diff configuration; past the budget Git degrades to
    delete-plus-add deterministically.
    """
    diff = ["diff", "-M", "-l1000", "--no-ext-diff", "--no-textconv", "-t", "--raw", "--no-abbrev", "-z", base, tree]
    raw, failure = git_read(repo, [*diff, "--numstat", "--unified=0", "--no-color"])
    errors: list[str] = []
    if failure:
        errors = [f"diff unified read failed: {failure}", f"diff numstat read failed: {failure}"]
        raw, failure = git_read(repo, diff)
        if failure:
            errors.insert(0, f"diff name-status read failed: {failure}")
    return _parse_diff(raw), errors


def collect_scope(repo: Path, base_ref: str | None, *, staged_only: bool = False, identity=None,
                  git_paths: tuple[str, ...] = ()) -> dict[str, object]:
    """One collection flow: resolve the base, capture the candidate tree, diff
    the captured pair. `staged_only` selects the capture strategy — the exact
    Git index instead of a worktree snapshot — not a second collection path.
    `git_paths` ride on the base's rev-parse; scope["git_paths"] holds those resolved."""
    source = "index" if staged_only else "worktree-snapshot"
    unresolved = f"index-tree:{base_ref}...unresolved" if staged_only else f"commit-range:{base_ref}...worktree"
    if staged_only and not base_ref:
        return _scope("", "caller", "index-tree:unresolved", ["staged-only mode requires --base-ref"], source)
    base, base_source, errors, located = _resolve_base(repo, base_ref, git_paths)
    if errors:
        return _scope("", base_source, unresolved, errors, source)
    if staged_only:
        # Capture the tree, then diff the captured tree, not the live index:
        # `--cached` re-reads whatever is staged now, so a concurrent stage could
        # be evaluated as if it were the candidate that gets authorised.
        tree = git_read(repo, ["write-tree"])[0].strip()
        capture_errors = [] if tree else ["git write-tree failed"]
    else:
        tree, capture_errors = _capture_worktree(repo, identity)
    if capture_errors:
        return _scope(base, base_source, unresolved if staged_only else f"commit-range:{base}...worktree", capture_errors, source,
                      git_paths=located)
    diff, errors = _diff_scope(repo, base, tree)
    return _scope(base, base_source, f"index-tree:{base[:12]}...{tree[:12]}" if staged_only
                  else f"commit-range:{base[:12]}...worktree-snapshot", errors, source, tree, diff, git_paths=located)


def _scope(
    base_commit: str,
    base_source: str,
    changed_scope: str,
    errors: list[str],
    candidate_source: str,
    candidate_tree: str = "",
    diff: dict[str, object] | None = None,
    git_paths: dict[str, str] | None = None,
) -> dict[str, object]:
    return {
        "base_commit": base_commit,
        "base_source": base_source,
        "changed_scope": changed_scope,
        **(diff or _parse_diff("")),
        "errors": errors,
        "candidate_source": candidate_source,
        "candidate_tree": candidate_tree,
        "git_paths": git_paths or {},
    }
