"""Execute and verify retained case commands against immutable Git source trees."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
import fnmatch
from functools import lru_cache, partial
import hashlib
import json
import math
import os
from pathlib import Path
import re
import shlex
import shutil
import stat
from statistics import median
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
from typing import Callable, TypeVar

from . import SESSION_LOG, behavior_map, secure_dir
from ._workflow_db import WorkflowError, cached_arms, evidence_write, read_active, read_evidence
from .command_runner import (
    MAX_CAPTURE,
    _tail,
    case_environment,
    join_streams,
    parse_case_command,
    run as _run,
    run_entry as _run_entry,
)
from .repo_identity import CanonicalRoot, RepoIdentity
from .state_store import (
    _EXECUTION,
    _flock,
    _git,
    active_candidate_tree,
    blob_reader,
    comparison_scope,
    is_test_path,
    repo_state_dir,
)

JsonObject = dict[str, object]
_Input = TypeVar("_Input")
MAX_CASE_SECONDS = 30.0
SESSION_SECONDS = 300.0  # limit for a case that runs a real model session


class Unstartable(WorkflowError):
    """A case command the runner cannot start by its words alone: refused where written."""


def scratch_path(identity: RepoIdentity, state: JsonObject | None = None) -> str | None:
    """The active pass's scratch directory, kept with its execution trees until the next pass begins."""
    active = state if state is not None else read_active(identity)
    wid = active.get("workflowId") if isinstance(active, dict) else None
    if not isinstance(wid, str) or not wid.strip():
        return None
    return str(repo_state_dir(identity) / "execution-trees" / wid / "scratch")


@lru_cache(maxsize=128)
def _changed_entries(identity: RepoIdentity, before: str, after: str) -> dict[str, tuple[str, str]]:
    raw = _git(identity, "diff", "--raw", "--no-abbrev", "--no-renames", "--no-ext-diff", "-z", before, after).split(b"\0")
    return {os.fsdecode(raw[index + 1]): tuple(os.fsdecode(oid) for oid in raw[index].split()[2:4])
            for index in range(0, len(raw) - 1, 2)
            if b"160000" not in (raw[index].split()[0].lstrip(b":"), raw[index].split()[1])}


def _sample_input(key: tuple[object, ...], read: Callable[[], _Input]) -> _Input:
    scope = _EXECUTION.get()
    if scope is None:
        return read()
    if key not in scope["samples"]:
        scope["samples"][key] = read()
    return scope["samples"][key]


def _executable(identity: RepoIdentity, command: str, environment: dict[str, str] | None = None, case: JsonObject | None = None) -> str:
    if os.path.dirname(command):
        return os.path.normpath(os.path.join(identity.root, command))
    search = _sample_input(
        ("search", identity.root, (os.environ if environment is None else environment).get("PATH")),
        lambda: os.pathsep.join(os.path.join(identity.root, entry) for entry in os.get_exec_path(environment)),
    )
    executable = _sample_input(("which", command, search), lambda: shutil.which(command, path=search))
    if executable is None:
        raise Unstartable("probe executable is unavailable: " + (str(case["command"]) if case else command))
    return executable


def _startable(identity: RepoIdentity, text: str, scratch: str | None = None) -> tuple[tuple[str, ...], str]:
    """Validate and bind a case command once: returns `(exec_words, bound_command_text)`."""
    try:
        _, exec_words, assignments, bound = parse_case_command(identity, text, scratch, require=True)
        behavior_map.growth_spec({"assignments": assignments}, exec_words)
    except ValueError as exc:
        raise Unstartable(str(exc)) from None
    _executable(identity, exec_words[0], assignments if "PATH" in assignments else None, {"command": bound})
    return exec_words, bound


def unstartable(identity: RepoIdentity, items: list[JsonObject], refuse: bool = True, *, scratch: str | None = None) -> list[str]:
    """Validate every declared command in `items` with pass-var binding; refuse on errors when `refuse` is true."""
    resolved = scratch_path(identity) if scratch is None else scratch
    errors = []
    for entry in items:
        for command in entry.get("cases", ()):
            try:
                _startable(identity, command, resolved)
            except Unstartable as exc:
                errors.append(f"{entry.get('id')}: {command}: {str(exc).partition(': -: ')[0]}")
    if errors and refuse:
        raise ValueError("; ".join(errors))
    return errors


def _case_launch(identity: RepoIdentity, command: list[str] | tuple[str, ...]) -> tuple[list[str], int | None]:
    """External input files, the program itself when it is one, and the position, if any, where this command inserts
    the Python launcher."""
    def binary(path):
        try:
            with open(path, "rb") as program:
                return os.access(path, os.X_OK) and program.read(4) == b"\x7fELF"
        except OSError:
            return False
    def resolve():
        paths, script = [], None
        for position, word in enumerate(command):
            path = os.path.normpath(os.path.join(identity.root, word))
            if (position or os.path.dirname(word)) and not Path(path).is_relative_to(identity.root) and not os.path.isdir(path) and not binary(path):
                paths.append(path)
                if script is None and position and re.fullmatch(r"python[\d.]*", os.path.basename(command[position - 1])):
                    script = position
        return paths, script
    return _sample_input(("launch", identity.root, *command), resolve)


def _own_files(identity: RepoIdentity, command: list[str] | tuple[str, ...]) -> list[str]:
    """The probe's files outside the checkout: each file its command names and the rest of that file's folder, read
    whole. A tool's folder (one on the search path, or a Python environment's) brings nothing more. A folder other
    programs share (the temporary folders, the home folder, any folder holding the checkout or the pass's state)
    brings only the entries the file's own text names: by name, or a file of its kind by stem; a folder named so is
    read whole unless it is a link. Compiled Python and the evidence a pass spills into its folder are no probe's input."""
    def resolve():
        files, pending = set(), list(_case_launch(identity, command)[0])
        tools, held = {os.path.normpath(entry) for entry in os.get_exec_path()}, (Path(identity.root), repo_state_dir(identity))
        def shared(top):
            return top in {"/tmp", "/var/tmp", os.path.expanduser("~")} or any(path.is_relative_to(top) for path in held)
        def whole(top):
            for folder, folders, names in os.walk(top):
                folders[:] = [inner for inner in folders if inner != "__pycache__"]
                files.update(os.path.join(folder, inner) for inner in names if not fnmatch.fnmatch(inner, "evidence-*.json"))
        while pending:
            if (name := pending.pop()) in files or not (os.path.isfile(name) and os.access(name, os.R_OK)):
                continue
            files.add(name)
            if (top := os.path.dirname(name)) in tools or os.path.isfile(os.path.join(os.path.dirname(top), "pyvenv.cfg")):
                continue
            if not shared(top):
                whole(top)
                continue
            words, kind = set(re.findall(r"[\w.-]+", Path(name).read_text("utf-8", "ignore"))), os.path.splitext(name)[1]
            for entry in os.scandir(top):
                stem, suffix = os.path.splitext(entry.name)
                if entry.name in words or suffix == kind and stem in words:
                    if entry.is_file():
                        pending.append(entry.path)
                    elif entry.is_dir(follow_symlinks=False) and not shared(entry.path):
                        whole(entry.path)
        return sorted(name for name in files if os.path.isfile(name))
    return _sample_input(("own", identity.root, *command), resolve)


