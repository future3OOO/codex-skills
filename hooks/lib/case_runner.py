"""Run the probes of `.workflow-probes/` on Git source trees and judge them: the one pass-or-fail decision."""
from __future__ import annotations

from collections import ChainMap
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, suppress
from functools import lru_cache, partial
import hashlib
from itertools import groupby
from io import BytesIO
import json
import math
import os
from pathlib import Path, PurePosixPath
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

from . import SESSION_LOG, secure_dir
from ._workflow_db import WorkflowError, read_active
from .command_runner import _tail, join_streams, probe_command, run as _run, split_assignments
from .repo_identity import CanonicalRoot, RepoIdentity
from .state_store import _EXECUTION, _flock, _git, atomic_write_bytes, blob_reader, comparison_scope, repo_state_dir

JsonObject = dict[str, object]
_Input = TypeVar("_Input")
MAX_CASE_SECONDS = 30.0
SESSION_SECONDS = 300.0  # limit for a case that runs a real model session
FOLDER = ".workflow-probes"
CONTROL = (".gitignore", "contract.md", "manifest")  # the folder's own files, never laid over a version
OUTPUT_KEPT = 4000  # characters of a run's output a judgment keeps; a failing run's whole output is its log
NAMES_NONE = f"names no file in {FOLDER}/: a change probe runs the same probe code on both versions"
EMPTY_RESULTS = (None, [], {})  # a change probe's printed result that keeps nothing, not even its case names
_MANIFEST = re.compile(r"(change|kept|floor|observe):\s*(\S.*)")
_COST_VALUE = re.compile(rb"([^\s]+)(?:\s+([A-Za-z][A-Za-z0-9_/-]*))?")
_SIZE_UNITS = frozenset({"b", "byte", "bytes", "kb", "kib", "mb", "mib", "gb", "gib", "stdoutbytes", "stderrbytes", "outputbytes"})
_DIAGNOSTIC_UNITS = frozenset({"s", "sec", "secs", "second", "seconds", "ms", "msec", "us", "usec", "ns", "nsec"})


class Unstartable(WorkflowError):
    """A probe command the runner cannot start by its words alone."""


def scratch_path(identity: RepoIdentity, state: JsonObject | None = None) -> str | None:
    """The active pass's scratch directory, kept with its execution trees until the next pass begins."""
    active = state if state is not None else read_active(identity)
    wid = active.get("workflowId") if isinstance(active, dict) else None
    if not isinstance(wid, str) or not wid.strip():
        return None
    return str(repo_state_dir(identity) / "execution-trees" / wid / "scratch")


def _sample_input(key: tuple[object, ...], read: Callable[[], _Input]) -> _Input:
    scope = _EXECUTION.get()
    if scope is None:
        return read()
    if key not in scope["samples"]:
        scope["samples"][key] = read()
    return scope["samples"][key]


def _executable(identity: RepoIdentity, command: str, environment: dict[str, str] | None = None) -> str:
    if os.path.dirname(command):
        return os.path.normpath(os.path.join(identity.root, command))
    search = _sample_input(
        ("search", identity.root, (os.environ if environment is None else environment).get("PATH")),
        lambda: os.pathsep.join(os.path.join(identity.root, entry) for entry in os.get_exec_path(environment)),
    )
    executable = _sample_input(("which", command, search), lambda: shutil.which(command, path=search))
    if executable is None:
        raise Unstartable("probe executable is unavailable: " + command)
    return executable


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


def _rests_on(identity: RepoIdentity, words: list[str], environment: dict[str, str], probes: dict, observe: bool) -> tuple[str, tuple[str, ...] | None]:
    """Fingerprint the real environment, named tools and packages. Stop at the first non-program
    argument (one PATH miss may cost 40 ms). Shell token groups only hint at dependencies, never argv."""
    inputs = sorted(environment.items())
    def digest():
        programs = []
        def collect(words, environment):
            name = _executable(identity, words[0], environment)
            if observe and os.sep in words[0] and not os.access(name, os.X_OK):
                return
            programs.append(name)
            for word in words[1:]:
                if (os.sep in word or word[:1] in ("", *"-0123456789") or "=" in word or word.partition("::")[0] in probes
                        or os.path.lexists(os.path.join(identity.root, word))):
                    continue
                try:
                    programs.append(_executable(identity, word, environment))
                except Unstartable:
                    break
        if observe:
            programs.append(words[0])
            lex = shlex.shlex(words[2], posix=True, punctuation_chars="();&|")
            lex.whitespace_split = True
            with suppress(ValueError):  # leave syntax diagnostics to the shell
                for op, group in groupby(lex, lambda word: bool(word) and not word.strip(lex.punctuation_chars)):
                    if not op:
                        with suppress(ValueError, Unstartable):  # assignments, builtins or dynamic commands
                            names, overrides = split_assignments(list(group))
                            collect(names, environment | overrides if overrides else environment)
        else:
            collect(words, environment)
        tools = [_tool_input(name) for name in programs]
        roots = {root.parent.parent for name, target, _ in tools for root in (Path(name), Path(target))}
        packages = sorted({(str(path), path.stat().st_mtime_ns) for root in roots for path in root.glob("lib/python*/*-packages")})
        nodes = _sample_input(("node-packages", identity.root), lambda: _node_inputs(Path(identity.root)))
        return hashlib.sha256(json.dumps([inputs, tools, packages, nodes]).encode()).hexdigest(), tuple(programs) if observe else None
    return _sample_input(("rests", identity.root, observe, *words, *inputs), digest)


def _stamp(path: Path | str):
    try:
        info = os.lstat(path)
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


