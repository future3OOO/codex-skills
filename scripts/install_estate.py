#!/usr/bin/env python3
"""Install the selected Codex estate, backing up paths before replacing them."""
from __future__ import annotations

import errno
import json
import os
import re
import shlex
import shutil
import stat
import sys
import tempfile
import time
import tomllib
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
RETIRED = ("rcf-intake-gate.py", "code-quality-gate.py", "review-handoff.py")


def _artifact(name: str) -> bool:
    return (name.endswith((".pyc", ":Zone.Identifier"))
            or name.startswith("test_") and name.endswith(".py")
            or name.startswith("test-") and name.endswith(".sh"))


def _status(path: Path) -> os.stat_result | None:
    try:
        return path.lstat()
    except FileNotFoundError:
        return None


def _write(path: Path, data: bytes | Path, mode: int, stamp: int | None = None, *, exclusive: bool = False) -> None:
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as output:
            if isinstance(data, Path):
                with data.open("rb") as source:
                    shutil.copyfileobj(source, output)
            else:
                output.write(data)
            os.fchmod(fd, mode)
        if stamp is not None:
            os.utime(temp, ns=(stamp, stamp))
        if exclusive:
            os.link(temp, path)
            os.unlink(temp)
        else:
            os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


class Install:
    def __init__(self, dest: Path, home: Path):
        self.dest = dest
        self.mask = os.umask(0o077)
        os.umask(self.mask)
        self.obsolete: list[Path] = []
        backups = home / ".codex-backups"
        backups.mkdir(exist_ok=True, mode=0o700)
        self.backup = Path(tempfile.mkdtemp(prefix=time.strftime("%Y%m%d-%H%M%S-"), dir=backups))

    def save(self, path: Path, *, remove: bool = False) -> None:
        saved = self.backup / path.relative_to(self.dest)
        saved.parent.mkdir(parents=True, exist_ok=True)
        if remove:
            shutil.move(path, saved)
        else:
            shutil.copy2(path, saved, follow_symlinks=False)

    def directory(self, path: Path) -> int | None:
        # Like rsync -a, replace a directory link instead of writing through it.
        old = _status(path)
        if old and stat.S_ISDIR(old.st_mode):
            return stat.S_IMODE(old.st_mode)
        if old:
            self.save(path, remove=True)
        path.mkdir()
        return None

    def file(self, src: Path, path: Path, info: os.stat_result) -> None:
        old = _status(path)
        if old and stat.S_ISDIR(old.st_mode):
            with os.scandir(path) as entries:
                if next(entries, None) is not None:
                    raise IsADirectoryError(path)
        if stat.S_ISFIFO(info.st_mode):
            mode = stat.S_IMODE(info.st_mode)
            if old and stat.S_ISFIFO(old.st_mode):
                if old.st_mode != info.st_mode:
                    path.chmod(mode)
                return
            if old:
                self.save(path, remove=True)
            os.mkfifo(path, mode)
            return
        if stat.S_ISLNK(info.st_mode):
            link = os.readlink(src)
            if old:
                if stat.S_ISLNK(old.st_mode) and os.readlink(path) == link:
                    return
                self.save(path, remove=True)
            path.symlink_to(link)
            return
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(f"not an installable file: {src}")
        mode = info.st_mode
        if src.parent == SOURCE / "hooks" and src.suffix == ".py":
            mode |= 0o111 & ~self.mask
        if old:
            if (old.st_mode, old.st_size, old.st_mtime_ns) == (mode, info.st_size, info.st_mtime_ns):
                return
            self.save(path, remove=not (stat.S_ISREG(old.st_mode) or stat.S_ISLNK(old.st_mode)))
        _write(path, src, stat.S_IMODE(mode), info.st_mtime_ns)

    def tree(self, src: Path, dest: Path, *, clean: bool) -> None:
        previous = self.directory(dest)
        with os.scandir(src) as entries:
            for entry in entries:
                name = entry.name
                if name == "__pycache__" or _artifact(name):
                    continue
                if entry.is_dir(follow_symlinks=False):
                    if name not in (".system", "tests"):
                        self.tree(Path(entry.path), dest / name, clean=clean)
                else:
                    self.file(Path(entry.path), dest / name, entry.stat(follow_symlinks=False))
        if clean and previous is not None:
            # Only inspect directories present in the installed source, never
            # walk unrelated skills, user hooks, or the .system estate.
            with os.scandir(dest) as entries:
                for entry in entries:
                    if ((entry.name in ("tests", "__pycache__") and entry.is_dir(follow_symlinks=False))
                            or (_artifact(entry.name) and entry.is_file(follow_symlinks=False))):
                        self.obsolete.append(Path(entry.path))
        mode = stat.S_IMODE(src.stat().st_mode)
        if mode != previous:
            dest.chmod(mode)

    def generated(self, path: Path, previous: bytes | None, data: bytes, *, follow: bool = False) -> None:
        if previous == data:
            return
        mode = 0o666 & ~self.mask
        if previous is not None:
            if not os.access(path, os.W_OK):
                raise PermissionError(path)
            saved = self.backup / path.name
            saved.write_bytes(previous)
            shutil.copystat(path, saved)
            mode = stat.S_IMODE(path.stat().st_mode)
        # Keep linked user settings, but don't write global rules through
        # AGENTS.md into a linked project.
        _write(path.resolve() if follow and path.is_symlink() else path, data, mode)

    def merge_hooks(self, home: Path) -> dict:
        hooks = self.dest / "hooks.json"
        previous = hooks.read_bytes() if hooks.exists() else None
        referenced = set()
        try:
            merged = _hooks(previous, self.dest, home)
            if self.obsolete:
                referenced = self._referenced(merged)
        finally:
            # Even a malformed hooks.json originally failed after artifact cleanup.
            for path in self.obsolete:
                if path not in referenced:
                    self.save(path, remove=True)
        self.generated(hooks, previous, (json.dumps(merged, indent=2) + "\n").encode(), follow=True)
        return merged

    def _referenced(self, document: dict) -> set[Path]:
        """Live user hooks can refer to test_*.py scripts and tests/ directories."""
        paths = set()
        commands = (h.get("command", "") for groups in document["hooks"].values()
                    for group in groups for h in group["hooks"])
        prefix = str(self.dest) + os.sep
        for command in commands:
            words = shlex.shlex(command, posix=True, punctuation_chars=True)
            words.whitespace_split = True
            cwd = ""
            changing = False
            while True:
                try:
                    word = words.get_token()
                except ValueError:
                    # Leave invalid quoting to advisor preparation, after retirement.
                    break
                if word is None:
                    break
                if word == "cd":
                    changing = True
                    continue
                if "$" in word:
                    word = os.path.expandvars(word.replace("${CODEX_HOME:-$HOME/.codex}", "${CODEX_HOME}"))
                elif word.startswith("~/"):
                    word = os.path.expanduser(word)
                if cwd:
                    word = os.path.join(cwd, word)
                if changing:
                    cwd = word
                    changing = False
                if word.startswith(prefix):
                    path = Path(word)
                    paths.add(path)
                    paths.update(path.parents)
        return paths


