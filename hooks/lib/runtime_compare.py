"""Run one operation on versions of a checkout and report what it prints, what it costs and what it leaves behind.

A version is the project's own checkout with a layer of changed files over it, so ignored files, dependencies and
absolute paths are the real ones. Every run is a fresh process without network whose writes stay in private copies of
the checkout, its Git folder, /tmp and every cache folder the environment names; every other file is read-only. Compared
versions differ only in their source: each is one clean commit on the same history, and none inherits a cache that a check
has warmed. CPU time is compared in side-by-side pairs until a 99% interval settles it, and shown with the time that passed and
the bytes written. Nothing here depends on a language.
"""
from __future__ import annotations

import difflib
import json
import math
import os
import pstats
import re
import shlex
import shutil
import stat
import subprocess
import tempfile
import time
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import cache, partial
from itertools import cycle, islice
from pathlib import Path
from statistics import median
from threading import Lock

from .case_runner import _CPU_SUPERVISOR, _memory_available, remove_execution_tree, usage_fields
from .command_runner import probe_command, run, split_assignments
from .repo_identity import CanonicalRoot, RepoIdentity

RUN_SECONDS, SETTLE_SECONDS, SLOW_SECONDS = 30, 8, 2
MARGIN = math.log(1.05)  # a smaller difference is not reported as better or worse
_SHELLS = frozenset({"env", "sh", "bash", "dash"})
# Test the opening word boundary after the first hex digit so the scanner can skip non-starters.
_MASK = partial(re.compile(r"[0-9a-fA-F](?<!\w.)[0-9a-fA-F]{11,}\b|\d+").sub, "#")
_WORD = r'"(?:[^"\\]|\\.)*"(?:\.\.\.)?'
_STARTED = re.compile(rf"execve\({_WORD}, \[((?:{_WORD}(?:, )?)*)\], \[((?:{_WORD}(?:, )?)*)\]")
# A shell's own, and those the engine sets. Without the bytecode cache, a measured command would compile everything in every run.
_NOT_PASSED_ON = frozenset({"_", "PWD", "OLDPWD", "SHLVL", "TMPDIR", "PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE"})
_COMMIT = ("sh -c 'git add -A && git -c user.name=x -c user.email=x -c commit.gpgsign=false -c core.hooksPath=/dev/null "
           "-c maintenance.auto=false commit {} --allow-empty -qm version && git rev-parse HEAD'")
# Every millisecond of CPU time, on a clock that needs no hardware counter and no privilege, with the callers found in two ways.
# The buffer is small enough for several samplers at once.
_SAMPLE_SECONDS, _SAMPLES = .001, "perf.data"
_SAMPLE = ("record", "-q", "-N", "-B", "-m", "16", "-c", "1000000",
           "-e", "cpu-clock/call-graph=dwarf,stack-size=8192/u", "-e", "cpu-clock/call-graph=fp/u")
_FRAME = re.compile(r"\t\s*([0-9a-f]+) (.*?)(?:\+0x([0-9a-f]+))?(?: \((/.*|\[[^()]*\])\))?$")
_PLACE = re.compile(r"(/.*):(\d+)")
_ARGUMENTS = re.compile(r"(?<=[\w~>=+*-])<[^<>]*>|(?<!\.)\([^()]*\)(?: const)?")
# V8 names places in the code it ran. The source map that generated code names in its last comment says where each came from.
_TRACE = r"""
const fs = require('fs'), {SourceMap} = require('module'), {fileURLToPath: path} = require('url'), maps = {}
function open(url, source) {
  try {
    const link = source.match(/^[ \t]*\/[/*][#@][ \t]*sourceMappingURL=(?!.*^[ \t]*\/[/*][#@][ \t]*sourceMappingURL=)(\S+)/ms)[1]
    const at = new URL(link, url), inline = at.protocol === 'data:'
    const map = JSON.parse(inline ? Buffer.from(link.slice(link.indexOf(',') + 1), 'base64') : fs.readFileSync(at))
    return [new SourceMap(map), new URL((map.sourceRoot || '.').replace(/\/?$/, '/'), inline ? url : at)]
  } catch { return [] }
}
function place(url, line, column, offset) {
  if (!maps[url]) {
    try {
      const source = fs.readFileSync(new URL(url), 'utf8')
      const starts = [0]
      if (offset !== undefined) {
        for (const match of source.matchAll(/\r\n|[\r\n\u2028\u2029]/g)) starts.push(match.index + match[0].length)
      }
      maps[url] = [starts, ...open(url, source)]
    } catch {
      maps[url] = [null]
    }
  }
  const [starts, map, base] = maps[url]
  if (offset !== undefined) {
    if (!starts) return null
    let lo = 0, hi = starts.length
    while (lo + 1 < hi) {
      const mid = (lo + hi) >>> 1
      if (starts[mid] <= offset) lo = mid
      else hi = mid
    }
    line = lo
    column = offset - starts[lo]
  }
  // Code that no source gave, such as a bundler's own, gets the entry of an earlier line.
  const {generatedLine, originalSource, originalLine} = map?.findEntry(line, column) ?? {}
  const source = generatedLine === line && originalSource ? new URL(originalSource, base) : {}
  return source.protocol === 'file:' ? [path(source), originalLine] : [path(url), line]
}
for (const name of fs.readdirSync(__dirname)) {
  const coverage = name.startsWith('coverage-') && name.endsWith('.json')
  if (!coverage && !name.endsWith('.cpuprofile')) continue
  const file = __dirname + '/' + name, profile = JSON.parse(fs.readFileSync(file))
  if (coverage) {
    for (const {url, functions} of profile.result) {
      if (!url.startsWith('file:')) continue
      for (const {functionName, ranges} of functions) {
        const {startOffset, count} = ranges[0]
        const location = place(url, 0, 0, startOffset)
        if (location) process.stdout.write(JSON.stringify([location[0], location[1] + 1, functionName, count]) + '\n')
      }
    }
  } else {
    for (const {callFrame: frame} of profile.nodes) {
      if (frame.url.startsWith('file:'))
        [frame.url, frame.lineNumber] = place(frame.url, frame.lineNumber, frame.columnNumber)
    }
    fs.writeFileSync(file, JSON.stringify(profile))
  }
}
"""


def env_command(words: list[str]) -> tuple[list[str], dict[str, str]]:
    """The program and its assignments through plain env launchers, with or without --."""
    given = {}
    while len(words) > 1 and words[0] in ("env", "/bin/env", "/usr/bin/env"):
        try:
            words, assignments = split_assignments(words[2:] if words[1] == "--" else words[1:])
        except ValueError:  # env without a program prints the environment
            break
        given.update(assignments)
    return words, given


class Unmeasured(RuntimeError):
    """The operation gave no usable evidence, but may have shown a version that fails."""

    def __init__(self, reason: str, failures: Sequence[_Phase] = ()):
        super().__init__("\n".join((reason, *(phase.text for phase in failures))))
        self.failures = tuple(failures)


@dataclass(frozen=True, slots=True)
class Operation:
    """A command that performs the changed operation for the input sizes in the environment variables N and M."""
    run: str
    build: str = ""
    files: Mapping[str, str] = field(default_factory=dict)
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Run:
    rc: int
    out: bytes
    err: bytes
    cpu: float
    seconds: float  # from the command's start to the end of its last process
    wrote: int = 0  # bytes written beside its output, on any file system
    commands: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()  # tracked files in first-read order
    environment: Mapping[str, str] = field(default_factory=dict)  # what it changed for the commands it started

    @property
    def usable(self) -> bool:
        return self.rc == 0 and bool(self.out.strip())

    @property
    def tail(self) -> str:
        return b"\n".join(filter(None, (self.out[-2000:], self.err[-2000:]))).decode("utf-8", "replace").strip()