def _prepared_tree(identity: RepoIdentity, scope, laid: str, tree: str, probes: dict):
    """A checkout of `tree` to run on, with the probe files beside it: this pass's kept one, updated in place with
    what earlier runs built, or a fresh one. Git sees the version alone there, as it does in the lead's checkout:
    each probe file, at its repo-relative path and in the folder, is an untracked file the checkout excludes."""
    if laid not in scope["sources"]:
        cache = scope.get("kept", {}).get(laid)
        if cache:
            cache.mkdir(parents=True, exist_ok=True)
        work = Path(scope["resources"].enter_context(tempfile.TemporaryDirectory(
            prefix="source-", dir=cache.parent if cache else scope["root"])))
        kept = bool(cache and (cache / "tree").is_dir() and (cache / "alternates").is_file())
        if kept:
            os.replace(cache / "tree", work / "tree")
        root = work / "tree"
        measure = bool(cache and not (cache / "wait").is_file())
        wait = (cache / "wait").read_text() == "1" if cache and not measure else bool(cache)
        alternates = root / ".git/objects/info/alternates"
        if kept:
            laid_before = {re.sub(r"\\(.)", r"\1", line) for line in (root / ".git/info/exclude").read_text().splitlines()}
            places_file = root / ".git/info/workflow-places"
            prev_places = json.loads(places_file.read_text()) if places_file.is_file() else {}
            paths = (cache / "alternates").read_text().splitlines()
            alternates.write_text("".join(path + "\n" for path in paths))
        else:
            laid_before, prev_places = set(), {}
            subprocess.run(["git", "clone", "--shared", "--quiet", "--no-checkout", "--template=", identity.root, str(root)], check=True, capture_output=True)
            paths = alternates.read_text().splitlines()
            if cache:
                (cache / "alternates").write_text("".join(path + "\n" for path in paths))
        for path in paths:
            if path not in scope["objects"]:
                scope["objects"][path] = Path("/tmp") / f".workflow-objects-{len(scope['objects'])}"
        snapshot = RepoIdentity(CanonicalRoot(str(root)), identity.key)
        entries = {name: value for name, value in _tree_entries(identity, tree).items() if value[0] != "160000"}
        places = {place + name: value for name, value in probes.items() for place in ("", FOLDER + "/") if place or name not in entries}
        for name in laid_before - {"/" + name for name in (*places, *entries)}:  # a probe file the folder no longer holds
            stale = root / name[1:]
            if stale.is_file() or stale.is_symlink():
                stale.unlink()
            for parent in stale.parents:
                if parent == root or not parent.is_dir() or any(parent.iterdir()):
                    break
                parent.rmdir()
        replaced = {}
        if kept:
            names = _git(snapshot, "diff", "--name-only", "--no-ext-diff", "--no-renames", "-z", tree)
            replaced = {os.fsdecode(name): before[3] for name in names.split(b"\0") if name
                        and (before := _stamp(root / os.fsdecode(name))) and stat.S_ISREG(before[0])}
        _git(snapshot, "read-tree", "--reset", "-u", tree)
        for name, previous in replaced.items():
            _advance_timestamp(root / name, previous)
        if kept:
            _git(snapshot, "clean", "-fd")
        read = _reader(identity)
        for name, (mode, oid) in places.items():
            if prev_places.get(name) != [mode, oid] or _stamp(root / name) is None:
                _write_entry(root, name, mode, read(oid))
        (root / ".git/info").mkdir(exist_ok=True)
        (root / ".git/info/workflow-places").write_text(json.dumps({name: list(value) for name, value in places.items()}))
        (root / ".git/info/exclude").write_text("".join("/" + re.sub(r"([\\*?\[\]])", r"\\\1", name) + "\n" for name in places))
        alternates.write_text("".join(str(scope["objects"][path]) + "\n" for path in paths))
        metadata: dict[str, tuple[str, bytes | None]] = {}
        directories: list[str] = []
        if wait:  # overlay runs never restore into the prepared tree; skip .git snapshot entirely there
            git_dir = root / ".git"
            for dirpath, dirnames, filenames in os.walk(git_dir):
                rel_dir = os.path.relpath(dirpath, root)
                for dname in dirnames:
                    directories.append(f"{rel_dir}/{dname}")
                for fname in filenames:
                    rel = f"{rel_dir}/{fname}"
                    full = Path(dirpath) / fname
                    mode = "100755" if full.stat().st_mode & 0o111 else "100644"
                    # .git/index is rebuilt from `tree` on mutation instead of slurping it into RAM
                    metadata[rel] = (mode, None if rel == ".git/index" else full.read_bytes())
        scope["sources"][laid] = {"root": root, "identity": identity, "tree": tree, "metadata": metadata, "managed": entries | places,
                                  "directories": directories, "ignore": None, "read": read, "resources": scope["resources"],
                                  "cache": cache, "wait": wait, "measure": measure, "times": []}
    return scope["sources"][laid]


def _finish_kept_trees():
    """Keep each pass tree for the next call unless its first run timed out, and note once whether later runs wait for the first."""
    for state in _EXECUTION.get()["sources"].values():
        cache = state["cache"]
        primer = state.get("primer", state) if state["wait"] else state
        if not cache or primer.get("result", {}).get("timedOut", False):
            continue
        try:
            first = next((seconds for initial, seconds in state["times"] if initial), None)
            others = [seconds for initial, seconds in state["times"] if not initial]
            if state["measure"] and first is not None and others:
                (cache / "wait").write_text("1" if first >= 2 * median(others) else "0")
            os.replace(primer["root"], cache / "tree")
        except OSError as error:
            print("Prepared tree not retained: " + str(error), file=sys.stderr)


def _ignored(state, name: str) -> bool:
    if name == ".git" or name.startswith(".git/"):
        return False
    if state["ignore"] is None:
        state["ignore"] = state["resources"].enter_context(subprocess.Popen(
            ["git", "-C", str(state["root"]), "check-ignore", "--no-index", "--stdin", "-z", "--verbose", "--non-matching"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={**os.environ, "GIT_FLUSH": "1"}))
        state["resources"].callback(state["ignore"].stdin.close)
        state["ignore_buf"] = bytearray()
    process = state["ignore"]
    process.stdin.write(os.fsencode(name) + b"\0")
    process.stdin.flush()
    buf = state["ignore_buf"]
    fd = process.stdout.fileno()
    fields = []
    pos = 0
    while len(fields) < 4:
        end = buf.find(b"\0", pos)
        if end < 0:
            chunk = os.read(fd, 4096)
            if not chunk:
                raise WorkflowError("Git ignore classification unavailable; comparison not recorded")
            buf.extend(chunk)
            continue
        fields.append(bytes(buf[pos:end]))
        pos = end + 1
    del buf[:pos]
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


def _restore_case(state, before):
    root = state["root"]
    restore_index = False
    for name, expected in before.items():
        if _stamp(root / name) != expected:
            if name in state["metadata"]:
                mode, data = state["metadata"][name]
                if data is None and name == ".git/index":
                    restore_index = True
                    continue
            else:
                mode, oid = state["managed"][name]
                data = state["read"](oid)
                if data is None:
                    raise WorkflowError("source restoration object unavailable: " + oid)
            _write_entry(root, name, mode, data, expected[3] if expected and stat.S_ISREG(expected[0]) else 0)
    if restore_index:
        _git(state["identity"], "read-tree", state["tree"], env={"GIT_INDEX_FILE": str(root / ".git/index")})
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


def _after(previous, identity, state, command, timeout, environment, cancel, memory, objects, *, first=False, scope=None, profile_tools=None):
    """One run on a prepared tree: the first of a tree whose runs wait for it runs in the tree itself, which is
    restored afterwards and keeps what it built; every other run gets an overlay of its own."""
    if previous is not None:
        previous.result()
    token = _EXECUTION.set(scope) if scope is not None and _EXECUTION.get() is None else None
    origin = state["primer"] if previous is not None else state
    restore = first and state["wait"]
    try:
        with ExitStack() as resources:
            private = {**state, "root": origin["root"], "ignore": None}
            if not restore:
                directory = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="case-", dir="/tmp")))  # under the /tmp a run does not see
                for name in ("upper", "work"):
                    (directory / name).mkdir()
                private.update(root=directory / "upper", lower=origin["root"], work=directory / "work", scratch=directory)
            else:
                state["primer"] = private
            if cancel.is_set():
                raise WorkflowError("comparison interrupted")
            before = {name: _stamp(private["root"] / name) for name in [*state["managed"], *state["metadata"]]} if restore else {}
            try:
                result = _execute_case(identity, private["root"], command, timeout, environment, cancel, memory, objects,
                                       overlay=private if private.get("lower") else None, profile_tools=profile_tools)
                if restore:
                    private["result"] = result
                if state["measure"] and not result["timedOut"]:
                    state["times"].append((restore, result["seconds"]))
                return result
            finally:
                if before:
                    _restore_case(private, before)
    finally:
        if token is not None:
            _EXECUTION.reset(token)


