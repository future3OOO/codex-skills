"""Atomic repository-scoped workflow state primitives."""
from __future__ import annotations

import contextlib
from contextvars import ContextVar
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

import fcntl

from .repo_identity import RepoIdentity
from . import codex_home as codex_home, secure_dir, state_root  # codex_home: re-exported for this Module's importers

DOC_SUFFIXES = {".md", ".markdown", ".rst", ".adoc"}
SCRATCH_PARTS = {"scratchpad", ".scratch", ".gitnexus"}
_STAT_FLAGS = ("-c", "core.trustctime=true", "-c", "core.checkStat=default")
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
        cmd = next((a for i, a in enumerate(args) if not a.startswith("-") and (i == 0 or args[i - 1] != "-c")), args[0])
        raise OSError(f"git {cmd} timed out after {exc.timeout} seconds") from exc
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


def _git_common_dir(root: Path) -> Path:
    dot_git = root / ".git"
    if dot_git.is_file():
        first = dot_git.read_text(encoding="utf-8", errors="surrogateescape").splitlines()[0]
        if first.startswith("gitdir:"):
            git_dir = Path(first[7:].strip())
            if not git_dir.is_absolute():
                git_dir = (root / git_dir).resolve()
            commondir = git_dir / "commondir"
            if commondir.is_file():
                common = Path(commondir.read_text(encoding="utf-8", errors="surrogateescape").strip())
                return (git_dir / common).resolve() if not common.is_absolute() else common
            return git_dir
    return dot_git


def _conversion_paths(identity: RepoIdentity) -> tuple[list[Path], list[Path]]:
    root = Path(identity.root)
    common = _git_common_dir(root)
    xdg = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    config_paths = [common / "config", Path.home() / ".gitconfig", xdg / "git" / "config"]
    if not os.environ.get("GIT_CONFIG_NOSYSTEM"):
        config_paths.append(Path("/etc/gitconfig"))
    attr_paths = [common / "info" / "attributes", xdg / "git" / "attributes", root / ".gitattributes"]
    if not os.environ.get("GIT_ATTR_NOSYSTEM"):
        attr_paths.append(Path("/etc/gitattributes"))
    return config_paths, attr_paths


def _directory_feeds_index(identity: RepoIdentity, directory: Path) -> bool:
    """Git status cannot see new ignore rules for staged additions or conversions on stat-clean files."""
    configs, attrs = _conversion_paths(identity)
    info, user, *_ = attrs
    paths = [*configs, *attrs, info.with_name("exclude"), user.with_name("ignore")]
    data = _git(identity, "config", "--null", "--show-origin", "--path", "--get-regexp",
                r"^core\.(attributesfile|excludesfile)$", accepted=(0, 1)).split(b"\0")
    root = Path(identity.root)
    for origin, setting in zip(data[::2], data[1::2]):
        paths.append(root / os.fsdecode(setting.partition(b"\n")[2]))
        if origin.startswith(b"file:"):
            paths.append(root / os.fsdecode(origin[5:]))
    return any(path.is_relative_to(directory) or Path(os.path.realpath(path)).is_relative_to(directory) for path in paths)


def _conversion_stat_stamp(identity: RepoIdentity) -> tuple[str | None, list[Path]]:
    """Stat-only fingerprint of Git config/attribute inputs (zero file opens on cache hit)."""
    if os.environ.get("GIT_ATTR_SOURCE"):
        return None, []
    config_paths, attr_paths = _conversion_paths(identity)
    digest = hashlib.sha256()
    for key, val in sorted((k, v) for k, v in os.environ.items() if k.startswith(("GIT_CONFIG", "GIT_ATTR"))):
        digest.update(f"E:{key}={val}\0".encode("utf-8", "surrogateescape"))
    for prefix, path in (*((b"C", p) for p in config_paths), *((b"A", p) for p in attr_paths)):
        try:
            st = path.stat()
        except OSError:
            digest.update(prefix + f":{path}:-\0".encode("utf-8", "surrogateescape"))
        else:
            digest.update(prefix + f":{path}:{st.st_mtime_ns}:{st.st_size}:{st.st_ctime_ns}:{st.st_ino}\0".encode("utf-8", "surrogateescape"))
    return digest.hexdigest(), config_paths


def _configs_cacheable(config_paths: list[Path]) -> bool:
    for path in config_paths:
        try:
            lower = path.read_bytes().lower()
        except OSError:
            continue
        if b"attributesfile" in lower or b"attr.tree" in lower or b"[attr]" in lower or b"include" in lower:
            return False
    return True