def _repo_rel(identity: RepoIdentity, name: str) -> str:
    return os.path.relpath(os.path.normpath(os.path.join(identity.root, name)), identity.root)


def _probe_files(command: list[str] | tuple[str, ...], identity: RepoIdentity, support: list[str]) -> list[str]:
    root = Path(identity.root)
    names = _git(identity, "ls-files", "--cached", "--others", "--exclude-standard", "-z")
    paths = {name for raw in names.split(b"\0") if raw
             and is_test_path(name := os.fsdecode(raw)) and (root / name).exists()}
    for argument in command[1:]:
        value = argument.split("::", 1)[0]
        if "=" in value:
            value = value.partition("=")[2]
        if value and os.path.lexists(root / value):
            name = os.path.relpath(root / value, root)
            if not name.startswith("..") and (is_test_path(name) or not (root / name).resolve().is_relative_to(root)):
                paths.add(name)
    paths.update(_repo_rel(identity, name) for name in support)
    for name in paths:
        path = root / name
        if not path.is_file() or not path.resolve().is_relative_to(root):
            raise WorkflowError("probe support is not a regular file: " + name)
        if not is_test_path(name):
            raise WorkflowError("unsupported probe: production source cannot be overlaid as test support: " + name)
    return sorted(paths)


def _run_words(identity: RepoIdentity, run: JsonObject) -> tuple[str, ...]:
    """An arm keeps the original words only for a PATH lookup without size substitution."""
    if (info := run.get("execution", {})).get("lookup") and "WORKFLOW_GROWTH" not in info["assignments"]:
        return (info["lookup"], *run["arms"][0]["executedCommand"][1:])
    return parse_case_command(identity, run["command"])[1]


def _command_files(identity: RepoIdentity, run: JsonObject) -> set[str]:
    """Explicit file arguments in a bound command, never inferred from frozen support membership."""
    frozen, selected = set(run["probeFiles"]), set()
    for argument in _run_words(identity, run):
        values = {argument.split("::", 1)[0]}
        if argument.startswith("-"):
            values.add(argument.split("=", 1)[-1].split("::", 1)[0])
        matches = frozen & {_repo_rel(identity, value) for value in values}
        if len(matches) > 1:
            matches &= {_repo_rel(identity, name) for name in run.get("support", ())}
            if not matches:
                raise WorkflowError("ambiguous file argument: " + argument + "; replay with --support naming the captured input")
        selected.update(matches)
    return selected


def _comparison_files(identity: RepoIdentity, probe: JsonObject) -> list[str]:
    """Derived once per comparison scope: each arm, context and freshness check reuses it."""
    def derive():
        declared = _command_files(identity, probe) | {_repo_rel(identity, name) for name in probe.get("support", ())}
        return [path for path in probe["probeFiles"] if is_test_path(path) or path in declared]
    return _sample_input(("files", probe["command"], *probe["probeFiles"], "", *probe.get("support", ())), derive)


@lru_cache(maxsize=128)
def _tree_entries(identity: RepoIdentity, tree: str) -> dict[str, tuple[str, str]]:
    entries = {}
    for record in _git(identity, "ls-tree", "-r", "-z", tree).split(b"\0"):
        if record:
            header, path = record.split(b"\t", 1)
            mode, kind, oid = header.split()
            if kind in {b"blob", b"commit"}:
                entries[os.fsdecode(path)] = (mode.decode(), oid.decode())
    return entries


def _reader(identity: RepoIdentity):
    """The comparison scope's single Git blob reader."""
    scope = _EXECUTION.get()
    if scope["reader"] is None:
        scope["reader"] = scope["resources"].enter_context(blob_reader(Path(identity.root)))
    return scope["reader"]


@lru_cache(maxsize=128)
def _source_input(identity: RepoIdentity, source: str, probe: str, files: tuple[str, ...], own: tuple[str, ...] = ()):
    def children(oid):
        def load():
            data, result, offset = _reader(identity)(oid, kind=b"tree"), {}, 0
            if data is None:
                raise WorkflowError("source tree unavailable: " + oid)
            width = len(oid) // 2
            while offset < len(data):
                end = data.index(b"\0", offset)
                mode, name = data[offset:end].split(b" ", 1)
                result[os.fsdecode(name)] = (mode.decode().zfill(6), data[end + 1:end + 1 + width].hex())
                offset = end + 1 + width
            return result
        return _sample_input(("tree", identity.root, oid), load)
    def native(tree, name):
        value = ("040000", tree)
        for part in (() if name == "." else name.split("/")):
            value = children(value[1]).get(part) if value and value[0] == "040000" else None
        return value
    source_entries = _tree_entries(identity, source)
    own_set = set(own)
    entries = {path: value for path, value in source_entries.items() if not is_test_path(path) or path in own_set}
    frozen_files = tuple(name for name in files if name not in own_set) if own_set else files
    frozen = _sample_input(("frozen", identity.root, probe, frozen_files), lambda: {name: value for name in frozen_files
                           if (value := (_tree_entries(identity, probe).get(name) if probe == source else native(probe, name))) is not None})
    entries.update(frozen)
    return json.dumps(entries, sort_keys=True).encode()


def _read_digest(path: str) -> str | None:
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest() if os.path.isfile(path) else None
    except OSError:
        return None  # gone or unreadable: nothing a probe read