_CPU_SUPERVISOR = '''import _signal as signal,ctypes,os,sys,time
if ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0):
    raise OSError(ctypes.get_errno(),"cannot supervise case descendants")
ctrl=int(sys.argv[1]);share=int(sys.argv[2]);over=0;session=sys.argv[3]
pid=os.fork()
if pid==0:
    os.close(ctrl)
    os.execvp(sys.argv[4],sys.argv[4:])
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
def check_session(pids,started):
    global session
    for child in pids:
        try: descriptors=os.listdir(f"/proc/{child}/fd")
        except OSError: continue
        for descriptor in descriptors:
            try: path=os.readlink(f"/proc/{child}/fd/{descriptor}")
            except OSError: continue
            if "/sessions/" not in path: continue
            if isinstance(session,str):
                before=time.monotonic()
                import re
                session=re.compile(session)
                started+=time.monotonic()-before
            if not session.search(path): continue
            try:
                with open(f"/proc/{child}/fdinfo/{descriptor}") as handle: flags=int(handle.read().split("flags:",1)[1].split()[0],8)
            except (OSError,IndexError,ValueError): continue
            if flags&os.O_ACCMODE!=os.O_RDONLY:
                os.write(ctrl,b"S\\n");session=None
                return started
    return started
def check(signum,frame):
    global over
    started=time.monotonic()
    pids=owned()
    if session: started=check_session(pids,started)
    if not over and charged(pids,cheap)>share and (used:=charged(pids,("smaps_rollup",("Pss_Anon:","SwapPss:")),cheap))>share: over=used
    for child in pids if over else ():
        try: os.kill(child,signal.SIGKILL)
        except ProcessLookupError: pass
    signal.setitimer(signal.ITIMER_REAL,max(.1,50*(time.monotonic()-started)))
signal.signal(signal.SIGALRM,check)
signal.setitimer(signal.ITIMER_REAL,.1)
cpu=0.;status=None;peak=blocks=0
while True:
    try: child,result,usage=os.wait4(-1,0)
    except ChildProcessError: break
    cpu+=usage.ru_utime+usage.ru_stime
    peak=max(peak,usage.ru_maxrss*1024)
    blocks+=usage.ru_oublock
    if child==pid: status=os.waitstatus_to_exitcode(result)
signal.setitimer(signal.ITIMER_REAL,0)
with open("/proc/self/io") as f:
    io=dict(line.split() for line in f)
os.write(ctrl,b"[%r,%d,%d,%d,%s,%s]\\n"%(cpu,over,peak,blocks*512,io["syscw:"].encode(),io["wchar:"].encode()))
os.close(ctrl)
if status<0:
    if status!=-signal.SIGKILL: signal.signal(-status,signal.SIG_DFL)
    os.kill(os.getpid(),-status)
sys.exit(status)
'''


SIZES = ((8, 8), (32, 8), (8, 32))
_METRICS = ("cpuSeconds", "over", "peakBytes", "blockWriteBytes", "writes", "writeBytes")


def usage_fields(lines):
    return dict(zip(_METRICS, json.loads(lines[-1]) if lines else [None, 0]))


def stored(root):
    import stat
    files = {}
    for folder, dirs, names in os.walk(root):
        dirs[:] = [d for d in dirs if d != ".git"]
        for name in names:
            path = Path(folder) / name
            info = path.lstat()
            if stat.S_ISREG(info.st_mode):
                files[str(path)] = (info.st_size, info.st_mtime_ns, info.st_ino, info.st_ctime_ns)
    return files


def storage(before, after, initial):
    count = written = retained = 0
    for path, entry in after.items():
        if before.get(path) != entry:
            count += 1
            written += entry[0]
        if initial.get(path) != entry:
            retained += entry[0]
    return {"filesWritten": count, "rewrittenBytes": written, "storedBytes": retained}


def growth(samples):
    """Compare independent axes, never a probe's ceiling. Keep the raw observations too."""
    base, active, unused = samples
    notes, problems = [], []
    for axis, larger in (("active", active), ("unused", unused)):
        same = base["digest"] == larger["digest"]
        if axis == "unused" and not same:
            problems.append("unused state changed the preserved output")
        if base.get("costUnit") != larger.get("costUnit"):
            problems.append(f"inconsistent {axis} work units")
        for key in ("cost", "rowsRead", "rowsRewritten", "setup", "deferred", "filesWritten",
                    "rewrittenBytes", "storedBytes", "writes", "writeBytes", "blockWriteBytes",
                    "cpuSeconds", "seconds", "peakBytes"):
            if (key in base) != (key in larger):
                problems.append(f"missing {axis} {key}")
            if key not in base or key not in larger or larger[key] <= base[key]:
                continue
            note = f"{axis} 8→32 {key} {base[key]}→{larger[key]} output={'equal' if same else 'changed'}"
            notes.append(note)
            if same and key in ("cost", "rowsRead", "rowsRewritten", "setup", "deferred",
                                "filesWritten", "rewrittenBytes", "storedBytes"):
                problems.append(note)
    return notes, problems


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


def _printed(raw: bytes, name: bytes) -> bytes | None:
    """What the last line declaring `name` says."""
    at = raw.rfind(b"\n" + name) + 1
    if not at and not raw.startswith(name):
        return None
    end = raw.find(b"\n", at)
    return raw[at + len(name):len(raw) if end < 0 else end].strip()


def _protocol(raw: bytes, stderr: bytes) -> JsonObject:
    """A run's declarations, each on stdout, else on stderr: the result both versions print alike, the last of its
    kind, and the total work count its operation did, which a run declares once."""
    fields: JsonObject = {}
    for field in ("result", "cost"):
        name = f"WORKFLOW_{field.upper()}=".encode()
        text = _printed(raw, name)
        if text is None and (text := _printed(stderr, name)) is None:
            continue
        try:
            if field == "result":
                fields[field] = json.loads(text)
            elif sum(stream.count(b"\n" + name) + stream.startswith(name) for stream in (raw, stderr)) > 1:
                fields["protocolError"] = "invalid WORKFLOW_COST: declare one scalar per run; print other named counts as native output"
            else:
                matched = _COST_VALUE.fullmatch(text)
                if not matched:
                    raise ValueError(text)
                value = float(matched[1])
                if not (math.isfinite(value) and value >= 0):
                    raise ValueError(value)
                fields["cost"] = value
                if matched[2]:
                    fields["costUnit"] = matched[2].decode("ascii")
        except ValueError:
            fields["protocolError"] = f"invalid WORKFLOW_{field.upper()}"
    for key, name in (("rowsRead", b"WORKFLOW_ROWS_READ="), ("rowsRewritten", b"WORKFLOW_ROWS_REWRITTEN="),
                      ("setup", b"WORKFLOW_SETUP="), ("deferred", b"WORKFLOW_DEFERRED=")):
        value = _printed(raw, name)
        if value is None and (value := _printed(stderr, name)) is None:
            continue
        if (len(value) <= 20 and value.isdigit()
                and sum(s.count(b"\n" + name) + s.startswith(name) for s in (raw, stderr)) == 1):
            fields[key] = int(value)
        else:
            fields["protocolError"] = f"invalid {name.decode()}"
    return fields


