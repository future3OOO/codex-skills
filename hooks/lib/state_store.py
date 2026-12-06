"""Atomic repository-scoped workflow state primitives."""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import importlib.util
import json
import os
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from types import ModuleType
from typing import Iterator

import fcntl

from .repo_identity import RepoIdentity
from . import codex_home as codex_home, secure_dir, state_root  # codex_home: re-exported for this Module's importers

_PATH_POLICY_FILE = (
    Path(__file__).resolve().parents[2]
    / "skills" / "production-code" / "scripts" / "_quality_gate" / "path_policy.py"
)
_path_policy: ModuleType | None = None

DOC_SUFFIXES = {".md", ".markdown", ".rst", ".adoc"}
SCRATCH_PARTS = {"scratchpad", ".scratch", ".gitnexus"}
_EXECUTION = ContextVar("comparison_execution", default=None)


@contextlib.contextmanager
def comparison_scope():
    if _EXECUTION.get() is not None:
        yield _EXECUTION.get()
        return
    with tempfile.TemporaryDirectory(prefix="workflow-comparison-") as temporary, contextlib.ExitStack() as resources:
        scope = {"root": Path(temporary), "sources": {}, "inputs": {}, "objects": {}, "cancel": threading.Event(),
                 "pool": None, "first": {}, "resources": resources, "reader": None, "samples": {}}
        token = _EXECUTION.set(scope)
        try:
            yield scope
        finally:
            try:
                scope["cancel"].set()
                if scope["pool"] is not None:
                    scope["pool"].shutdown(wait=True, cancel_futures=True)
                if finish := scope.get("finish"):
                    finish()
            finally:
                _EXECUTION.reset(token)


def repo_state_dir(identity: RepoIdentity) -> Path:
    return secure_dir(state_root() / identity.key)


def atomic_write_bytes(path: Path, value: bytes) -> None:
    secure_dir(path.parent)
    descriptor, name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    temporary = Path(name)
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(value)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        path.chmod(0o600)
    finally:
        temporary.unlink(missing_ok=True)


