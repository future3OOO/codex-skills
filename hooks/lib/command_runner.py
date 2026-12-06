"""Command execution and bounded reporting shared by workflow recorders."""
from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from collections import deque
from contextlib import contextmanager
from pathlib import Path

from .repo_identity import RepoIdentity
from .state_store import utc_timestamp

MAX_CAPTURE = 16000
_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=")
_QUOTED_OR_VAR_RE = re.compile(r"'[^']*'|\\.|\"(?:\\.|[^\"\\])*\"|\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_DQUOTE_PART_RE = re.compile(r"\\(.)|\$(?:\{([A-Za-z_]\w*)\}|([A-Za-z_]\w*))")
_OWNED_ENV = frozenset({
    "SHLVL", "_", "PWD", "OLDPWD", "PYTHONHOME", "TMPDIR", "CODEX_WORKFLOW_STATE_ROOT", "PYTHONDONTWRITEBYTECODE",
    "CODEX_TOOL_CALL_ID", "CODEX_WORKFLOW_EXEC_TRACE", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_CI",
    "CODEX_VERSION", "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS", "ADVISOR_ACTIVE", "CODEX_ADVISOR_ACTIVE",
    "ADVISOR_PHASE", "CODEX_WORKFLOW_HELD", "GH_PAGER", "GIT_PAGER", "PAGER", "NO_COLOR", "LC_ALL", "LC_CTYPE",
})
_PARSED_CACHE: dict[tuple[str, str, str], tuple[tuple[str, ...], int, int, dict[str, str], str]] = {}
TERM_GRACE_SECONDS = 0.2
KILL_GRACE_SECONDS = 0.2
GROUP_POLL_SECONDS = 0.05


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def base_environment() -> dict[str, str]:
    """Clean subprocess environment stripped of workflow/harness-owned variables."""
    return {**{key: value for key, value in os.environ.items() if key not in _OWNED_ENV and not key.startswith("CODEX_ADVISOR_")},
            "SHLVL": "0", "PYTHONDONTWRITEBYTECODE": ""}


def _join_shell_command(assignments: dict[str, str], exec_words: tuple[str, ...] | list[str], quote=shlex.quote) -> str:
    """Format leading `NAME=VALUE` assignments with value-only quoting so bash interprets them as assignments."""
    return " ".join([*(f"{k}={quote(v)}" for k, v in assignments.items()), *map(quote, exec_words)])


def _expand_pass_vars(text: str, pass_vars: dict[str, str]) -> str:
    """Expand only explicit pass variables respecting shell single/double quotes and POSIX backslash escapes."""
    if "$" not in text:
        return text
    def sub_dquote(m: re.Match[str]) -> str:
        if m.group(1) == "$":
            return '"\'$\'"'  # POSIX inside "...": \$ yields literal $ without passing a backslash to shlex
        val = pass_vars.get(m.group(2) or m.group(3) or "")
        return m.group(0) if val is None else val.replace("\\", "\\\\").replace('"', '\\"')
    def sub_token(m: re.Match[str]) -> str:
        tok = m.group(0)
        if tok[0] == '"':
            return '"' + _DQUOTE_PART_RE.sub(sub_dquote, tok[1:-1]) + '"'
        val = pass_vars.get(m.group(1) or m.group(2) or "")
        return tok if val is None else shlex.quote(val)
    return _QUOTED_OR_VAR_RE.sub(sub_token, text)


def parse_case_command(
    identity: RepoIdentity, text: str, scratch: str | None = None, *, require: bool = False,
) -> tuple[tuple[str, ...], tuple[str, ...], dict[str, str], str]:
    """Parse and bind a case command once, caching both incoming and bound forms.

    Only explicit pass variables (PWD, REPO_ROOT, and SCRATCH/scratchPath/SCRATCH_PATH
    when `scratch` is given) expand; all other `$VAR` references remain literal.
    Returns `(full_words, exec_words, leading_assignments, bound_command_text)`.
    """
    effective_scratch = (scratch or "") if "$" in text else ""
    key = (identity.root, effective_scratch, text)
    cached = _PARSED_CACHE.get(key)
    if cached is None:
        pass_vars = {"PWD": identity.root, "REPO_ROOT": identity.root}
        if effective_scratch:
            pass_vars.update(SCRATCH=effective_scratch, scratchPath=effective_scratch, SCRATCH_PATH=effective_scratch)
        words = tuple(shlex.split(_expand_pass_vars(text, pass_vars)))
        leading = next((i for i, word in enumerate(words) if not _ASSIGN_RE.match(word)), len(words))
        env_pos = next((i for i in range(1, len(words)) if not _ASSIGN_RE.match(words[i])), len(words)) if words and Path(words[0]).name == "env" else leading
        assignments = dict(word.split("=", 1) for word in words[:leading])
        bound = _join_shell_command(assignments, words[leading:])
        cached = (words, leading, env_pos, assignments, bound)
        if len(_PARSED_CACHE) > 2048:
            _PARSED_CACHE.clear()
        _PARSED_CACHE[key] = cached
        _PARSED_CACHE[(identity.root, "" if "$" not in bound else effective_scratch, bound)] = cached
    words, leading, env_pos, assignments, bound = cached
    if "WORKFLOW_CASE" in assignments:
        raise ValueError(f"WORKFLOW_CASE is retired: {bound}: replace it (tdd --case CASEKEY 'NEW') with a command that prints WORKFLOW_RESULT=<JSON> and WORKFLOW_METRICS=<JSON counts by item id>")
    if require and env_pos == len(words):
        raise ValueError("probe command must name an executable")
    return words, words[leading:], dict(assignments), bound


def case_command_identity(
    identity: RepoIdentity, text: str, scratch: str | None = None,
) -> tuple[tuple[tuple[str, str], ...], tuple[str, ...]]:
    """Canonical command identity normalizing only workflow-injected checkout PYTHONPATH while preserving all user env."""
    _, exec_words, assignments, _ = parse_case_command(identity, text, scratch)
    if "PYTHONPATH" in assignments:
        def _norm(value: str) -> list[str]:
            return [os.path.normpath(os.path.join(identity.root, entry)) for entry in value.split(os.pathsep) if entry]
        entries = _norm(assignments.pop("PYTHONPATH"))
        if entries[:1] == [os.path.normpath(identity.root)]:
            entries = entries[1:]
        if entries and entries != _norm(base_environment().get("PYTHONPATH", "")):
            assignments["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(entries))
    return tuple(sorted(assignments.items())), exec_words


def compact_case_command(
    identity: RepoIdentity, text: str, scratch: str | None = None, paths: dict[str, str] | None = None,
) -> str:
    """Bound command omitting default PYTHONPATH and substituting expandable $REPO_ROOT/$SCRATCH prefixes."""
    try:
        _, exec_words, assignments, _ = parse_case_command(identity, text, scratch)
    except ValueError:
        return text
    roots = sorted(((n, r) for n, r in (("SCRATCH", scratch), ("REPO_ROOT", identity.root)) if r), key=lambda x: -len(x[1]))
    def _fmt(value: str) -> str:
        for name, root in roots:
            if value == root or value.startswith(root + os.sep):
                if paths is not None:
                    paths[name] = root
                tail = value[len(root):]
                return f"${name}{tail}" if shlex.quote(value) == value else f'"${name}' + re.sub(r'([\\"$`])', r'\\\1', tail) + '"'
        return shlex.quote(value)
    return _join_shell_command(assignments, exec_words, _fmt)


def case_environment(identity: RepoIdentity, text: str, scratch: str | None = None) -> tuple[list[str], dict[str, str], dict[str, str]]:
    """Bound command words after leading assignments, those assignments, and the runner environment."""
    _, exec_words, assignments, _ = parse_case_command(identity, text, scratch)
    environment = base_environment() | assignments
    environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(
        os.path.normpath(os.path.join(identity.root, entry)) for entry in (identity.root, *environment.get("PYTHONPATH", "").split(os.pathsep))))
    return list(exec_words), assignments, environment


def display_case_command(identity: RepoIdentity, text: str, scratch: str | None = None) -> str:
    """The command, including the import path its processes inherit from the runner."""
    words, assignments, environment = case_environment(identity, text, scratch)
    return _join_shell_command({**assignments, "PYTHONPATH": environment["PYTHONPATH"]}, words)


@contextmanager
def interruptible():
    """Let normal unwinding clean owned processes and snapshots on termination."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    previous = signal.signal(signal.SIGTERM, _interrupt)
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def join_streams(out: bytes, err: bytes) -> bytes:
    return out + (b"\n" if out and not out.endswith(b"\n") else b"") + err if err else out


def run(
    command: list[str], identity: RepoIdentity, timeout: float,
    env: dict[str, str] | None = None,
    cancel: threading.Event | None = None, declared: bytes | None = None,
    split: bool = False,
):
    """Run one command; a command is complete when its owned process group is.

    Stdout and stderr go to separate regular files so streams never interleave
    mid-line and the timeout cannot be extended by a
    descendant that escaped the group while holding the inherited stdout. With
    `declared`, read a diagnostic tail. A nonempty prefix also needs its last declared line on success.
    """
    deadline = time.monotonic() + timeout
    with interruptible(), tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        process = subprocess.Popen(
            command,
            cwd=str(identity.root),
            stdout=output,
            stderr=errors,
            start_new_session=os.name == "posix",
            env=env,
        )
        timed_out = True
        try:
            timed_out = not _group_exits_by(process, deadline, cancel)
        finally:
            if timed_out:
                _terminate(process)
        start = max(0, output.seek(0, os.SEEK_END) - MAX_CAPTURE - 3) if declared is not None else 0
        output.seek(start)
        raw = output.read()
        code = 124 if timed_out else int(process.returncode)
        if start and declared and not code and b"\n" + declared not in raw:
            output.seek(0)
            # End the declaration even at EOF. A truncated first diagnostic line is not a declaration.
            raw = b"".join(deque((line for line in output if line.startswith(declared)), 1)) + b"\n " + raw
        err_start = max(0, errors.seek(0, os.SEEK_END) - MAX_CAPTURE - 3) if declared is not None else 0
        errors.seek(err_start)
        err = errors.read()
    if split:
        return raw, err, code, timed_out
    return join_streams(raw, err), code, timed_out


def _group_exits_by(process: subprocess.Popen[bytes], deadline: float, cancel: threading.Event | None = None) -> bool:
    """Reap the leader, then wait for its whole group, bounded by the deadline."""
    while True:
        if cancel is not None and cancel.is_set():
            return False
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        try:
            process.wait(timeout=min(remaining, GROUP_POLL_SECONDS) if cancel is not None else remaining)
            break
        except subprocess.TimeoutExpired:
            if cancel is None:
                return False
    while os.name == "posix":
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        if cancel is not None and cancel.is_set() or time.monotonic() >= deadline:
            return False
        time.sleep(GROUP_POLL_SECONDS)
    return True


def _terminate(process: subprocess.Popen[bytes]) -> None:
    """TERM the owned group, grace, then KILL with a bounded reap."""
    _signal(process, signal.SIGTERM)
    if _group_exits_by(process, time.monotonic() + TERM_GRACE_SECONDS):
        return
    _signal(process, signal.SIGKILL)
    _group_exits_by(process, time.monotonic() + KILL_GRACE_SECONDS)


def _signal(process: subprocess.Popen[bytes], value: signal.Signals) -> None:
    if os.name != "posix":
        process.kill() if value == signal.SIGKILL else process.terminate()
        return
    try:
        os.killpg(process.pid, value)
    except ProcessLookupError:
        pass


def _tail(raw: bytes) -> str:
    """Decode the last MAX_CAPTURE bytes, starting after a valid character the cut split."""
    start = max(0, len(raw) - MAX_CAPTURE)
    for lead in range(start - 1, max(start - 4, -1), -1):
        byte = raw[lead]
        if byte & 0xC0 == 0x80:
            continue
        width = 1 if byte < 0xC0 else 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
        try:
            raw[lead:lead + width].decode("utf-8")
        except UnicodeDecodeError:
            break
        start = max(start, lead + width)
        break
    return raw[start:].decode("utf-8", errors="replace")


def run_entry(raw: bytes, exit_code: int, timed_out: bool, **fields: object) -> dict[str, object]:
    return {
        **fields,
        "exitCode": exit_code,
        "timedOut": timed_out,
        "at": utc_timestamp(),
    }


def emit_json(value: object, *, sort_keys: bool = True) -> None:
    print_output(json.dumps(value, sort_keys=sort_keys) + "\n")


def print_output(raw: str | bytes) -> None:
    if not (text := raw if isinstance(raw, str) else _tail(raw)): return
    try:
        print(text, end="" if text.endswith("\n") else "\n", flush=isinstance(raw, str))
    except OSError:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