def native_output(output: bytes) -> str:
    """A bounded excerpt, preferring complete object lines and named fields over transcript fragments."""
    notes, records = bytearray(), bytearray()
    # A verbose setup can otherwise crowd the same field's post-transition value out of the excerpt.
    fields: dict[bytes, list[bytes]] = {}
    remaining = 1600
    for line in BytesIO(output):
        if line.startswith((b"WORKFLOW_RESULT=", b"WORKFLOW_COST=")) or not (line := line.strip()):
            continue
        if line.startswith(b"{") and line.endswith(b"}") and len(records) + len(line) <= 1600:
            records.extend(line + b"\n")
        elif len(line) <= 1600 and b"=" in line:
            key = line[:line.index(b"=")]
            if len(line) <= remaining:
                fields.setdefault(key, []).append(line)
                remaining -= len(line) + 1
            elif values := fields.get(key):
                values[1:] = [line]
        if len(notes) <= 801 or not (records or fields):
            notes.extend(line + b"\n")
            if len(notes) > 801:
                notes[400:-400] = b"\n...\n"
    if len(notes) > 801:
        for values in fields.values():
            for line in values:
                if len(records) + len(line) <= 1600:
                    records.extend(line + b"\n")
    return (records if len(notes) > 801 and records else notes).decode("utf-8", "replace").rstrip()


def run_case(snapshot: RepoIdentity, command: list[str], timeout: float, environment: dict[str, str],
             *, cancel=None, pass_fds=(), head=False) -> tuple[JsonObject, bytes, bytes]:
    """Run a prepared command and interpret its complete streams before bounding diagnostics."""
    started = time.perf_counter()
    raw, err, code, timed_out = _run(command, snapshot, timeout, env=environment, cancel=cancel,
                                     split=True, pass_fds=pass_fds)
    arm = {"outcome": "incomplete" if timed_out else "passed" if code == 0 else "failed",
           "exitCode": code, "timedOut": timed_out, "seconds": round(time.perf_counter() - started, 3)}
    if not head:
        arm.update(_protocol(raw, err))
    return arm, raw, err


def _execute_case(identity: RepoIdentity, root: Path, command: list[str], timeout: float, environment: dict[str, str],
                  cancel, memory: int, objects, *, overlay=None, profile_tools: tuple[str, ...] | None = None) -> JsonObject:
    head = profile_tools is not None
    with ExitStack() as resources:
        base = overlay["scratch"] if overlay else Path(resources.enter_context(tempfile.TemporaryDirectory(prefix="workflow-proof-", dir="/tmp")))
        private_tmp = base / "tmp"
        private_tmp.mkdir()
        snapshot = RepoIdentity(CanonicalRoot(str(root)), identity.key)
        runner_env = dict(environment)
        env = dict(runner_env)
        env.update(PWD=identity.root, TMPDIR="/tmp", CODEX_WORKFLOW_STATE_ROOT="/tmp/.workflow-state")
        actual = [_executable(identity, command[0], env), *command[1:]]
        binding = ["bwrap", "--die-with-parent", "--dev-bind", "/", "/",
                   "--bind", str(private_tmp), "/tmp",
                   *(arg for original, mount in objects for arg in ("--ro-bind", original, str(mount)))]
        if overlay:
            binding.extend(("--overlay-src", str(overlay["lower"]), "--overlay", str(root), str(overlay["work"]), identity.root))
        else:
            binding.extend(("--bind", str(root), identity.root))
        binding.extend(arg for key, value in env.items() if runner_env.get(key) != value for arg in ("--setenv", key, value))
        dependencies = Path(identity.root) / "node_modules"
        runtimes = [dependencies] if dependencies.is_dir() else []
        for runtime in dict.fromkeys(Path(name).parent.parent for name in profile_tools or actual[:1]):
            if runtime.is_relative_to(identity.root) and (runtime / "pyvenv.cfg").is_file():
                runtimes.append(runtime)
        for index, runtime in enumerate(runtimes):
            runtime_upper = base / f"runtime-{index}"
            runtime_work = base / f"runtime-work-{index}"
            runtime_upper.mkdir()
            runtime_work.mkdir()
            binding.extend(("--overlay-src", str(runtime), "--overlay", str(runtime_upper), str(runtime_work), str(runtime)))
        baseline = stored(root) if "WORKFLOW_ACTIVE" in environment else None
        ctrl_r, ctrl_w = os.pipe()
        os.set_blocking(ctrl_r, False)
        buf, saw_session = bytearray(), False
        def drain() -> None:
            nonlocal saw_session
            while True:
                try:
                    chunk = os.read(ctrl_r, 4096)
                except BlockingIOError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
            if not saw_session and (buf.startswith(b"S\n") or b"\nS\n" in buf):
                saw_session = True
        launched = time.monotonic()
        def should_stop() -> bool:
            if cancel.is_set():
                return True
            if (spent := time.monotonic() - launched) < timeout:
                return False
            drain()
            return spent >= SESSION_SECONDS or not saw_session
        stop = SimpleNamespace(is_set=should_stop)
        try:
            arm, raw, err = run_case(snapshot, [*binding, "--chdir", identity.root, "--", sys.executable, "-I", "-S", "-c",
                                                _CPU_SUPERVISOR, str(ctrl_w), str(memory), SESSION_LOG.pattern, *actual],
                                     max(timeout, SESSION_SECONDS), runner_env, cancel=stop, pass_fds=(ctrl_w,), head=head)
        finally:
            os.close(ctrl_w)
            drain()
            os.close(ctrl_r)
        lines = [line for line in buf.splitlines() if line and line != b"S"]
        arm.update(usage_fields(lines))
        output = join_streams(raw, err)
        arm["output"] = _tail(output)[-OUTPUT_KEPT:]
        if baseline is not None:
            after = stored(root)
            after.update(stored(private_tmp))
            for index in range(len(runtimes)):
                after.update(stored(base / f"runtime-{index}"))
            arm.update(storage(baseline, after, baseline))
            if "result" in arm:
                result = json.dumps(arm["result"], sort_keys=True).encode()
                arm.update(digest=hashlib.sha256(result).hexdigest(), outputBytes=len(result))
        if head:
            arm["observation"] = output[:1600].decode("utf-8", "replace")
        elif len(output) > OUTPUT_KEPT:  # the retained tail can omit project counts
            arm["observation"] = native_output(output)
        if over := arm.pop("over"):
            arm["outcome"] = "incomplete"
            arm["error"] = f"memory: the run held {over >> 20} MB over its {memory >> 20} MB share"
        if saw_session:
            arm["session"] = True
        if (output or head) and (cache_root := (_EXECUTION.get() or {}).get("cache_root")) is not None:  # a compact package names it
            kept = secure_dir(cache_root / "output") / f"{hashlib.sha256(output).hexdigest()[:16]}.txt"
            if not kept.exists():
                kept.write_bytes(output)
            arm["log"] = str(kept)
        return arm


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


