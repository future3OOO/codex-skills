"""Run the probes of `.workflow-probes/` on Git source trees and judge them: the one pass-or-fail decision."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, wait
from contextlib import ExitStack
from decimal import Decimal
from functools import lru_cache, partial
import hashlib
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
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
from .command_runner import _tail, join_streams, probe_command, run as _run
from .repo_identity import CanonicalRoot, RepoIdentity
from .state_store import _EXECUTION, _flock, _git, blob_reader, comparison_scope, repo_state_dir

JsonObject = dict[str, object]
_Input = TypeVar("_Input")
MAX_CASE_SECONDS = 30.0
SESSION_SECONDS = 300.0  # limit for a case that runs a real model session
FOLDER = ".workflow-probes"
CONTROL = (".gitignore", "contract.md", "manifest")  # the folder's own files, never laid over a version
OUTPUT_KEPT = 4000  # characters of a run's output a judgment keeps; a failing run's whole output is its log
NAMES_NONE = f"names no file in {FOLDER}/: a change probe runs the same probe code on both versions"
STATES = {  # the caller states a floor counts a change's cost in, each as a refused manifest is told it
    "first": "the first call in a fresh process, with any refresh or validation the caller runs on each call",
    "repeat": "later calls in one process on distinct inputs, wherever the public interface allows them",
    "edit": "the first call after one stored input changes, which takes effect while unchanged inputs are reused, "
            "and the call after it with nothing changed",
    "stored": "the exact logical bytes (st_size) of the store the change writes",
}
_MANIFEST = re.compile(rf"(change|kept|floor\[(?:{'|'.join(STATES)})\] [1-9]\d*(?:\.\d+)?x|n/a\[(?:{'|'.join(STATES)})\]):\s*(\S.*)")
_COST_VALUE = re.compile(rb"([^\s]+)(?:\s+([A-Za-z][A-Za-z0-9_/-]*))?")
_MULTIPLE = r"[1-9]\d*(?:\.\d+)?"
_MINIMUM_EXCEPTION = re.compile(rf"Minimum exception:[ \t]*({'|'.join(STATES)}) +({_MULTIPLE}) *x +\(MIN +({_MULTIPLE})x, +MAX +({_MULTIPLE})x?\)")
_NEW_ENTRY = re.compile(r"New entry:[ \t]+\S.*")


def _floor_declarations(contract: str) -> list[str]:
    return [line for line in contract.splitlines() if _NEW_ENTRY.fullmatch(line) or _MINIMUM_EXCEPTION.fullmatch(line)]



class Unstartable(WorkflowError):
    """A probe command the runner cannot start by its words alone."""


def is_floor(kind: str) -> bool:
    return kind.startswith("floor")


def _state(kind: str) -> str | None:
    """The state a `floor[STATE]` or `n/a[STATE]` kind declares."""
    return kind[kind.index("[") + 1:kind.index("]")] if "[" in kind else None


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


@comparison_scope()
def bound_declarations(identity: RepoIdentity, entries: dict[str, tuple[str, str]]) -> list[str]:
    entry = entries.get("contract.md")
    return _floor_declarations(_reader(identity)(entry[1]).decode("utf-8", "replace")) if entry else []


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


def _rests_on(identity: RepoIdentity, words: list[str], environment: dict[str, str], probes: dict) -> str:
    """What a run rests on beyond its tree and its command: the environment, the programs the command names and
    their package folders. A recorded run is taken again only while this is unchanged. The programs are the
    executable and each following word found on the search path, up to the first that is not: an option, an
    assignment, a number, a probe file and a path of the checkout are passed over unlooked, because a word the
    search path does not hold costs 40 ms on one of 80 folders."""
    def digest():
        search = os.pathsep.join(os.path.join(identity.root, entry) for entry in os.get_exec_path(environment))
        programs = [_executable(identity, words[0], environment)]
        for word in words[1:]:
            if (os.sep in word or word[:1] in ("", *"-0123456789") or "=" in word or word.partition("::")[0] in probes
                    or os.path.lexists(os.path.join(identity.root, word))):
                continue
            found = _sample_input(("which", word, search), lambda word=word: shutil.which(word, path=search))
            if found is None:
                break
            programs.append(found)
        tools = [_tool_input(name) for name in programs]
        roots = {root.parent.parent for name, target, _ in tools for root in (Path(name), Path(target))}
        packages = sorted({(str(path), path.stat().st_mtime_ns) for root in roots for path in root.glob("lib/python*/*-packages")})
        nodes = _sample_input(("node-packages", identity.root), lambda: _node_inputs(Path(identity.root)))
        return hashlib.sha256(json.dumps([sorted(environment.items()), tools, packages, nodes]).encode()).hexdigest()
    return _sample_input(("rests", identity.root, *words, *sorted(environment.items())), digest)


def _stamp(path: Path | str):
    try:
        info = os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return (info.st_mode, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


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
            subprocess.run(["git", "clone", "--shared", "--quiet", "--no-checkout", identity.root, str(root)], check=True, capture_output=True)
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
        (root / ".git/info/workflow-places").write_text(json.dumps({name: list(value) for name, value in places.items()}))
        (root / ".git/info/exclude").write_text("".join("/" + re.sub(r"([\\*?\[\]])", r"\\\1", name) + "\n" for name in places))
        alternates.write_text("".join(str(scope["objects"][path]) + "\n" for path in paths))
        metadata = {str(path.relative_to(root)): ("100755" if path.stat().st_mode & 0o111 else "100644", path.read_bytes())
                    for path in (root / ".git").rglob("*") if path.is_file()}
        scope["sources"][laid] = {"root": root, "metadata": metadata, "managed": entries | places,
                                  "directories": [str(path.relative_to(root)) for path in (root / ".git").rglob("*") if path.is_dir()],
                                  "ignore": None, "read": read, "resources": scope["resources"],
                                  "cache": cache, "wait": wait, "measure": measure, "times": []}
    return scope["sources"][laid]


def _finish_kept_trees():
    """Keep each pass tree for the next call unless its first run timed out, and note once whether later runs wait for the first."""
    for state in _EXECUTION.get()["sources"].values():
        cache = state["cache"]
        primer = state.get("primer", state) if state["wait"] else state
        if not cache or primer.get("result", {}).get("timedOut", False) or (state["wait"] and not primer.get("restored")):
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


def _after(previous, identity, state, command, timeout, environment, cancel, memory, objects, *, first=False, scope=None):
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
                                       overlay=private if private.get("lower") else None)
                if restore:
                    private["result"] = result
                if state["measure"] and not result["timedOut"]:
                    state["times"].append((restore, result["seconds"]))
                return result
            finally:
                if before:
                    _restore_case(private, before)
                    private["restored"] = True
    finally:
        if token is not None:
            _EXECUTION.reset(token)


_CPU_SUPERVISOR = '''import ctypes,json,os,re,signal,sys,time
if ctypes.CDLL(None,use_errno=True).prctl(36,1,0,0,0):
    raise OSError(ctypes.get_errno(),"cannot supervise case descendants")
ctrl=int(sys.argv[1]);share=int(sys.argv[2]);over=0;session=re.compile(sys.argv[3]);limit=float(sys.argv[4])
root=os.getcwd();hz=os.sysconf("SC_CLK_TCK");seen={};cut=0;end=time.monotonic()+limit if limit else float("inf")
pid=os.fork()
if pid==0:
    os.close(ctrl)
    os.execv(sys.argv[5],sys.argv[5:])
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
def calls(path):
    with open(path) as handle: return sum(int(line.split()[1]) for line in handle if line.startswith("sysc"))
def shown(word,cwd):
    path=os.path.normpath(os.path.join(cwd,word))
    return "./"+os.path.relpath(path,root) if path.startswith(root+"/") and os.path.exists(path) else word
def sample(pids):
    for child in pids:
        try:
            with open(f"/proc/{child}/stat") as handle: fields=handle.read().rsplit(")",1)[1].split()
            with open(f"/proc/{child}/cmdline") as handle: words=handle.read().split("\\0")
            cwd=os.readlink(f"/proc/{child}/cwd")
        except OSError: continue
        name=" ".join(shown(word,cwd) for word in [words[0],*[word for word in words[1:] if word[:1] not in ("","-")][:1]]) if words[0] else ""
        seen[child]=(name or seen.get(child,("",))[0],(int(fields[11])+int(fields[12]))/hz)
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
    global over,session,cut,end
    started=time.monotonic()
    pids=owned()
    if session and logging(pids):
        os.write(ctrl,b"S\\n");session=None
    if not over and charged(pids,cheap)>share and (used:=charged(pids,("smaps_rollup",("Pss_Anon:","SwapPss:")),cheap))>share: over=used
    if limit: sample(pids)
    if started>=end: cut=1;end=float("inf")
    for child in pids if over or cut else ():
        try: os.kill(child,signal.SIGKILL)
        except ProcessLookupError: pass
    signal.setitimer(signal.ITIMER_REAL,min(max(.02 if limit else .1,50*(time.monotonic()-started)),max(.001,end-time.monotonic())))
signal.signal(signal.SIGALRM,check)
signal.setitimer(signal.ITIMER_REAL,.02 if limit else .1)
cpu=0.;status=None
while True:
    try: child,result,usage=os.wait4(-1,0)
    except ChildProcessError: break
    cpu+=usage.ru_utime+usage.ru_stime
    if child==pid: status=os.waitstatus_to_exitcode(result)
signal.setitimer(signal.ITIMER_REAL,0)
programs={}
for name,seconds in seen.values(): programs[name]=programs.get(name,0)+seconds
# the reaped tree's read and write calls: this process's with its children's, less its own, of which two read the first file
os.write(ctrl,json.dumps([cpu,over,2+calls("/proc/self/io")-calls("/proc/thread-self/io"),sorted(programs.items(),key=lambda item:-item[1])[:8],cut]).encode()+b"\\n")
os.close(ctrl)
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
                fields["protocolError"] = "invalid WORKFLOW_COST: more than one in a run, where each measured cost takes its own `floor[STATE] Nx:` command"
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
    return fields


def _execute_case(identity: RepoIdentity, root: Path, command: list[str], timeout: float, environment: dict[str, str],
                  cancel, memory: int, objects, *, overlay=None, profile: bool = False) -> JsonObject:
    """One run of `command` on `root`. A `profile` run is cut by its own supervisor at `timeout` whatever it does,
    and holds what its programs spent until then."""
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
        runtime = Path(actual[0]).parent.parent
        if runtime.is_relative_to(identity.root) and (runtime / "pyvenv.cfg").is_file():
            runtimes.append(runtime)
        for index, runtime in enumerate(runtimes):
            runtime_upper = base / f"runtime-{index}"
            runtime_work = base / f"runtime-work-{index}"
            runtime_upper.mkdir()
            runtime_work.mkdir()
            binding.extend(("--overlay-src", str(runtime), "--overlay", str(runtime_upper), str(runtime_work), str(runtime)))
        started = time.perf_counter()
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
            raw, err, code, timed_out = _run([*binding, "--chdir", identity.root, "--", sys.executable, "-I", "-S", "-c", _CPU_SUPERVISOR,
                                              str(ctrl_w), str(memory), SESSION_LOG.pattern, str(timeout if profile else 0), *actual],
                                             snapshot, timeout + 1 if profile else max(timeout, SESSION_SECONDS), env=runner_env,
                                             cancel=cancel if profile else stop, split=True, pass_fds=(ctrl_w,))
        finally:
            os.close(ctrl_w)
            drain()
            os.close(ctrl_r)
        lines = [line for line in buf.splitlines() if line and line != b"S"]
        cpu, over, calls, programs, cut = json.loads(lines[-1]) if lines else (None, 0, None, [], 0)
        outcome = "incomplete" if timed_out or over or cut else "passed" if code == 0 else "failed"
        output = join_streams(raw, err)
        arm = {"outcome": outcome, "exitCode": code, "timedOut": timed_out, "seconds": round(time.perf_counter() - started, 3),
               "cpuSeconds": cpu, "ioCalls": calls, "output": _tail(output)[-OUTPUT_KEPT:], **_protocol(raw, err)}
        if profile:
            arm.update(programs=programs, cut=bool(cut))
        if over:
            arm["error"] = f"memory: the run held {over >> 20} MB over its {memory >> 20} MB share"
        if saw_session:
            arm["session"] = True
        if output and (cache_root := (_EXECUTION.get() or {}).get("cache_root")) is not None:  # a compact package names it
            kept = secure_dir(cache_root / "output") / f"{hashlib.sha256(output).hexdigest()[:16]}.txt"
            if not kept.exists():
                kept.write_bytes(output)
            arm["log"] = str(kept)
        return arm


@comparison_scope()
def operation_share(identity: RepoIdentity, contract: str) -> str:
    """One line for the advisors on where the contract's `User operation: COMMAND` spends its CPU, by program: a
    program of the checkout shows as `./…`, any other is none of the product's. The command runs once, unpinned,
    over an overlay of the checkout, and is cut at the case limit with the shares seen until then. Empty without
    such a line; a command that cannot run says so. It decides nothing."""
    if not (found := re.search(r"^User operation:[ \t]*(\S.*)$", contract, re.M)):
        return ""
    try:
        words, environment = probe_command(identity, found[1].strip())
        _require_overlay(_executable(identity, "bwrap", environment))
        with tempfile.TemporaryDirectory(prefix="case-", dir="/tmp") as directory:
            scratch = Path(directory)
            for name in ("upper", "work"):
                (scratch / name).mkdir()
            arm = _execute_case(identity, scratch / "upper", words, MAX_CASE_SECONDS, environment, _EXECUTION.get()["cancel"], _memory_available(), (),
                                overlay={"lower": identity.root, "work": scratch / "work", "scratch": scratch}, profile=True)
    except (ValueError, WorkflowError, OSError) as exc:
        return f"User operation share: not measured ({exc})\n"
    if arm["ioCalls"] is None:
        return "User operation share: not measured (the run ended without its report)\n"
    total = max(arm["cpuSeconds"], sum(seconds for _, seconds in arm["programs"]))
    names = [(" ".join(name.split()), seconds) for name, seconds in arm["programs"]]
    shares = [f"{name if len(name) <= 80 else name[:39] + '…' + name[-40:]} {seconds / total:.0%}" for name, seconds in names if total]
    other = 1 - sum(seconds for _, seconds in arm["programs"]) / total if total else 1
    ended = f"cut at {MAX_CASE_SECONDS:g} s" if arm["cut"] else f"exit {arm['exitCode']} in {arm['seconds']} s"
    return (f"User operation share (run once, unpinned; {ended}; CPU {total:.2f} s; ioCalls {arm['ioCalls']}; `./` is the checkout): "
            + "; ".join([*shares, f"other {other:.0%}"]) + "\n")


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


def _manifest(identity: RepoIdentity, folder: str | None = None) -> tuple[list[tuple[str, str]], list[str], list[tuple[str, str]]]:
    """The manifest of the folder as it stands, or of a stored `folder`: its probes in order, each its kind and
    command; the lines that are no manifest line; and the lines that declare a state, each its kind and text: a floor,
    which is a probe too, or an `n/a` with its measured reason, which is never run."""
    probes, others, declared = [], [], []
    if folder is None:
        text = folder_text(identity, "manifest")
    else:
        entry = _tree_entries(identity, folder).get("manifest")
        text = _reader(identity)(entry[1]).decode("utf-8", "replace") if entry else ""
    for line in map(str.strip, text.splitlines()):
        if found := _MANIFEST.fullmatch(line):
            entry = (found[1], found[2].strip())
            if "[" in found[1]:
                declared.append(entry)
            if not found[1].startswith("n/a"):
                probes.append(entry)
        elif line:
            others.append(line)
    return probes, others, declared


def manifest_lines(identity: RepoIdentity, folder: str | None = None) -> tuple[list[tuple[str, str]], list[str]]:
    """The manifest's probes in order, each its kind and command, and the lines that are no manifest line."""
    return _manifest(identity, folder)[:2]