def _hooks(previous: bytes | None, dest: Path, home: Path) -> dict:
    live = json.loads(previous) if previous is not None else {"hooks": {}}
    managed = json.loads((SOURCE / "hooks.json").read_bytes())["hooks"]
    owned = set()
    for prefix in (home / ".codex", dest):
        owned.update(f"python3 {prefix}/hooks/{script}" for script in RETIRED)
        owned.update(f"sh {prefix}/hooks/workflow-command.sh{tail}" for tail in ("", " answered"))

    paths = {"~/.codex": str(dest), "$CODEX_HOME": str(dest), "$HOME": str(home)}
    tokens = re.compile("|".join(map(re.escape, paths)))

    def expand(value, key=""):
        if isinstance(value, dict):
            return {k: expand(v, k) for k, v in value.items()}
        if isinstance(value, list):
            return [expand(v) for v in value]
        if not isinstance(value, str):
            return value
        if key != "command":
            return tokens.sub(lambda m: paths[m[0]], value)
        # Only exact commands belong to this installer, including the old
        # default-home spelling written even for custom estates.
        owned.add(value.replace("$HOME", str(home)).replace("~/.codex", str(home / ".codex")))
        command = tokens.sub(lambda m: shlex.quote(paths[m[0]]), value)
        owned.add(command)
        return command

    managed = expand(managed)
    events = live.setdefault("hooks", {})
    for event, groups in events.items():
        for group in groups:
            group["hooks"] = [h for h in group.get("hooks", []) if h.get("command") not in owned]
        events[event] = [g for g in groups if g.get("hooks")]
    for event, groups in managed.items():
        events.setdefault(event, []).extend(groups)
    return live