def _memory_available() -> int:
    with open("/proc/meminfo") as meminfo:
        return next(int(line.split()[1]) for line in meminfo if line.startswith("MemAvailable:")) * 1024


def store_folder(identity: RepoIdentity, name: str) -> None:
    """Move the folder out of the checkout, to the workflow state of the pass that wrote it."""
    folder = Path(identity.root) / FOLDER
    if os.path.lexists(folder):
        target = secure_dir(repo_state_dir(identity) / "probes") / name
        while os.path.lexists(target):
            target = target.with_name(target.name + "+")
        shutil.move(folder, target)


def new_folder(identity: RepoIdentity, previous: str | None) -> None:
    """A pass's folder, empty and ignoring itself: no commit, candidate tree or shared Git file ever holds it."""
    store_folder(identity, previous or "unowned")
    folder = Path(identity.root) / FOLDER
    folder.mkdir()
    (folder / ".gitignore").write_text("*\n")


def folder_tree(identity: RepoIdentity) -> str | None:
    """The folder's files as a Git tree written from a private index, or None without a folder. One call writes it
    once for each state of the folder's files it meets."""
    folder = os.path.join(identity.root, FOLDER)
    if not os.path.isdir(folder) or os.path.islink(folder):
        return None
    stamps = sorted((path, *_stamp(path)) for top, _, names in os.walk(folder) for name in names for path in (f"{top}{os.sep}{name}",))
    # compiled Python is no probe: a run by hand rewrites it
    return _sample_input(("folder", *stamps), lambda: _indexed(identity, "--empty", (
        ("--work-tree", folder, "add", "-A", "-f", "--", ".", ":(exclude,glob)**/__pycache__/**"), None)))


def folder_text(identity: RepoIdentity, name: str) -> str:
    path = Path(identity.root) / FOLDER / name
    try:
        return path.read_text("utf-8", "replace") if path.is_file() and not path.is_symlink() else ""
    except OSError:
        return ""


def manifest_lines(identity: RepoIdentity, folder: str | None = None) -> tuple[list[tuple[str, str]], list[str]]:
    """The manifest's probes in order, each its kind and command, and the lines that are neither: of the folder as it
    stands, or of a stored `folder`."""
    if folder is None:
        return _parse_manifest(folder_text(identity, "manifest"))

    def stored():
        entry = _tree_entries(identity, folder).get("manifest")
        return _parse_manifest(_reader(identity)(entry[1]).decode("utf-8", "replace") if entry else "")
    return _sample_input(("manifest", identity.root, folder), stored)


def _parse_manifest(text: str) -> tuple[list[tuple[str, str]], list[str]]:
    probes, others = [], []
    for line in map(str.strip, text.splitlines()):
        if found := _MANIFEST.fullmatch(line):
            probes.append((found[1], found[2].strip()))
        elif line:
            others.append(line)
    return probes, others


CaseOwners = dict[tuple[str, str], str]


def case_owners(identity: RepoIdentity, source: str | CaseOwners | None) -> CaseOwners:
    """Case -> input snapshot. A legacy caller supplies one folder for its entire manifest."""
    if isinstance(source, str):
        return dict.fromkeys(manifest_lines(identity, source)[0], source) if source else {}
    return source or {}


def _approved_units(identity: RepoIdentity, owners: CaseOwners, manifest, live: str):
    return {f: _sample_input(("approved", identity.root, f), partial(_folder_probes, identity, f))
            for f in {owners[entry] for entry in manifest if entry[0] != "observe" and entry in owners} if f != live}


def probe_slot(kind: str | None, command: str) -> tuple[str | None, str]:
    """A profile or floor keeps its kind; an unlisted check gets its kind from the original, never a finding's label."""
    return (kind if kind in ("floor", "observe") else None, command)


def read_folder(identity: RepoIdentity, versions: tuple[str, ...], floor_folder: str | CaseOwners | None = None, *, extra=()):
    """The folder as the judge reads it: its tree, what is wrong with it, the probe files to lay over each version
    (path to mode and blob), and the manifest's probes. A probe file has a path of its own: none of the original's,
    and one of the candidate's only with identical content, which is how a probe ships."""
    folder, errors, probes = folder_tree(identity), [], {}
    if folder is None:
        return None, [f"{FOLDER}/ is missing: begin creates it"], probes, []
    for name, (mode, oid) in _tree_entries(identity, folder).items():
        if mode not in {"100644", "100755"}:
            errors.append(f"{FOLDER}/{name} is no regular file")
        elif name not in CONTROL:
            probes[name] = (mode, oid)
    if folder_text(identity, ".gitignore").strip() != "*":
        errors.append(f"{FOLDER}/.gitignore must hold only `*`, which keeps the folder out of Git")
    manifest, others = manifest_lines(identity)
    approved_owners = case_owners(identity, floor_folder)
    errors += [f"manifest line is no probe (change: COMMAND, kept: COMMAND, floor: COMMAND, or observe: COMMAND): {line}" for line in others]
    if extra:
        listed = {probe_slot(*entry) for entry in manifest}
        for item in extra:
            kind, command = item if isinstance(item, tuple) else (None, item)
            key = probe_slot(kind, command)
            if key not in listed:
                listed.add(key)
                manifest.append((kind, command))
    unit_probes = _approved_units(identity, approved_owners, manifest, folder)
    checked = (probes, *(files for files in unit_probes.values() if files and files != probes))
    names = set().union(*checked)
    parents = {str(path) for name in names for path in PurePosixPath(name).parents} - {"."}
    paths = names | parents
    pathspec = sorted(paths)
    for position, version in enumerate(versions if paths else ()):
        owner = "a candidate file with other content" if position else "a file of the original"
        for record in filter(None, _git(identity, "ls-tree", "-z", version, "--", *pathspec, env={"GIT_LITERAL_PATHSPECS": "1"}).split(b"\0")):
            (mode, kind, oid), name = record.split(b"\t", 1)[0].decode().split(), os.fsdecode(record.split(b"\t", 1)[1])
            if name not in paths:  # a neighbour Git lists beside a deeper path
                continue
            if name in parents and kind != "tree":
                errors.append(f"a probe file lies under {name}, {owner.replace(' with other content', '')}")
            elif any(name in unit and (not position or unit[name] != (mode, oid)) for unit in checked):
                errors.append(f"{FOLDER}/{name} takes the path of {owner}")
    return folder, errors, probes, manifest