def _tool_input(name: str) -> tuple:
    try:
        info = os.stat(name)
        value = (info.st_dev, info.st_ino, info.st_mode, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    except FileNotFoundError:
        value = None
    return name, os.path.realpath(name), value


def _node_inputs(root: Path) -> list[tuple]:
    metadata, pending, seen = [], [root / "node_modules"], set()
    while pending:
        modules = pending.pop()
        if modules.resolve() in seen:
            continue
        seen.add(modules.resolve())
        for manifest in sorted([*modules.glob("*/package.json"), *modules.glob("@*/*/package.json")]):
            info = manifest.stat()
            metadata.append((str(manifest), info.st_ino, info.st_mtime_ns, hashlib.sha256(manifest.read_bytes()).hexdigest()))
            nested = manifest.parent / "node_modules"
            if nested.is_dir():
                pending.append(nested)
    return metadata


def _comparison_input(identity: RepoIdentity, probe: JsonObject, scratch: str | None = None) -> tuple[list[str], JsonObject, dict[str, str]]:
    command, assignments, environment = case_environment(identity, probe["command"], scratch)
    execution = {
        "executable": _executable(identity, command[0], environment, probe),
        "assignments": assignments,
        "search": _sample_input(("search", identity.root, environment.get("PATH")),
                                lambda: os.pathsep.join(os.path.join(identity.root, entry) for entry in os.get_exec_path(environment))),
        "lookup": command[0] if not os.path.dirname(command[0]) else None,
        "environment": hashlib.sha256(json.dumps(sorted(environment.items())).encode()).hexdigest(),
    }
    return command, execution, environment


def _input_identity(identity: RepoIdentity, execution: JsonObject, arm: JsonObject, recorded: bool = False) -> str:
    """What an arm's result rests on beyond its source and command: the environment, the programs its command names
    with their package folders, and the probe's own files outside the checkout by content."""
    files, words = arm.get("files", []), arm["executedCommand"]
    scope = None if recorded else _EXECUTION.get()
    cache_key = json.dumps([identity.root, execution.get("lookup") or execution["executable"], execution.get("search"),
                            execution.get("assignments", {}), words, files], sort_keys=True)
    if scope is not None and cache_key in scope["inputs"]:
        return scope["inputs"][cache_key]["digest"]
    current = execution if recorded else _sample_input(
        ("environment", identity.root, tuple(sorted(execution.get("assignments", {}).items()))),
        lambda: _comparison_input(identity, {"command": shlex.join([
            *(f"{name}={value}" for name, value in execution.get("assignments", {}).items()),
            execution.get("lookup") or execution["executable"]])})[1],
    )
    search = current["search"]
    programs = [words[0], *filter(None, (_sample_input(("which", word, search), lambda word=word: shutil.which(word, path=search))
                                         for word in words[1:] if os.sep not in word))]
    tools = [_sample_input(("tool", name), lambda name=name: _tool_input(name)) for name in programs]
    roots = {root.parent.parent for name, target, _ in tools for root in (Path(name), Path(target))}
    metadata = [("environment", current["environment"]), *tools,
                *(("file", name, _sample_input(("read", name), partial(_read_digest, name))) for name in files),
                *sorted({entry for root in roots for entry in _sample_input(
                    ("python-packages", root), lambda root=root: [(str(path), path.stat().st_mtime_ns) for path in root.glob("lib/python*/*-packages")])}),
                *_sample_input(("node-packages", identity.root), lambda: _node_inputs(Path(identity.root)))]
    digest = hashlib.sha256(json.dumps(metadata, sort_keys=True).encode()).hexdigest()
    if scope is not None:
        scope["inputs"][cache_key] = {"files": files, "digest": digest}
    return digest


# How a Python script outside the checkout starts: mounted checkout heads sys.path, script folder next.
LAUNCH = ("__file__=__import__('sys').argv.pop(1);__import__('sys').argv[0]=__file__;__import__('sys').path[0:1]=[__import__('os').getcwd(),__import__('os').path.dirname(__file__)];"
          "exec(compile(open(__file__,'rb').read(),__file__,'exec'))")


def _execution_key(identity: RepoIdentity, source: str, probe: str, files: list[str], command: list[str] | tuple[str, ...], timeout: float, execution: JsonObject, own: tuple[str, ...] = ()) -> str:
    launcher = (LAUNCH,) if _case_launch(identity, command)[1] is not None else ()
    config = json.dumps([list(command), timeout, *launcher, {key: value for key, value in execution.items()
                                                             if key not in {"search", "lookup", "assignments"}}], sort_keys=True).encode()
    return hashlib.sha256(config + _source_input(identity, source, probe, tuple(files), own)).hexdigest()


def _stamp(path: Path):
    try:
        info = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns)


def _advance_timestamp(path: Path, previous: int) -> None:
    if not previous:
        return
    try:
        current = path.lstat()
    except (FileNotFoundError, NotADirectoryError):
        return
    if stat.S_ISREG(current.st_mode):
        os.utime(path, ns=(current.st_atime_ns, max(current.st_mtime_ns, previous) + 1_000_000_000))


def remove_execution_tree(path: Path) -> None:
    """Remove an owned tree. A probe may have made any of its directories inaccessible."""
    def grant_directory(name: Path | str, parent: int | None = None) -> None:
        # O_PATH can pin a mode-000 directory. chmod through the pinned descriptor
        # cannot follow a substituted symlink, or change a hard-linked file.
        fd = os.open(name, os.O_DIRECTORY | os.O_PATH | os.O_NOFOLLOW, dir_fd=parent)
        try:
            pinned = f"/proc/self/fd/{fd}"
            if os.fstat(fd).st_mode & 0o700 != 0o700:
                os.chmod(pinned, 0o700)
            with os.scandir(pinned) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        grant_directory(entry.name, fd)
        finally:
            os.close(fd)

    try:
        shutil.rmtree(path)
    except PermissionError:
        grant_directory(path)
        shutil.rmtree(path)


def _write_entry(root: Path, name: str, mode: str, data: bytes, previous: int = 0) -> None:
    path = root / name
    before = _stamp(path)
    if before and stat.S_ISREG(before[0]):
        previous = max(previous, before[3])
    for parent in reversed(path.parents):
        if parent.is_relative_to(root) and parent != root:
            if parent.is_symlink() or parent.exists() and not parent.is_dir():
                parent.unlink()
            parent.mkdir(exist_ok=True)
    if path.is_dir() and not path.is_symlink():
        remove_execution_tree(path)
    elif path.is_symlink():
        path.unlink()
    if mode == "120000":
        if path.exists():
            path.unlink()
        path.symlink_to(os.fsdecode(data))
    else:
        path.write_bytes(data)
        path.chmod(0o755 if mode == "100755" else 0o644)
        _advance_timestamp(path, previous)


def _prepared_tree(identity: RepoIdentity, scope, source: str, probe: str, files: list[str], *, isolated=False, own: tuple[str, ...] = ()):
    key = (source, "growth") if isolated else source
    if key not in scope["sources"]:
        cache = scope.get("kept", {}).get(key)
        if cache:
            cache.mkdir(parents=True, exist_ok=True)
        work = Path(scope["resources"].enter_context(tempfile.TemporaryDirectory(
            prefix="source-", dir=cache.parent if cache else scope["root"])))
        kept = bool(cache and (cache / "tree").is_dir())
        if kept:
            os.replace(cache / "tree", work / "tree")
        root, clone = work / "tree", work / ("metadata" if kept else "tree")
        measure = bool(cache and not (cache / "wait").is_file())
        wait = (cache / "wait").read_text() == "1" if cache and not measure else bool(cache)
        old_index = (root / ".git/index").read_bytes() if kept else None
        subprocess.run(["git", "clone", "--shared", "--quiet", "--no-checkout", identity.root, str(clone)], check=True, capture_output=True)
        if kept:
            remove_execution_tree(root / ".git")
            shutil.move(clone / ".git", root / ".git")
            (root / ".git/index").write_bytes(old_index)
        alternates = root / ".git/objects/info/alternates"
        paths = alternates.read_text().splitlines()
        for path in paths:
            if path not in scope["objects"]:
                mount = scope["root"] / ("objects-" + str(len(scope["objects"])))
                mount.mkdir()
                scope["objects"][path] = mount
        snapshot = RepoIdentity(CanonicalRoot(str(root)), identity.key)
        replaced = {}
        if kept:
            names = _git(snapshot, "diff", "--name-only", "--no-ext-diff", "--no-renames", "-z", source)
            replaced = {os.fsdecode(name): before[3] for name in names.split(b"\0") if name
                        and (before := _stamp(root / os.fsdecode(name))) and stat.S_ISREG(before[0])}
        _git(snapshot, "read-tree", "--reset", "-u", source)
        for name, previous in replaced.items():
            _advance_timestamp(root / name, previous)
        if kept:
            _git(snapshot, "clean", "-fd")
        entries = {name: value for name, value in _tree_entries(identity, source).items() if value[0] != "160000"}
        base = {name: value for name, value in entries.items() if not is_test_path(name)}
        alternates.write_text("".join(str(scope["objects"][path]) + "\n" for path in paths))
        metadata = {str(path.relative_to(root)): ("100755" if path.stat().st_mode & 0o111 else "100644", path.read_bytes())
                    for path in (root / ".git").rglob("*") if path.is_file()}
        scope["sources"][key] = {"root": root, "base": base, "managed": entries, "metadata": metadata,
                                 "entries": entries,
                                 "directories": [str(path.relative_to(root)) for path in (root / ".git").rglob("*") if path.is_dir()],
                                 "ignore": None, "read": _reader(identity), "resources": scope["resources"],
                                 "cache": cache, "source": source, "wait": wait, "measure": measure, "times": [], "temporary": scope["root"]}
    state, own_set = scope["sources"][key], set(own)
    frozen = _tree_entries(identity, probe)
    overlay = {path: frozen[path] for path in files if path not in own_set and path in frozen}
    if own_set:
        overlay.update({path: state["entries"][path] for path in own if path in state["entries"]})
    return state, overlay