def atomic_write_json(path: Path, value: object) -> None:
    atomic_write_bytes(path, (json.dumps(value, sort_keys=True, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))


@contextlib.contextmanager
def _flock(path: Path, *, blocking: bool = True) -> Iterator[bool]:
    """Hold this lock file's exclusive flock, yielding whether it was acquired.

    One implementation for every holder, so a second caller cannot serialize on
    a different contract. Non-blocking callers get False rather than an
    exception, and the file is never unlinked: releasing by unlink would let a
    waiting writer lock a fresh inode at the same path and lose exclusion.
    """
    handle = os.open(path, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        if not blocking:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                yield False
                return
        else:
            fcntl.flock(handle, fcntl.LOCK_EX)
        yield True
    finally:
        os.close(handle)


def read_json(path: Path) -> dict[str, object] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git(
    identity: RepoIdentity,
    *args: str,
    stdin: bytes | None = None,
    env: dict[str, str] | None = None,
    accepted: tuple[int, ...] = (0,),
) -> bytes:
    try:
        result = subprocess.run(
            ["git", "-C", str(identity.root), *args],
            input=stdin,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=30,
            check=False,
            env={**os.environ, **env} if env else None,
        )
    except subprocess.TimeoutExpired as exc:
        raise OSError(f"git {args[0]} timed out after {exc.timeout} seconds") from exc
    if result.returncode not in accepted:
        message = (result.stderr or result.stdout or b"git command failed").decode("utf-8", errors="replace").strip()
        raise RuntimeError(message)
    return result.stdout


@contextlib.contextmanager
def blob_reader(repo: Path):
    """One native Git object stream, reusable across bounded reads."""
    with subprocess.Popen(["git", "cat-file", "--batch"], cwd=repo, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        assert process.stdin is not None and process.stdout is not None
        lock = threading.Lock()
        def read(oid: str, *, kind: bytes = b"blob") -> bytes | None:
            with lock:
                try:
                    process.stdin.write((oid + "\n").encode("ascii"))
                    process.stdin.flush()
                    header = process.stdout.readline().split()
                    if len(header) != 3:
                        return None
                    size = int(header[2])
                    data = process.stdout.read(size)
                    return data if len(data) == size and process.stdout.read(1) == b"\n" and header[1] == kind else None
                except BrokenPipeError:
                    return None
        try:
            yield read
        finally:
            process.stdin.close()
            process.stdout.close()




def read_blobs(repo: Path, objects: list[str]) -> dict[str, str | None]:
    """Read selected immutable blobs through the shared object reader."""
    if not objects:
        return {}
    with blob_reader(repo) as read:
        return {oid: data.decode("utf-8", "surrogateescape") if (data := read(oid)) is not None else None
                for oid in dict.fromkeys(objects)}


def _write_candidate_tree(identity: RepoIdentity) -> str:
    handle = tempfile.NamedTemporaryFile(prefix="workflow-candidate-index-", delete=False)
    handle.close()
    scope = _EXECUTION.get()
    if scope is not None:
        scope["resources"].callback(Path(handle.name).unlink, missing_ok=True)
    env = {"GIT_INDEX_FILE": handle.name}
    step = "read-tree"
    try:
        try:
            _git(identity, "read-tree", "HEAD", env=env)
        except RuntimeError:
            # Normal HEAD needs no existence probe. Preserve the empty seed
            # fallback for unresolvable HEAD; a valid HEAD's seed failure refuses.
            try:
                _git(identity, "rev-parse", "--verify", "HEAD^{commit}")
            except RuntimeError:
                _git(identity, "read-tree", "--empty", env=env)
            else:
                raise
        step = "add"
        _git(identity, "add", "-A", ".", env=env)
        step = "write-tree"
        tree = _git(identity, "write-tree", env=env).decode("utf-8").strip()
        if scope is not None:
            scope.setdefault("indices", {})[identity.root] = handle.name
        return tree
    except RuntimeError as exc:
        raise OSError(f"candidate capture failed at git {step}: {exc}") from exc
    finally:
        if scope is None:
            Path(handle.name).unlink(missing_ok=True)


@comparison_scope()
def active_candidate_tree(identity: RepoIdentity) -> str:
    scope = _EXECUTION.get()
    if identity.root in scope.setdefault("candidates", {}):
        return scope["candidates"][identity.root]
    first = _write_candidate_tree(identity)
    scope["candidates"][identity.root] = first
    if not _candidate_matches(identity, first):
        del scope["candidates"][identity.root]
        raise OSError("candidate capture drift: worktree changed during capture")
    return first


_active_candidate_tree = active_candidate_tree


def _candidate_matches(identity: RepoIdentity, expected: str) -> bool:
    scope = _EXECUTION.get()
    if scope is None or identity.root not in scope.get("candidates", {}):
        return active_candidate_tree(identity) == expected
    if scope["candidates"][identity.root] != expected:
        return False
    env = {**os.environ, "GIT_INDEX_FILE": scope["indices"][identity.root]}
    checked = subprocess.run(["git", "-C", str(identity.root), "diff", "--quiet", "--no-ext-diff", "--no-textconv", "--ignore-submodules=dirty"],
                             env=env, capture_output=True, check=False)
    if checked.returncode not in {0, 1}:
        raise OSError(checked.stderr.decode("utf-8", "replace"))
    return checked.returncode == 0 and not _git(identity, "ls-files", "--others", "--exclude-standard", "-z", env=env)


def _paths(identity: RepoIdentity, *args: str) -> list[str]:
    return sorted(os.fsdecode(item) for item in _git(identity, *args).split(b"\0") if item)


def analysis_unchanged(identity: RepoIdentity, before: str, after: str) -> bool:
    """Compare real Git inputs for graph reuse; code positions remain significant."""
    try:
        changes = _git(identity, "diff", "--raw", "-z", "--no-abbrev", "--no-renames", before, after).split(b"\0")
        for header, name in zip(changes[::2], changes[1::2]):
            old_mode, new_mode, old_oid, new_oid, status = header.split()
            if old_mode[1:] != new_mode or new_mode not in {b"100644", b"100755"} or status != b"M":
                return False
            if Path(os.fsdecode(name)).suffix.lower() not in DOC_SUFFIXES:
                return False
        return True
    except (OSError, RuntimeError, SyntaxError, UnicodeError, ValueError):
        return False


def is_reviewable_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    p = Path(normalized)
    return not (p.suffix.lower() in DOC_SUFFIXES or bool(set(p.parts) & SCRATCH_PARTS) or normalized.startswith("docs/"))


def changed_paths(identity: RepoIdentity, recorded: str, current: str) -> list[str]:
    """Paths whose content, mode, link target or submodule commit differ between two candidate trees; filtered by
    is_reviewable_path, the one test of whether evidence bound to `recorded` still describes `current`."""
    return [] if recorded == current else _paths(identity, "diff", "--name-only", "--no-renames", "-z", recorded, current)


def drifted_since(identity: RepoIdentity, recorded: str) -> list[str]:
    """Reviewable paths the worktree changed after a run captured `recorded`, read afresh rather than from the scope."""
    if _candidate_matches(identity, recorded):
        return []
    token = _EXECUTION.set(None)  # an uncached capture that leaves the scope's own index untouched
    try:
        current = _write_candidate_tree(identity)
    finally:
        _EXECUTION.reset(token)
    return [path for path in changed_paths(identity, recorded, current) if is_reviewable_path(path)]


def _path_policy_module() -> ModuleType | None:
    global _path_policy
    if _path_policy is None:
        try:
            spec = importlib.util.spec_from_file_location("_workflow_path_policy", _PATH_POLICY_FILE)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
        except (OSError, AttributeError, ImportError, SyntaxError):
            return None
        _path_policy = module
    return _path_policy


def is_test_path(path: str) -> bool:
    """Test inputs by filename; an unavailable policy stays production."""
    module = _path_policy_module()
    return module is not None and module.is_test_path(path.replace("\\", "/"))


def is_governance_path(path: str) -> bool:
    normalized = path.replace("\\", "/")
    return (
        Path(normalized).name in {"AGENTS.md", "CLAUDE.md"}
        or normalized.startswith("skills/")
        or normalized.startswith("docs/agents/")
    )