def _named_probes(identity: RepoIdentity, words: list[str], probes: dict) -> set[str]:
    """Probe files a command names directly or by a directory holding them, as written in the folder or laid over."""
    matched: set[str] = set()
    for word in words:
        for value in {word, word.partition("=")[2]} - {""}:
            path, deep = value.split("::", 1)[0].removeprefix(identity.root + "/"), False
            if path.endswith("/..."):
                path, deep = path[:-4], True
            path = os.path.normpath(path).removeprefix(FOLDER + "/") if path else ""
            if path in probes:
                matched.add(path)
            elif path not in ("", ".", FOLDER):
                matched.update(name for name in probes if name.startswith(path + "/"))
            elif path in (".", FOLDER):
                matched.update(name for name in probes if deep or path == FOLDER or "/" not in name)
    return matched


def _folder_probes(identity: RepoIdentity, folder: str) -> dict[str, tuple[str, str]]:
    return {name: value for name, value in _tree_entries(identity, folder).items()
            if name not in CONTROL and value[0] in {"100644", "100755"}}


@comparison_scope()
def restore_floor(identity: RepoIdentity, author_folder: str | CaseOwners | None, *, withdrawn: set[str] | None = None,
                  reviewed: str | None = None) -> None:
    """Put back every active approved manifest line and each probe file its command names from `author_folder` into `.workflow-probes/`."""
    folder_root = Path(identity.root) / FOLDER
    owners = {entry: f for entry, f in case_owners(identity, author_folder).items()
              if not withdrawn or entry[1] not in withdrawn}
    if not owners or not (live_tree := folder_tree(identity)) or all(f == live_tree for f in owners.values()):
        return
    # A profile owns a manifest line, never check files, even for the same command.
    checks = {entry: f for entry, f in owners.items() if entry[0] != "observe"}
    folders = dict.fromkeys(checks.values())
    live = _tree_entries(identity, live_tree)
    probes_by_folder = {folder: _folder_probes(identity, folder) for folder in folders}
    # A new live review command can extend the same script an approved probe names.
    # Leave shared files live: the judge already isolates the approved command.
    skip, reviewed_additions = set(), set()
    if reviewed:
        approved_slots = {probe_slot(*entry) for entry in checks}
        for kind, command in manifest_lines(identity, reviewed)[0]:
            if kind != "observe" and (kind, command) not in owners:
                if probe_slot(kind, command) not in approved_slots:
                    reviewed_additions.add((kind, command))
                if reviewed in folders:  # a pinned replacement already supplies these files
                    continue
                words, _ = probe_command(identity, command)
                for author_probes in probes_by_folder.values():
                    skip.update(name for name in _named_probes(identity, words, author_probes)
                                if _tree_entries(identity, reviewed).get(name) != author_probes[name])
    current = folder_text(identity, "manifest")
    approved_commands = {cmd for _, cmd in checks}
    # A live addition can also import a shared script indirectly; preserve the live copy while the approved command stays isolated.
    additions = any(kind != "observe" and cmd not in approved_commands for kind, cmd in _parse_manifest(current)[0])
    # A replacement or reviewed floor can import a shared script without naming it. Restore the
    # newest verified copy on disk; each approved command still runs on its own snapshot.
    on_disk = ChainMap(*reversed(probes_by_folder.values()))
    if reviewed and reviewed not in folders and any(kind == "floor" for kind, _ in reviewed_additions):
        on_disk = on_disk.new_child(_folder_probes(identity, reviewed))
    for (kind, command), folder in checks.items():
        author_probes = probes_by_folder[folder]
        try:
            words, _ = probe_command(identity, command)
        except ValueError:
            continue
        for name in _named_probes(identity, words, author_probes) - skip:
            mode, oid, target = *on_disk[name], folder_root / name
            if additions and kind != "floor" and target.is_file() and not target.is_symlink():
                continue
            skip.add(name)
            if live.get(name) != (mode, oid):
                _write_entry(folder_root, name, mode, _reader(identity)(oid))
    remaining, kept_lines = set(owners), []
    for line in current.splitlines():
        if found := _MANIFEST.fullmatch(line.strip()):
            kind, cmd = found[1], found[2].strip()
            entry = (kind, cmd)
            if entry in owners:
                if kind == "floor" and entry not in remaining:
                    continue
                remaining.discard(entry)
            elif kind != "observe" and cmd in approved_commands and entry not in reviewed_additions:
                # Restore a relabel, not a distinct reviewed check sharing the command.
                replace = next((case for case in checks if case[1] == cmd and case in remaining), None)
                if replace is None:
                    continue
                remaining.remove(replace)
                line = f"{replace[0]}: {replace[1]}"
        kept_lines.append(line)
    updated = "".join(line + "\n" for line in [*kept_lines, *(f"{kind}: {cmd}" for kind, cmd in owners if (kind, cmd) in remaining)])
    if updated != current:
        _write_entry(folder_root, "manifest", "100644", updated.encode())


def verdict(kind: str, original: JsonObject, tree: JsonObject, *, require_result: bool = False) -> JsonObject:
    """The one rule. A `change` probe fails on the original and passes on the tree; a `kept` probe passes on both;
    an `observe` or `floor` row passes on the tree (original decides nothing); a printed WORKFLOW_RESULT is
    the same on both, and a `change` probe prints a non-empty one on the original; a run that timed out or was killed
    for memory decides nothing.
    `version` names the side a verdict other than pass comes from: the original's makes a probe unfit for approval."""
    result_hint = "print WORKFLOW_RESULT=<JSON> with the non-empty preserved outputs on both versions"
    arms = (("original", original), ("candidate", tree))
    for version, arm in arms:
        if arm["outcome"] == "incomplete":
            return {"verdict": "incomplete", "version": version, "why": "did not finish: " + str(arm.get("error") or "it ran past its limit")}
        if arm.get("protocolError"):
            why = "prints an " + arm["protocolError"]
            if require_result and arm["protocolError"] == "invalid WORKFLOW_RESULT":
                why += ": " + result_hint
            return {"verdict": "fail", "version": version, "why": why}
    if require_result:
        for version, arm in arms:
            if "result" not in arm or arm["result"] in EMPTY_RESULTS:
                return {"verdict": "fail", "version": version,
                        "why": f"prints no or an empty WORKFLOW_RESULT on the {version}: {result_hint}"}
    elif kind == "change" and ("result" not in original or original["result"] in EMPTY_RESULTS):  # it hides unrun cases
        return {"verdict": "fail", "version": "original",
                "why": "prints no or an empty WORKFLOW_RESULT on the original: collect every case, print the kept outputs (or the case names) "
                       "before asserting, then report every mismatch together"}
    if kind not in ("floor", "observe") and (original["outcome"] == "passed") == (kind == "change"):
        return {"verdict": "fail", "version": "original", "why": "passes on the original: a change probe fails there" if kind == "change"
                else "fails on the original: a kept probe passes on both versions"}
    if tree["outcome"] != "passed":
        return {"verdict": "fail", "version": "candidate", "why": "fails on the candidate"}
    if kind == "observe":
        return {"verdict": "pass"}
    if not require_result and ("result" in original) != ("result" in tree):
        return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_RESULT is printed on one version only, the "
                + ("original" if "result" in original else "candidate") + ": print what both versions keep before asserting what changes"}
    if (require_result or "result" in original) and (found := _difference(original["result"], tree["result"])):
        return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_RESULT differs at " + found}
    if (kind == "floor" and "cost" in original and "cost" in tree
            and str(original.get("costUnit") or "").lower() != str(tree.get("costUnit") or "").lower()):
        return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_COST unit changed between original and candidate"}
    return {"verdict": "pass"}