def _finish_kept_trees():
    scope = _EXECUTION.get()
    for state in scope["sources"].values():
        cache = state.get("cache")
        primer = state.get("primer", state) if state["wait"] else state
        if not cache or primer.get("result", {}).get("timedOut", False):
            continue
        try:
            identity = scope["identity"]
            indexed = _tree_entries(identity, state["source"])
            desired = primer["managed"]
            absent = ("0", "0" * len(state["source"]))
            changes = b"".join(os.fsencode(f"{(val := desired.get(name, absent))[0]} {val[1]}\t{name}") + b"\0"
                               for name in indexed.keys() | desired.keys() if indexed.get(name) != desired.get(name))
            if changes:
                _git(RepoIdentity(CanonicalRoot(str(primer["root"])), identity.key), "update-index", "-z", "--index-info", stdin=changes,
                     env={"GIT_ALTERNATE_OBJECT_DIRECTORIES": os.pathsep.join(scope["objects"])})
            if state["measure"] and state["times"]:
                first = next((s for init, s in state["times"] if init), None)
                others = [s for init, s in state["times"] if not init]
                if first is not None and others:
                    (cache / "wait").write_text("1" if first >= 2 * median(others) else "0")
            os.replace(primer["root"], cache / "tree")
        except (OSError, RuntimeError) as error:
            print("Prepared tree not retained: " + str(error), file=sys.stderr)


def _ignored(state, name: str) -> bool:
    if name == ".git" or name.startswith(".git/"):
        return False
    if state["ignore"] is None:
        state["ignore"] = state["resources"].enter_context(subprocess.Popen(
            ["git", "-C", str(state["root"]), "check-ignore", "--no-index", "--stdin", "-z", "--verbose", "--non-matching"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "GIT_FLUSH": "1"}))
        state["resources"].callback(state["ignore"].stdin.close)
    process = state["ignore"]
    process.stdin.write(os.fsencode(name) + b"\0")
    process.stdin.flush()
    fields = []
    for _ in range(4):
        field = bytearray()
        while (byte := process.stdout.read(1)) != b"\0":
            if not byte:
                raise WorkflowError("Git ignore classification unavailable; comparison not recorded")
            field.extend(byte)
        fields.append(bytes(field))
    return bool(fields[2]) and not fields[2].startswith(b"!")


@lru_cache(maxsize=16)
def _require_overlay(executable: str) -> None:
    with tempfile.TemporaryDirectory(prefix="workflow-overlay-check-") as directory:
        root = Path(directory)
        for name in ("lower", "upper", "work", "view"):
            (root / name).mkdir()
        checked = subprocess.run([executable, "--dev-bind", "/", "/", "--overlay-src", str(root / "lower"),
                                  "--overlay", str(root / "upper"), str(root / "work"), str(root / "view"),
                                  "--", "/bin/true"], capture_output=True, timeout=10)
    if checked.returncode:
        raise WorkflowError("Proof comparisons require bubblewrap 0.11 or later with working overlays: "
                            + checked.stderr.decode("utf-8", "replace").strip())


def _overlay_probe(state, frozen, restore=True):
    root, desired = state["root"], state["base"] | frozen
    for name in state["managed"].keys() - desired.keys():
        path = root / name
        if state.get("lower"):
            path.parent.mkdir(parents=True, exist_ok=True)
            os.mknod(path, stat.S_IFCHR | 0o600, os.makedev(0, 0))
        else:
            path.unlink(missing_ok=True)
    for name, (mode, oid) in desired.items():
        if state["managed"].get(name) != (mode, oid):
            data = state["read"](oid)
            if data is None:
                raise WorkflowError("frozen source object unavailable: " + oid)
            lower = _stamp(state["lower"] / name) if state.get("lower") else None
            _write_entry(root, name, mode, data, lower[3] if lower and stat.S_ISREG(lower[0]) else 0)
    state["managed"] = desired
    return {name: _stamp(root / name) for name in [*desired, *state["metadata"]]} if restore else {}


def _restore_case(state, before):
    root = state["root"]
    for name, expected in before.items():
        if _stamp(root / name) != expected:
            if name in state["metadata"]:
                mode, data = state["metadata"][name]
            else:
                mode, oid = state["managed"][name]
                data = state["read"](oid)
                if data is None:
                    raise WorkflowError("source restoration object unavailable: " + oid)
            _write_entry(root, name, mode, data, expected[3] if expected and stat.S_ISREG(expected[0]) else 0)
    for name in state["directories"]:
        (root / name).mkdir(parents=True, exist_ok=True)
    parents = {str(parent) for name in before for parent in Path(name).parents if str(parent) != "."} | set(state["directories"])
    def clean(directory):
        for entry in list(os.scandir(directory)):
            name = str(Path(entry.path).relative_to(root))
            if name in before:
                continue
            if name not in parents and _ignored(state, name):
                continue
            if entry.is_dir(follow_symlinks=False):
                clean(entry.path)
                if name not in parents and not any(os.scandir(entry.path)):
                    Path(entry.path).rmdir()
            else:
                Path(entry.path).unlink()
    clean(root)


def _after(previous, identity, source, prepared, command, timeout, environment, cancel, memory, objects, *, first=False, scope=None):
    state, frozen = prepared
    if previous is not None:
        previous.result()
    token = _EXECUTION.set(scope) if scope is not None and _EXECUTION.get() is None else None
    origin = state["primer"] if previous is not None else state
    restore = first and state["wait"]
    try:
        with ExitStack() as resources:
            private = {**state, "root": origin["root"], "ignore": None, "metadata": origin["metadata"], "managed": dict(origin["managed"])}
            if not restore:
                directory = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="case-", dir=state["temporary"])))
                for name in ("upper", "work"):
                    (directory / name).mkdir()
                private.update(root=directory / "upper", lower=origin["root"], work=directory / "work")
            else:
                state["primer"] = private
            if cancel.is_set():
                raise WorkflowError("comparison interrupted")
            before = _overlay_probe(private, frozen, restore)
            try:
                result = _execute_case(identity, source, private["root"], command, timeout, environment, cancel, memory, objects,
                                       overlay=private if private.get("lower") else None)
                if restore:
                    private["result"] = result
                if private.get("measure") and not result["timedOut"]:
                    private["times"].append((restore, result["timing"]["executionSeconds"]))
                return result
            finally:
                if before:
                    _restore_case(private, before)
    finally:
        if token is not None:
            _EXECUTION.reset(token)


