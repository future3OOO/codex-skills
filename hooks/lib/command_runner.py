"""Command execution and bounded reporting shared by workflow recorders."""
from __future__ import annotations

import json
import math
import os
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import threading
import time
from contextlib import contextmanager

from .repo_identity import RepoIdentity

MAX_CAPTURE = 16000
_ASSIGN_RE = re.compile(r"[A-Za-z_][A-Za-z_0-9]*=")
LEAD_ENV_VAR = "CODEX_WORKFLOW_ENV"
_OWNED_ENV = frozenset({
    "SHLVL", "_", "PWD", "OLDPWD", "PYTHONHOME", "TMPDIR", "CODEX_WORKFLOW_STATE_ROOT", "PYTHONDONTWRITEBYTECODE",
    "CODEX_TOOL_CALL_ID", "CODEX_WORKFLOW_EXEC_TRACE", "CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_CI",
    "CODEX_VERSION", "CODEX_APPLY_PATCH_PRESERVE_LINE_ENDINGS", "ADVISOR_ACTIVE", "CODEX_ADVISOR_ACTIVE",
    "ADVISOR_PHASE", "CODEX_WORKFLOW_HELD", LEAD_ENV_VAR, "GH_PAGER", "GIT_PAGER", "PAGER", "NO_COLOR", "LC_ALL", "LC_CTYPE",
})
TERM_GRACE_SECONDS = 0.2
KILL_GRACE_SECONDS = 0.2
GROUP_POLL_SECONDS = 0.05
_POLL_STEPS = (0.001, 0.002, 0.005, 0.01, 0.02, GROUP_POLL_SECONDS)


def _interrupt(signum, frame):
    raise KeyboardInterrupt


def _clean_env(source: dict[str, str]) -> dict[str, str]:
    return {**{key: value for key, value in source.items() if key not in _OWNED_ENV and not key.startswith("CODEX_ADVISOR_")},
            "SHLVL": "0", "PYTHONDONTWRITEBYTECODE": ""}


def lead_environment_record() -> dict[str, str]:
    """Keep the usual single record; Linux limits each exec string to 32 pages."""
    raw = json.dumps(base_environment())
    limit = 128 * 1024 - 128  # ASCII JSON, reserving space for name, '=' and NUL
    if len(raw) <= limit:
        return {LEAD_ENV_VAR: raw}
    parts = {f"CODEX_ADVISOR_ENV_PART_{i}": raw[start:start + limit]
             for i, start in enumerate(range(0, len(raw), limit))}
    return {LEAD_ENV_VAR: f"parts:{len(parts)}", **parts}


def base_environment() -> dict[str, str]:
    """Clean subprocess environment stripped of workflow/harness-owned variables."""
    if raw := os.environ.get(LEAD_ENV_VAR):
        try:
            if raw.startswith("parts:"):
                raw = "".join(os.environ[f"CODEX_ADVISOR_ENV_PART_{i}"] for i in range(int(raw[6:])))
            elif raw.startswith("mount:"):
                with open(raw[6:], encoding="ascii") as snapshot:
                    raw = snapshot.read()
            parsed = json.loads(raw)
        except (ValueError, KeyError, OSError):
            parsed = None
        if isinstance(parsed, dict) and all(isinstance(k, str) and isinstance(v, str) for k, v in parsed.items()):
            return _clean_env(parsed)
    return _clean_env(os.environ)


def split_assignments(words: list[str]) -> tuple[list[str], dict[str, str]]:
    leading = next((index for index, word in enumerate(words) if not _ASSIGN_RE.match(word)), len(words))
    if leading == len(words):
        raise ValueError("a probe command names an executable")
    return words[leading:], dict(word.split("=", 1) for word in words[:leading])


def probe_command(identity: RepoIdentity, text: str | list[str]) -> tuple[list[str], dict[str, str]]:
    """Direct words and environment, with leading assignments and the checkout first on the import path."""
    words, assignments = split_assignments(shlex.split(text) if isinstance(text, str) else text)
    environment = base_environment() | assignments
    environment["PYTHONPATH"] = os.pathsep.join(dict.fromkeys(
        os.path.normpath(os.path.join(identity.root, entry)) for entry in (identity.root, *environment.get("PYTHONPATH", "").split(os.pathsep))))
    return words, environment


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
    cancel: threading.Event | None = None,
    split: bool = False,
    pass_fds: tuple[int, ...] = (),
):
    """Run one command; a command is complete when its owned process group is.

    Stdout and stderr go to separate regular files so streams never interleave
    mid-line and the timeout cannot be extended by a
    descendant that escaped the group while holding the inherited stdout.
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
            pass_fds=pass_fds,
        )
        timed_out = True
        try:
            timed_out = not _group_exits_by(process, deadline, cancel)
        finally:
            if timed_out:
                _terminate(process)
        output.seek(0)
        raw = output.read()
        code = 124 if timed_out else int(process.returncode)
        errors.seek(0)
        err = errors.read()
    if split:
        return raw, err, code, timed_out
    return join_streams(raw, err), code, timed_out


def _group_exits_by(process: subprocess.Popen[bytes], deadline: float, cancel: threading.Event | None = None) -> bool:
    """Reap the leader once the kernel reports its exit, then wait for its whole group, bounded by the deadline."""
    descriptor = None
    try:
        while True:
            if cancel is not None and cancel.is_set():
                return False
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            if process.returncode is not None:
                break
            span = min(remaining, GROUP_POLL_SECONDS) if cancel is not None else remaining
            if descriptor is None:
                exited = select.poll()
                try:
                    descriptor = os.pidfd_open(process.pid)
                except (AttributeError, OSError):
                    try:
                        process.wait(timeout=span)
                    except subprocess.TimeoutExpired:
                        if cancel is None:
                            return False
                        continue
                    break
                exited.register(descriptor, select.POLLIN)
            if exited.poll(None if span == math.inf else min(span * 1000, 2**31 - 1)):
                process.wait()
                break
    finally:
        if descriptor is not None:
            os.close(descriptor)
    step = 0
    while os.name == "posix":
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            break
        remaining = deadline - time.monotonic()
        if cancel is not None and cancel.is_set() or remaining <= 0:
            return False
        time.sleep(min(remaining, _POLL_STEPS[min(step, len(_POLL_STEPS) - 1)]))
        step += 1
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


def emit_json(value: object) -> None:
    print_output(json.dumps(value, sort_keys=True) + "\n")


def print_output(raw: str | bytes) -> None:
    if not (text := raw if isinstance(raw, str) else _tail(raw)): return
    try:
        print(text, end="" if text.endswith("\n") else "\n", flush=isinstance(raw, str))
    except OSError:
        with open(os.devnull, "wb") as sink:
            os.dup2(sink.fileno(), sys.stdout.fileno())