def _format_count(value: float, unit: str = "") -> str:
    shown = f"{int(value):,}" if value.is_integer() else f"{value:.4g}"
    return f"{shown} {unit}" if unit else shown


def _cost(rows: list[JsonObject]) -> JsonObject:
    """Each probe's work count on both versions, reported in manifest order."""
    measured = [row for row in rows if len(arms := row.get("arms", ())) == 2 and all("cost" in arm for arm in arms)]
    if not measured:
        return {}
    def format_row(row: JsonObject) -> str:
        arms = row["arms"]
        pair = tuple(arm["cost"] for arm in arms)
        units = tuple(str(arm.get("costUnit") or "") for arm in arms)
        low_units = tuple(u.lower() for u in units)
        if low_units[0] != low_units[1]:
            suffix = ""
        elif low_units[0] in _SIZE_UNITS or low_units[0].endswith("bytes"):
            suffix = " (size, not speed)"
        elif low_units[0] in _DIAGNOSTIC_UNITS:
            suffix = " (diagnostic)"
        else:
            suffix = ""
        summary = f"original {_format_count(pair[0], units[0])}, now {_format_count(pair[1], units[1])}" + suffix
        for side in ("original", "candidate"):
            if notes := row.get(side + "Growth"):
                summary += f"; {side}: " + "; ".join(notes)
        return f"{row['command']}: {summary}" if len(measured) > 1 else summary
    return {"line": "; ".join(map(format_row, measured))}


def _keep_finished(path: Path, pending: dict, folders: dict[str, str], returned: list) -> None:
    """When a judgment is stopped before it returns, keep each run that finished complete, in one write, for the next
    judgment to take under the ordinary reuse rules until a judgment returns. A run stopped, cancelled or raising is
    not kept."""
    if returned[0]:
        return
    finished = {key: {**future.result(), "key": key, "folder": folders[key]} for key, future in pending.items()
                if future.done() and not future.cancelled() and future.exception() is None
                and future.result()["outcome"] in ("passed", "failed")}
    if finished:
        kept = json.loads(path.read_bytes()) if path.is_file() else []
        atomic_write_bytes(path, json.dumps([*(arm for arm in kept if arm["key"] not in finished), *finished.values()]).encode())


def _reusable(identity: RepoIdentity, held: JsonObject | None, version: str, original: str,
              folder: str, probes: dict[str, tuple[str, str]], words: list[str]) -> bool:
    if not held or not (held["outcome"] == "passed" or held["outcome"] == "failed" and version == original):
        return False
    prev_folder = held.get("folder")
    if prev_folder == folder or not isinstance(prev_folder, str):
        return prev_folder == folder
    prev_probes = _folder_probes(identity, prev_folder)
    if any(probes.get(name) != value for name, value in prev_probes.items()):
        return False
    added = {name: value for name, value in probes.items() if name not in prev_probes}
    return not added or bool(_named_probes(identity, words, prev_probes)) and not _named_probes(identity, words, added)