def _config(dest: Path, cli: Path | None) -> dict | None:
    from advisor_consult import toml_string

    path = dest / "config.toml"
    text = path.read_bytes().decode() if path.exists() else ""
    try:
        # Compare float spellings rather than IEEE values: nan != nan.
        document = tomllib.loads(text, parse_float=str)
    except tomllib.TOMLDecodeError:
        return None  # An invalid user file is never rewritten.
    servers = document.get("mcp_servers", {})
    if not isinstance(servers, dict):
        return document
    missing = {}
    if "gitnexus" not in servers:
        missing["gitnexus"] = (['command = "node"', f'args = [ {toml_string(cli)}, "mcp" ]'] if cli is not None
                               else ['command = "gitnexus"', 'args = ["mcp"]'])
    if "workflow" not in servers:
        tool = dest / "skills/repo-production-workflow/scripts/workflow_tool.py"
        missing["workflow"] = ['command = "python3"', f'args = [ {toml_string(tool)} ]',
                               'tool_timeout_sec = 3600', 'omit_tools_from = [ "code_mode", "deferred" ]']
    if not missing:
        return document
    extra = "".join(f"\n[mcp_servers.{name}]\n" + "\n".join(lines) + "\n" for name, lines in missing.items())
    try:
        tomllib.loads(text + extra)
    except tomllib.TOMLDecodeError:
        # An inline table is sealed. Accept an insertion only when TOML
        # confirms the entire original document with just the new entries.
        expected = document | {"mcp_servers": servers | tomllib.loads(extra)["mcp_servers"]}
        insert = ", ".join(name + " = { " + ", ".join(lines) + " }" for name, lines in missing.items())
        for match in re.finditer(r"(?m)^[^#=\n]*=[ \t]*\{", text):
            try:
                if tomllib.loads(match[0] + "}") != {"mcp_servers": {}}:
                    continue
                pos = match.end()
                candidate = text[:pos] + insert + (", " if servers else "") + text[pos:]
                if tomllib.loads(candidate, parse_float=str) == expected:
                    _write(path.resolve(), candidate.encode(), stat.S_IMODE(path.stat().st_mode))
                    return document
            except tomllib.TOMLDecodeError:
                continue
        raise
    with path.open("ab") as output:
        output.write(extra.encode())
    return document


def _install_gitnexus_launcher(install: Install, home: Path) -> Path | None:
    runtime = home / ".local/share/gitnexus/current/gitnexus/dist/cli/index.js"
    if not runtime.is_file():
        return None

    def expose(launcher: Path) -> bool:
        old = _status(launcher)
        if old:
            regular = stat.S_ISREG(old.st_mode) or stat.S_ISLNK(old.st_mode) and launcher.is_file()
            return regular and os.access(launcher, os.X_OK)
        # Forge gives its MCP child a private HOME. Pin the account's current
        # path, not the build it points at or that child's HOME.
        script = f'#!/bin/sh\nexec node {shlex.quote(str(runtime))} "$@"\n'
        launcher.parent.mkdir(parents=True, exist_ok=True)
        _write(launcher, script.encode(), 0o755, exclusive=True)
        return True

    try:
        if expose(home / ".local/bin/gitnexus"):
            return runtime
    except OSError as exc:
        if exc.errno not in (errno.EEXIST, errno.EACCES, errno.EROFS, errno.ENOTDIR):
            raise
    # Preserve occupied paths and support read-only account bin mounts.
    fallback = install.dest / "skills/repo-context-forge/bin/gitnexus"
    install.directory(fallback.parent)
    if not expose(fallback):
        raise FileExistsError(f"GitNexus launcher path occupied: {fallback}")
    return runtime


def main() -> None:
    home = Path.home()
    dest = Path(os.environ.get("CODEX_HOME") or home / ".codex").expanduser().absolute()
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    install = Install(dest, home)
    for name in ("agents", "hooks", "skills"):
        install.tree(SOURCE / name, dest / name, clean=name != "agents")
    docs = Path("docs/agents")
    rules = (SOURCE / docs / "global-rules.md").read_bytes() + (SOURCE / docs / "proof-invariants.md").read_bytes()
    agents = dest / "AGENTS.md"
    install.generated(agents, agents.read_bytes() if agents.exists() else None, rules)
    install.directory(dest / "docs")
    install.directory(dest / docs)

    def copy_doc(name: str) -> None:
        src = SOURCE / docs / name
        install.file(src, dest / docs / name, src.lstat())

    # The original two-source copy attempts both before launch selection.
    try:
        copy_doc("advisor-role.md")
    finally:
        copy_doc("proof-invariants.md")
    if not (dest / docs / "advisor-launch.json").exists():
        copy_doc("advisor-launch.json")
    os.environ["CODEX_HOME"] = str(dest)
    merged = install.merge_hooks(home)
    for script in (*RETIRED, "workflow-command.py", "workflow-command.sh"):
        path = dest / "hooks" / script
        old = _status(path)
        if old and stat.S_ISDIR(old.st_mode):
            raise IsADirectoryError(path)
        if old:
            install.save(path, remove=True)
    state = Path(os.environ.get("CODEX_WORKFLOW_STATE_ROOT") or dest / "state")
    for name in ("_running", "_advisories", "_handoff"):
        # Sidecars are best effort; a read-only mount must not block the others.
        shutil.rmtree(state / name, ignore_errors=True)
    sys.path.insert(0, str(dest / "skills/codex-advisor/scripts"))
    from advisor_consult import prepare_estate

    cli = _install_gitnexus_launcher(install, home)
    config = _config(dest, cli)
    prepare_estate("codex", native_hooks=merged, native_config=config)
    print(f"installed -> {dest} (backup: {install.backup})")
    print("verify: codex session -> /hooks to trust the new hooks, or run with --dangerously-bypass-hook-trust")


if __name__ == "__main__":
    main()