@dataclass(frozen=True, slots=True)
class Report:
    NO_SOURCE = "cost by function: not measured, none of it traces to the project's source"

    text: str
    sites: tuple[tuple[str, int], ...] = ()
    measured: bool = True
    phases: tuple[_Phase, ...] = ()
    outputs: tuple[bytes, bytes] | None = None
    worse: tuple[str, ...] = ()

    def same_output(self) -> bool:
        if not self.outputs:
            return False
        before, after = self.outputs
        return before == after or _MASK(before.decode("utf-8", "backslashreplace")) == _MASK(
            after.decode("utf-8", "backslashreplace"))

    def review_difference(self, review: Report) -> str:
        """Output the draft preserved and the review changed, excluding variation in the original."""
        if not self.outputs or not review.outputs:
            return ""
        before, draft = self.outputs
        repeated, after = review.outputs
        if after == before or after == draft or after == repeated:
            return ""

        normalize = cache(_MASK)

        def lines(data):
            return list(map(normalize, data.decode("utf-8", "backslashreplace").splitlines()))

        original = lines(before)
        reviewed = lines(after)
        if reviewed == original:
            return ""

        def changes(other):
            for tag, start, end, left, right in difflib.SequenceMatcher(None, original, other, autojunk=False).get_opcodes():
                if tag != "equal":
                    yield start, end, left, right

        excluded = set()
        insertions = set()
        for data in (draft, repeated) if draft != repeated else (draft,):
            if data == before:
                continue
            other = lines(data)
            if other == reviewed:
                return ""
            if other != original:
                for start, end, _, _ in changes(other):
                    if start == end:
                        insertions.add(start)
                    else:
                        excluded.update(range(start, end))

        count, examples = 0, []
        for start, end, left, right in changes(reviewed):
            previous = count
            if start == end and start not in insertions and start not in excluded:
                count += 1
            for index in range(start, end):
                if index not in excluded:
                    count += 1
                    if len(examples) < 8:
                        examples.append("    original and candidate: " + original[index][:212])
            if count != previous:
                for index in range(left, min(right, left + 8 - len(examples))):
                    examples.append("    yours: " + reviewed[index][:229])
        if not count:
            return ""
        return (f"- {count} lines of output that the original and the candidate both print, and yours does not "
                "(digits shown as #):\n" + "\n".join(examples))


class _Profiles(dict):
    def __init__(self, edit):
        super().__init__()
        self.edit = edit
        self.counted = False


@dataclass(slots=True)
class _Costs:
    own: Counter
    total: Counter
    duration: float
    calls: Counter = field(default_factory=Counter)
    runtime: str = ""
    reason: str = ""
    inside: Counter = field(default_factory=Counter)
    outside: dict = field(default_factory=lambda: defaultdict(Counter))
    direct: Counter = field(default_factory=Counter)


@dataclass(frozen=True, slots=True)
class _Phase:
    text: str  # its name, a colon and what it cost
    cost: float = 0.0  # of the last version, in ms of CPU
    wrote: tuple[float, ...] = (0.0,)  # by each version, in bytes
    elapsed_worse: bool = False
    failed: bool = False
    verdict: str = ""

    @property
    def name(self) -> str:
        return self.text.partition(":")[0]


@dataclass(frozen=True, slots=True)
class _Version:
    layers: tuple[Path, ...]
    tmp: Path
    bytecode: Path
    git: tuple[Path, ...] = ()
    commit: bytes = b""
    tree: str = ""