@comparison_scope()
def judge(identity: RepoIdentity, original: str, tree: str, previous=(), *, extra=(), cache: Path | None = None,
          floor_folder: str | CaseOwners | None = None) -> JsonObject:
    """The one judgment, for approval (the tree is the original), the lead's run, a finding and a repair.

    Every probe of the manifest, and every command of `extra` with its kind taken from its result on the original,
    runs as written on the original and on `tree` and gets its `verdict`. All except `observe` receive the probe
    files at their repo-relative paths and in the folder itself. A run is taken from `previous` while its
    version, command, dependencies and every prior probe file are unchanged (an added file reruns only commands that
    name it or name no probe file)."""
    scope, versions = _EXECUTION.get(), tuple(dict.fromkeys((original, tree)))
    approved_owners = case_owners(identity, floor_folder)
    folder, errors, probes, manifest = read_folder(identity, versions, floor_folder=approved_owners, extra=extra)
    rows = [{"kind": kind, "command": command, "size": size} for kind, command in manifest
            for size in (SIZES if kind == "floor" else (None,))]
    document = {"original": original, "tree": tree, "folder": folder, "errors": errors, "rows": rows}
    # what a run rests on in its checkout: the version, and each probe file beside it
    if errors:
        return {**document, "rows": [], "cost": {}, "approvable": False, "green": False}

    def layouts(files):
        items = sorted(files.items())
        return {version: hashlib.sha256(json.dumps([version, items]).encode()).hexdigest() for version in versions}

    laid = layouts(probes)
    # Even an empty check layout can inherit ignored build products from earlier checks.
    profile_laid = {version: "observe:" + version for version in versions}
    unit_probes = _approved_units(identity, approved_owners, manifest, folder)
    unit_laid = {f: (laid if files == probes else layouts(files)) for f, files in unit_probes.items()}
    pinned_folders = set(approved_owners.values())
    if cache is not None and "cache_root" not in scope:  # this pass's kept trees, held under its lock
        scope["resources"].enter_context(_flock(secure_dir(cache).with_suffix(".lock")))
        scope.update(cache_root=cache, finish=_finish_kept_trees, kept={})
    known = {arm["key"]: arm for row in previous for sample in row.get("samples", (row,)) for arm in sample.get("arms", ())}
    previous_commands = {row["command"]: row for row in previous if "command" in row and row.get("kind") != "observe"}
    previous_layouts = {}
    kept_runs = cache / "interrupted.json" if cache is not None else None
    # Finished runs of a judgment stopped before it returned: taken only where the last judgment's own run is not.
    interrupted = {arm["key"]: arm for arm in json.loads(kept_runs.read_bytes())} if kept_runs is not None and kept_runs.is_file() else {}
    pending, pending_folders, alone = {}, {}, {}
    returned = [kept_runs is None]
    if kept_runs is not None:
        scope["resources"].callback(_keep_finished, kept_runs, pending, pending_folders, returned)
    for row in rows:
        is_observe = row["kind"] == "observe"
        if is_observe:
            row_folder, row_probes, row_laid = "", {}, profile_laid
        else:
            owner_folder = approved_owners.get((row["kind"], row["command"]))
            isolated = owner_folder is not None and owner_folder in unit_probes
            row_folder = owner_folder if isolated else folder
            row_probes = unit_probes[owner_folder] if isolated else probes
            row_laid = unit_laid[owner_folder] if isolated else laid
        try:
            words, environment = probe_command(identity, ["/bin/sh", "-c", row["command"]] if is_observe else row["command"])
            if row["size"]:
                active, unused = map(str, row["size"])
                environment = dict(environment, WORKFLOW_ACTIVE=active, WORKFLOW_UNUSED=unused)
                words = [word.replace("{active}", active).replace("{unused}", unused) for word in words]
            row["named"] = not is_observe and bool(_named_probes(identity, words, row_probes))
            if row["kind"] == "change" and not row["named"]:
                raise Unstartable(NAMES_NONE)
            rests, profile_tools = _rests_on(identity, words, environment, row_probes, is_observe)
        except (ValueError, Unstartable) as exc:
            row.update(verdict="fail", version="original", why=str(exc))
            continue
        def arm_key(base: str) -> str:
            parts = [base, words, MAX_CASE_SECONDS, rests]
            if row["size"]:
                parts.append(row["size"])
            return hashlib.sha256(json.dumps(parts).encode()).hexdigest()
        row["keys"] = [arm_key(row_laid[version]) for version in (original, tree)]
        for key, version in zip(row["keys"], (original, tree)):
            if key in pending:
                continue
            legacy = key if is_observe else arm_key(version)
            candidates = (known.get(key), interrupted.get(key), known.get(legacy), interrupted.get(legacy))
            reuse = next((arm for arm in candidates if _reusable(identity, arm, version, original, row_folder, row_probes, words)
                          and (arm["key"] == key or arm["folder"] == row_folder or _folder_probes(identity, arm["folder"]) == row_probes)), None)
            # Only a continuing live command can carry over across unrelated file additions; a new argv spelling sees its own layout.
            prior = previous_commands.get(row["command"])
            if reuse is None and tree != original and row_folder not in pinned_folders and row["kind"] not in ("floor", "observe"):
                for arm in [*(prior.get("arms", ()) if prior else ()), *interrupted.values()]:
                    pf = arm.get("folder")
                    if not pf or pf == row_folder or pf in pinned_folders:
                        continue
                    if pf not in previous_layouts:
                        previous_layouts[pf] = layouts(_folder_probes(identity, pf))
                    if (arm["key"] in (legacy, arm_key(previous_layouts[pf][version]))
                            and _reusable(identity, arm, version, original, row_folder, row_probes, words)):
                        reuse = arm
                        break
            if reuse is not None:
                known[key] = reuse
                continue
            # Only check layouts can take or prime an incremental check build.
            if cache is not None and not is_observe:
                slot = cache / ("original" if version == original else "candidate")
                if slot not in scope["kept"].values():
                    scope["kept"][row_laid[version]] = slot
            state = _prepared_tree(identity, scope, row_laid[version], version, row_probes)
            if scope["pool"] is None:
                cpus = sorted(os.sched_getaffinity(0))
                starts = iter(range(os.getpid(), os.getpid() + 8))
                scope["pool"] = ThreadPoolExecutor(min(len(cpus), 8), initializer=lambda: os.sched_setaffinity(0, [cpus[next(starts) % len(cpus)]]))
                scope["memory"] = _memory_available() // min(len(cpus), 8)
            _require_overlay(_executable(identity, "bwrap", environment))
            alone[key] = partial(_after, scope["first"].get(row_laid[version]) if state["wait"] else None, identity, state, words,
                                 MAX_CASE_SECONDS, environment, scope["cancel"], first=not row["size"] and row_laid[version] not in scope["first"],
                                 scope=scope, profile_tools=profile_tools)
            pending[key] = scope["pool"].submit(alone[key], scope["memory"], tuple(scope["objects"].items()))
            pending_folders[key] = row_folder
            if state["wait"] and not row["size"]:
                scope["first"].setdefault(row_laid[version], pending[key])
    for key, execute in alone.items():  # a run that did not finish beside others, or for memory, runs once more alone
        result = pending[key].result()
        if result["outcome"] == "incomplete" and not result.get("session") and (len(alone) > 1 or not result["timedOut"]):
            pending[key] = scope["pool"].submit(execute, _memory_available(), tuple(scope["objects"].items()))
            pending[key].result()
    for row in rows:
        named = row.pop("named", False)
        if "keys" not in row:
            continue
        arms = [{**pending[key].result(), "key": key, "folder": pending_folders[key]} if key in pending else known[key] for key in row.pop("keys")]
        if row["kind"] is None and arms[0]["outcome"] != "incomplete":
            row["kind"] = "kept" if arms[0]["outcome"] == "passed" else "change"
        row.update(arms=arms, **({"verdict": "fail", "version": "original", "why": NAMES_NONE} if row["kind"] == "change" and not named
                                 else verdict(row["kind"], *arms)))
    grouped = []
    stream = iter(rows)
    for row in stream:
        if not row["size"]:
            row.pop("size")
            grouped.append(row)
            continue
        samples = [row, next(stream), next(stream)]
        combined = dict(row, samples=samples)
        grouped.append(combined)
        failure = next((s for s in samples if s["verdict"] != "pass"), None)
        if failure:
            combined.update(failure)
        if any(len(s.get("arms", ())) != 2 for s in samples):
            continue
        for index, side in enumerate(("original", "candidate")):
            runs = [s["arms"][index] for s in samples]
            if any(not r.get("digest") or r.get("result") in (None, "", [], {}) or "cost" not in r
                   or not r.get("peakBytes") or r.get("cpuSeconds") is None for r in runs):
                if not failure:
                    combined.update(verdict="fail", version=side, why="missing floor result, work count or rusage at both sizes")
                break
            notes, problems = growth(runs)
            combined[side + "Growth"] = notes
            if failure:
                continue
            if not index:
                problems = [p for p in problems if "8→32" not in p]
            else:
                for sample in samples:
                    left, right = sample["arms"]
                    if left["digest"] != right["digest"]:
                        problems.append(f"preserved output differs at {sample['size']}")
                    if left.get("costUnit") != right.get("costUnit") or any(
                            k in left and k not in right for k in ("rowsRead", "rowsRewritten", "setup", "deferred")):
                        problems.append(f"incomparable work at {sample['size']}")
            if problems:
                combined.update(verdict="fail", version=side, why="unexplained growth: " + "; ".join(problems))
                failure = combined
    rows[:] = grouped
    cost = _cost(rows)
    returned[0] = True
    if interrupted:  # this judgment's rows are now the newest runs; an older stopped run must never outrank them
        kept_runs.unlink(missing_ok=True)
    return {**document, "cost": cost, "approvable": all(row["verdict"] == "pass" or row["version"] == "candidate" for row in rows),
            "green": all(row["verdict"] == "pass" for row in rows)}