def read_folder(identity: RepoIdentity, versions: tuple[str, ...]):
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
    manifest, others, declared = _manifest(identity)
    errors += ["manifest line is no probe (change: COMMAND, kept: COMMAND, floor[STATE] Nx: COMMAND or n/a[STATE]: MEASURED REASON; "
               f"STATE is {', '.join(STATES)}; N is a decimal of at least 1): {line}" for line in others]
    stated = [_state(kind) for kind, _ in declared]
    errors += [f"manifest declares {state} more than once: a state takes one line" for state in STATES if stated.count(state) > 1]
    if missing := [state for state in STATES if state not in stated]:
        errors.append(f"manifest declares no cost for {', '.join(missing)}: each state takes one `floor[STATE] Nx` or `n/a[STATE]` line. "
                      + "; ".join(f"{state}: {text}" for state, text in STATES.items()))
    paths = sorted({str(path) for name in probes for path in (PurePosixPath(name), *PurePosixPath(name).parents)} - {"."})
    for position, version in enumerate(versions if paths else ()):
        owner = "a candidate file with other content" if position else "a file of the original"
        for record in filter(None, _git(identity, "ls-tree", "-z", version, "--", *paths, env={"GIT_LITERAL_PATHSPECS": "1"}).split(b"\0")):
            (mode, kind, oid), name = record.split(b"\t", 1)[0].decode().split(), os.fsdecode(record.split(b"\t", 1)[1])
            if name not in paths:  # a neighbour Git lists beside a deeper path
                continue
            if name not in probes and kind != "tree":
                errors.append(f"a probe file lies under {name}, {owner.replace(' with other content', '')}")
            elif name in probes and (not position or probes[name] != (mode, oid)):
                errors.append(f"{FOLDER}/{name} takes the path of {owner}")
    return folder, errors, probes, manifest


