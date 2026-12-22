"""Run one operation on versions of a checkout and report what it prints, what it costs and what it leaves behind.

A version is the project's own checkout with a layer of changed files over it, so ignored files, dependencies and
absolute paths are the real ones. Every run is a fresh process without network whose writes stay in private copies of
the checkout, /tmp and the cache folders; everything else is read-only. CPU time is compared in side-by-side pairs until
a 99% interval settles it. Nothing here depends on a language.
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
from collections.abc import Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from itertools import cycle
from pathlib import Path
from statistics import median

from .case_runner import _CPU_SUPERVISOR, _memory_available, remove_execution_tree, usage_fields
from .command_runner import probe_command, run
from .repo_identity import CanonicalRoot, RepoIdentity

CHECK_SECONDS, RUN_SECONDS, SETTLE_SECONDS = 30, 10, 8
MARGIN = math.log(1.05)  # a smaller difference is not reported as better or worse
_SHELLS = frozenset({"env", "sh", "bash", "dash"})


class Unmeasured(RuntimeError):
    """The operation gave no usable evidence."""


@dataclass(frozen=True, slots=True)
class Operation:
    """A command that performs the changed operation at the size in the environment variable N."""
    run: str
    build: str = ""
    files: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Run:
    rc: int
    out: bytes
    err: bytes
    cpu: float
    commands: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()  # the smallest tracked files it read

    @property
    def usable(self) -> bool:
        return self.rc == 0 and bool(self.out.strip()) and self.cpu > 0

    @property
    def tail(self) -> str:
        return b"\n".join(filter(None, (self.out[-2000:], self.err[-2000:]))).decode("utf-8", "replace").strip()


@dataclass(frozen=True, slots=True)
class Report:
    text: str
    ratio: float = 1.0  # the last version's settled cost over the first's, multiplied across phases
    sites: tuple[tuple[str, int], ...] = ()
    measured: bool = True


@dataclass(frozen=True, slots=True)
class _Version:
    layers: tuple[Path, ...]
    tmp: Path
    bytecode: Path


class Lab:
    """Private runs of a clean checkout's trees. `objects` is a repository that holds the trees."""

    def __init__(self, project: Path, objects: Path):
        self.project, self.objects = Path(project), Path(objects)
        self.identity = RepoIdentity(CanonicalRoot(str(self.project)), "")
        self.base, self.versions, self.tracked = Path(tempfile.mkdtemp(prefix="workflow-lab-")), {}, {}
        with open("/proc/self/mountinfo", encoding="utf-8") as mounts:
            self.mounts = [line.split()[4] for line in mounts]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        remove_execution_tree(self.base)

    def _git(self, *args, **kwargs) -> bytes:
        return subprocess.run(["git", "-C", str(self.objects), *args], check=True, capture_output=True, **kwargs).stdout

    def _folder(self) -> Path:
        return Path(tempfile.mkdtemp(dir=self.base))

    def _version(self, tree: str, operation: Operation | None = None) -> _Version:
        """The tree's changed files and whiteouts for its deleted ones; for an operation, also its files and build."""
        key = tree, operation and (operation.build, *operation.files.items())
        if key in self.versions:
            return self.versions[key]
        if operation:
            version = self._built(self._version(tree), operation)
        else:
            folder = self._folder()
            layer, empty, bytecode = (folder / name for name in ("layer", "empty", "bytecode"))
            for path in (layer, empty, bytecode):
                path.mkdir()
            fields = self._git("diff", "--name-status", "--no-renames", "-z", "HEAD", tree).split(b"\0")
            changed = dict(zip(fields[1::2], fields[::2]))
            if kept := [name for name, status in changed.items() if status != b"D"]:
                env = {**os.environ, "GIT_INDEX_FILE": str(folder / "index")}
                self._git("read-tree", tree, env=env)
                self._git("checkout-index", "-z", "--stdin", f"--prefix={layer}/", env=env, input=b"\0".join(kept))
            for name in changed.keys() - set(kept):
                target = layer / os.fsdecode(name)
                target.parent.mkdir(parents=True, exist_ok=True)
                os.mknod(target, stat.S_IFCHR, 0)
            version = _Version((layer,), empty, bytecode)
        self.versions[key] = version
        return version

    def _built(self, version: _Version, operation: Operation) -> _Version:
        driver = self._folder()
        for name, source in operation.files.items():
            if os.path.lexists(self.project / name) or os.path.lexists(version.layers[0] / name):
                raise Unmeasured(f"{name} already exists")
            (driver / name).parent.mkdir(parents=True, exist_ok=True)
            (driver / name).write_text(source, encoding="utf-8")
        version = replace(version, layers=(*version.layers, driver))
        if not operation.build:
            return version
        state = self._folder()
        built = self._run(operation.build, version, state)
        if built.rc:
            raise Unmeasured(f"build exited {built.rc}: {built.tail[-1500:]}")
        return replace(version, layers=(*version.layers, state / "root"), tmp=state / "tmp")

    def _run(self, command: str, version: _Version, state: Path, timeout: float = CHECK_SECONDS, *, trace=False,
             env: Mapping[str, str] | None = None) -> Run:
        """Run a command: a check or a build over the user's caches, or with `env` an operation that starts without any."""
        words, environment = probe_command(self.identity, command)
        environment.setdefault("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
        caches = dict.fromkeys(os.path.realpath(value) for name, value in environment.items() if "CACHE" in name
                               and os.path.isdir(value) and not any(mount.startswith(value + "/") for mount in self.mounts))
        if env or os.path.realpath(environment["XDG_CACHE_HOME"]) not in caches:  # one that holds other mounts cannot be overlaid
            environment["XDG_CACHE_HOME"] = "/tmp/.cache"
        environment.update({"TMPDIR": "/tmp", "PYTHONPYCACHEPREFIX": "/tmp/.bytecode", **(env or {})})
        if trace and shutil.which("strace"):
            words = ["strace", "-f", "-qq", "-y", "-z", "-s", "400", "-e", "trace=execve,openat", "-o", "/tmp/.trace", *words]
        root = str(self.project)
        overlays = (("/tmp", "tmp", (version.tmp,)), *((path, f"cache{index}", (path,)) for index, path in enumerate(caches)),
                    (root, "root", (root, *version.layers)))
        binds = []
        for target, name, sources in overlays:
            for folder in (state / name, state / f"{name}-work"):
                folder.mkdir(exist_ok=True)
            binds += [word for source in sources for word in ("--overlay-src", str(source))]
            binds += ["--overlay", str(state / name), str(state / f"{name}-work"), target]
            if name == "tmp":
                binds += ["--bind", str(version.bytecode), "/tmp/.bytecode"]
        with tempfile.TemporaryFile() as control:
            out, err, rc, timed_out = run(
                ["bwrap", "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", *binds,
                 "--chdir", root, "--",
                 "python3", "-I", "-S", "-c", _CPU_SUPERVISOR, str(control.fileno()), str(_memory_available() // 4), "", *words],
                self.identity, timeout, env=environment, split=True, pass_fds=(control.fileno(),))
            control.seek(0)
            cpu = usage_fields(control.read().splitlines())["cpuSeconds"]
        commands, read = {}, {}
        if trace and (log := state / "tmp/.trace").is_file():
            for line in log.read_text(errors="replace").splitlines():
                if called := re.search(r'execve\("([^"]+)", \[(.*)\], ', line):
                    if len(commands) < 10 and os.path.basename(called[1]) not in _SHELLS:
                        arguments = re.findall(r'"((?:[^"\\]|\\.)*)"', called[2])
                        commands[shlex.join(re.sub(r"\\(.)", r"\1", word) for word in arguments)[:300]] = None
                elif opened := re.search(rf"O_RDONLY.* = \d+<{re.escape(root)}/([^>]+)>$", line):
                    read[opened[1]] = None
            log.unlink()
        return Run(124 if timed_out else rc, out, err, cpu or 0.0, tuple(commands), tuple(read))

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
            return Run(127, b"", str(exc).encode(), 0.0)
        finally:
            remove_execution_tree(state)

    def measure(self, operation: Operation, trees: Sequence[str]) -> Report:
        """Describe the operation on one tree, or compare it on two."""
        versions = [self._version(tree, operation) for tree in trees]
        names = ("original",) if len(trees) == 1 else ("before", "after")

        def fresh(version, size, state=None):
            ephemeral = state is None
            state = state or self._folder()
            try:
                return self._run(operation.run, version, state, RUN_SECONDS, env={"N": str(size)})
            finally:
                if ephemeral:
                    remove_execution_tree(state)

        def saved(version, size, state=None):
            """Runs that keep one saved state, each after appending a line to `edit`."""
            state = state or self._folder()

            def run(edit="", trace=False):
                if edit:
                    target = state / "root" / edit
                    if target.resolve() != target or target.exists() and not target.is_file():
                        raise Unmeasured(f"{edit} is no longer a regular file")
                    if not target.exists():
                        source = next(path for folder in (*reversed(version.layers), self.project)
                                      if (path := folder / edit).is_file())
                        target.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copy(source, target)
                    with target.open("ab") as stream:
                        stream.write(b"\n")
                return self._run(operation.run, version, state, RUN_SECONDS, trace=trace, env={"N": str(size)})
            return run

        with ThreadPoolExecutor(8) as pool:
            def grow(size):
                states = [self._folder() for _ in versions]
                return list(pool.map(fresh, versions, (size,) * len(versions), states)), states

            # Grow N until the operation, and not process start-up, is most of the cost.
            initial, seeds = grow(1)
            rows = {1: initial}
            failed = [f"{name}: exit {row.rc}: {row.tail[-1200:] or 'no output'}"
                      for name, row in zip(names, initial) if not row.usable]
            if len(failed) == len(trees):
                raise Unmeasured("\n".join(failed))
            size = previous = 1
            if not failed:
                while size < 1 << 22:
                    most, last = (max(row.cpu for row in rows[at]) for at in (size, previous))
                    share = min(row.cpu / first.cpu for row, first in zip(rows[size], initial))
                    # Stop at a clear cost, or before a size too slow for the pairs a verdict needs.
                    if most >= .03 and share >= 3 or most * max(4, most / last) > SETTLE_SECONDS / 16:
                        break
                    # Existing commands may ignore N or print the same aggregate at small
                    # sizes. Widen the spacing after two unchanged steps, not the range.
                    flat = not operation.files and len(rows) >= 3 and all(
                        a.out == b.out for sample in rows.values() for a, b in zip(initial, sample))
                    next_size = min(1 << 22, size ** 3 if flat else size * 4)
                    grown, states = grow(next_size)
                    if not all(row.usable for row in grown):
                        for state in states:
                            remove_execution_tree(state)
                        break
                    for state in seeds:
                        remove_execution_tree(state)
                    seeds = states
                    previous, size = size, next_size
                    rows[size] = grown

            lines = [f"RUN: {operation.run}" + (f" (N={size})" if size > 1 else ""), *failed]
            has_state = False
            for index, (name, row, state) in enumerate(zip(names, rows[size], seeds)):
                if row.usable:
                    count = stored = 0
                    for part in state.iterdir():
                        if part.name.endswith("-work"):
                            continue
                        for path in part.rglob("*"):
                            info = path.lstat()
                            if stat.S_ISREG(info.st_mode):
                                count += 1
                                stored += info.st_size
                    has_state |= bool(count)
                    growth = f"{row.cpu / rows[previous][index].cpu:.1f}x the CPU for {size // previous}x the size, " if size > 1 else ""
                    lines.append(f"{name}: {growth}leaves {count} files ({stored:,} bytes)")

            def repeated():
                return _settle("repeated on its saved state", *(saved(v, size, state) for v, state in zip(versions, seeds)))

            def edited():
                """The saved state after edits to the files the operation reads, spread over their sizes."""
                runs = [saved(version, size) for version in versions]
                traces = [run(trace=True) for run in runs]
                if any(not row.usable for row in traces):
                    return "after one more line: no usable traced run", 1.0
                common = set.intersection(*(set(row.read) for row in traces))
                read = [name for _, name in self._tracked(sorted(common))]
                edits = read[::max(1, len(read) // 8)]
                if not edits:
                    return "", 1.0
                return _settle(f"after one more line in 1 of {len(edits)} files it reads",
                               *(lambda run=run, turns=cycle(edits): run(next(turns)) for run in runs))

            phases = []
            if len(versions) == 1:
                lines.append(f"fresh process: {rows[size][0].cpu * 1000:.1f} ms CPU")
            else:
                phases.append(lambda: _settle("fresh process", *(lambda version=version: fresh(version, size) for version in versions)))
            if has_state:
                phases += [repeated, edited]
            settled = [pool.submit(run) for run in ([] if failed else phases)]
            owners = pool.submit(self._owners, operation, versions[-1], size) if rows[size][-1].usable else None
            if len(trees) == 2 and not failed:
                lines.append(self._output(versions[0], rows, names, fresh))
            ratio = 1.0
            for line, part in (future.result() for future in settled):
                lines += [line] if line else []
                ratio *= part
            shown, sites = owners.result() if owners else ([], ())
        return Report("\n".join((*lines, *shown)), ratio, sites, not failed)

    def _output(self, version, rows, names, fresh) -> str:
        """The first size at which the two versions print different results."""
        for size, pair in rows.items():
            before, after = (row.out for row in pair)
            if before != after:
                repeat = fresh(version, size)
                if not repeat.usable or repeat.out != before:
                    return "output: varies between runs of the same version"
                shown = "\n".join(line[:300] for line in difflib.unified_diff(
                    *(data.decode("utf-8", "backslashreplace").splitlines(keepends=True) for data in (before, after)),
                    *names, lineterm="", n=0))
                return f"output differs at N={size}:\n{shown[:1500]}"
        return "output: identical at every size"

    def _owners(self, operation, version, size):
        """Cost by the repository function that owns it, from the profilers a runtime can start through its environment.
        A process that was killed leaves a truncated profile, which is skipped."""
        state = self._folder()
        folder = state / "tmp/.profile"
        folder.mkdir(parents=True)
        (folder / "sitecustomize.py").write_text(
            "import atexit,cProfile,os\np=cProfile.Profile()\n"
            "atexit.register(lambda: (p.disable(), p.dump_stats(f'/tmp/.profile/{os.getpid()}.pstats')))\np.enable()\n")
        path = probe_command(self.identity, operation.run)[1]["PYTHONPATH"]
        profiled = self._run(operation.run, version, state, RUN_SECONDS, env={
            "N": str(size), "NODE_OPTIONS": f"{os.environ.get('NODE_OPTIONS', '')} --cpu-prof --cpu-prof-dir=/tmp/.profile".strip(),
            "PYTHONPATH": f"/tmp/.profile{os.pathsep}{path}"})
        cost, places = Counter(), (f"{self.project}/", "/tmp/")
        for path in folder.iterdir() if profiled.usable else ():
            if path.suffix == ".pstats":
                try:
                    stats = pstats.Stats(str(path)).stats
                except (EOFError, TypeError, ValueError):
                    continue
                for owner, (_, _, own, _, callers) in stats.items():
                    if owner[0].startswith(places):
                        cost[owner] += own
                    else:
                        for caller, (_, _, _, total) in callers.items():
                            if caller[0].startswith(places):
                                cost[caller] += total
            elif path.suffix == ".cpuprofile":
                nodes = {node["id"]: node for node in json.loads(path.read_text())["nodes"]}
                parents = {child: node["id"] for node in nodes.values() for child in node.get("children", ())}
                for at, node in nodes.items():
                    while at is not None and not nodes[at]["callFrame"]["url"].removeprefix("file://").startswith(places):
                        at = parents.get(at)
                    if at is not None:
                        frame = nodes[at]["callFrame"]
                        cost[frame["url"].removeprefix("file://"), frame["lineNumber"] + 1, frame["functionName"]] += node["hitCount"]
        total = sum(cost.values())
        top = [((path.removeprefix(places[0]), line, name), value / total) for (path, line, name), value in cost.most_common(12)
               if value > total / 25]
        shown = [f"  {share:4.0%} {path}:{line} {name[:60]}" for (path, line, name), share in top]
        return (["cost by function:", *shown] if shown else []), tuple((path, line) for (path, line, _), _ in top)


def _settle(phase, *samples) -> tuple[str, float]:
    """Run both versions side by side until the 99% interval of the median cost ratio clears the margin or sits inside it."""
    # Exact two-sided sign intervals, allowing for repeated looks. For independent pairs
    # sum(2 * sum(comb(n,i) for i in range(cut+1)) / 2**n) over these looks is 0.009952.
    cuts = {8: 0, 16: 1, 20: 2, 24: 3, 28: 4, 31: 5, 34: 6, 37: 7, 40: 8}
    pairs, changed, end, verdict = [], 0, time.monotonic() + SETTLE_SECONDS, "not settled"
    with ThreadPoolExecutor(2) as pool:
        while verdict == "not settled" and len(pairs) < 40 and time.monotonic() < end + (len(pairs) < 8) * SETTLE_SECONDS:
            rows = list(pool.map(lambda sample: sample(), samples))
            for name, row in zip(("before", "after"), rows):
                if not row.usable:
                    return f"{phase}: {name} exit {row.rc}: {row.tail[-500:]}", 1.0
            pairs.append([row.cpu for row in rows])
            changed += rows[0].out != rows[-1].out
            if len(rows) == 1:
                return f"{phase}: {rows[0].cpu * 1000:.1f} ms CPU", 1.0
            if (cut := cuts.get(len(pairs))) is not None:
                ranked = sorted(math.log(after / before) for before, after in pairs)
                low, high = ranked[cut], ranked[-1 - cut]
                verdict = ("slower" if low > MARGIN else "faster" if high < -MARGIN
                           else "same" if low > -MARGIN and high < MARGIN else verdict)
    ratio = median(after / before for before, after in pairs)
    before, after = (median(costs) * 1000 for costs in zip(*pairs))
    return (f"{phase}: {before:.1f} -> {after:.1f} ms CPU, {ratio:.2f}x, {verdict} ({len(pairs)} pairs)"
            + (f", prints a different result in {changed}" if changed else ""),
            ratio if verdict in ("slower", "faster") else 1.0)