class Lab:
    """Private runs of a clean checkout's trees. `objects` is a repository that holds the trees."""

    def __init__(self, project: Path, objects: Path):
        self.project, self.objects = Path(project), Path(objects)
        self.identity = RepoIdentity(CanonicalRoot(str(self.project)), "")
        self.base, self.versions, self.tracked = Path(tempfile.mkdtemp(prefix="workflow-lab-")), {}, {}
        self.preparing, self.warm, self.costs, self.empty, self.profiler = {}, {}, {}, self._folder(), None
        # A linked worktree keeps its index, objects and refs outside the checkout.
        common = Path(os.fsdecode(subprocess.run(["git", "-C", str(self.project), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                                                 check=True, capture_output=True).stdout).rstrip("\n"))
        self.git_dir = () if common.is_relative_to(self.project) else (common,)
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            self.mounts = [line.split()[4] for line in mounts]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        remove_execution_tree(self.base)

    def _git(self, *args, **kwargs) -> bytes:
        return subprocess.run(["git", "-C", str(self.objects), *args], check=True, capture_output=True, **kwargs).stdout

    def _folder(self, parent: Path | None = None) -> Path:
        return Path(tempfile.mkdtemp(dir=parent or self.base))

    @contextmanager
    def _area(self) -> Iterator[Callable[[], Path]]:
        """Folders that end with one measurement."""
        parent = self._folder()
        try:
            yield partial(self._folder, parent)
        finally:
            remove_execution_tree(parent)

    def _version(self, tree: str, operation: Operation | None = None) -> _Version:
        """The tree's changed files and whiteouts for its deleted ones; for an operation, also its files and build."""
        key = tree, operation and (operation.build, *operation.files.items(), *operation.environment.items())
        # The check and both review comparisons may request the same version concurrently.
        with self.preparing.setdefault(key, Lock()):
            if key not in self.versions:
                if operation and operation.build:
                    base = self._version(tree, replace(operation, build=""))
                    self.versions[key] = self._build(base, operation)
                else:
                    self.versions[key] = self._built(self._version(tree), operation) if operation else self._checkout(tree)
            return self.versions[key]

    def _checkout(self, tree: str) -> _Version:
        folder = self._folder()
        layer, empty, bytecode = (folder / name for name in ("layer", "empty", "bytecode"))
        for path in (layer, empty, bytecode):
            path.mkdir()
        fields = self._git("diff", "--name-status", "--no-renames", "-z", "HEAD", tree).split(b"\0")
        changed = dict(zip(fields[1::2], fields[::2]))
        if kept := [name for name, status in changed.items() if status != b"D"]:
            # The named files alone, with the tree's own attributes and without an index.
            self._git(f"--work-tree={layer}", "restore", f"--source={tree}", "--worktree", "--pathspec-from-file=-", "--pathspec-file-nul",
                      input=b"\0".join(kept), env={**os.environ, "GIT_LITERAL_PATHSPECS": "1", "GIT_ATTR_SOURCE": tree,
                                                    "GIT_INDEX_FILE": str(folder / "index")})
        files = {Path(os.fsdecode(name)) for name in kept}
        parents = {parent for path in files for parent in path.parents}
        for path in (Path(os.fsdecode(name)) for name, status in changed.items() if status == b"D"):
            if path in parents or any(parent in files for parent in path.parents):
                continue
            target = layer / path
            target.parent.mkdir(parents=True, exist_ok=True)
            os.mknod(target, stat.S_IFCHR, 0)
        return _Version((layer,), empty, bytecode, tree=tree)

    def _built(self, version: _Version, operation: Operation) -> _Version:
        """The version with the operation's files, as one clean commit on the original's history, and its build."""
        driver = self._folder()
        for name, source in operation.files.items():
            if os.path.lexists(self.project / name) or os.path.lexists(version.layers[0] / name):
                raise Unmeasured(f"{name} already exists")
            (driver / name).parent.mkdir(parents=True, exist_ok=True)
            (driver / name).write_text(source, encoding="utf-8")
        version = replace(version, layers=(*version.layers, driver), bytecode=self._folder())
        return self._commit(version)

    def _build(self, version, operation, *, deadline=None, wrappers=False):
        state = self._folder()
        if wrappers:
            tools = state / "tmp/.compilers"
            tools.mkdir(parents=True)
            for compiler in ("gcc", "g++", "cc", "c++", "clang", "clang++"):
                script = tools / compiler
                script.write_text(f'#!/bin/sh\nPATH=${{PATH#*:}}\nexec {compiler} "$@" --coverage -fno-inline\n')
                script.chmod(0o755)
        built = self._run(operation.build, version, state, given=operation.environment, deadline=deadline)
        if built.rc:
            raise Unmeasured(f"build exited {built.rc}: {built.tail[-1500:]}")
        version = replace(version, layers=(*version.layers, state / "root"), tmp=state / "tmp",
                          git=(*version.git, *(state / "git" for _ in self.git_dir)))
        # A build may change a driver mode or write a binary into the checkout.
        # Empty cache directories have no Git entry.
        if (any(not stat.S_ISDIR(path.lstat().st_mode) for path in (state / "root").rglob("*"))
                or self.git_dir and any((state / "git").iterdir())):
            version = self._commit(version, amend=True, deadline=deadline)
        return version

    def _commit(self, version: _Version, *, amend=False, deadline=None) -> _Version:
        state = self._folder()
        committed = self._run(_COMMIT.format("--amend" if amend else ""), version, state, warm=False, deadline=deadline)
        if committed.rc:
            raise Unmeasured(f"the version could not be committed: {committed.tail[-1500:]}")
        return replace(version, layers=(*version.layers, state / "root"), commit=committed.out.split()[-1],
                       git=(*version.git, *(state / "git" for _ in self.git_dir)))

    def _run(self, command: str, version: _Version, state: Path, *, trace=False,
             env: Mapping[str, str] | None = None, profile: Sequence[str] | None = None, saved: Path | None = None,
             given: Mapping[str, str] = {}, warm=True, deadline=None) -> Run:
        """Run a command: a check or a build over the user's caches and what the first check added to them, or with `env` an
        operation, whose general cache starts empty. `given` are variables that the command's own assignments override."""
        args = shlex.split(command)
        words, environment = probe_command(self.identity, [*map("=".join, given.items()), *args])
        direct = split_assignments(args)[1] if len(words) != len(args) else {}
        program, assignments = env_command(words)
        cache_args = {key: value for key, value in assignments.items() if "CACHE" in key}
        environment.update(cache_args)
        environment.setdefault("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
        root, caches = str(self.project), {}
        local, directories = {}, set()
        checkout, temporary = [], []
        for name, value in environment.items():
            if "CACHE" not in name or not value:
                continue
            path = os.path.realpath(os.path.join(root, value))
            if path in directories:
                continue
            if path in caches:
                if caches[path][0] != path:
                    environment[name] = caches[path][0]
                continue
            exists = os.path.isdir(path)
            if not exists and os.path.lexists(path):
                continue
            target, source = path, path if exists else self.empty
            # A missing checkout directory can be mounted in place. Elsewhere the parent may be read-only.
            if (not exists and not path.startswith((f"{root}/", "/tmp/"))
                    or any(mount.startswith(path + "/") for mount in self.mounts)):
                environment[name] = target = f"/tmp/.caches/{name}"
                source = self.empty
            # Only the original check needs separate uppers to capture local caches. Otherwise use
            # the enclosing private layer so build products survive, without committing the check's seed.
            seed = self.warm.get(path, ()) if warm and not env else ()
            project_cache = path.startswith(f"{root}/")
            if target == path and (project_cache or not exists and path.startswith("/tmp/")):
                if env or not trace or seed:
                    directories.add(target)
                    (checkout if project_cache else temporary).extend(seed)
                    continue
                relative = local[path] = path.removeprefix(f"{root}/" if project_cache else "/tmp/")
                if project_cache:
                    seed = tuple(layer / relative for layer in version.layers if (layer / relative).is_dir())
            caches[path] = target, (source, *seed)
        if cache_args:
            # Keep the actual launcher, but give its assignments the same private paths.
            for i in range(len(words) - len(program)):
                if (key := words[i].partition("=")[0]) in cache_args:
                    words[i] = f"{key}={environment[key]}"
        if env and "XDG_CACHE_HOME" not in given and "XDG_CACHE_HOME" not in direct and "XDG_CACHE_HOME" not in cache_args:
            # The private /tmp already excludes the check's seed. Keep the build's own products.
            environment["XDG_CACHE_HOME"] = "/tmp/.cache"
            directories.add("/tmp/.cache")
        environment.update({"TMPDIR": "/tmp", "PYTHONPYCACHEPREFIX": "/tmp/.bytecode", **(env or {})})
        if profile is not None:
            environment["NODE_OPTIONS"] = f"{environment.get('NODE_OPTIONS', '')} --cpu-prof --cpu-prof-dir=/tmp/.profile".strip()
            environment["PYTHONPATH"] = f"/tmp/.profile{os.pathsep}{environment['PYTHONPATH']}"
            if profile:
                words = [*profile, "-o", f"/tmp/.profile/{_SAMPLES}", "--", *words]
        if trace and shutil.which("strace"):
            # Only checks need a recipe. A measured command's trace contributes just the files it read.
            # A Linux exec string can span 32 pages, including a child's configuration.
            events = ["-e", "trace=openat"] if env else ["-v", "-s", str(32 * os.sysconf("SC_PAGE_SIZE")), "-e", "trace=execve,openat"]
            words = ["strace", "--seccomp-bpf", "-f", "-qq", "-y", "-z", *events, "-o", "/tmp/.trace", *words]
        mounts = []
        for target, sources in caches.values():
            if env and sources[0] == self.empty:
                directories.add(target)  # already private under /tmp
            else:
                mounts.append((target, f"cache{len(mounts)}", sources))
        overlays = (("/tmp", "tmp", (version.tmp, *temporary)), *(mount for mount in mounts if not mount[0].startswith(f"{root}/")),
                    *((str(path), "git", (path, *version.git)) for path in self.git_dir),
                    (root, "root", (root, *version.layers, *checkout)), *(mount for mount in mounts if mount[0].startswith(f"{root}/")))
        binds = []
        for target, name, sources in overlays:
            for folder in (state / name, state / f"{name}-work"):
                folder.mkdir(exist_ok=True)
            if saved is not None:
                sources = (*sources, saved / name)
            binds += [word for source in sources for word in ("--overlay-src", str(source))]
            binds += ["--overlay", str(state / name), str(state / f"{name}-work"), target]
            if name == "tmp":
                binds += ["--bind", str(version.bytecode), "/tmp/.bytecode"]
        for target in directories:
            binds += ["--dir", target]
        timeout = RUN_SECONDS if deadline is None else min(RUN_SECONDS, deadline - time.monotonic())
        if timeout <= 0:
            raise TimeoutError("coverage time limit")
        with tempfile.TemporaryFile() as control:
            out, err, rc, timed_out = run(
                ["bwrap", "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--bind", "/proc", "/proc", *binds,
                 "--chdir", root, "--",
                 "python3", "-I", "-S", "-c", _CPU_SUPERVISOR, str(control.fileno()), str(_memory_available() // 4), "", *words],
                self.identity, timeout, env=environment, split=True, pass_fds=(control.fileno(),))
            control.seek(0)
            usage = usage_fields(control.read().splitlines())
        def private_tmp(value):
            return value.startswith("/") and os.path.normpath("/" + value.lstrip("/")).startswith("/tmp/")

        commands, read, changed = {}, {}, {}
        if trace and (log := state / "tmp/.trace").is_file():
            with log.open(errors="replace") as lines:
                for line in lines:
                    if not env and (called := _STARTED.search(line)):
                        # A string cut at the limit ends in dots outside its quotes and is not a value to pass on.
                        arguments, variables = ([_unescaped(word[1:-1])
                                                 for word in re.findall(_WORD, part) if not word.endswith("...")] for part in called.groups())
                        if arguments and len(commands) < 10 and os.path.basename(arguments[0]) not in _SHELLS:
                            commands[shlex.join(arguments)] = None
                        for name, _, value in (variable.partition("=") for variable in variables):
                            if name.isidentifier() and environment.get(name) != value and not private_tmp(value):
                                changed.setdefault(name, value)
                    elif opened := re.search(rf"O_RDONLY.* = \d+<{re.escape(root)}/([^>]+)>$", line):
                        read[opened[1]] = None
            log.unlink()
            if not env:
                changed = {name: value for name, value in {**direct, **cache_args, **changed}.items()
                           if name not in _NOT_PASSED_ON and not private_tmp(value)}
                for path, (_, name, _) in zip(caches, mounts):
                    if any((state / name).iterdir()):
                        kept = self._folder() / "warm"
                        target = kept / local[path] if path in local else kept
                        if target != kept:
                            target.parent.mkdir(parents=True)
                        (state / name).rename(target)
                        self.warm.setdefault(path, (kept,))
        # The clock can miss a short run.
        return Run(124 if timed_out else rc, out, err, max(usage["cpuSeconds"] or 0, 1e-4), usage.get("elapsedSeconds", RUN_SECONDS),
                   max(0, usage.get("writeBytes", 0) - len(out) - len(err)), tuple(commands), tuple(read), environment=changed)

    def _files(self, tree: str, names: Sequence[str]) -> list[str]:
        """The names that are files of a tree."""
        known = self.tracked.setdefault(tree, {})
        if new := [name for name in names if name not in known and "\n" not in name]:
            kinds = self._git("cat-file", "--batch-check=%(objecttype)", input=os.fsencode("".join(f"{tree}:{name}\n" for name in new)))
            known.update(zip(new, (kind == b"blob" for kind in kinds.splitlines())))
        return [name for name in names if known.get(name)]

    def _tracked(self, read: Sequence[str]) -> list[tuple[int, str]]:
        """The tracked files among those a run read, in first-read order."""
        return [(path.stat().st_size, name) for name in self._files("HEAD", read) if (path := self.project / name).is_file()]

    def _sources(self, version: _Version, paths: set[str]) -> set[str]:
        """The paths that are the version's own source, and not its driver, a build product or a dependency."""
        root = f"{self.project}/"
        return {root + name for name in self._files(version.tree, [path.removeprefix(root) for path in paths if path.startswith(root)])}

    def check(self, tree: str, command: str, *, trace=False) -> Run:
        """The repository's own check on a tree."""
        state = self._folder()
        try:
            run = self._run(command, self._version(tree), state, trace=trace)
            budget, shown = 4000, []
            for size, name in self._tracked(run.read):
                if 0 < size <= budget:
                    budget -= size
                    shown.append(f"--- {name} ---\n{(self.project / name).read_text(encoding='utf-8', errors='replace').rstrip()}")
            return replace(run, sources=tuple(shown))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return Run(127, b"", str(exc).encode(), 0.0, 0.0)
        finally:
            remove_execution_tree(state)

    def measure(self, operation: Operation, trees: Sequence[str], *, timed=True, profile=True) -> Report:
        """Describe the operation on one tree, or compare it on two.

        Saved-state repeats require a regular file left by the run, not just a write or a build product.
        The edit also requires a tracked file read by every version. Drivers use the N run for both.
        """
        versions = [self._version(tree, operation) for tree in trees]
        names = ("original",) if len(trees) == 1 else ("before", "after")
        lanes = 1 if len(trees) == 1 else 4 if (cores := len(os.sched_getaffinity(0))) >= 24 else 2 if cores >= 12 else 1

        def launch(version, state, sizes, **options):
            return self._run(operation.run, version, state, env={"N": "1", **({"M": "1"} if operation.files else {}), **sizes}, given=operation.environment, **options)

        def fresh(version, sizes):
            state = folder()
            try:
                return launch(version, state, sizes)
            finally:
                remove_execution_tree(state)

        with self._area() as folder, ThreadPoolExecutor(12) as pool:
            def grow(sizes, *, trace=False):
                folders = [folder() for _ in versions]
                return list(pool.map(partial(launch, trace=trace), versions, folders, (sizes,) * len(versions))), folders

            def broken(rows, at=""):
                """The versions without a result. Where the original has one, the lead must hear of it."""
                return [_Phase(f"{name}{at}: exit {row.rc}: {row.tail[-1200:] or 'no output'}", failed=name == "after")
                        for name, row in zip(names, rows) if not row.usable]

            def climb(name, states):
                """Grow one size until its work outweighs start-up, but never to runs of over a second: a verdict needs at least 16."""
                size, rows = 1, {1: initial}
                while True:
                    # The cheapest run is start-up alone. The first may also have filled a cache.
                    idle = [min(row.cpu for row in runs) for runs in zip(*rows.values())]
                    work, last = (max(row.cpu - spent for row, spent in zip(rows[at], idle)) for at in (size, max(1, size // 4)))
                    share, start = min(row.cpu / spent for row, spent in zip(rows[size], idle)), max(idle)
                    rise = min(16, max(4, work / last)) if last > .005 else 16
                    # One cold start is not a growth prediction.
                    if size > 1 and (size >= 1 << 22 or start + work >= .03 and share >= 3 or start + max(work, .005) * rise > 1):
                        break
                    sizes = {name: str(size * 4)}
                    if name == "M":  # Only N seeds saved-state runs.
                        grown, folders = list(pool.map(partial(fresh, sizes=sizes), versions)), ()
                    else:
                        grown, folders = grow(sizes)
                    usable = all(row.usable and row.seconds <= SLOW_SECONDS and row.cpu <= 1 for row in grown)
                    for state in states if usable else folders:
                        remove_execution_tree(state)
                    if not usable:
                        # A size that only one version survives says more than any cost.
                        if len(stopped := broken(grown, f" at {name}={size * 4}")) < len(grown):
                            failures.extend(stopped)
                        break
                    size, states = size * 4, folders
                    rows[size] = grown
                return size, rows, states, work > .01 and work > .3 * max(idle)

            empty = timed and not any(versions[-1].bytecode.iterdir())
            initial, states = grow({})
            compiled = empty and any(versions[-1].bytecode.iterdir())  # a first run that also filled its cache is no fresh run
            failures = broken(initial)
            failed = bool(failures)
            if len(failures) == len(trees):
                raise Unmeasured("\n".join(phase.text for phase in failures))
            outputs = None
            if len(trees) == 2 and not failed:
                difference = _difference(versions, initial)
                outputs = difference or (initial[0].out, initial[0].out)
            if not timed or max(row.seconds for row in initial) > SLOW_SECONDS:
                reason = Unmeasured("too slow to compare by repeated runs, one run each: " + " -> ".join(
                    f"{row.cpu:.1f}" for row in initial) + " s CPU" if timed else "one run each", failures)
                text = f"RUN: {operation.run}\nnot measured: {reason}"
                if timed and outputs:
                    text += "\n" + self._output(versions, "N", {1: initial}, names, fresh, difference)
                return Report(text, measured=False, phases=reason.failures, outputs=outputs)
            # Many small cases and one large one spend their time in different code, so each size is grown and compared alone.
            views = [("fresh process", "N", 1, {1: initial})]
            if not failed and operation.files:
                large = pool.submit(climb, "M", ())
                size, rows, states, _ = climb("N", states)
                views = [("many small cases", "N", size, rows)]
                size, rows, _, grows = large.result()
                if grows:
                    views.append(("one large case", "M", size, rows))
                del large, rows  # Don't keep unused outputs alive through settlement.
            at = {"N": str(views[0][2])}

            lines, stateful = [f"RUN: {operation.run}", *(phase.text for phase in failures)], False
            retained, worse, storage = [], [], []
            for name, row, state in zip(names, views[0][3][views[0][2]], states):
                if row.usable:
                    left = [info.st_size for part in state.iterdir() if not part.name.endswith("-work")
                            for path in part.rglob("*") if stat.S_ISREG((info := path.lstat()).st_mode)]
                    stateful |= bool(left)
                    retained.append(sum(left))
                    lines.append(f"{name}: leaves {len(left)} files ({retained[-1]:,} bytes)")

            def traced():
                """The tracked files every version reads, spread over their sizes."""
                runs, seeds = grow(at, trace=True)
                if any(not row.usable for row in runs):
                    return seeds, None
                read = [name for _, name in sorted(self._tracked(list(set.intersection(*(set(row.read) for row in runs)))))]
                return seeds, read[::max(1, len(read) // 8)]

            def saved(phase, seeds, folders, edits=()):
                """Each lane writes over the same immutable seed and takes its stride through the edit sequence."""
                def sample(version, seed, state, turns):
                    if turns:
                        self._append(version, state, next(turns), seed)
                    return launch(version, state, at, saved=seed)

                return _settle(versions, phase, [[partial(sample, *arm, islice(cycle(edits), i, None, lanes) if edits else None)
                                                  for arm in zip(versions, seeds, lane)] for i, lane in enumerate(folders)])

            def private():
                return [[folder() for _ in versions] for _ in range(lanes)]

            def repeated():
                return [saved("repeated on its saved state", states, private())]

            def edited():
                seeds, edits = reads.result()
                if not edits:
                    return [] if edits is not None else [_Phase("after one more line: no usable traced run")]
                folders = private()
                changed = saved(f"after one more line in 1 of {len(edits)} files it reads", seeds, folders, edits)
                # Every lane has just run on its last edit, so nothing has changed since.
                return [changed, saved("repeated after that edit, nothing changed", seeds, folders)] if changed.cost else [changed]

            if stateful and not failed:
                reads = pool.submit(traced)
            settled, tables = [], []
            for phase, axis, size, rows in views:
                sizes = {axis: str(size)}
                sample = fresh if len(versions) > 1 or compiled and size == 1 else lambda *_, row=rows[size][0]: row
                if not failed:
                    settled.append(pool.submit(_settle, versions, phase, [[partial(sample, version, sizes) for version in versions]] * lanes))
                if profile:
                    tables.append({name: pool.submit(
                        self._profiles, version, (operation.run, *sizes.items()), folder, partial(launch, version, sizes=sizes), phase,
                        lambda state=stateful and not failed and axis == "N": (reads.result()[1] or [""])[0] if state else None)
                        for name, version, row in zip(names, versions, rows[size]) if row.usable})
            saves = [pool.submit(phase) for phase in ((repeated, edited) if stateful and not failed else ())]
            for phase, axis, size, rows in views:
                if size > 1:
                    lines.append(f"{phase}, {axis}={size}: " + ", ".join(f"{name} {last.cpu / row.cpu:.1f}x the CPU for 4x {axis}" for name, row, last
                                                                         in zip(names, rows[size // 4], rows[size])))
                if outputs and (axis == "N" or not difference):
                    lines.append(self._output(versions, axis, rows, names, fresh, difference))
            first, *others = [phase.result() for phase in settled] or [_Phase("")]
            results = [first]
            for phase in (phase for future in saves for phase in future.result()):
                if phase.cost and first.cost:
                    phase = replace(phase, text=f"{phase.text}, {phase.cost / first.cost:.0%} of a fresh run"
                                    + (f" and {phase.wrote[-1] / first.wrote[-1]:.0%} of its writes" if first.wrote[-1] >= 1000 else ""))
                results.append(phase)
            results += others
            profiles = [{name: job.result() for name, job in table.items()} for table in tables]
            deadline = time.monotonic() + RUN_SECONDS
            jobs = []
            visible = []
            for table, (_, axis, size, _) in zip(profiles, views):
                if not any(cost and cost.own.total() >= .01 for phases in table.values() for cost in phases.values()):
                    continue
                visible.append(table)
                for name, version in zip(names, versions):
                    if name in table:
                        jobs.append(pool.submit(self._counts, version, operation, table[name], axis, size, folder, deadline))
            for job in jobs:
                job.result()
            edits = self._edited(trees, visible) if len(trees) == 2 and visible else {}
            sites, reasons = {}, {}
            lines.extend(phase.text for phase in results if phase.text)
            after_phases = len(lines)
            if len(trees) == 2:
                def more_bytes(label, values, entries):
                    if len(values) == 2 and values[1] - values[0] > 8000 and 10 * values[1] > 11 * values[0]:
                        entries.append(f"{label} {_shown(values, 1)} bytes")

                for phase in results:
                    if phase.verdict == "more CPU":
                        worse.append(f"{phase.name} more CPU")
                    if phase.elapsed_worse:
                        worse.append(f"{phase.name} elapsed time")
                    more_bytes(f"{phase.name} writes", phase.wrote, worse if phase.name.startswith("repeated") else storage)
                more_bytes("left behind", retained, storage)
            regressions = tuple(worse)
            worse.extend(storage)
            for table, (_, axis, size, _) in zip(profiles, views):
                shown, places = self._owners(table, edits, axis, size, names[-1], reasons, worse)
                lines.extend(shown)
                sites.update(dict.fromkeys(places))
            if worse:
                lines.insert(after_phases, "worse than the original: " + "; ".join(worse))
            if reasons:
                lines.append("calls not counted: " + "; ".join(reasons))
        return Report("\n".join(lines), tuple(sites), not failed, (*results, *failures), outputs, regressions)

    def _append(self, version: _Version, state: Path, name: str, seed: Path | None = None) -> None:
        """Add a line to one file in this state, keeping its mode."""
        target = state / "root" / name
        source = None
        for layer in (state, seed):
            if layer is None:
                break
            path = layer / "root" / name
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                mode = None
            if path.resolve() != path or mode is not None and not stat.S_ISREG(mode):
                raise Unmeasured(f"{name} is no longer a regular file")
            if mode is not None:
                source = path
                break
        if source != target:
            source = source or next(path for folder in (*reversed(version.layers), self.project) if (path := folder / name).is_file())
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(source, target)
        with target.open("ab") as stream:
            stream.write(b"\n")

    def _output(self, versions, name, rows, names, fresh, initial_difference) -> str:
        """The first size at which the two versions print different results, or the sizes at which they agree."""
        sizes = f" at {name}={', '.join(map(str, rows))}" if len(rows) > 1 else ""
        apart = ""
        for size, pair in rows.items():
            if difference := initial_difference if size == 1 else _difference(versions, pair):
                before, after = difference
                repeat = fresh(versions[0], {name: str(size)})
                if not repeat.usable:
                    return "output: varies between runs of the same version" + sizes
                if repeat.out != before:
                    after = _align_varying(before, repeat.out, after)
                    if after is None:
                        return "output: varies between runs of the same version" + sizes
                    if after == before:
                        apart = ", apart from parts that vary between runs of the same version"
                        continue
                diff = difflib.unified_diff(
                    *(data.decode("utf-8", "backslashreplace").splitlines(keepends=True) for data in (before, after)),
                    *names, n=0)
                budgets, remaining, omitted = (1500, 6000), [1500, 6000], [0, 0]
                lines, widths = [], [60, 60]
                for index, line in enumerate(diff):
                    side = index >= 2 and line[0] == "+"
                    if not omitted[side]:
                        text = line[:300].rstrip("\n")
                        suffix = "" if line.endswith("\n") else " [no final newline]"
                        remaining[side] -= min(len(text), 60) + len(suffix) + 1
                        if remaining[side] >= 0:
                            lines.append((side, text, suffix))
                            continue
                    omitted[side] += 1
                for side, budget in enumerate(budgets):
                    if not omitted[side]:
                        lengths = [len(text) for s, text, _ in lines if s == side and len(text) > 60]
                        widths[side] = next(w for w in range(300, 59, -10)
                                            if sum(min(n, w) - 60 for n in lengths) <= remaining[side])
                shown = [text[:widths[side]] + suffix for side, text, suffix in lines]
                if any(omitted):
                    shown.append("; ".join(f"{n} {label} lines omitted" for n, label in zip(omitted, names) if n))
                return (f"compared{sizes}\n" if sizes else "") + f"output differs at {name}={size}:\n" + "\n".join(shown)
        return "output: identical" + sizes + apart

    def _system_profiler(self, version) -> tuple[str, ...]:
        """A sampler for programs whose runtime has no profiler to start, if one works inside these runs. A distribution's
        `perf` can be a script that wants the running kernel's exact version, so the installed programs are tried too."""
        with self.preparing.setdefault("profiler", Lock()):
            if self.profiler is None:
                found = filter(None, (shutil.which("perf"), *map(str, sorted(Path("/usr/lib").glob("linux-tools*/perf"), reverse=True))))
                self.profiler = next(((perf, *_SAMPLE) for perf in found if not self._run(
                    shlex.join((perf, *_SAMPLE, "-o", "/dev/null", "true")), version, self._folder(), warm=False).rc), ())
            return self.profiler

    def _profiles(self, version, key, folder, launch, phase, edited):
        """Own cost and cost with everything it calls, by function, in each phase: from the profilers a runtime can start
        through its environment, else from the system's. `edited` gives the file to change once the state is saved, or None
        when nothing is saved."""
        def profile(phase, state, saved=None):
            place = _profile_folder(state)
            run, sources = partial(self._run, version=version, state=state, env={"LC_ALL": "C"}, saved=saved), partial(self._sources, version)
            costs = None
            # A user may lock only so much memory, so one of several samplers can be refused. It then runs nothing.
            if any(launch(state, profile=sampler, saved=saved).usable for sampler in dict.fromkeys((self._system_profiler(version), ()))):
                if any(place.glob("*.cpuprofile")):
                    (place / "trace.js").write_text(_TRACE)
                    run("node /tmp/.profile/trace.js")
                costs = _profiled(place, sources)
                if not costs.duration and (place / _SAMPLES).is_file():
                    costs = _sampled(run, self.profiler[0], (f"{self.project}/", "/tmp/"), sources)
            phases[phase] = costs
            shutil.rmtree(place)

        name = edited()
        # The original meets every candidate, and its costs do not change.
        key = version, key, name
        with self.preparing.setdefault(key, Lock()):
            if key not in self.costs:
                state, phases = folder(), _Profiles(name)
                profile(phase, state)
                if name is not None:
                    # As in the timed runs, repeat and edit each start from the fresh state.
                    profile("repeated", folder(), saved=state)
                if name:
                    self._append(version, state, name)
                    profile("after an edit", state)
                    profile("repeated after it", state)
                self.costs[key] = phases
            return self.costs[key]

    def _instrument(self, version, operation, runtime, deadline):
        key = "coverage", version, runtime
        with self.preparing.setdefault(key, Lock()):
            if key not in self.versions:
                if not operation.build:
                    raise ValueError("no build command for coverage")
                env = dict(operation.environment)
                if runtime == "go":
                    flag, extra = "GOFLAGS", "-cover -covermode=count"
                elif runtime == "rust":
                    flag, extra = "RUSTFLAGS", "-C instrument-coverage"
                else:
                    flag, extra = "PATH", ""
                prior = env.get(flag, os.environ.get(flag, ""))
                env[flag] = "/tmp/.compilers:" + prior if runtime == "c" else f"{prior} {extra}".strip()
                base = self._version(version.tree, replace(operation, build=""))
                self.versions[key] = self._build(replace(base, bytecode=self._folder()), replace(operation, environment=env),
                                                 deadline=deadline, wrappers=runtime == "c")
            return self.versions[key]

    def _counts(self, version, operation, phases, axis, size, folder, deadline):
        """Replay only where the original profile lacks counters. Never feed a coverage run into settlement."""
        key = "calls", version, operation.run, axis, size, phases.edit
        with self.preparing.setdefault(key, Lock()):
            if phases.counted:
                return
            costs = [cost for phase, cost in phases.items() if phase and cost]
            runtime = next((cost.runtime for cost in costs if cost.total and cost.runtime), "")
            if not runtime or runtime == "python" and size == 1:
                return
            owners = {owner for cost in costs for owner in cost.total}
            targets = [cost for cost in costs if cost.runtime != "python"]
            if size > 1:
                small = phases[None] = _Costs(Counter(), Counter(), 0)
                targets.append(small)
            errors = (OSError, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError,
                      RuntimeError, subprocess.SubprocessError, EOFError)

            def failed(exc):
                return " ".join(str(exc).split())[:200] or type(exc).__name__

            try:
                if runtime == "native":
                    extensions = {Path(path).suffix for path, _, _ in owners}
                    runtime = "go" if ".go" in extensions else "rust" if ".rs" in extensions else "c"
                counted = (replace(version, bytecode=self._folder()) if runtime in ("python", "node")
                           else self._instrument(version, operation, runtime, deadline))
                sizes = {"N": "1", **({"M": "1"} if operation.files else {}), axis: str(size)}

                def collect(cost, state, saved=None):
                    env = dict(sizes)
                    if runtime == "python":
                        place = _profile_folder(state)
                    else:
                        place = state / "tmp/.counts"
                        place.mkdir(parents=True)
                        variable, suffix = {"node": ("NODE_V8_COVERAGE", ""), "go": ("GOCOVERDIR", ""),
                                            "rust": ("LLVM_PROFILE_FILE", "/%p.profraw"), "c": ("", "")}[runtime]
                        if variable:
                            env[variable] = "/tmp/.counts" + suffix

                    def execute(command, environment):
                        result = self._run(command, counted, state, env=environment, given=operation.environment,
                                           saved=saved, deadline=deadline,
                                           profile=() if runtime == "python" else None)
                        if result.rc:
                            raise ValueError(f"{shlex.split(command)[0]} exited {result.rc}: {result.tail[-160:]}")
                        return result.out

                    def tool(*args):
                        return execute(shlex.join(args), None)

                    try:
                        execute(operation.run, env)
                        if runtime == "python":
                            for path in place.glob("*.pstats"):
                                for owner, entry in pstats.Stats(str(path)).stats.items():
                                    if owner in owners:
                                        cost.calls[owner] += entry[1]
                        elif runtime == "node":
                            (place / "trace.js").write_text(_TRACE)
                            calls = Counter()
                            for row in tool("node", "/tmp/.counts/trace.js").splitlines():
                                path, line, name, count = json.loads(row)
                                if (path, line, name) in owners:
                                    calls[path, line, name] += count
                            cost.calls.update(calls)
                        else:
                            cost.calls = self._native_counts(runtime, operation, tool, state, owners)
                        if not cost.calls:
                            cost.reason = f"no matching {runtime} coverage"
                    except errors as exc:
                        cost.reason = failed(exc)
                    finally:
                        shutil.rmtree(place)

                if runtime != "python":
                    state = folder()
                    for phase, cost in phases.items():
                        if phase is None:
                            continue
                        if phase == "after an edit":
                            self._append(counted, state, phases.edit)
                        repeat = phase == "repeated"
                        collect(cost or _Costs(Counter(), Counter(), 0), folder() if repeat else state, state if repeat else None)
                if size > 1:
                    sizes[axis] = str(size // 4)
                    collect(small, folder())
            except errors as exc:
                reason = failed(exc)
                for cost in targets:
                    if not cost.calls and not cost.reason:
                        cost.reason = reason
            phases.counted = True

    def _native_counts(self, runtime, operation, tool, state, owners):
        regions = {}
        def add(path, start, end, count):
            path = os.path.normpath(self.project / path)
            regions.setdefault(path, Counter())[start, end] += count

        if runtime == "go":
            module = re.search(rb"(?m)^\s*module\s+(\S+)", tool("cat", "go.mod"))[1].decode().strip('"') + "/"
            tool("go", "tool", "covdata", "textfmt", "-i=/tmp/.counts", "-o", "/tmp/.counts/blocks")
            for row in (state / "tmp/.counts/blocks").read_text().splitlines():
                if row.startswith(module):
                    path, block = row[len(module):].rsplit(":", 1)
                    start, _, count = block.split()
                    line, column = start.split(",", 1)[0].split(".")
                    add(path, int(line), int(column), int(count))
        elif runtime == "rust":
            root = Path(os.fsdecode(tool("rustc", "--print", "sysroot")).strip())
            tools = next((p.parent for p in (root / "lib/rustlib").glob("*/bin/llvm-profdata")
                          if (p.parent / "llvm-cov").is_file()), None)
            if tools is None:
                raise ValueError("Rust LLVM coverage tools unavailable")
            merged = "/tmp/.counts/merged"
            raw = [f"/tmp/.counts/{p.name}" for p in (state / "tmp/.counts").glob("*.profraw")]
            if not raw:
                raise ValueError("no Rust profiles")
            tool(str(tools / "llvm-profdata"), "merge", "-sparse", *raw, "-o", merged)
            program = env_command(split_assignments(shlex.split(operation.run))[0])[0][0]
            data = json.loads(tool(str(tools / "llvm-cov"), "export", f"-instr-profile={merged}", program))
            for function in data["data"][0]["functions"]:
                region = function["regions"][0]
                add(function["filenames"][0], region[0], region[2], function["count"])
        else:
            files = {p: str(base / p.relative_to(state / part))
                     for part, base in (("root", self.project), ("tmp", Path("/tmp")))
                     for p in (state / part).rglob("*.gcda")}
            if not files:
                raise ValueError("no gcov data")
            try:
                output = tool("gcov", "--json-format", "--stdout", *files.values())
            finally:
                for path in files:
                    path.unlink(missing_ok=True)
            for row in output.splitlines():
                data = json.loads(row)
                for source in data["files"]:
                    path = Path(data.get("current_working_directory", "")) / source["file"]
                    for function in source["functions"]:
                        add(path, function["start_line"], function["end_line"], function["execution_count"])
        ordered = {path: sorted(blocks) for path, blocks in regions.items()}
        calls = Counter()
        for owner in owners:
            path, line, _ = owner
            blocks = ordered.get(path, ())
            if runtime == "go":
                index = bisect_left(blocks, (line,))
                if index < len(blocks):
                    calls[owner] = regions[path][blocks[index]]
            else:
                index = bisect_right(blocks, (line, math.inf)) - 1
                while index >= 0:
                    start, end = blocks[index]
                    if line <= end:
                        calls[owner] = regions[path][start, end]
                        break
                    index -= 1
        return calls

    def _edited(self, trees, profiles):
        from .fast_path import _DIFF_HUNK_RE, _parse_enclosing_spans

        paths = {path for table in profiles for phases in table.values() for cost in phases.values() if cost
                 for path, _, _ in cost.total}
        changed = self._git("diff", "--no-renames", "--name-only", "-z", *trees)
        edits = {}
        for raw in changed.split(b"\0"):
            rel = os.fsdecode(raw)
            path = str(self.project / rel)
            if path not in paths:
                continue
            diff = self._git("--literal-pathspecs", "diff", "--no-renames", "--no-ext-diff", "--no-textconv", "-U0", *trees, "--", rel)
            hunks = [m for line in diff.decode(errors="replace").splitlines() if (m := _DIFF_HUNK_RE.match(line))]
            for name, tree, side in zip(("before", "after"), trees, (1, 3)):
                spans = [(int(m[side]), int(m[side]) + int(m[side + 1] or 1) - 1)
                         for m in hunks if m[side + 1] != "0"]
                if spans:
                    source = self._git("show", f"{tree}:{rel}").decode(errors="replace")
                    edits[name, path] = _parse_enclosing_spans(rel, source, spans, len(source.splitlines()))
        return edits

    def _owners(self, versions, edits, axis, size, last, reasons, worse=None):
        profiles = [cost for phases in versions.values() for phase, cost in phases.items() if phase and cost]
        if any(cost.duration >= .01 for cost in profiles) and not any(cost.own for cost in profiles):
            return [Report.NO_SOURCE], ()
        whole = next((cost.duration for cost in profiles if cost.own.total() >= .01), 0)
        if not whole:
            return [], ()
        shared = [phase for phase in next(iter(versions.values()), ()) if phase and any(p[phase] for p in versions.values())]
        tables, lines, most, touched = {}, {}, Counter(), {}
        keys, longest, steady = {}, Counter(), Counter()
        for version, phases in versions.items():
            found, same = Counter(), {}
            for path, line, name in sorted({owner for phase, cost in phases.items() if phase and cost for owner in cost.total}):
                same[path, line, name] = owner = path, name, found[path, name]
                found[path, name] += 1
                lines[owner] = line
                if re.match(r"\w", name) and any(start <= line <= end for start, end in edits.get((version, path), ())):
                    touched[owner] = None
            keys[version] = {owner: key for key, owner in same.items()}
            tables[version] = table = {}
            for phase, cost in phases.items():
                if cost and cost.reason:
                    reasons[cost.reason] = None
                if cost:
                    table[phase] = ({same[key]: value for key, value in cost.own.items() if key in same},
                                    {same[key]: value for key, value in cost.total.items() if key in same},
                                    {same[key]: value for key, value in cost.calls.items() if key in same})
            active = [phase for phase in shared if phase in table]
            durations = [phases[phase].duration or whole for phase in active]
            for owner in same.values():
                totals = [table[phase][1].get(owner, 0) for phase in active]
                peak = max(totals)
                longest[owner] = max(longest[owner], peak)
                returns = peak / whole if min(totals) < peak / 10 else 0
                if len(active) == len(shared):
                    shares = [value / duration for value, duration in zip(totals, durations)]
                    if min(shares) > .02 and max(shares) < .5:
                        steady[owner] = max(steady[owner], min(shares))
                most[owner] = max(most[owner], returns, *(table[phase][0].get(owner, 0) / duration
                                                        for phase, duration in zip(active, durations)))
        original = dict.fromkeys(owner for owner, share in most.most_common(16) if share > .02)
        original.update(touched)
        kept = keys.get(last, {})
        sites = [(owner[0].removeprefix(f"{self.project}/"), lines[owner]) for owner in original if owner in kept]
        for owner, share in steady.items():
            most[owner] = max(most[owner], share)
        top = sorted(touched, key=longest.get, reverse=True)
        top.extend(owner for owner, share in most.most_common(16) if share > .02 and owner not in touched)
        if not top:
            return [], ()
        shown = []

        def timed(seconds):
            return f"{seconds * 1e3:,.3g} ms" if seconds >= 1e-3 else f"{seconds * 1e6:.3g} µs"

        for owner in top:
            path, name, _ = owner
            rel = path.removeprefix(f"{self.project}/")
            label = f"{rel}:{lines[owner]} {name[:60]}"
            cells, growth = [], []
            first, inside, detail = {}, {}, ""
            for phase in shared:
                pair = []
                for version, table in tables.items():
                    if phase not in table or not table[phase][1] and owner not in table[phase][2]:
                        pair.append("-")
                        continue
                    _, total, calls = table[phase]
                    seconds, count = total.get(owner, 0), calls.get(owner)
                    pair.append((f"{count:,} × {timed(seconds / count)}" if seconds else f"{count:,} calls") if count
                                else timed(seconds) if seconds else "-")
                    if count is None and owner in total and not versions[version][phase].reason:
                        reasons["no matching function counter"] = None
                    cost = versions[version][phase]
                    key = keys[version].get(owner)
                    if version not in first and (owner in total or count):
                        first[version] = phase
                        if owner in touched and key in cost.inside:
                            inside[version] = cost.inside[key]
                    if version != last:
                        continue
                    if phase == first.get(version) and name != "<module>" and (outside := cost.outside.get(key)):
                        callee = max(outside, key=outside.get)
                        spent = outside[callee]
                        if cost.own[key] > 0 and spent > cost.own[key] / 5:
                            file, function = callee
                            number = cost.direct.get((key, callee))
                            prefix = f"{number:,} x " if number is not None else ""
                            location = ", " + "/".join(file.rsplit("/", 3)[-3:]) if file and file != "~" else ""
                            detail = f"  [{spent / cost.own[key]:.0%} of its own time is inside {prefix}{function[:60]}{location}]"
                cells.append(" -> ".join(pair))
            if size > 1:
                for version, table in tables.items():
                    small = table.get(None, ({}, {}, {}))[2].get(owner)
                    fresh = next(iter(versions[version]))
                    large = table.get(fresh, ({}, {}, {}))[2].get(owner)
                    if small is None or large is None:
                        growth.append("-")
                        if large is not None and None in versions[version] and not versions[version][None].reason:
                            reasons["no matching growth counter"] = None
                    else:
                        ratio = f"{large / small:.3g}x" if small else "new" if large else "0x"
                        growth.append(f"{small}→{large} ({ratio})")
                cells.append(" -> ".join(growth))
            if owner in touched:
                cells.append("EDITED")
                if inside:
                    counts = " -> ".join(f"{round(inside[version]):,}" if version in inside else "-" for version in versions)
                    cells.append(f"calls inside {counts}")
                    if worse is not None and len(inside) == 2:
                        before, after = (inside[version] for version in versions)
                        if 10 * after > 11 * before:
                            worse.append(f"{label} calls inside {counts}")
            shown.append("  ".join((*cells, label)) + detail)
        growth_header = f", calls {axis}={size // 4}→{size}" if size > 1 else ""
        return ([f"cost by function with everything it calls, {' -> '.join(versions)}, calls × time per call "
                 f"(time alone is total; {', '.join(shared)}{growth_header}):", *shown], sites)


def _unescaped(text: str) -> str:
    """A string as strace prints it: ASCII, with the escapes of C."""
    return os.fsdecode(text.encode().decode("unicode_escape").encode("latin-1")) if "\\" in text else text


def _profile_folder(state):
    place = state / "tmp/.profile"
    place.mkdir(parents=True)
    (place / "sitecustomize.py").write_text(
        "import atexit,cProfile,os\np=cProfile.Profile()\n"
        "atexit.register(lambda: (p.disable(), p.dump_stats(f'/tmp/.profile/{os.getpid()}.pstats')))\np.enable()\n")
    return place


def _inside(stats, children, roots, inside):
    """An unfinished ancestor contributes its edge count but no descendants."""
    totals = {}
    for root in roots:
        if root not in totals:
            totals[root] = 0
            stack = [(root, iter(children.get(root, ())), 0, 0)]
            while stack:
                owner, edges, incoming, subtotal = stack.pop()
                for callee, count in edges:
                    subtotal += count
                    if callee not in children:
                        continue
                    if callee not in totals:
                        totals[callee] = 0
                        stack.append((owner, edges, incoming, subtotal))
                        stack.append((callee, iter(children[callee]), count, 0))
                        break
                    subtotal += count * totals[callee] / (stats[callee][1] or 1)
                else:
                    totals[owner] = subtotal
                    if stack:
                        parent, edges, incoming_parent, value = stack.pop()
                        stack.append((parent, edges, incoming_parent,
                                      value + incoming * subtotal / (stats[owner][1] or 1)))
        inside[root] += totals[root]


def _profiled(folder: Path, sources: Callable[[set[str]], set[str]]) -> _Costs:
    """Cost by function of the project's source: its own, with anything it calls elsewhere, and the total with everything it
    calls. Without such a function, the last is the cost that traces to none. A truncated profile is skipped."""
    costs = _Costs(Counter(), Counter(), 0.0)
    own, total, calls = costs.own, costs.total, costs.calls
    duration, elsewhere = 0.0, 0.0
    for path in folder.iterdir():
        if path.suffix == ".pstats":
            try:
                stats = pstats.Stats(str(path))
            except (EOFError, TypeError, ValueError):
                continue
            # Attributed costs overlap when a library calls back into the project.
            # Only the profiler's own clock counts that interval once.
            named = sources({owner[0] for owner in stats.stats})
            if not named:
                elsewhere += stats.total_tt
                continue
            duration += stats.total_tt
            costs.runtime = costs.runtime or "python"
            children, roots = defaultdict(list), []
            for owner, (_, count, spent, everything, callers) in stats.stats.items():
                project = owner[0] in named
                if project:
                    roots.append(owner)
                    calls[owner] += count
                    own[owner] += spent
                    total[owner] += everything
                for caller, edge in callers.items():
                    count = edge if isinstance(edge, int) else edge[0]
                    children[caller].append((owner, count))
                    if not project and caller[0] in named and not isinstance(edge, int):
                        callee = owner[0], owner[2]
                        own[caller] += edge[-1]
                        costs.outside[caller][callee] += edge[-1]
                        costs.direct[caller, callee] += count
            _inside(stats.stats, children, roots, costs.inside)
        elif path.suffix == ".cpuprofile":
            profile = json.loads(path.read_text())
            nodes = {node["id"]: node["callFrame"] for node in profile["nodes"]}
            parents = {child: node["id"] for node in profile["nodes"] for child in node.get("children", ())}
            named = sources({frame["url"].removeprefix("file://") for frame in nodes.values()})
            if named:
                costs.runtime = "node"
            # V8 intervals are microseconds; pstats reports seconds. Hits alone have no shared unit.
            elapsed = Counter()
            for sample, delta in zip(profile["samples"], profile["timeDeltas"]):
                elapsed[sample] += delta / 1_000_000
            for at, seconds in elapsed.items():
                stack, callee = {}, None
                while at is not None:
                    frame = nodes[at]
                    file = frame["url"].removeprefix("file://")
                    if file in named:
                        stack[file, frame["lineNumber"] + 1, frame["functionName"]] = None
                    elif not stack:
                        callee = file, frame["functionName"]
                    at = parents.get(at)
                for owner in stack:
                    total[owner] += seconds
                if stack:
                    duration += seconds
                    owner = next(iter(stack))
                    own[owner] += seconds
                    if callee is not None:
                        costs.outside[owner][callee] += seconds
                else:
                    elsewhere += seconds
    costs.duration = duration if own else elsewhere
    return costs


def _sampled(run: Callable[[str], Run], perf: str, places: tuple[str, ...],
             sources: Callable[[set[str]], set[str]]) -> _Costs:
    """The same from a system profiler, in seconds of samples. Each moment was sampled twice: compiled code that keeps no
    frame pointers has unwind tables, and code without tables keeps the pointers. The way that finds more callers is right."""
    listed = run(shlex.join(("sh", "-c", f"{shlex.quote(perf)} script -i /tmp/.profile/{_SAMPLES} -F event,ip,sym,symoff,dso,srcline "
                                         "--full-source-path | { c++filt || cat; }")))
    ways, stack = {}, []
    for line in listed.out.decode("utf-8", "replace").splitlines():
        if frame := _FRAME.match(line):
            stack.append([*frame.groups(""), ""])
        elif "/call-graph=" in line:
            ways.setdefault(line.strip(), []).append(stack := [])
        elif line and stack:
            stack[-1][-1] = line.strip()
    stacks = max(ways.values(), key=lambda way: sum(map(len, way)), default=[])
    # GNU addr2line misreads the file table of some Go programs. Their line table still has a row for where each function starts.
    unread = {}
    for stack in stacks:
        for frame in stack:
            at, _, offset, program, source = frame
            frame[2] = f"{int(at, 16) - int(offset or '0', 16):x}"
            if source.endswith(":0") and not source.startswith("?") and program.startswith(places):
                unread.setdefault(program, set()).add(frame[2])
    first = {}
    for program, starts in unread.items():
        path, rows = "", run(shlex.join(("sh", "-c", f"readelf -wL {shlex.quote(program)} | grep -E ':$|0x({'|'.join(starts)})\\b'")))
        for row in rows.out.decode("utf-8", "replace").splitlines():
            if row.endswith(":"):
                path = row
            elif location := re.search(r"\s(\d+)\s+0x([0-9a-f]+)\b", row):
                first.setdefault((program, location[2]), f"{path}{location[1]}")

    def owner(_, name, start, program, source):
        place = _PLACE.match(first.get((program, start), source))
        return (os.path.normpath(place[1]), int(place[2]), name) if place else ("", 0, name)

    owners = [[owner(*frame) for frame in stack] for stack in stacks]
    named = sources({path for stack in owners for path, _, _ in stack})
    lines = {}
    for path, line, name in (found for stack in owners for found in stack if found[0] in named):
        lines[path, name] = min(filter(None, (line, lines.get((path, name)))), default=0)  # a compiler gives its own code line 0
    # Keep overloads distinct when locating them. Shorten only symbols that would lose their name in the table.
    sites = {}
    for key, line in lines.items():
        path, name = key
        if len(name) > 60:
            while (plain := _ARGUMENTS.sub("", name)) != name:
                name = plain
            name = name.rpartition(" ")[2].rpartition("/")[2] or key[1]
        sites[key] = path, line, name
    costs = _Costs(Counter(), Counter(), 0, runtime="native")
    for stack, frames in zip(owners, stacks):
        seen, callee = {}, None
        for (path, _, name), frame in zip(stack, frames):
            if path in named:
                seen[sites[path, name]] = None
            elif not seen:
                callee = path or frame[3], name
        if seen:
            owner = next(iter(seen))
            costs.own[owner] += _SAMPLE_SECONDS
            if callee is not None:
                costs.outside[owner][callee] += _SAMPLE_SECONDS
            for owner in seen:
                costs.total[owner] += _SAMPLE_SECONDS
    costs.duration = costs.own.total() or len(stacks) * _SAMPLE_SECONDS
    return costs


def _align_varying(before: bytes, repeated: bytes, after: bytes) -> bytes | None:
    original, again = before.splitlines(keepends=True), repeated.splitlines(keepends=True)
    if len(original) != len(again):
        return None
    changed = after.splitlines(keepends=True)
    start = 0
    for line, other in zip(original, again):
        if line == other:
            continue
        left, right = re.split(rb"(\w+)", line), re.split(rb"(\w+)", other)
        if left[::2] != right[::2]:
            return None
        pattern = re.compile(b"".join(re.escape(a) if a == b else rb"\w+" for a, b in zip(left, right)))
        for index in range(start, len(changed)):
            if pattern.fullmatch(changed[index]):
                changed[index] = line
                start = index + 1
                break
    return b"".join(changed)


def _difference(versions: Sequence[_Version], pair: Sequence[Run]) -> tuple[bytes, bytes] | None:
    """Compare the private commit ids at equal widths, without consuming adjacent result bytes."""
    before, after = pair[0].out, pair[1].out
    if before == after:
        return None
    old, new = versions[0].commit, versions[1].commit
    if new[:4] in after and old[:4] in before:
        def stamp(match):
            token = match[0]
            return old[:len(token)] if new.startswith(token) else token

        # Git abbreviations start at four digits. A full id has a known end even in packed output.
        after = re.sub(new + b"|(?<![0-9a-f])" + new[:4] + b"[0-9a-f]*", stamp, after)
        if before == after:
            return None
    return before, after


def _settle(versions, phase, lanes) -> _Phase:
    """Run both versions side by side, in every lane at once, until the 99% interval of the median cost ratio clears the
    margin or sits inside it."""
    # Exact two-sided sign intervals, allowing for repeated looks. For independent pairs
    # sum(2 * sum(comb(n,i) for i in range(cut+1)) / 2**n) over these looks is 0.0098.
    cuts = {8: 0, 16: 1, 20: 2, 24: 3, 28: 4, 32: 6, 36: 6, 40: 7}
    pairs, changed, end, verdict = [], 0, time.monotonic() + SETTLE_SECONDS, "not settled"
    with ThreadPoolExecutor(sum(map(len, lanes))) as pool:
        # Pairs count only once a look is reached, so the time limit may stop at a look but not just short of one.
        while verdict == "not settled" and len(pairs) < 40 and time.monotonic() < end + (len(pairs) not in cuts) * SETTLE_SECONDS:
            for jobs in [[pool.submit(sample) for sample in lane] for lane in lanes]:
                rows = [job.result() for job in jobs]
                for name, row in zip(("before", "after"), rows):
                    if not row.usable:
                        return _Phase(f"{phase}: {name} exit {row.rc}: {row.tail[-500:]}", failed=name == "after")
                changed += len(rows) > 1 and _difference(versions, rows) is not None
                pairs.append([replace(row, out=b"", err=b"") for row in rows])
            if len(versions) == 1:
                break
            if (cut := cuts.get(len(pairs))) is not None:
                ranked = sorted(math.log(after.cpu / before.cpu) for before, after in pairs)
                low, high = ranked[cut], ranked[-1 - cut]
                verdict = ("more CPU" if low > MARGIN else "less CPU" if high < -MARGIN
                           else "same CPU" if low > -MARGIN and high < MARGIN else verdict)
    elapsed_worse = (len(versions) == 2 and len(pairs) in cuts
                     and sum(not (after.seconds > before.seconds and
                                  (not before.seconds or math.log(after.seconds / before.seconds) > MARGIN))
                             for before, after in pairs) <= cuts[len(pairs)])
    cost, elapsed, wrote = ([median(getattr(row, name) for row in side) for side in zip(*pairs)] for name in ("cpu", "seconds", "wrote"))
    ratio = median(rows[-1].cpu / rows[0].cpu for rows in pairs)
    return _Phase(f"{phase}: {_shown(cost, 1000, 1)} ms CPU" + (f", {ratio:.2f}x, {verdict} ({len(pairs)} pairs)" if len(versions) > 1 else "")
                  + f", {_shown(elapsed, 1000)} ms elapsed" + (f", writes {_shown(wrote, 1e-3)} KB" if max(wrote) >= 1000 else "")
                  + (f", prints a different result in {changed}" if changed else ""),
                  cost[-1] * 1000, tuple(wrote), elapsed_worse, verdict=verdict)


def _shown(values: Sequence[float], scale: float, digits: int = 0) -> str:
    return " -> ".join(f"{value * scale:,.{digits}f}" for value in values)