def _named_probes(identity: RepoIdentity, words: list[str], probes: dict, *, direct: bool = False) -> set[str]:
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
            elif not direct and path not in ("", ".", FOLDER):
                matched.update(name for name in probes if name.startswith(path + "/"))
            elif not direct and path in (".", FOLDER):
                matched.update(name for name in probes if deep or path == FOLDER or "/" not in name)
    return matched


def _folder_probes(identity: RepoIdentity, folder: str) -> dict[str, tuple[str, str]]:
    return {name: value for name, value in _tree_entries(identity, folder).items()
            if name not in CONTROL and value[0] in {"100644", "100755"}}


def standing_lines(identity: RepoIdentity, before: str | None, folder: str | None) -> set[tuple[str, str]]:
    """The manifest lines of the `before` folder whose probes stand unchanged in `folder`: every line while no probe
    file differs; else each line naming probe files of which none differs, while each file that differs is directly
    named by some line (any other is a helper any probe may load: a line's `.` or directory names those too)."""
    if not before or not folder:
        return set()
    was = set(manifest_lines(identity, before)[0])
    if before == folder:
        return was
    old, new = _folder_probes(identity, before), _folder_probes(identity, folder)
    moved = {name for name in {*old, *new} if old.get(name) != new.get(name)}
    if not moved:
        return was
    all_probes, names, direct = {**old, **new}, {}, set()
    for line in {*was, *manifest_lines(identity, folder)[0]}:
        try:
            words = probe_command(identity, line[1])[0]
        except ValueError:
            names[line] = set()
            continue
        names[line] = _named_probes(identity, words, all_probes)
        direct |= _named_probes(identity, words, all_probes, direct=True)
    return {line for line in was if names[line] and not names[line] & moved} if moved <= direct else set()