_CPU_SUPERVISOR = '''import ctypes,json,os,re,signal,sys,time
if ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0):
    raise OSError(ctypes.get_errno(),"cannot supervise case descendants")
share=int(sys.argv[2]);over=0;session=re.compile(sys.argv[3])
pid=os.fork()
if pid==0: os.execv(sys.argv[4],sys.argv[4:])
def owned():
    found=[os.getpid()]
    for parent in found:
        try: tasks=os.listdir(f"/proc/{parent}/task")
        except FileNotFoundError: continue
        for task in tasks:
            try:
                with open(f"/proc/{parent}/task/{task}/children") as handle: children=[int(child) for child in handle.read().split()]
            except (FileNotFoundError,ProcessLookupError): continue
            found+=children
    return found[1:]
cheap=("status",("RssAnon:","VmSwap:"))
def charged(pids,*sources):
    total=0
    for child in pids:
        for name,keys in sources:
            try:
                with open(f"/proc/{child}/{name}") as handle: total+=sum(int(line.split()[1]) for line in handle if line.startswith(keys))
            except PermissionError: continue
            except (FileNotFoundError,ProcessLookupError): pass
            break
    return total*1024
def logging(pids):
    for child in pids:
        try: descriptors=os.listdir(f"/proc/{child}/fd")
        except OSError: continue
        for descriptor in descriptors:
            try:
                if session.search(os.readlink(f"/proc/{child}/fd/{descriptor}")):
                    with open(f"/proc/{child}/fdinfo/{descriptor}") as handle: flags=int(handle.read().split("flags:",1)[1].split()[0],8)
                    if flags&os.O_ACCMODE!=os.O_RDONLY: return True
            except (OSError,IndexError,ValueError): continue
def check(signum,frame):
    global over,session
    started=time.monotonic()
    pids=owned()
    if session and logging(pids):
        open(sys.argv[1]+".session","w").close();session=None
    if not over and charged(pids,cheap)>share and (used:=charged(pids,("smaps_rollup",("Pss_Anon:","SwapPss:")),cheap))>share: over=used
    for child in pids if over else ():
        try: os.kill(child,signal.SIGKILL)
        except ProcessLookupError: pass
    signal.setitimer(signal.ITIMER_REAL,max(.1,50*(time.monotonic()-started)))
signal.signal(signal.SIGALRM,check)
signal.setitimer(signal.ITIMER_REAL,.1)
cpu=0.;status=None
while True:
    try: child,result,usage=os.wait4(-1,0)
    except ChildProcessError: break
    cpu+=usage.ru_utime+usage.ru_stime
    if child==pid: status=os.waitstatus_to_exitcode(result)
signal.setitimer(signal.ITIMER_REAL,0)
with open(sys.argv[1],"w") as output: json.dump([cpu,over],output)
if status<0:
    if status!=-signal.SIGKILL: signal.signal(-status,signal.SIG_DFL)
    os.kill(os.getpid(),-status)
sys.exit(status)
'''


def _difference(expected: object, actual: object, path: str = "result") -> str | None:
    if type(expected) is type(actual):
        if isinstance(expected, (dict, list)):
            left, right = (dict(enumerate(expected)), dict(enumerate(actual))) if isinstance(expected, list) else (expected, actual)
            for key in dict.fromkeys([*left, *right]):
                field = f"{path}[{key!r}]"
                if key not in left or key not in right:
                    return field[:245] + (": absent on original" if key not in left else ": absent on candidate")
                if found := _difference(left[key], right[key], field):
                    return found
            return None
        if expected == actual:
            return None
    return f"{path[:140]}: original {json.dumps(expected)[:65]}, candidate {json.dumps(actual)[:65]}"


def _declared(raw: bytes, prefix: bytes):
    at = raw.rfind(b"\n" + prefix) + 1
    if at or raw.startswith(prefix):
        at += len(prefix)
        end = raw.find(b"\n", at)
        return at, len(raw) if end < 0 else end


def _counts(encoded: bytes) -> dict:
    value = json.loads(encoded)
    if not isinstance(value, dict) or not all(type(n) in (int, float) and n >= 0 and (isinstance(n, int) or math.isfinite(n)) for n in value.values()):
        raise ValueError("invalid counts")
    return value


def _protocol(raw: bytes, growth: bool, failed: bool, stderr: bytes = b"") -> dict:
    """Extract the last declaration of each kind from stdout cleanly before cutting the diagnostic tail."""
    fields = {}
    diagnostic = raw
    for field in ("result", "metrics"):
        start = ("WORKFLOW_" + field.upper() + "=").encode()
        stream = raw
        if bounds := _declared(raw, start):
            offset, end = bounds
            encoded = raw[offset:end]
        elif stderr and (bounds := _declared(stderr, start)):
            stream, (offset, end) = stderr, bounds
            encoded = stderr[offset:end]
        elif field == "metrics" and growth:
            encoded = raw
        else:
            continue
        try:
            value = _counts(encoded) if field == "metrics" else json.loads(encoded)
        except ValueError:
            fields["protocolError"] = f"invalid WORKFLOW_{field.upper()}"
            continue
        fields[field] = value
        if field == "result" and stream is raw and len(encoded) > 1200:
            diagnostic = raw[max(0, offset - MAX_CAPTURE):offset] + b"(see resultRef)" + raw[max(end, len(raw) - MAX_CAPTURE):]
    diagnostic = join_streams(diagnostic, stderr)
    if fields or len(diagnostic) >= MAX_CAPTURE - 3:
        fields["protocol"] = 1
    if failed and len(diagnostic) > MAX_CAPTURE:
        half = (MAX_CAPTURE - 5) // 2
        diagnostic = diagnostic[:half] + b"\n...\n" + diagnostic[-half:]
    fields["output"] = _tail(diagnostic)
    return fields


def _captured(arm: JsonObject) -> bool:
    return "protocol" in arm or len(arm.get("output", "").encode()) < MAX_CAPTURE - 3


def _measured_once(identity: RepoIdentity, bound_command: str, scratch: str | None) -> tuple:
    def measure():
        try:
            words, _, environment = case_environment(identity, bound_command, scratch)
            raw, err, code, _ = _run(words, identity, MAX_CASE_SECONDS, env=environment, declared=b"WORKFLOW_METRICS=", split=True)
        except (OSError, ValueError) as exc:
            return _tail(str(exc).encode()), None, None
        doc = _protocol(raw, False, code != 0, stderr=err)
        return doc["output"], code, {} if "protocolError" in doc else doc.get("metrics")
    return _sample_input(("measured", identity.root, bound_command, scratch), measure)


