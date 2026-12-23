"""Run one operation on versions of a checkout and report what it prints, what it costs and what it leaves behind.

A version is the project's own checkout with a layer of changed files over it, so ignored files, dependencies and
absolute paths are the real ones. Every run is a fresh process without network whose writes stay in private copies of
the checkout, its Git folder, /tmp and every cache folder the environment names; every other file is read-only. Compared
versions differ only in their source: each is one clean commit on the same history, and none inherits a cache that a check
has warmed. CPU time is compared in side-by-side pairs until a 99% interval settles it. Nothing here depends on a language.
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
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from functools import partial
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
_WORD = r'"(?:[^"\\]|\\.)*"(?:\.\.\.)?'
_STARTED = re.compile(rf"execve\({_WORD}, \[((?:{_WORD}(?:, )?)*)\], \[((?:{_WORD}(?:, )?)*)\]")
# A shell's own, and those the engine sets. Without the bytecode cache, a measured command would compile everything in every run.
_NOT_PASSED_ON = frozenset({"_", "PWD", "OLDPWD", "SHLVL", "TMPDIR", "PYTHONPYCACHEPREFIX", "PYTHONDONTWRITEBYTECODE"})
_COMMIT = ("sh -c 'git add -A && git -c user.name=x -c user.email=x -c commit.gpgsign=false -c core.hooksPath=/dev/null "
           "-c maintenance.auto=false commit {} --allow-empty -qm version && git rev-parse HEAD'")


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
    """The operation gave no usable evidence."""


@dataclass(frozen=True, slots=True)
class Operation:
    """A command that performs the changed operation at the size in the environment variable N."""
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
    seconds: float
    commands: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()  # the smallest tracked files it read
    environment: Mapping[str, str] = field(default_factory=dict)  # what it changed for the commands it started

    @property
    def usable(self) -> bool:
        return self.rc == 0 and bool(self.out.strip())

    @property
    def tail(self) -> str:
        return b"\n".join(filter(None, (self.out[-2000:], self.err[-2000:]))).decode("utf-8", "replace").strip()


@dataclass(frozen=True, slots=True)
class Report:
    text: str
    ratio: float = 1.0  # the last version's settled cost over the first's, multiplied across phases
    sites: tuple[tuple[str, int], ...] = ()
    measured: bool = True
    slower: tuple[_Phase, ...] = ()


@dataclass(frozen=True, slots=True)
class _Phase:
    text: str  # its name, a colon and what it cost
    ratio: float = 1.0
    cost: float = 0.0  # of the last version


@dataclass(frozen=True, slots=True)
class _Version:
    layers: tuple[Path, ...]
    tmp: Path
    bytecode: Path
    git: tuple[Path, ...] = ()
    commit: bytes = b""


class Lab:
    """Private runs of a clean checkout's trees. `objects` is a repository that holds the trees."""

    def __init__(self, project: Path, objects: Path):
        self.project, self.objects = Path(project), Path(objects)
        self.identity = RepoIdentity(CanonicalRoot(str(self.project)), "")
        self.base, self.versions, self.tracked = Path(tempfile.mkdtemp(prefix="workflow-lab-")), {}, {}
        self.preparing, self.warm, self.costs, self.empty = {}, {}, {}, self._folder()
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
        for name in changed.keys() - set(kept):
            target = layer / os.fsdecode(name)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.mknod(target, stat.S_IFCHR, 0)
        return _Version((layer,), empty, bytecode)

    def _built(self, version: _Version, operation: Operation) -> _Version:
        """The version with the operation's files, as one clean commit on the original's history, and its build."""
        driver = self._folder()
        for name, source in operation.files.items():
            if os.path.lexists(self.project / name) or os.path.lexists(version.layers[0] / name):
                raise Unmeasured(f"{name} already exists")
            (driver / name).parent.mkdir(parents=True, exist_ok=True)
            (driver / name).write_text(source, encoding="utf-8")
        version = replace(version, layers=(*version.layers, driver), bytecode=self._folder())
        version = self._commit(version)
        if not operation.build:
            return version
        state = self._folder()
        built = self._run(operation.build, version, state, given=operation.environment)
        if built.rc:
            raise Unmeasured(f"build exited {built.rc}: {built.tail[-1500:]}")
        version = replace(version, layers=(*version.layers, state / "root"), tmp=state / "tmp",
                          git=(*version.git, *(state / "git" for _ in self.git_dir)))
        # A build may change a driver mode or write a binary into the checkout.
        # Empty cache directories have no Git entry.
        if (any(not stat.S_ISDIR(path.lstat().st_mode) for path in (state / "root").rglob("*"))
                or self.git_dir and any((state / "git").iterdir())):
            version = self._commit(version, amend=True)
        return version

    def _commit(self, version: _Version, *, amend=False) -> _Version:
        state = self._folder()
        committed = self._run(_COMMIT.format("--amend" if amend else ""), version, state, warm=False)
        if committed.rc:
            raise Unmeasured(f"the version could not be committed: {committed.tail[-1500:]}")
        return replace(version, layers=(*version.layers, state / "root"), commit=committed.out.split()[-1],
                       git=(*version.git, *(state / "git" for _ in self.git_dir)))

    def _run(self, command: str, version: _Version, state: Path, *, trace=False,
             env: Mapping[str, str] | None = None, profile=False, saved: Path | None = None, given: Mapping[str, str] = {},
             warm=True) -> Run:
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
        if profile:
            environment["NODE_OPTIONS"] = f"{environment.get('NODE_OPTIONS', '')} --cpu-prof --cpu-prof-dir=/tmp/.profile".strip()
            environment["PYTHONPATH"] = f"/tmp/.profile{os.pathsep}{environment['PYTHONPATH']}"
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
        started = time.monotonic()
        with tempfile.TemporaryFile() as control:
            out, err, rc, timed_out = run(
                ["bwrap", "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", "--bind", "/proc", "/proc", *binds,
                 "--chdir", root, "--",
                 "python3", "-I", "-S", "-c", _CPU_SUPERVISOR, str(control.fileno()), str(_memory_available() // 4), "", *words],
                self.identity, RUN_SECONDS, env=environment, split=True, pass_fds=(control.fileno(),))
            control.seek(0)
            cpu = usage_fields(control.read().splitlines())["cpuSeconds"]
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
                            # What the check itself made in its /tmp ends with it.
                            if (name.isidentifier() and environment.get(name) != value
                                    and not (value.startswith("/tmp/") and os.path.lexists(state / value[1:]))):
                                changed.setdefault(name, value)
                    elif opened := re.search(rf"O_RDONLY.* = \d+<{re.escape(root)}/([^>]+)>$", line):
                        read[opened[1]] = None
            log.unlink()
            if not env:
                changed = {name: value for name, value in {**direct, **cache_args, **changed}.items()
                           if name not in _NOT_PASSED_ON}
                for path, (_, name, _) in zip(caches, mounts):
                    if any((state / name).iterdir()):
                        kept = self._folder() / "warm"
                        target = kept / local[path] if path in local else kept
                        if target != kept:
                            target.parent.mkdir(parents=True)
                        (state / name).rename(target)
                        self.warm.setdefault(path, (kept,))
        cpu = max(cpu or 0, 1e-4)  # the clock can miss a short run
        return Run(124 if timed_out else rc, out, err, cpu, time.monotonic() - started, tuple(commands), tuple(read), environment=changed)

    def _tracked(self, read: Sequence[str]) -> list[tuple[int, str]]:
        """The tracked files among those a run read, smallest first."""
        if new := [name for name in read if name not in self.tracked and "\n" not in name]:
            kinds = self._git("cat-file", "--batch-check=%(objecttype)", input=os.fsencode("".join(f"HEAD:{name}\n" for name in new)))
            self.tracked.update(zip(new, (kind == b"blob" for kind in kinds.splitlines())))
        return sorted((path.stat().st_size, name) for name in read if self.tracked.get(name) and (path := self.project / name).is_file())

    def check(self, tree: str, command: str, *, trace=False) -> Run:
        """The repository's own check on a tree."""
        state = self._folder()
        try:
            run = self._run(command, self._version(tree), state, trace=trace)
            budget, shown = 4000, []
            for size, name in self._tracked(run.read):
                if (budget := budget - size) >= 0 and size:
                    shown.append(f"--- {name} ---\n{(self.project / name).read_text(encoding='utf-8', errors='replace').rstrip()}")
            return replace(run, sources=tuple(shown))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            return Run(127, b"", str(exc).encode(), 0.0, 0.0)
        finally:
            remove_execution_tree(state)

    def measure(self, operation: Operation, trees: Sequence[str]) -> Report:
        """Describe the operation on one tree, or compare it on two."""
        versions = [self._version(tree, operation) for tree in trees]
        names = ("original",) if len(trees) == 1 else ("before", "after")
        lanes = 1 if len(trees) == 1 else 4 if (cores := len(os.sched_getaffinity(0))) >= 24 else 2 if cores >= 12 else 1

        def launch(version, state, size, **options):
            return self._run(operation.run, version, state, env={"N": str(size)}, given=operation.environment, **options)

        def fresh(version, size):
            state = folder()
            try:
                return launch(version, state, size)
            finally:
                remove_execution_tree(state)

        with self._area() as folder, ThreadPoolExecutor(8) as pool:
            def grow(size, *, trace=False):
                folders = [folder() for _ in versions]
                return list(pool.map(partial(launch, trace=trace), versions, folders, (size,) * len(versions))), folders

            size, empty = 1, not any(versions[-1].bytecode.iterdir())
            initial, states = grow(size)
            compiled = empty and any(versions[-1].bytecode.iterdir())  # a first run that also filled its cache is no fresh run
            rows = {size: initial}
            failed = [f"{name}: exit {row.rc}: {row.tail[-1200:] or 'no output'}" for name, row in zip(names, initial) if not row.usable]
            if len(failed) == len(trees):
                raise Unmeasured("\n".join(failed))
            start = max(row.cpu for row in initial)
            if max(row.seconds for row in initial) > SLOW_SECONDS:
                raise Unmeasured("\n".join(["too slow to compare by repeated runs, one run each: " + " -> ".join(
                    f"{row.cpu:.1f}" for row in initial) + " s CPU", *failed]))
            scales = not failed and operation.files
            while scales and size < 1 << 22:
                # Grow until the work outweighs start-up, but never to runs of over a second: a verdict needs at least 16.
                work, last = (max(row.cpu for row in rows[at]) - start for at in (size, max(1, size // 4)))
                share = min(row.cpu / first.cpu for row, first in zip(rows[size], initial))
                rise = min(16, max(4, work / last)) if last > .005 else 16
                if start + work >= .03 and share >= 3 or start + max(work, .005) * rise > 1:
                    break
                grown, folders = grow(size * 4)
                usable = all(row.usable and row.seconds <= SLOW_SECONDS and row.cpu <= 1 for row in grown)
                for state in states if usable else folders:
                    remove_execution_tree(state)
                if not usable:
                    break
                size, states = size * 4, folders
                rows[size] = grown

            lines, stateful = [f"RUN: {operation.run}" + (f" (N={size})" if size > 1 else ""), *failed], False
            for index, (name, row, state) in enumerate(zip(names, rows[size], states)):
                if row.usable:
                    left = [info.st_size for part in state.iterdir() if not part.name.endswith("-work")
                            for path in part.rglob("*") if stat.S_ISREG((info := path.lstat()).st_mode)]
                    stateful |= bool(left)
                    growth = f"{row.cpu / rows[size // 4][index].cpu:.1f}x the CPU for 4x the size, " if size > 1 else ""
                    lines.append(f"{name}: {growth}leaves {len(left)} files ({sum(left):,} bytes)")

            def traced():
                """The tracked files every version reads, spread over their sizes."""
                runs, seeds = grow(size, trace=True)
                if any(not row.usable for row in runs):
                    return seeds, None
                read = [name for _, name in self._tracked(sorted(set.intersection(*(set(row.read) for row in runs))))]
                return seeds, read[::max(1, len(read) // 8)]

            def saved(phase, seeds, folders, edits=()):
                """Each lane writes over the same immutable seed and takes its stride through the edit sequence."""
                def sample(version, seed, state, turns):
                    if turns:
                        self._append(version, state, next(turns), seed)
                    return launch(version, state, size, saved=seed)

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

            sample = fresh if len(versions) > 1 or compiled and size == 1 else lambda *_: rows[size][0]
            phases = [lambda: [_settle(versions, "fresh process", [[partial(sample, version, size) for version in versions]] * lanes)]]
            if stateful and not failed:
                reads = pool.submit(traced)
                phases += [repeated, edited]
            settled = [pool.submit(phase) for phase in ([] if failed else phases)]
            costs = {name: pool.submit(self._profiles, version, (operation.run, size), folder, partial(launch, version, size=size),
                                       lambda: (reads.result()[1] or [""])[0] if stateful and not failed else None)
                     for name, version, row in zip(names, versions, rows[size]) if row.usable}
            if len(trees) == 2 and not failed:
                lines.append(self._output(versions, rows, names, fresh))
            results = [phase for future in settled for phase in future.result()]
            for at, phase in enumerate(results[1:], 1):
                if phase.cost and results[0].cost:
                    results[at] = replace(phase, text=f"{phase.text}, {phase.cost / results[0].cost:.0%} of a fresh run")
            shown, sites = self._owners({name: cost.result() for name, cost in costs.items()})
        return Report("\n".join((*lines, *(phase.text for phase in results if phase.text), *shown)), math.prod(phase.ratio for phase in results),
                      sites, not failed, tuple(phase for phase in results if phase.ratio > 1))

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

    def _output(self, versions, rows, names, fresh) -> str:
        """The first size at which the two versions print different results, or the sizes at which they agree."""
        sizes = f" at N={', '.join(map(str, rows))}" if len(rows) > 1 else ""
        for size, pair in rows.items():
            if difference := _difference(versions, pair):
                before, after = difference
                repeat = fresh(versions[0], size)
                if not repeat.usable or repeat.out != before:
                    return "output: varies between runs of the same version" + sizes
                diff = difflib.unified_diff(
                    *(data.decode("utf-8", "backslashreplace").splitlines(keepends=True) for data in (before, after)),
                    *names, n=0)
                shown = "\n".join(line[:300].rstrip("\n") + ("" if line.endswith("\n") else " [no final newline]") for line in diff)
                return (f"compared{sizes}\n" if sizes else "") + f"output differs at N={size}:\n{shown[:1500]}"
        return "output: identical" + sizes

    def _profiles(self, version, command, folder, launch, edited) -> dict[str, tuple[Counter, Counter, float] | None]:
        """Own cost and cost with everything it calls, by function, in each phase, from the profilers a runtime can start
        through its environment. `edited` gives the file to change once the state is saved, or None when nothing is saved."""
        def profile(phase, state, saved=None):
            place = state / "tmp/.profile"
            place.mkdir(parents=True)
            (place / "sitecustomize.py").write_text(
                "import atexit,cProfile,os\np=cProfile.Profile()\n"
                "atexit.register(lambda: (p.disable(), p.dump_stats(f'/tmp/.profile/{os.getpid()}.pstats')))\np.enable()\n")
            usable = launch(state, profile=True, saved=saved).usable
            phases[phase] = _profiled(place, (f"{self.project}/", "/tmp/")) if usable else None
            shutil.rmtree(place)

        name = edited()
        # The original meets every candidate, and its costs do not change.
        key = version, command, name
        with self.preparing.setdefault(key, Lock()):
            if key not in self.costs:
                state, phases = folder(), {}
                profile("fresh", state)
                if name is not None:
                    # As in the timed runs, repeat and edit each start from the fresh state.
                    profile("repeated", folder(), saved=state)
                if name:
                    self._append(version, state, name)
                    profile("after an edit", state)
                    profile("repeated after it", state)
                self.costs[key] = phases
            return self.costs[key]

    def _owners(self, versions) -> tuple[list[str], tuple[tuple[str, int], ...]]:
        """The functions that spend the time, and those that decide to spend it again: their own time is small, but with
        what they call their cost disappears in one phase and returns in another."""
        shared = [phase for phase in next(iter(versions.values()), ()) if any(phases[phase] for phases in versions.values())]
        spent = {name: [phases[phase][2] if phases[phase] else 0 for phase in shared] for name, phases in versions.items()}
        # The first run in which a profiler sees any function: the original may have none, and neither may a fresh run.
        basis, whole = next(((f"{name} {phase}", cost) for name, costs in spent.items() for phase, cost in zip(shared, costs) if cost), ("", 0))
        if not whole:
            return [], ()
        # A version may move a function, so the same function is the one of that name, in order, in the same file.
        tables, lines, most = [], {}, Counter()
        for version, phases in versions.items():
            found, same = Counter(), {}
            for path, line, name in sorted({owner for costs in phases.values() if costs for owner in costs[1]}):
                same[path, line, name] = owner = path, name, found[path, name]
                found[path, name] += 1
                lines[owner] = line
            table = [[{same[owner]: cost for owner, cost in costs.items()} for costs in phases[phase][:2]]
                     if phases[phase] else ({}, None) for phase in shared]
            tables.append([total or None for _, total in table])
            for owner in same.values():
                shares = [total.get(owner, 0) / whole for _, total in table if total is not None]
                returns = max(shares) if min(shares) < max(shares) / 10 else 0
                most[owner] = max(most[owner], returns, *(own.get(owner, 0) / (cost or whole) for (own, _), cost in zip(table, spent[version])))
        top = [owner for owner, share in most.most_common(16) if share > .02]
        if not top:
            return [], ()
        shown = ["  ".join(" -> ".join("   -" if total is None else f"{total.get(owner, 0) / whole:4.0%}" for total in pair)
                           for pair in zip(*tables))
                 + f"  {owner[0].removeprefix(f'{self.project}/')}:{lines[owner]} {owner[1][:60]}" for owner in top]
        kept = set(same.values())  # a function the last version deleted has no line in it
        return ([f"cost by function with everything it calls, {' -> '.join(versions)}, as a share of the run '{basis}' "
                 f"({', '.join(shared)}):", *shown],
                tuple((owner[0].removeprefix(f"{self.project}/"), lines[owner]) for owner in top if owner in kept))


def _unescaped(text: str) -> str:
    """A string as strace prints it: ASCII, with the escapes of C."""
    return os.fsdecode(text.encode().decode("unicode_escape").encode("latin-1")) if "\\" in text else text


def _profiled(folder: Path, places: tuple[str, ...]) -> tuple[Counter, Counter, float]:
    """Cost by function in `places`: its own, with anything it calls elsewhere, and the total with everything it calls. A
    truncated profile is skipped."""
    own, total, duration = Counter(), Counter(), 0.0

    def named(path):
        return path.startswith(places) and not path.startswith("/tmp/.profile/")

    for path in folder.iterdir():
        if path.suffix == ".pstats":
            try:
                stats = pstats.Stats(str(path))
            except (EOFError, TypeError, ValueError):
                continue
            # Attributed costs overlap when a library calls back into the project.
            # Only the profiler's own clock counts that interval once.
            duration += stats.total_tt
            for owner, (_, _, spent, everything, callers) in stats.stats.items():
                if named(owner[0]):
                    own[owner] += spent
                    total[owner] += everything
                else:
                    for caller, (_, _, _, spent) in callers.items():
                        if named(caller[0]):
                            own[caller] += spent
        elif path.suffix == ".cpuprofile":
            profile = json.loads(path.read_text())
            nodes = {node["id"]: node["callFrame"] for node in profile["nodes"]}
            parents = {child: node["id"] for node in profile["nodes"] for child in node.get("children", ())}
            # V8 intervals are microseconds; pstats reports seconds. Hits alone have no shared unit.
            elapsed = Counter()
            for sample, delta in zip(profile["samples"], profile["timeDeltas"]):
                elapsed[sample] += delta / 1_000_000
            for at, seconds in elapsed.items():
                stack = {}
                while at is not None:
                    if named(file := nodes[at]["url"].removeprefix("file://")):
                        stack[file, nodes[at]["lineNumber"] + 1, nodes[at]["functionName"]] = None
                    at = parents.get(at)
                for owner in stack:
                    total[owner] += seconds
                if stack:
                    duration += seconds
                    own[next(iter(stack))] += seconds
    return own, total, duration if total else 0.0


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
                        return _Phase(f"{phase}: {name} exit {row.rc}: {row.tail[-500:]}")
                if len(rows) == 1:
                    return _Phase(f"{phase}: {rows[0].cpu * 1000:.1f} ms CPU", 1.0, rows[0].cpu * 1000)
                pairs.append([row.cpu for row in rows])
                changed += _difference(versions, rows) is not None
            if (cut := cuts.get(len(pairs))) is not None:
                ranked = sorted(math.log(after / before) for before, after in pairs)
                low, high = ranked[cut], ranked[-1 - cut]
                verdict = ("slower" if low > MARGIN else "faster" if high < -MARGIN
                           else "same" if low > -MARGIN and high < MARGIN else verdict)
    ratio = median(after / before for before, after in pairs)
    before, after = (median(costs) * 1000 for costs in zip(*pairs))
    return _Phase(f"{phase}: {before:.1f} -> {after:.1f} ms CPU, {ratio:.2f}x, {verdict} ({len(pairs)} pairs)"
                  + (f", prints a different result in {changed}" if changed else ""),
                  ratio if verdict in ("slower", "faster") else 1.0, after)