@comparison_scope()
def restore_floor(identity: RepoIdentity, author_folder: str | None) -> None:
    """Put back from `author_folder` into `.workflow-probes/` each state's line, a floor or an `n/a`, and each probe
    file a floor's command names. A line returns in place where the manifest declares its state, or runs its floor's
    command as another kind while the state is gone; else at the end."""
    folder_root = Path(identity.root) / FOLDER
    if not author_folder or author_folder == folder_tree(identity) or not folder_root.is_dir() or folder_root.is_symlink():
        return
    declared = _manifest(identity, author_folder)[2]
    if not declared:
        return
    author_probes, read, author, runs = _folder_probes(identity, author_folder), _reader(identity), {}, {}
    for kind, command in declared:
        author[_state(kind)] = f"{kind}: {command}"
        if not is_floor(kind):
            continue
        runs.setdefault(command, []).append(_state(kind))
        try:
            words, _ = probe_command(identity, command)
        except ValueError:
            continue
        for name in _named_probes(identity, words, author_probes):
            mode, oid, target = *author_probes[name], folder_root / name
            data = read(oid)
            if not target.is_file() or target.is_symlink() or target.read_bytes() != data or bool(target.stat().st_mode & 0o111) != (mode == "100755"):
                _write_entry(folder_root, name, mode, data)
    approved = bound_declarations(identity, _tree_entries(identity, author_folder))
    contract = folder_text(identity, "contract.md")
    present = _floor_declarations(contract)
    if present != approved:
        text = "".join(line for line in contract.splitlines(keepends=True) if line.rstrip("\r\n") not in present)
        _write_entry(folder_root, "contract.md", "100644", (text + ("\n" if text and not text.endswith("\n") else "")
                     + "".join(line + "\n" for line in approved)).encode())
    current = folder_text(identity, "manifest")
    lines = current.splitlines()
    matches = [_MANIFEST.fullmatch(line.strip()) for line in lines]
    states = [found and _state(found[1]) for found in matches]
    stated, kept_lines, seen = set(states), [], set()
    for line, found, state in zip(lines, matches, states):
        if found and state is None and (floors := runs.get(found[2].strip())):  # a floor's command, run as another kind
            state = next((state for state in floors if state not in stated | seen), "")
        if state is None:
            kept_lines.append(line)
        elif state and state not in seen:
            kept_lines.append(author.get(state, line)); seen.add(state)
    updated = "".join(line + "\n" for line in [*kept_lines, *(line for state, line in author.items() if state not in seen)])
    if updated != current:
        _write_entry(folder_root, "manifest", "100644", updated.encode())


