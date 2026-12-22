"""Run one operation on versions of a checkout and report what it prints, what it costs and what it leaves behind.

A version is the project's own checkout with a layer of changed files over it, so ignored files, dependencies and
absolute paths are the real ones. Every run is a fresh process without network whose writes stay in private copies of
the checkout, its Git folder, /tmp and the cache folders; everything else is read-only. Compared versions differ only in
their source: each is one clean commit on the same history, and none inherits a cache that a check has warmed. CPU time is compared in
side-by-side pairs until a 99% interval settles it. Nothing here depends on a language.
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
from functools import partial
from itertools import cycle, islice
from pathlib import Path
from statistics import median
from threading import Lock

from .case_runner import _CPU_SUPERVISOR, _memory_available, remove_execution_tree, usage_fields
from .command_runner import probe_command, run
from .repo_identity import CanonicalRoot, RepoIdentity

RUN_SECONDS, SETTLE_SECONDS, SLOW_SECONDS = 30, 8, 2
MARGIN = math.log(1.05)  # a smaller difference is not reported as better or worse
_SHELLS = frozenset({"env", "sh", "bash", "dash"})
_COMMIT = ("sh -c 'git add -A && git -c user.name=x -c user.email=x -c commit.gpgsign=false -c core.hooksPath=/dev/null "
           "-c maintenance.auto=false commit {} --allow-empty -qm version && git rev-parse HEAD'")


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
    seconds: float
    commands: tuple[str, ...] = ()
    read: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()  # the smallest tracked files it read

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
    slower: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class _Phase:
    text: str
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
        self.preparing = {}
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

    def _folder(self) -> Path:
        return Path(tempfile.mkdtemp(dir=self.base))

    def _version(self, tree: str, operation: Operation | None = None) -> _Version:
        """The tree's changed files and whiteouts for its deleted ones; for an operation, also its files and build."""
        key = tree, operation and (operation.build, *operation.files.items())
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
            env = {**os.environ, "GIT_INDEX_FILE": str(folder / "index")}
            self._git("read-tree", tree, env=env)
            self._git("checkout-index", "-z", "--stdin", f"--prefix={layer}/", env=env, input=b"\0".join(kept))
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
        built = self._run(operation.build, version, state)
        if built.rc:
            raise Unmeasured(f"build exited {built.rc}: {built.tail[-1500:]}")
        version = replace(version, layers=(*version.layers, state / "root"), tmp=state / "tmp",
                          git=(*version.git, *(state / "git" for _ in self.git_dir)))
        # A build may change a driver mode or write a binary into the checkout.
        if any((state / "root").iterdir()) or self.git_dir and any((state / "git").iterdir()):
            version = self._commit(version, amend=True)
        return version

    def _commit(self, version: _Version, *, amend=False) -> _Version:
        state = self._folder()
        committed = self._run(_COMMIT.format("--amend" if amend else ""), version, state)
        if committed.rc:
            raise Unmeasured(f"the version could not be committed: {committed.tail[-1500:]}")
        return replace(version, layers=(*version.layers, state / "root"), commit=committed.out.split()[-1],
                       git=(*version.git, *(state / "git" for _ in self.git_dir)))

    def _run(self, command: str, version: _Version, state: Path, *, trace=False,
             env: Mapping[str, str] | None = None, profile=False, saved: Path | None = None) -> Run:
        """Run a command: a check or a build over the user's caches, or with `env` an operation that starts without any."""
        words, environment = probe_command(self.identity, command)
        environment.setdefault("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))
        caches = dict.fromkeys(os.path.realpath(value) for name, value in environment.items() if "CACHE" in name
                               and os.path.isdir(value) and not any(mount.startswith(value + "/") for mount in self.mounts))
        if env or os.path.realpath(environment["XDG_CACHE_HOME"]) not in caches:  # one that holds other mounts cannot be overlaid
            environment["XDG_CACHE_HOME"] = "/tmp/.cache"
        environment.update({"TMPDIR": "/tmp", "PYTHONPYCACHEPREFIX": "/tmp/.bytecode", **(env or {})})
        if profile:
            environment["NODE_OPTIONS"] = f"{environment.get('NODE_OPTIONS', '')} --cpu-prof --cpu-prof-dir=/tmp/.profile".strip()
            environment["PYTHONPATH"] = f"/tmp/.profile{os.pathsep}{environment['PYTHONPATH']}"
        if trace and shutil.which("strace"):
            words = ["strace", "-f", "-qq", "-y", "-z", "-s", "400", "-e", "trace=execve,openat", "-o", "/tmp/.trace", *words]
        root = str(self.project)
        overlays = (("/tmp", "tmp", (version.tmp,)),
                    *((path, f"cache{index}", (path,)) for index, path in enumerate(caches)),
                    *((str(path), "git", (path, *version.git)) for path in self.git_dir),
                    (root, "root", (root, *version.layers)))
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
        started = time.monotonic()
        with tempfile.TemporaryFile() as control:
            out, err, rc, timed_out = run(
                ["bwrap", "--die-with-parent", "--unshare-net", "--ro-bind", "/", "/", "--dev", "/dev", *binds,
                 "--chdir", root, "--",
                 "python3", "-I", "-S", "-c", _CPU_SUPERVISOR, str(control.fileno()), str(_memory_available() // 4), "", *words],
                self.identity, RUN_SECONDS, env=environment, split=True, pass_fds=(control.fileno(),))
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
        cpu = max(cpu or 0, 1e-4)  # the clock can miss a short run
        return Run(124 if timed_out else rc, out, err, cpu, time.monotonic() - started, tuple(commands), tuple(read))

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
            return self._run(operation.run, version, state, env={"N": str(size)}, **options)

        def fresh(version, size):
            state = self._folder()
            try:
                return launch(version, state, size)
            finally:
                remove_execution_tree(state)

        with ThreadPoolExecutor(8) as pool:
            def grow(size, *, trace=False):
                folders = [self._folder() for _ in versions]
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

            def saved(phase, seeds, edits=()):
                """Each lane writes over the same immutable seed and takes its stride through the edit sequence."""
                def sample(version, seed, state, turns):
                    if turns:
                        self._append(version, state, next(turns), seed)
                    return launch(version, state, size, saved=seed)

                return _settle(versions, phase, [[partial(sample, v, seed, self._folder(), islice(cycle(edits), i, None, lanes) if edits else None)
                                                  for v, seed in zip(versions, seeds)] for i in range(lanes)])

            def edited():
                seeds, edits = reads.result()
                if edits is None:
                    return _Phase("after one more line: no usable traced run")
                return saved(f"after one more line in 1 of {len(edits)} files it reads", seeds, edits) if edits else _Phase("")

            sample = fresh if len(versions) > 1 or compiled and size == 1 else lambda *_: rows[size][0]
            phases = [lambda: _settle(versions, "fresh process", [[partial(sample, version, size) for version in versions]] * lanes)]
            if stateful and not failed:
                reads = pool.submit(traced)
                phases += [partial(saved, "repeated on its saved state", states), edited]
            settled = [pool.submit(phase) for phase in ([] if failed else phases)]
            owners = pool.submit(self._owners, versions[-1], partial(launch, versions[-1], size=size),
                                 lambda: (reads.result()[1] or []) if stateful and not failed else None) if rows[size][-1].usable else None
            if len(trees) == 2 and not failed:
                lines.append(self._output(versions, rows, names, fresh))
            results = [future.result() for future in settled]
            for at, phase in enumerate(results[1:], 1):
                if phase.cost and results[0].cost:
                    results[at] = replace(phase, text=f"{phase.text}, {phase.cost / results[0].cost:.0%} of a fresh run")
            shown, sites = owners.result() if owners else ([], ())
        return Report("\n".join((*lines, *(phase.text for phase in results if phase.text), *shown)), math.prod(phase.ratio for phase in results),
                      sites, not failed, tuple(phase.text for phase in results if phase.ratio > 1))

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

    def _owners(self, version, launch, edits):
        """Cost by the repository function that owns it, in each phase, from the profilers a runtime can start through its
        environment. `edits` gives the files to change once the state is saved, or None when nothing is saved."""
        def profile(state, saved=None):
            folder = state / "tmp/.profile"
            folder.mkdir(parents=True)
            (folder / "sitecustomize.py").write_text(
                "import atexit,cProfile,os\np=cProfile.Profile()\n"
                "atexit.register(lambda: (p.disable(), p.dump_stats(f'/tmp/.profile/{os.getpid()}.pstats')))\np.enable()\n")
            usable = launch(state, profile=True, saved=saved).usable
            cost = _profiled(folder, (f"{self.project}/", "/tmp/")) if usable else Counter()
            cost = Counter({owner: value for owner, value in cost.items() if not owner[0].startswith("/tmp/.profile/")})
            shutil.rmtree(folder)
            return cost

        state = self._folder()
        phases = {"fresh": profile(state)}
        changed = edits()
        if changed is not None:
            # As in the timed runs, repeat and edit each start from the fresh state.
            phases["repeated"] = profile(self._folder(), saved=state)
        if changed:
            self._append(version, state, changed[0])
            phases["after an edit"] = profile(state)
        totals = {name: sum(cost.values()) for name, cost in phases.items()}
        whole = totals["fresh"]
        most = Counter()  # each owner's largest share of any one phase
        for name, cost in phases.items():
            if not (total := totals[name]):
                continue
            for owner, value in cost.items():
                most[owner] = max(most[owner], value / total)
        top = [owner for owner, share in most.most_common(12) if share > .02]
        if not top:
            return [], ()
        basis = "the fresh run" if whole else "each profiled phase"
        shown = [" ".join(f"{cost[owner] / (whole or totals[name]):7.0%}" if totals[name] else "      -"
                          for name, cost in phases.items())
                 + f"  {owner[0].removeprefix(f'{self.project}/')}:{owner[1]} {owner[2][:60]}" for owner in top]
        return ([f"cost by function, as a share of {basis} ({', '.join(phases)}):", *shown],
                tuple((path.removeprefix(f"{self.project}/"), line) for path, line, _ in top))


def _profiled(folder: Path, places: tuple[str, ...]) -> Counter:
    """Own cost by function in `places`; anything they call elsewhere is theirs. A truncated profile is skipped."""
    cost = Counter()
    for path in folder.iterdir():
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
            profile = json.loads(path.read_text())
            nodes = {node["id"]: node for node in profile["nodes"]}
            parents = {child: node["id"] for node in nodes.values() for child in node.get("children", ())}
            # V8 intervals are microseconds; pstats reports seconds. Hits alone have no shared unit.
            elapsed = Counter()
            for sample, delta in zip(profile["samples"], profile["timeDeltas"]):
                elapsed[sample] += delta
            for at, micros in elapsed.items():
                while at is not None and not nodes[at]["callFrame"]["url"].removeprefix("file://").startswith(places):
                    at = parents.get(at)
                if at is not None:
                    frame = nodes[at]["callFrame"]
                    cost[frame["url"].removeprefix("file://"), frame["lineNumber"] + 1, frame["functionName"]] += micros / 1_000_000
    return cost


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