def measured(identity: RepoIdentity, command: str, target=None, strict: bool = False, *, scratch: str | None = None) -> tuple[str, str | None]:
    """Run a measured case once per bound command, validating exit status and target metric."""
    resolved = scratch_path(identity) if scratch is None else scratch
    try:
        _, bound = _startable(identity, command, resolved)
    except Unstartable as exc:
        return str(exc), str(exc)
    output, code, counts = _measured_once(identity, bound, resolved)
    if code != 0:
        return output, f"the command exited {code}: " + behavior_map.failure_line({"output": output})
    if target and target not in (counts or {} if strict or counts is not None or not output.strip() else {target}):
        return output, f'its measurement reports no count for {target}: print WORKFLOW_METRICS={{"{target}": COUNT, ...}}, a flat object of non-negative numbers, on the workload its case measures'
    return output, None


def _execute_case(identity: RepoIdentity, source_tree: str, root: Path,
                  command: list[str], timeout: float, environment: dict[str, str], cancel, memory: int, objects, *, overlay=None) -> JsonObject:
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="workflow-proof-") as temporary:
        snapshot = RepoIdentity(CanonicalRoot(str(root)), identity.key)
        runner_env = dict(environment)
        env = dict(runner_env)
        env.update(PYTHONPATH=os.pathsep.join(dict.fromkeys(filter(None, (identity.root, *env.get("PYTHONPATH", "").split(os.pathsep))))), PWD=identity.root,
                   TMPDIR=temporary, CODEX_WORKFLOW_STATE_ROOT=str(Path(temporary) / "state"))
        actual = [_executable(identity, command[0], env), *command[1:]]
        script = _case_launch(identity, command)[1]
        launch = [*actual[:script], "-c", LAUNCH, *actual[script:]] if script is not None else actual
        binding = ["bwrap", "--die-with-parent", "--dev-bind", "/", "/",
                   *(arg for original, mount in objects for arg in ("--ro-bind", original, str(mount)))]
        if overlay:
            binding.extend(("--overlay-src", str(overlay["lower"]), "--overlay", str(root), str(overlay["work"]), identity.root))
        else:
            binding.extend(("--bind", str(root), identity.root))
        binding.extend(arg for key, value in env.items() if runner_env.get(key) != value for arg in ("--setenv", key, value))
        dependencies = Path(identity.root) / "node_modules"
        runtimes = [dependencies] if dependencies.is_dir() else []
        runtime = Path(actual[0]).parent.parent
        if runtime.is_relative_to(identity.root) and (runtime / "pyvenv.cfg").is_file():
            runtimes.append(runtime)
        for index, runtime in enumerate(runtimes):
            runtime_upper = Path(temporary) / f"runtime-{index}"
            runtime_work = Path(temporary) / f"runtime-work-{index}"
            runtime_upper.mkdir()
            runtime_work.mkdir()
            binding.extend(("--overlay-src", str(runtime), "--overlay", str(runtime_upper), str(runtime_work), str(runtime)))
        process_started = time.perf_counter()
        cpu_path = Path(temporary) / "cpu"
        session = Path(temporary) / "cpu.session"  # its supervisor's word that the case writes a model session log
        launched = time.monotonic()
        stop = SimpleNamespace(is_set=lambda: cancel.is_set() or (spent := time.monotonic() - launched) >= timeout
                               and (spent >= SESSION_SECONDS or not session.exists()))
        raw, err, code, timed_out = _run([*binding, "--chdir", identity.root, "--", sys.executable, "-I", "-S", "-c", _CPU_SUPERVISOR,
                                          str(cpu_path), str(memory), SESSION_LOG.pattern, *launch],
                                         snapshot, max(timeout, SESSION_SECONDS), env=runner_env, cancel=stop, split=True)
        cpu = json.loads(cpu_path.read_bytes()) if cpu_path.exists() else [None, 0]
        timing = {"totalSeconds": time.perf_counter() - started, "executionSeconds": time.perf_counter() - process_started}
        outcome = "incomplete" if timed_out or cpu[1] else "passed" if code == 0 else "failed"
        memory_error = {"error": f"memory: case held {cpu[1] >> 20} MB over its {memory >> 20} MB share"} if cpu[1] else {}
        fields = _protocol(raw, "WORKFLOW_GROWTH" in env, outcome != "passed", stderr=err)
        full_output = join_streams(raw, err)
        if outcome != "passed" and full_output:
            cache_root = (_EXECUTION.get() or {}).get("cache_root")
            if cache_root is not None:
                kept = secure_dir(cache_root / "output") / f"{hashlib.sha256(full_output).hexdigest()[:16]}.txt"
                if not kept.exists():
                    kept.write_bytes(full_output)
                fields["outputFile"] = str(kept)
        return _run_entry(full_output, code, timed_out, sourceTree=source_tree, outcome=outcome,
                          **fields, loadedRoot=identity.root, executedCommand=actual, timing=timing, work={"cpuSeconds": cpu[0]}, **memory_error,
                          **({"modelSession": True} if session.exists() else {}))


def _indexed(identity: RepoIdentity, tree: str, *steps: tuple[tuple[str, ...], bytes | None]) -> str:
    """`tree` after git `steps` on a private index; the checkout is never touched."""
    if not steps:
        return tree
    with tempfile.TemporaryDirectory(prefix="workflow-finding-index-") as directory:
        env = {"GIT_INDEX_FILE": os.path.join(directory, "index")}
        if tree != "--empty":
            _git(identity, "read-tree", tree, env=env)
        for args, stdin in steps:
            _git(identity, *args, stdin=stdin, env=env)
        return _git(identity, "write-tree", env=env).decode().strip()


@lru_cache(maxsize=128)
def _kept_tests(identity: RepoIdentity, candidate: str, original: str, overrides: tuple[str, ...]):
    before, current = _tree_entries(identity, original), _tree_entries(identity, candidate)
    files = {name for name in before if is_test_path(name)} - set(overrides)
    tree = _indexed(identity, candidate, (("restore", "--staged", "--source=" + original, "--", *sorted(files)), None)) if any(current.get(name) != before[name] for name in files) else candidate
    return tree, files


def _probe_capture(identity: RepoIdentity, probe: object, candidate: str, timeout: float = MAX_CASE_SECONDS,
                   support: list[str] | None = None, inventory: list[str] | None = None, preserved: str | None = None,
                   *, scratch: str | None = None) -> JsonObject:
    if not isinstance(probe, dict) or not (isinstance(probe.get("command"), str) and probe["command"].strip()):
        raise ValueError("probe needs command; source content is not an input")
    resolved = scratch_path(identity) if scratch is None else scratch
    exec_words, bound = _startable(identity, probe["command"], resolved)
    overrides = {_repo_rel(identity, name) for name in support or []}
    tree, original_files = _kept_tests(identity, candidate, preserved, tuple(sorted(overrides))) if preserved else (candidate, set())
    files = _probe_files(exec_words, identity, support or []) if inventory is None else sorted(inventory)
    if preserved is not None:
        files = sorted(original_files | (set(files) & overrides))
        support = sorted(overrides & _tree_entries(identity, preserved).keys())
    return {"command": bound, "candidateTree": candidate, "probeTree": tree,
            "probeFiles": files, "support": support or [], "timeout": timeout, "captureKey": os.urandom(16).hex()}