def verdict(kind: str, original: JsonObject | None, tree: JsonObject, *, enforce: str | None = None,
            candidate_only: bool = False) -> JsonObject:
    """The one rule. A `change` probe fails on the original and passes on the tree; a `kept` probe passes on both;
    a `floor[STATE] Nx` probe passes on both, prints its WORKFLOW_COST on both, and counts on the tree, times N, at
    most what it counts on the original, compared exactly; a printed WORKFLOW_RESULT is the same on both; a run that
    timed out or was killed for memory decides nothing. A new entry runs the candidate only; a contract minimum
    exception replaces N with its measured achievable bound.
    `version` names the side a verdict other than pass comes from: the original's makes a probe unfit for approval."""
    if candidate_only:
        original = None
    for version, arm in (("original", original), ("candidate", tree)):
        if arm is None:
            continue
        if arm["outcome"] == "incomplete":
            return {"verdict": "incomplete", "version": version, "why": "did not finish: " + str(arm.get("error") or "it ran past its limit")}
        if arm.get("protocolError"):
            return {"verdict": "fail", "version": version, "why": "prints an " + arm["protocolError"]}
    if original is not None and (original["outcome"] == "passed") == (kind == "change"):
        return {"verdict": "fail", "version": "original", "why": "passes on the original: a change probe fails there" if kind == "change"
                else f"fails on the original: a {kind.partition('[')[0]} probe passes on both versions"}
    floor = is_floor(kind)
    if floor and original is not None and "cost" not in original:
        return {"verdict": "fail", "version": "original", "why": "prints no WORKFLOW_COST on the original: a floor counts both versions"}
    if tree["outcome"] != "passed":
        return {"verdict": "fail", "version": "candidate", "why": "fails on the candidate"}
    if original is not None and ("result" in original) != ("result" in tree):
        return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_RESULT is printed on one version only, the "
                + ("original" if "result" in original else "candidate") + ": print what both versions keep before asserting what changes"}
    if original is not None and "result" in original and (found := _difference(original["result"], tree["result"])):
        return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_RESULT differs at " + found}
    if floor:
        multiple = (enforce or kind[kind.index(" ") + 1:-1]).removesuffix("x")
        if "cost" not in tree:
            return {"verdict": "fail", "version": "candidate", "why": "prints no WORKFLOW_COST on the candidate"}
        if original is None:
            return {"verdict": "pass"}
        if str(original.get("costUnit") or "") != str(tree.get("costUnit") or ""):
            return {"verdict": "fail", "version": "candidate", "why": "WORKFLOW_COST units differ: "
                    f"original {original.get('costUnit') or 'unitless'}, candidate {tree.get('costUnit') or 'unitless'}"}
        if Decimal(str(tree["cost"])) * Decimal(multiple) > Decimal(str(original["cost"])):
            return {"verdict": "fail", "version": "candidate", "why": f"WORKFLOW_COST {_format_count(float(tree['cost']))} times {multiple} "
                    f"is above the original's {_format_count(float(original['cost']))}"}
    return {"verdict": "pass"}