def _save_scratch_index(source: Path, target: Path, meta_path: Path, stamp: str | None, tree: str) -> None:
    """Atomically publish the stat-carrying scratch index without fsync overhead; readers see a whole file or nothing."""
    if stamp is None:
        return
    try:
        secure_dir(target.parent)
        descriptor, name = tempfile.mkstemp(prefix=f".{target.name}.", dir=target.parent)
        temporary = Path(name)
        try:
            os.fchmod(descriptor, 0o600)
            st = source.stat()
            with os.fdopen(descriptor, "wb") as dst, source.open("rb") as src:
                shutil.copyfileobj(src, dst, 65536)
            os.utime(temporary, ns=(st.st_atime_ns, st.st_mtime_ns))
            pub_st = temporary.stat()
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
        meta_bytes = f"{pub_st.st_ino} {pub_st.st_mtime_ns} {pub_st.st_size}\n{stamp}\n{tree}\n".encode("ascii")
        md, mname = tempfile.mkstemp(prefix=f".{meta_path.name}.", dir=meta_path.parent)
        mtemp = Path(mname)
        try:
            os.fchmod(md, 0o600)
            with os.fdopen(md, "wb") as handle:
                handle.write(meta_bytes)
            os.replace(mtemp, meta_path)
        finally:
            mtemp.unlink(missing_ok=True)
    except OSError:
        pass


def _write_candidate_tree(identity: RepoIdentity) -> str:
    handle = tempfile.NamedTemporaryFile(prefix="workflow-candidate-index-", delete=False)
    handle.close()
    index_path = Path(handle.name)
    scope = _EXECUTION.get()
    if scope is not None:
        scope["resources"].callback(index_path.unlink, missing_ok=True)
    state_dir = repo_state_dir(identity)
    cached = state_dir / "scratch-index"
    meta_path = state_dir / "scratch-index.meta"
    stamp, config_paths = _conversion_stat_stamp(identity)
    seeded, prev_tree = False, None
    try:
        if stamp is not None and cached.is_file():
            st = cached.stat()
            lines = meta_path.read_text(encoding="ascii").splitlines() if meta_path.is_file() else []
            if (st.st_size > 0 and len(lines) == 3
                    and lines[0] == f"{st.st_ino} {st.st_mtime_ns} {st.st_size}"
                    and lines[1] == stamp):
                shutil.copy2(cached, index_path)
                seeded, prev_tree = True, lines[2]
    except OSError:
        index_path.unlink(missing_ok=True)
    if not seeded and stamp is not None and not _configs_cacheable(config_paths):
        stamp = None
    env = {"GIT_INDEX_FILE": handle.name}
    step = "read-tree"
    try:
        while True:
            step = "read-tree"
            if seeded:
                try:
                    # --reset keeps cached stat entries for files unchanged from HEAD even when tracked or non-HEAD
                    # entries are dirty in the worktree, while dropping non-HEAD paths so changed .gitignore rules stick.
                    _git(identity, *_STAT_FLAGS, "read-tree", "--reset", "HEAD", env=env)
                except RuntimeError:
                    index_path.unlink(missing_ok=True)
                    seeded = False
            if not seeded:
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
            _git(identity, *_STAT_FLAGS, "add", "-A", ".", env=env)
            step = "write-tree"
            tree = _git(identity, "write-tree", env=env).decode("utf-8").strip()
            if (seeded and prev_tree is not None and tree != prev_tree
                    and any(p == ".gitattributes" or p.endswith("/.gitattributes") for p in changed_paths(identity, prev_tree, tree))):
                index_path.unlink(missing_ok=True)
                seeded, prev_tree = False, None
                continue
            break
        _save_scratch_index(index_path, cached, meta_path, stamp, tree)
        if scope is not None:
            scope.setdefault("indices", {})[identity.root] = handle.name
        return tree
    except RuntimeError as exc:
        raise OSError(f"candidate capture failed at git {step}: {exc}") from exc
    finally:
        if scope is None:
            index_path.unlink(missing_ok=True)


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
    return _staged_changes(identity) is not None


def _staged_changes(identity: RepoIdentity) -> list[bytes] | None:
    """Status against the captured index, or None on worktree drift."""
    env = {**os.environ, "GIT_INDEX_FILE": _EXECUTION.get()["indices"][identity.root]}
    checked = subprocess.run(
        ["git", "-C", str(identity.root), *_STAT_FLAGS, "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=normal", "--ignore-submodules=dirty"],
        env=env, capture_output=True, check=False,
    )
    if checked.returncode != 0:
        raise OSError(checked.stderr.decode("utf-8", "replace"))
    entries = checked.stdout.split(b"\0")
    return entries if all(entry[1:2] == b" " for entry in entries if entry) else None


@contextlib.contextmanager
def replacing_ignored_directory(identity: RepoIdentity, directory: Path):
    """Reuse the capture unless replacing a self-ignoring directory changes the checkout or its Git inputs."""
    replacing = os.path.lexists(directory)
    # Check before moving an old directory: even the configuration can disappear with it.
    affected = replacing and _directory_feeds_index(identity, directory)
    yield
    # A new ignore file can only hide additions, so clean starts need no config query.
    if affected or (changes := _staged_changes(identity)) is None or (
            not replacing and any(row.startswith(b"A") for row in changes) and _directory_feeds_index(identity, directory)):
        _EXECUTION.get()["candidates"].pop(identity.root)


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