def revised_probe(identity: RepoIdentity, run: JsonObject, candidate: str, preserved: str | None) -> JsonObject | None:
    moved = _sample_input(("moved", run["candidateTree"]), lambda: _changed_entries(identity, run["candidateTree"], candidate)) if run["candidateTree"] != candidate else ()
    if not any(name in moved for name in (run["support"] if preserved else _comparison_files(identity, run))):
        return None
    def capture():
        captured = _probe_capture(identity, {"command": run["command"]}, candidate, run["timeout"], run["support"],
                                  _sample_input(("inventory", *run["support"]), lambda: _probe_files([], identity, run["support"])), preserved)
        def frozen(probe):
            entries = _tree_entries(identity, probe["probeTree"])
            return {(name, entries[name][1]) for name in _comparison_files(identity, probe)}
        return captured if frozen(captured) - frozen(run) else None
    revised = _sample_input(("revised", identity.root, run["captureKey"], candidate, preserved), capture)
    return dict(revised) if revised else None


def _arm_commands(command, execution, original, candidate):
    sizes = behavior_map.growth_spec(execution, command)
    if sizes is None:
        return [(original, command), (candidate, command)]
    small, large, _ = sizes
    return [(source, [arg.replace("{size}", str(size)) for arg in command])
            for source, size in ((original, large), (original, small), (candidate, small), (candidate, large))]


def _memory_available() -> int:
    with open("/proc/meminfo") as meminfo:
        return next(int(line.split()[1]) for line in meminfo if line.startswith("MemAvailable:")) * 1024


@comparison_scope()
def refresh_proof(identity: RepoIdentity, items: list[JsonObject], *, candidate: str | None = None) -> None:
    """Judge current inputs against recorded frozen probe files without re-lexing bound commands."""
    freshness = {}
    def fresh(proof, target):
        key = (proof["candidateKey"], target)
        if key not in freshness:
            try:
                execution = proof["execution"]
                command = _run_words(identity, proof)
                arms = proof["arms"]
                checked = [_input_identity(identity, execution, arm, recorded=True) for arm in arms]
                contexts = [_execution_key(identity, source, proof.get("probeTree", proof["candidateTree"]), _comparison_files(identity, proof), arm_command, proof["timeout"], execution,
                                           tuple(proof.get("armFiles") or ()))
                            for source, arm_command in _arm_commands(command, execution, proof["originalTree"], target)]
                freshness[key] = {"fresh": all(map(_captured, arms)) and len(arms) == len(contexts)
                                  and all(inputs and arm.get("contextKey") == context and arm.get("inputs") == inputs
                                          and arm.get("key") == hashlib.sha256((context + inputs).encode()).hexdigest()
                                          for arm, inputs, context in zip(arms, checked, contexts)),
                                  "freshnessReason": "execution inputs changed or unrecorded"}
            except (WorkflowError, OSError, RuntimeError, ValueError):
                freshness[key] = {"fresh": False, "freshnessReason": "recorded proof inputs could not be verified"}
        return freshness[key]
    current = candidate or active_candidate_tree(identity)
    for entry in items:
        if (proof := entry.get("comparison")) and proof.get("arms"):
            status = fresh(proof, current)
            proof["fresh"] = status["fresh"]
            if status["fresh"]:
                proof.pop("freshnessReason", None)
            else:
                proof["freshnessReason"] = status["freshnessReason"]


def _execution_cache(identity: RepoIdentity, state: JsonObject) -> None:
    """Bind the scope to this pass's retained execution trees while holding its lock."""
    scope = _EXECUTION.get()
    if scope is not None and not scope.get("cache_root"):
        cache = secure_dir(repo_state_dir(identity) / "execution-trees" / str(state["workflowId"]))
        scope["resources"].enter_context(_flock(cache.with_suffix(".lock")))
        original = _git(identity, "rev-parse", f"{state['passStartOid']}^{{tree}}").decode().strip()
        scope.update(identity=identity, cache_root=cache, finish=_finish_kept_trees,
                     kept={original: cache / "original", active_candidate_tree(identity): cache / "candidate"})