def _format_count(value: float, unit: str = "") -> str:
    shown = f"{int(value):,}" if value.is_integer() else f"{value:.4g}"
    return f"{shown} {unit}" if unit else shown


def _cost(rows: list[JsonObject]) -> JsonObject:
    """Each probe's work count on both versions, reported in manifest order: a floor under its state and the multiple it must meet."""
    measured = [row for row in rows if (arms := row.get("arms")) and all("cost" in arm for arm in arms)]
    if not measured:
        return {}
    def format_row(row: JsonObject) -> str:
        arms, floor = row["arms"], is_floor(row["kind"] or "")
        pair = tuple(arm["cost"] for arm in arms)
        units = tuple(str(arm.get("costUnit") or "") for arm in arms)
        if len(arms) == 1:
            return f"{row['kind']}: new entry, now {_format_count(pair[0], units[0])}"
        summary = f"original {_format_count(pair[0], units[0])}, now {_format_count(pair[1], units[1])}" + (f" ({pair[0] / pair[1]:.3g}x)" if pair[1] else "")
        return f"{row['kind'] if floor else row['command']}: {summary}" if floor or len(measured) > 1 else summary
    return {"line": "; ".join(map(format_row, measured))}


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
    return not {name for name in probes if name not in prev_probes}


@comparison_scope()
def judge(identity: RepoIdentity, original: str, tree: str, previous=(), *, extra=(), cache: Path | None = None) -> JsonObject:
    """The one judgment, for approval (the tree is the original), the lead's run, a finding and a repair.

    Every probe of the manifest, and every command of `extra` with its kind taken from its result on the original,
    runs as written on the original and on `tree`, each with the folder's probe files beside it at their
    repo-relative paths and in the folder itself, and gets its `verdict`. A run is taken from `previous` while its
    version, command, dependencies and every prior probe file are unchanged (an added file reruns only commands that
    name it or name no probe file). A floor's runs come last, one at a time."""
    scope, versions = _EXECUTION.get(), tuple(dict.fromkeys((original, tree)))
    folder, errors, probes, manifest = read_folder(identity, versions)
    contract = folder_text(identity, "contract.md")
    declarations = _floor_declarations(contract)
    new_entry = any(_NEW_ENTRY.fullmatch(line) for line in declarations)
    if new_entry and any(kind.startswith("n/a[") for kind, _ in _manifest(identity)[2]):
        errors.append("a new entry needs a measured floor for every state, including stored size")
    exceptions = {(state, Decimal(minimum)): achievable for line in declarations if (match := _MINIMUM_EXCEPTION.fullmatch(line))
                  for state, achievable, minimum, maximum in [match.groups()] if Decimal(achievable) <= Decimal(maximum) < Decimal(minimum)}
    rows = [{"kind": kind, "command": command} for kind, command in manifest]
    listed = {line for _, line in manifest}
    for command in extra:
        if command not in listed:
            listed.add(command)
            rows.append({"kind": None, "command": command})
    document = {"original": original, "tree": tree, "folder": folder, "errors": errors, "rows": rows}
    # what a run rests on in its checkout: the version, and each probe file beside it
    laid = {version: hashlib.sha256(json.dumps([version, sorted(probes.items())]).encode()).hexdigest() for version in versions}
    if errors:
        return {**document, "rows": [], "cost": {}, "approvable": False, "green": False}
    if cache is not None and "cache_root" not in scope:  # this pass's kept trees, held under its lock
        scope["resources"].enter_context(_flock(secure_dir(cache).with_suffix(".lock")))
        scope.update(cache_root=cache, finish=_finish_kept_trees, kept=dict(zip(laid.values(), (cache / "original", cache / "candidate"))))
    known = {arm["key"]: arm for row in previous for arm in row.get("arms", ())}
    pending, alone, runs = {}, {}, []
    for row in rows:
        try:
            words, environment = probe_command(identity, row["command"])
            row["named"] = bool(_named_probes(identity, words, probes))
            if row["kind"] == "change" and not row["named"]:
                raise Unstartable(NAMES_NONE)
            rests = _rests_on(identity, words, environment, probes)
        except (ValueError, Unstartable) as exc:
            row.update(verdict="fail", version="original", why=str(exc))
            continue
        sides = (tree,) if new_entry and is_floor(row["kind"] or "") else (original, tree)
        row["keys"] = [hashlib.sha256(json.dumps([version, words, MAX_CASE_SECONDS, rests]).encode()).hexdigest() for version in sides]
        runs.append((row, words, environment, sides))
    # a floor's runs, whichever line asks for them, by the key that shares a run: they come last, each with no run beside it
    serial = {key for row, _, _, _ in runs if is_floor(row["kind"] or "") for key in row["keys"]}
    for row, words, environment, sides in sorted(runs, key=lambda run: not serial.isdisjoint(run[0]["keys"])):
        for key, version in zip(row["keys"], sides):
            if key in pending or _reusable(identity, known.get(key), version, original, folder, probes, words):
                continue
            state = _prepared_tree(identity, scope, laid[version], version, probes)
            if scope["pool"] is None:
                cpus = sorted(os.sched_getaffinity(0))
                starts = iter(range(os.getpid(), os.getpid() + 8))
                scope["pool"] = ThreadPoolExecutor(min(len(cpus), 8), initializer=lambda: os.sched_setaffinity(0, [cpus[next(starts) % len(cpus)]]))
                scope["memory"] = _memory_available() // min(len(cpus), 8)
            _require_overlay(_executable(identity, "bwrap", environment))
            alone[key] = partial(_after, scope["first"].get(laid[version]) if state["wait"] else None, identity, state, words,
                                 MAX_CASE_SECONDS, environment, scope["cancel"], first=laid[version] not in scope["first"], scope=scope)
            if key in serial:
                wait(pending.values())
            pending[key] = scope["pool"].submit(alone[key], scope["memory"], tuple(scope["objects"].items()))
            if state["wait"]:
                scope["first"].setdefault(laid[version], pending[key])
    wait(pending.values())
    for key, execute in alone.items():  # a run that did not finish beside others, or for memory, runs once more alone
        result = pending[key].result()
        if result["outcome"] == "incomplete" and not result.get("session") and (len(alone) > 1 and key not in serial or not result["timedOut"]):
            pending[key] = scope["pool"].submit(execute, _memory_available(), tuple(scope["objects"].items()))
            pending[key].result()
    for row in rows:
        named = row.pop("named", False)
        if "keys" not in row:
            continue
        arms = [{**pending[key].result(), "key": key, "folder": folder} if key in pending else known[key] for key in row.pop("keys")]
        if row["kind"] is None and arms[0]["outcome"] != "incomplete":
            row["kind"] = "kept" if arms[0]["outcome"] == "passed" else "change"
        floor = is_floor(row["kind"] or "")
        state_name = _state(row["kind"]) if floor else None
        row.update(arms=arms, **({"verdict": "fail", "version": "original", "why": NAMES_NONE} if row["kind"] == "change" and not named
                                 else verdict(row["kind"], arms[0] if len(arms) == 2 else None, arms[-1],
                                              enforce=exceptions.get((state_name, Decimal(row["kind"].split()[1][:-1]))) if floor else None)))
    cost = _cost(rows)
    return {**document, "cost": cost, "approvable": all(row["verdict"] == "pass" or row["version"] == "candidate" for row in rows),
            "green": all(row["verdict"] == "pass" for row in rows)}