@comparison_scope()
def _compare_many(identity: RepoIdentity, original: str, candidate: str, probes: list[JsonObject],
                  runs: list[JsonObject], *, passing_original: bool = False,
                  recapture: dict[int, Callable[[list[JsonObject]], JsonObject | None]] | None = None) -> list[JsonObject]:
    """Compare each probe against `original` and `candidate`, reusing cached arm executions."""
    probes = [{**probe, "timeout": min(MAX_CASE_SECONDS, probe["timeout"])} for probe in probes]
    scope = _EXECUTION.get()
    cache = scope.setdefault("arms", {})
    for run in [*runs, *probes]:
        for arm in run.get("arms", []):
            if arm.get("contextKey") and arm.get("outcome") in {"passed", "failed"}:
                cache.setdefault(arm["contextKey"], {})[arm["key"]] = arm
    values = scope.setdefault("resultEvidence", {})
    def finish(probe, tree, execution, selected, before, after):
        arms = []
        for source, key, found in selected:
            context = key[:64]
            if not isinstance(found, dict):
                found = pending[key].result()
            if "result" in found:
                write = evidence_write(workflows[identity.key], "case-result", {"values": [found.pop("result")]})
                values[write.evidence_id] = write
                found["resultRef"] = write.evidence_id
            if "key" not in found:
                found["files"] = [name for name in probe["own"] if name not in written]
                inputs = _input_identity(identity, execution, found)
                found = {**found, "contextKey": context, "inputs": inputs,
                         "key": hashlib.sha256((context + inputs).encode()).hexdigest()}
                cache.setdefault(context, {})[found["key"]] = found
            arms.append({**found, "requestedTree": source})
        metadata = {"command": probe["command"], "support": probe.get("support", []), "timeout": probe["timeout"],
                    "probeFiles": probe["probeFiles"],
                    "candidateTree": after, "probeTree": tree, "originalTree": before,
                    "captureKey": probe.get("captureKey", probe.get("candidateKey", arms[-1]["key"])),
                    **({"armFiles": probe["armFiles"]} if "armFiles" in probe else {})}
        retained = next((run for run in reversed(runs) if run["candidateTree"] == after
                         and run["arms"] == arms
                         and all(run.get(key) == value for key, value in metadata.items())), None)
        if retained is not None:
            return retained
        outcomes = [arm["outcome"] for arm in arms]
        differs = next((arm["protocolError"] for arm in arms if arm.get("protocolError")), None)
        result_refs = []
        for left, right in zip(arms[:len(arms) // 2], reversed(arms[len(arms) // 2:])):
            if differs or left["outcome"] != "passed" or right["outcome"] != "passed":
                continue
            refs = [arm.get("resultRef") for arm in (left, right)]
            if refs[0] != refs[1]:
                if None in refs:
                    differs = "WORKFLOW_RESULT missing on " + ("original" if refs[0] is None else "candidate")
                else:
                    docs = [values[ref].document if ref in values else (read_evidence(identity, ref) or {}).get("document") for ref in refs]
                    if all(docs):
                        result_refs = refs
                        differs = _difference(*(doc["values"][0] for doc in docs)) or "different JSON values"
                    else:
                        differs = "structured result evidence unavailable"
            differs = differs or behavior_map.metric_gap(left, right)
        counts = [arm.get("metrics") for arm in (arms[0], arms[-1])]
        timed_out = any(arm["timedOut"] for arm in arms)
        valid = all(o == "passed" for o in outcomes[len(arms) // 2:]) and not timed_out and outcomes[0] in {"passed", "failed"} and not differs
        run = {**metadata, **({"differs": differs} if differs else {}), **({"resultRefs": result_refs} if result_refs else {}),
               "runIndex": len(runs), "candidateKey": arms[-1]["key"],
               **({"counts": {name: [count, counts[1][name]] for name, count in counts[0].items() if type(count) in (int, float) and type(counts[1].get(name)) in (int, float)}} if all(isinstance(side, dict) for side in counts) else {}),
               "comparison": "incomplete" if not valid else "preserved" if set(outcomes) == {"passed"} else "changed",
               "arms": arms, "valid": valid, "execution": execution, "exitCode": 0 if valid else 1,
               "timedOut": timed_out}
        if errors := behavior_map.work_errors(run):
            run.update(valid=False, exitCode=1, comparison="incomplete", differs=errors[0])
        runs.append(run)
        return run
    pending, alone = {}, {}
    def schedule(source, probe, prepared, command):
        files, own, timeout = _comparison_files(identity, probe), tuple(probe.get("armFiles") or ()), probe["timeout"]
        _, execution, environment = prepared
        tree = probe.get("probeTree", probe["candidateTree"])
        context = _execution_key(identity, source, tree, files, command, timeout, execution, own)
        found = next((arm for arm in reversed(list(cache.get(context, {}).values()))
                      if _captured(arm) and (arm["outcome"] == "passed" or source in probe.get("failing", (source,)))
                      and (inputs := _input_identity(identity, execution, arm))
                      and arm["key"] == hashlib.sha256((context + inputs).encode()).hexdigest()), None)
        if found is None:
            if context not in pending:
                state, frozen = _prepared_tree(identity, scope, source, tree, files, isolated="WORKFLOW_GROWTH" in execution["assignments"], own=own)
                if scope["pool"] is None:
                    cpus = sorted(os.sched_getaffinity(0))
                    starts = iter(range(os.getpid(), os.getpid() + 8))
                    scope["pool"] = ThreadPoolExecutor(min(len(cpus), 8), initializer=lambda: os.sched_setaffinity(0, [cpus[next(starts) % len(cpus)]]))
                    scope["memory"] = _memory_available() // min(len(cpus), 8)
                previous = scope["first"].get(source) if state["wait"] else None
                _require_overlay(_executable(identity, "bwrap", environment))
                execute = partial(_after, previous, identity, source, (state, frozen), command, timeout, environment, scope["cancel"],
                                  first=source not in scope["first"], scope=scope)
                pending[context] = scope["pool"].submit(execute, scope["memory"], tuple(scope["objects"].items()))
                alone[context] = execute, id(probe)
                if state["wait"]:
                    scope["first"].setdefault(source, pending[context])
            found = pending[context]
        return (source, context, found)
    def planned(probe):
        """A probe's command and environment, with its own files outside the checkout read before any arm of the call runs."""
        prepared = _comparison_input(identity, probe)
        probe["own"] = _own_files(identity, prepared[0])
        for name in probe["own"]:
            _sample_input(("read", name), partial(_read_digest, name))
        return prepared
    plans, contexts = [], {}
    for probe in probes:
        prepared = planned(probe)
        command, execution, _ = prepared
        tree = probe.get("probeTree", probe["candidateTree"])
        own = tuple(probe.get("armFiles") or ())
        for source, arm_command in _arm_commands(command, execution, original, candidate):
            contexts[_execution_key(identity, source, tree, _comparison_files(identity, probe), arm_command, probe["timeout"], execution, own)] = execution
        plans.append((probe, tree, prepared))
    def keys_for_arm(arm):
        context = arm["contextKey"]
        return [hashlib.sha256((context + _input_identity(identity, contexts[context], arm)).encode()).hexdigest()]
    workflows = scope.setdefault("workflow_ids", {})
    if identity.key not in workflows:
        active = read_active(identity) or {}
        workflows[identity.key] = active.get("workflowId") if isinstance(active.get("workflowId"), str) else None
    for arm in cached_arms(identity, workflows[identity.key], contexts, keys_for_arm):
        cache.setdefault(arm["contextKey"], {}).setdefault(arm["key"], arm)
    jobs = []
    def selections(first, last, probe, prepared):
        return [schedule(source, probe, prepared, command) for source, command in _arm_commands(*prepared[:2], first, last)]
    for probe, tree, prepared in plans:
        jobs.append((probe, tree, prepared[1], selections(original, candidate, probe, prepared), original, candidate))
    for position, capture in (recapture or {}).items():
        if extra := capture([found if isinstance(found, dict) else pending[context].result() for _, context, found in jobs[position][3]]):
            prepared = planned(extra)
            plans.append((extra, extra["probeTree"], prepared))
            jobs.append((extra, extra["probeTree"], prepared[1], selections(original, candidate, extra, prepared), original, candidate))
    cases, again = {case for _, case in alone.values()}, {}
    for key, (_, case) in alone.items():
        if (result := pending[key].result())["outcome"] == "incomplete" and not result.get("modelSession") and (len(cases) > 1 or not result["timedOut"]):
            again.setdefault(case, []).append(key)
    for keys in again.values():
        for key in keys:
            pending[key] = scope["pool"].submit(alone[key][0], _memory_available(), tuple(scope["objects"].items()))
            pending[key].result()
    written = set()  # a file a run of this call wrote is its output: no arm rests on it, and a reused arm that read it runs again
    if pending:
        names = {name for probe, _, _ in plans for name in probe["own"]} | {
            name for _, _, _, selection, _, _ in jobs for _, _, arm in selection if isinstance(arm, dict) for name in arm.get("files", ())}
        def changed():
            samples = scope["samples"]
            moved = {name for name in names if samples.get(("read", name)) != _read_digest(name)}
            for name in moved:
                samples.pop(("read", name), None)
            for key in [key for key, record in scope["inputs"].items() if moved.intersection(record["files"])]:
                del scope["inputs"][key]
            return moved
        if written := changed():
            for index, ((probe, tree, prepared), job) in enumerate(zip(plans, jobs)):
                if any(isinstance(arm, dict) and written.intersection(arm.get("files", ())) for _, _, arm in job[3]):
                    first, last = job[-2:]
                    jobs[index] = (probe, tree, prepared[1], selections(first, last, probe, prepared), first, last)
            for future in pending.values():
                future.result()
            written |= changed()
    compared = [finish(*job) for job in jobs]
    for result in compared:
        result["sensitive"] = not passing_original and behavior_map.original_outcome(result) == "failed" and result["arms"][-1]["outcome"] == "passed"
    return compared


def _compare(identity: RepoIdentity, original: str, candidate: str, probe: JsonObject, runs: list[JsonObject], *, passing_original: bool = False) -> JsonObject:
    return _compare_many(identity, original, candidate, [probe], runs, passing_original=passing_original)[0]
