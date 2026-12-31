"""One public command-line Interface for repository workflow operations."""
from __future__ import annotations

import argparse
import json
import os
import re
from contextlib import ExitStack, contextmanager, redirect_stdout
import subprocess
import sys
import tempfile
from pathlib import Path

from .command_runner import emit_json as _emit_json, interruptible, print_output as _print_output
from .repo_identity import RepoIdentity, RepoIdentityError, resolve_repo_identity
from . import codex_home, secure_dir, state_root

ROOT = Path(__file__).resolve().parents[2]
# The two long-running entry points beside the pass's own steps, so the one blocking tool reaches all three.
ENTRY = {"consult": [sys.executable, str(ROOT / "skills/codex-advisor/scripts/advisor_consult.py"), "--quiet"],
         "context": [sys.executable, str(ROOT / "skills/repo-context-forge/scripts/bootstrap.py")]}
JsonObject = dict[str, object]


# Failing checks' first five locations. Each location prints as at most 100 bytes of JSON, escapes included
# (file:line tail kept).
def _report_projection(report: dict[str, object]) -> bytes:
    def clip(text):
        if len(json.dumps(text, ensure_ascii=False).encode()) <= 100:
            return text
        text = text[-100:]
        while len(json.dumps(text, ensure_ascii=False).encode()) > 97:
            text = text[1:]
        return "…" + text
    rows = [{"check": check["name"], "count": len(check["sample"]), "at": list(map(clip, check["sample"][:5]))}
            for check in report["checks"] if check["passed"] is False]
    return b"".join((json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n").encode() for row in rows)


def _repo(command: argparse.ArgumentParser, *, instance: bool = False) -> argparse.ArgumentParser:
    command.add_argument("--repo", "--cwd", dest="repo", default=".")
    if instance:
        command.add_argument("--slug")
        command.add_argument("--workflow-id")
    return command


def parser(word: str) -> argparse.ArgumentParser:
    """Build only the selected command, keeping the parent parser's diagnostics."""
    root = argparse.ArgumentParser(prog="workflow")
    legacy = "{begin,abandon,status,summary,paths,history,evidence,prune}"
    commands = root.add_subparsers(dest="command", required=True, metavar=legacy if word != "fast" else None)
    command = commands.add_parser(word, allow_abbrev=word != "fast")
    if word == "prune":
        command.add_argument("--apply", action="store_true")
        return root
    if word == "abandon":
        command.set_defaults(repo=".")
        return root
    _repo(command, instance=word in ("status", "summary"))
    if word in ("begin", "fast"):
        command.add_argument("--slug", required=True)
        if word == "begin":
            command.add_argument("--no-fast", action="store_true", help="start the normal workflow without trying the fast path")
            source = command.add_mutually_exclusive_group()
            source.add_argument("--intent", default="")
            source.add_argument("--intent-file")
        else:
            command.add_argument("--intent-file", required=True)
    elif word == "status":
        command.add_argument("--fields", nargs="+", help="comma- or space-separated fields; default is full status")
    elif word == "paths":
        command.add_argument("--workflow-id")
    elif word == "history":
        command.add_argument("--workflow-id")
    elif word == "evidence":
        command.add_argument("--evidence-id", required=True)
        command.add_argument("--full", action="store_true")
        command.add_argument("--fields", nargs="+", help="comma- or space-separated document fields")
    elif word != "summary":
        raise ValueError(f"no workflow command {word!r}: args [] run the pass's next step")
    return root


def _session_log(thread: str) -> Path | None:
    sessions = codex_home() / "sessions"
    if raw := os.environ.get("_WORKFLOW_LEAD_LOG"):
        path = Path(raw)
        try:
            resolved_sessions = sessions.resolve()
            if len(path.parents) >= 4 and path.parents[3] == resolved_sessions and path.name.endswith(f"-{thread}.jsonl"):
                return path
        except OSError:
            return None
        return None
    logs = sorted(sessions.glob(f"*/*/*/rollout-*-{thread}.jsonl"))
    return logs[0] if logs else None


def _opening_message() -> str | None:
    """In a fresh Codex session, the user's one message so far; else None. The rollout log named for
    CODEX_THREAD_ID records the user's own words as UserMessage items (instructions, skills and
    environment context are other items). Relocation's own note after a successful codex-relocate is
    not the user's; a second message or a session that already began a pass is deep."""
    thread = os.environ.get("CODEX_THREAD_ID")
    log = _session_log(thread) if thread else None
    if log is None:
        return None
    opening, relocated = None, None
    try:
        with open(log, "rb") as lines:
            for line in lines:
                if b'"item_completed"' not in line or (
                    b'"UserMessage"' not in line and b"begin" not in line and b"codex-relocate" not in line
                ):
                    continue
                record = json.loads(line)
                item = record.get("payload", {}).get("item") or {}
                kind = item.get("type")
                if kind == "UserMessage":
                    text = "".join(str(part.get("text", "")) for part in item.get("content", ()) if part.get("type") == "text")
                    if text != relocated and opening is not None:
                        return None
                    opening, relocated = (opening if text == relocated else text), None
                elif (kind, item.get("server"), item.get("tool")) == ("McpToolCall", "workflow", "run"):  # a begin through the workflow tool
                    words = item.get("arguments", {}).get("args") or [None]
                    if words[0] == "begin" and not {"--help", "-h"} & set(words) and not item.get("result", {}).get("isError", True):
                        return None
                elif kind == "CommandExecution":
                    ok = item.get("exit_code") == 0
                    command = " ".join(map(str, item.get("command", ()))) if ok else ""
                    relocation = re.search(r"codex-relocate\S*\s+\"?(/\S+?)\"?(?:\s|$)", command) if ok else None
                    relocated = f"continue from {relocation.group(1)}" if relocation else None
                    if ok and re.search(r"workflow\.py\S*\s+begin\b", command) and not re.search(r"\s(?:--help|-h)\b", command):
                        return None
    except (OSError, UnicodeError, ValueError, AttributeError):
        return None
    return opening


def _sync_lead_turns(identity: RepoIdentity, state: JsonObject) -> JsonObject:
    """Bind post-begin user turns from the live session rollout log in O(|delta|) bytes before next or dispute."""
    from . import workflow_state as ws
    thread = os.environ.get("CODEX_THREAD_ID")
    log = _session_log(thread) if thread else None
    if log is None or not state.get("workflowId") or not state.get("createdAt"):
        return state
    from datetime import datetime
    from .state_store import atomic_write_json, read_json, repo_state_dir
    cache = repo_state_dir(identity) / "execution-trees" / str(state["workflowId"]) / "lead.json"
    mark = read_json(cache)
    bound = isinstance(mark, dict) and mark.get("thread") == thread and bool(mark.get("bound"))
    offset = int(mark["offset"]) if bound and isinstance(mark.get("offset"), int) else 0
    cwd = str(mark.get("cwd") or "") if bound else ""
    active, relocated = bound, None
    lines_out: list[str] = []
    ids_out: list[str] = []
    try:
        created = int(datetime.fromisoformat(str(state["createdAt"])).timestamp())
        with log.open("rb") as handle:
            if bound:
                if os.fstat(handle.fileno()).st_size < offset:
                    return state
                handle.seek(offset)
            else:
                first_line = handle.readline()
                if not first_line:
                    return state
                header = json.loads(first_line).get("payload") or {}
                if header.get("id") != thread or isinstance(header.get("source"), dict):
                    return state
                cwd = str(header.get("cwd") or "")
                offset = handle.tell()
            for raw_line in handle:
                if not raw_line.endswith(b"\n"):
                    break  # retry a partially appended line on the next call
                offset += len(raw_line)
                if b'"item_completed"' not in raw_line or (
                    b'"UserMessage"' not in raw_line and b"begin" not in raw_line and b"codex-relocate" not in raw_line
                ):
                    continue
                record = json.loads(raw_line)
                payload = record.get("payload") or {}
                if payload.get("type") != "item_completed" or payload.get("thread_id", thread) != thread:
                    continue
                item = payload.get("item") or {}
                kind = item.get("type")
                if kind == "UserMessage":
                    text = "".join(str(part.get("text", "")) for part in item.get("content", ()) if part.get("type") == "text")
                    if active and text and text != relocated:
                        item_id = str(item.get("id") or offset)
                        for idx, part in enumerate(text.splitlines()):
                            if part.strip():
                                lines_out.append("> " + part)
                                ids_out.append(f"{item_id}:{idx}")
                    relocated = None
                elif kind == "CommandExecution":
                    ok = item.get("exit_code") == 0
                    command = " ".join(map(str, item.get("command", ()))) if ok else ""
                    relocation = re.search(r'codex-relocate\S*\s+"?(/\S+?)"?(?:\s|$)', command) if ok else None
                    relocated = f"continue from {relocation.group(1)}" if relocation else None
                elif (kind, item.get("server"), item.get("tool")) == ("McpToolCall", "workflow", "run"):
                    arguments = item.get("arguments") or {}
                    words = arguments.get("args") or []
                    if words[:1] != ["begin"] or {"--help", "-h"} & set(words):
                        continue
                    completed_ms = payload.get("completed_at_ms")
                    if not bound and (not isinstance(completed_ms, int) or completed_ms // 1000 < created):
                        continue
                    try:
                        task = parser("begin").parse_args(words)
                    except SystemExit:
                        continue
                    base_cwd = str(arguments.get("cwd") or cwd or ".")
                    root = os.path.realpath(os.path.join(base_cwd, task.repo))
                    active = root == identity.root and ws.safe_slug(task.slug) == state["slug"]
                    if not active:
                        lines_out.clear()
                        ids_out.clear()
                    else:
                        bound = True
    except (OSError, UnicodeError, ValueError, AttributeError, TypeError):
        return state
    if lines_out:
        ws.add_user_lines(identity, lines_out, ids=ids_out)
    if bound:
        cursor = {"thread": thread, "offset": offset, "bound": True, "cwd": cwd}
        if cursor != mark:
            atomic_write_json(cache, cursor)
    return ws.bound_state(identity) if lines_out else state


def _intent(args: argparse.Namespace) -> str:
    """The task text exactly as sent: in a fresh Codex session the opening message, then any
    supplied text; otherwise the supplied text. Raw UTF-8, no newline translation; U+0000 is
    refused because the consult payload cannot carry it."""
    if args.intent_file is not None:
        text = Path(args.intent_file).read_bytes().decode("utf-8")
    else:
        text = sys.stdin.buffer.read().decode("utf-8") if args.intent == "-" else args.intent
    if args.command == "begin" and (opening := _opening_message()) is not None:
        text = opening + ("\n\n" + text if text else "")
    if "\0" in text:
        raise ValueError("intent text cannot contain U+0000; the consult payload cannot carry it")
    return text


def _quality_gate():
    scripts = str(ROOT / "skills" / "production-code" / "scripts")
    if scripts not in sys.path:
        sys.path.insert(0, scripts)
    from _quality_gate import runner
    return runner


def _gate(identity: RepoIdentity, state: JsonObject) -> tuple[JsonObject, JsonObject]:
    """Run the typed quality gate on the candidate and hold its result; a failing gate's bounded summary goes to stderr."""
    from . import workflow_state as ws
    import shlex
    from .state_store import active_candidate_tree, utc_timestamp
    base_ref, tree = str(state.get("baseOid") or state["passStartOid"]), active_candidate_tree(identity)
    runner = _quality_gate()
    report = runner.check(Path(identity.root), base_ref, False, identity)
    gate = {"ok": bool(report["ok"]), "errors": report.get("errors") or []}
    base = str(((report.get("evaluation") or {}).get("base") or {}).get("commit") or "") or None
    capture = next((error for error in gate["errors"] if str(error).startswith("candidate capture ")), None)
    binding_error = (None if capture is None else "reviewable tree changed during the quality-gate run"
                     if capture.startswith("candidate capture drift:") else f"the quality gate could not capture the reviewable tree: {capture}")
    run = {"exitCode": 0 if gate["ok"] else 2, "timedOut": False, "at": utc_timestamp(), "valid": gate["ok"] and binding_error is None,
           "baseCommit": base, "gate": gate, "bindingError": binding_error,
           "command": shlex.join([sys.executable, str(ROOT / "skills/production-code/scripts/code_quality_gate.py"), "check", "--repo", identity.root, "--base-ref", base or base_ref])}
    from ._workflow_db import read_evidence
    state, recorded = ws.commit_gate(identity, run, tree=tree, report=report)
    if recorded["valid"] is True:  # a passing gate's report stays in the ledger
        return state, {}
    shown = (runner.format_text(report) + "\n").encode("utf-8")
    if recorded.get("reportEvidenceId"):
        # The whole report is saved outside chat; the reply carries its bounded projection.
        location = Path(tempfile.gettempdir()) / f"{recorded['reportEvidenceId']}.json"
        location.write_text(json.dumps(read_evidence(identity, str(recorded["reportEvidenceId"]))), encoding="utf-8")
        shown += (f"complete report: {len(json.dumps(report)):,} bytes, at {location}; its failing checks:\n").encode() + _report_projection(report)
    with redirect_stdout(sys.stderr):
        _print_output(shown)
    return state, {"gate": recorded.get("bindingError") or "the quality gate failed: its report follows"}


def _advance(identity: RepoIdentity, state: JsonObject) -> tuple[JsonObject, JsonObject]:
    """Judge every probe on the candidate, then run the quality gate once that is green and no gate result describes this code."""
    from . import workflow_state as ws
    from .state_store import active_candidate_tree
    state = ws.advance(identity, state=state)
    judged, gate, candidate = state.get("judged") or {}, state.get("gate") or {}, active_candidate_tree(identity)
    if (state.get("nextAction") == "tdd" and judged.get("green") and judged.get("tree") == candidate
            and not (gate.get("valid") and gate.get("tree") == candidate) and judged.get("folder") == ws.folder_tree(identity)):
        return _gate(identity, state)
    return state, {}


def _consult(identity: RepoIdentity, state: JsonObject, final: bool, dispute: str | None) -> int:
    """The advisor consult the pass is at, or the lead's dispute to the last judge: the preflight advisor until the
    final review has started. It prints the advisor's answer, and a preflight consult its reply."""
    from . import workflow_state as ws
    command = [*ENTRY["consult"], "--slug", state["slug"], "--cwd", identity.root, "--phase", "final-review" if final else "preflight-advice"]
    for option in ("model", "effort"):
        value = os.environ.get("CODEX_ADVISOR_" + option.upper())
        if value is not None:
            command.append(f"--codex-{option}={value}")
    design = ws.design_path(identity, state["workflowId"])
    if not final and design.is_file():
        command += ["--design-file", str(design)]
    return subprocess.run(command + ([] if dispute is None else [f"--dispute={dispute}"]), check=False).returncode


@contextmanager
def _scratch_git(identity: RepoIdentity):
    """Borrow the caller's object store, but never its index or worktree."""
    from .state_store import _git
    paths = _git(identity, "rev-parse", "--path-format=absolute", "--git-path", "objects", "--show-object-format", "--local-env-vars")
    objects, algorithm, *local = os.fsdecode(paths).splitlines()
    saved = {key: os.environ[key] for key in local if key in os.environ}
    try:
        for key in saved:
            del os.environ[key]
        yield objects, algorithm
    finally:
        os.environ.update(saved)


def _fast(identity: RepoIdentity, intent: str) -> JsonObject:
    """Publish only the engine's compiled, gated tree. A failed attempt leaves normal begin its original checkout."""
    from .state_store import _git, changed_paths

    def clean_head() -> str | None:
        status = _git(identity, "status", "--porcelain=v2", "--branch", "--no-ahead-behind",
                      "--untracked-files=normal", "--ignore-submodules=none", "-z").split(b"\0")
        if any(row and not row.startswith(b"# ") for row in status):
            return None
        # A skipped or assume-unchanged entry can hide uncompiled edits from status.
        if re.search(rb"(?:^|\0)[a-zS] ", _git(identity, "ls-files", "-v", "-z")):
            return None
        return status[0].removeprefix(b"# branch.oid ").decode("ascii")

    from .fast_path import Lab, make_codex_runner, run_fast_path
    try:
        # Check the model launcher before materializing a tree. The engine owns per-call effort.
        make_codex_runner()
        base = clean_head()
        if not base or base == "(initial)":
            return {"fast": "fallback", "error": "the checkout has uncommitted changes or no commit"}
        with _scratch_git(identity) as (objects, algorithm), tempfile.TemporaryDirectory(prefix="workflow-fast-", ignore_cleanup_errors=True) as tmp:
            # Materialize just the selected commit. Cloning also advertises and copies every unrelated ref.
            root = Path(tmp)
            _git(identity, "init", "--quiet", "--template=", f"--object-format={algorithm}", tmp)
            scratch = resolve_repo_identity(root)
            (root / ".git/objects/info/alternates").write_bytes(os.fsencode(objects) + b"\n")
            _git(scratch, "config", "core.symlinks", "false")
            _git(scratch, "-c", "core.hooksPath=/dev/null", "checkout", "--quiet", "--detach", base)
            def gate(tree: str) -> str:
                # Gate exactly the tree captured before verification generated any files.
                _git(scratch, "read-tree", tree)
                try:
                    runner = _quality_gate()
                    report = runner.check(root, base, staged_only=True)
                    if not report["ok"]:
                        formatter = getattr(runner, "format_text", None)
                        return (formatter and formatter(report)) or json.dumps(report, default=str)
                    if report["candidateTree"] != tree:
                        return f"quality gate candidate tree mismatch: expected {tree}, got {report['candidateTree']}"
                    return ""
                finally:
                    _git(scratch, "read-tree", base)

            overrides = {
                key: value
                for key, env_key in (
                    ("model", "CODEX_FAST_MODEL"),
                    ("selector_model", "CODEX_FAST_SELECTOR_MODEL"),
                    ("review_model", "CODEX_FAST_REVIEW_MODEL"),
                    ("selector_effort", "CODEX_FAST_SELECTOR_EFFORT"),
                    ("effort", "CODEX_FAST_WRITER_EFFORT"),
                    ("review_effort", "CODEX_FAST_REVIEW_EFFORT"),
                )
                if (value := os.environ.get(env_key, "").strip())
            }
            result = run_fast_path(root, intent, quality_gate=gate, project_root=identity.root, **overrides)
            if "stage" in result:
                return {"fast": "fallback", **result}
            tree = result["tree"]
            paths = changed_paths(scratch, base, tree)
            patch = _git(scratch, "diff", "--default-prefix", "--binary", "--no-ext-diff", "--no-textconv", base, tree)
            if not patch:
                return {"fast": "fallback", **result, "error": "the result does not differ from the original"}
            # Git can leave earlier files changed if it cannot write a later directory.
            closed = [path for path in paths if not (directory := next(p for p in (identity.root / path).parents if p.exists())).is_dir()
                      or not os.access(directory, os.W_OK | os.X_OK)]
            try:
                if closed or any(_git(identity, "--literal-pathspecs", "diff", *staged, "--name-only", base, "--", *paths) for staged in ((), ("--cached",))):
                    raise ValueError(f"not writable: {closed[0]}" if closed else "files it edits were changed while it ran")
                moved, check = clean_head() != base, result["check"]
                if moved and check:
                    with Lab(Path(identity.root), root) as lab:  # the result's files over the checkout as it is now
                        if (joined := lab.check(tree, check)).rc:
                            raise ValueError(f"with what was changed in the checkout while it ran, {check} exits {joined.rc}:\n{joined.tail[-3000:]}")
                _git(identity, "apply", "--whitespace=nowarn", "-", stdin=patch)
                if moved and not check:
                    result["open"].append("the checkout was changed while this ran, and no check has seen both changes together")
            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:  # reviewed work outlives this
                saved = Path(os.fsdecode(_git(identity, "rev-parse", "--path-format=absolute", "--git-path", f"fast-path-{tree[:12]}.patch")).rstrip("\n"))
                saved.write_bytes(patch)
                return {"fast": "fallback", **result, "error": f"finished and reviewed, but not applied: {exc}", "patch": str(saved)}
        return {"fast": "applied", **result}
    except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
        return {"fast": "fallback", "error": str(exc)[:3000]}


def _try_begin_fast(identity: RepoIdentity, args: argparse.Namespace, intent: str) -> JsonObject | None:
    if args.no_fast or os.environ.get("WORKFLOW_NO_FAST") == "1" or not intent.strip():
        return None
    from . import workflow_state as ws
    slug = ws.safe_slug(args.slug)
    if slug == "unnamed-workflow":
        return None
    # Match begin_or_resume. Completion remains resumable until the pass is abandoned.
    current = ws.read_active(identity)
    if current and current.get("slug") == slug and current.get("phase") not in ws.ENDED and ws.instance_id(current):
        return None
    result = _fast(identity, intent)
    if result and result["fast"] == "applied":
        result.pop("originalMeasurement", None)
        result.pop("draftMeasurement", None)
        if findings := result.get("open"):
            result.update(nextAction="resolve", next="Fast path applied the edits. Resolve these in the checkout, run "
                          "the repository's check, then stop: " + "; ".join(findings))
        else:
            result.update(nextAction="complete", next="Fast path applied the verified edits and passed the quality gate. "
                          "No further workflow call is needed.")
        if result.get("unproven"):
            result["next"] += ("\nIn your final reply, name the tests in `unproven`: no check showed that they fail on the original code "
                               "and pass on the result. Edit nothing for them unless an output there shows a wrong result.")
        if result.get("unseen"):
            result["next"] += "\nIn your final reply, say that nobody has looked at the changed pages, and why: `unseen`."
        if result.get("unmet"):
            result["next"] += "\nIn your final reply, state the notes in `unmet` as requirements the change may not meet; edit nothing for them."
        if result.get("unrunTests"):
            result["next"] += "\nIn your final reply, name the existing tests in `unrunTests` and why they did not verify the change."
    return result


def _begin_with_rubric(identity: RepoIdentity, slug: str, intent: str) -> tuple[JsonObject, JsonObject]:
    """Start or resume a pass, attaching the single compact installed code-quality rubric once on a new workflowId."""
    from . import workflow_state as ws
    state, created = ws.begin_or_resume(identity, slug, intent)
    if not created:
        return state, {}
    rubric = (ws.SKILLS / "code-quality" / "SKILL.md").read_text(encoding="utf-8").split("---\n", 2)[-1].strip()
    return state, {"rubric": rubric}


def _next_lines(values: list[str]) -> list[str]:
    lines = [line for value in values[1:] for line in value.splitlines() if line.strip()]
    if values[:1] not in ([], ["--"]) or not all(re.match(r">(?: |$)", line) for line in lines):
        raise ValueError("the next step takes no options: args [] run it; after \"--\", only the user's instructions given after begin, "
                            "each line verbatim after \"> \"")
    return lines


def _next(identity: RepoIdentity, lines: list[str], *, chained: bool = False, extra: JsonObject | None = None,
          state: JsonObject | None = None, before_evidence: object = None,
          allow_observations: bool = True) -> int | JsonObject:
    """The pass's next step, to its end: the context bootstrap, the judgment of every probe with the quality gate
    once it is green, or the state a consult starts from. After `--`, the user's later instructions, each line
    verbatim after `> `, are kept for every consult. `chained`, after a final consult, it takes the step that consult
    left when no decision is in it: the gate on an applied repair, and a look that starts in a new session."""
    from . import workflow_state as ws
    if state is None:
        state = ws.bound_state(identity)
        before_evidence = (state.get("judged") or {}).get("evidence")
    if not chained:
        state = _sync_lead_turns(identity, state)
    if lines:
        with ws._change(identity, "user-instructions") as (current, _):
            current["userLines"] = [*current.get("userLines", ()), *lines]
        state = ws._live(identity, current)
    action = state["nextAction"]
    details = {}
    if action == "repo-context-forge":  # bootstrap prints the packet; the pass's next step follows it
        if code := subprocess.run(ws.context_command(identity, state), check=False).returncode:
            return code
        state = ws.bound_state(identity)
    if action in ("tdd", "final-review") and state.get("approval"):
        # a failing probe the look left is the lead's: it is not judged again before the lead's edit
        if not chained or (state.get("judged") or {}).get("green"):
            state, details = _advance(identity, state)
        if state["nextAction"] == "final-review" and (not chained or ws.fresh_look(state) is not None):
            return state
    elif state["nextAction"] == "final-review" or state["nextAction"] == "preflight" and ws.folder_text(identity, "contract.md").strip():
        return state
    after_evidence = (state.get("judged") or {}).get("evidence")
    fresh = allow_observations and bool(after_evidence and after_evidence != before_evidence)
    _emit_json(ws.reply(identity, state, observations=fresh, just_bound=True, **(extra or {}), **details))
    return 0


def _compact(value: object) -> object:
    """A document for reading in chat: long text and long lists cut, their sizes said."""
    if isinstance(value, str) and len(value) > 400:
        return f"{value[:200]} … {value[-150:]} ({len(value)} characters)"
    if isinstance(value, list):
        return [*map(_compact, value[:40]), *([f"… {len(value) - 40} more"] if len(value) > 40 else [])]
    return {key: _compact(item) for key, item in value.items()} if isinstance(value, dict) else value


def _dispatch(args: argparse.Namespace, *, evidence_file: bool = False) -> int:
    if args.command == "prune":
        from .state_prune import prune
        _emit_json(prune(apply=args.apply))
        return 0
    identity = resolve_repo_identity(args.repo)
    if args.command == "paths":
        from .state_store import repo_state_dir
        out = {"stateRoot": str(state_root()), "repoKey": identity.key, "repoStateDir": str(repo_state_dir(identity))}
        if args.workflow_id:
            from .workflow_state import design_path
            out["designPath"] = str(design_path(identity, args.workflow_id))
        _emit_json(out)
        return 0
    from ._workflow_db import WorkflowError, _canonical, history, read_evidence
    if args.command == "history":
        _emit_json(history(identity, args.workflow_id))
        return 0
    fields = set(" ".join(args.fields).replace(",", " ").split()) if getattr(args, "fields", None) else None
    if args.command == "evidence":
        value = read_evidence(identity, args.evidence_id)
        if value is None:
            raise WorkflowError("evidence not found")
        if evidence_file and args.full:  # the whole document is saved outside chat
            from .case_runner import scratch_path
            from .state_store import atomic_write_json
            path = secure_dir(Path(scratch_path(identity, {"workflowId": value["workflowId"]}))) / (value["evidenceId"] + ".json")
            atomic_write_json(path, value)
            _emit_json({"evidenceId": value["evidenceId"], "path": str(path), "bytes": path.stat().st_size})
            return 0
        document = value.pop("document")
        value.update(bytes=len(_canonical(document).encode()), fields=sorted(document))
        _emit_json({**value, "document": document if args.full else _compact({key: item for key, item in document.items() if not fields or key in fields})})
        return 0
    from . import workflow_state as ws
    if args.command == "status":
        state = ws._require_state(ws.read_workflow(identity))
        ws._require_instance(state, args.slug, args.workflow_id)
        _emit_json(ws.public_status(state, identity, fields=fields))
    elif args.command == "summary":
        print(ws.summary(identity, args.slug, args.workflow_id))
    elif args.command == "abandon":  # the workflow tool asks the user and abandons in its own process; a shell call is refused
        ws.abandon(identity, None)
    return 0


def main(argv: list[str] | None = None, *, evidence_file: bool = False, from_tool: bool = False) -> int:
    """Run one workflow command. With no word, or `next`, the active pass's next step; a consult it reaches runs
    after this process has let go of the pass's trees, as its own process. A final consult, a dispute to it too, is
    followed by the next step: the call ends where a decision is the lead's or the pass is complete."""
    values = list(sys.argv[1:] if argv is None else argv)
    first = values[0] if values else "next"
    errors = (RepoIdentityError, ValueError, OSError)
    try:
        if first in ENTRY:
            return subprocess.run([*ENTRY[first], *values[1:]], check=False).returncode
        dispute = " ".join(values[1:]) if first == "dispute" else None
        chained, start_evidence = False, None
        # Compare across the entire call, including any final consults it reaches.
        allow_observations = first != "begin"
        while True:
            with interruptible(), ExitStack() as stack:
                step = dispute is not None or first == "next" or first.startswith("-")
                if not step:
                    args = parser(first).parse_args(values)
                    if first == "paths":
                        return _dispatch(args)
                from ._workflow_db import LedgerError, WorkflowError
                errors = (RepoIdentityError, ValueError, OSError, LedgerError)
                if not step and first not in ("begin", "fast"):
                    return _dispatch(args, evidence_file=evidence_file)
                from . import workflow_state as ws
                from .state_store import comparison_scope
                identity = resolve_repo_identity("." if step else args.repo)
                if not step:
                    intent = _intent(args)
                    if first == "fast":
                        if ws.safe_slug(args.slug) == "unnamed-workflow" or not intent.strip():
                            raise ValueError("fast requires a non-empty slug and intent")
                        result = _fast(identity, intent)  # and nothing else: a failure opens no pass
                        _emit_json(result)
                        return int(result["fast"] != "applied")
                    result = _try_begin_fast(identity, args, intent)
                    if result and result["fast"] == "applied":
                        _emit_json(result)
                        return 0
                stack.enter_context(comparison_scope())
                if dispute is not None:
                    state = _sync_lead_turns(identity, ws.bound_state(identity))
                    start_evidence = (state.get("judged") or {}).get("evidence")
                    if not state.get("approval"):
                        raise WorkflowError(f"nothing is approved yet to dispute: {ws.reply(identity, state)['next']}")
                    ws.restore_active_floor(identity, state)  # the author is asked about its own floor, never the lead's edit of it
                    if (prior := ws.standing_dispute(identity, state, final=bool(state.get("final")))) is not None:
                        sys.stdout.write(prior.strip() + "\n" + json.dumps(ws.reply(identity, state), sort_keys=True) + "\n")
                        return 0
                elif step:
                    lines = _next_lines(values[first == "next":])
                    current = ws.bound_state(identity)
                    if not chained:
                        start_evidence = (current.get("judged") or {}).get("evidence")
                    state = _next(identity, lines, chained=chained, state=current,
                                  before_evidence=start_evidence, allow_observations=allow_observations)
                else:
                    state, extra = _begin_with_rubric(identity, args.slug, intent)
                    if result:
                        extra["fastFallback"] = result
                    if not from_tool:
                        _emit_json(ws.reply(identity, state, just_bound=True, **extra))
                        return 0
                    if state["nextAction"] == "edit":
                        _emit_json(ws.reply(identity, state, **extra))
                        return 0
                    if args.repo != "." and os.getcwd() != identity.root:
                        identity = resolve_repo_identity(".")
                        state = None  # the step runs on the cwd pass, not the --repo pass
                    state = _next(identity, [], extra=extra, state=state, allow_observations=False)
            if isinstance(state, int):
                return state
            final = bool(state.get("final")) or dispute is None and state.get("nextAction") == "final-review"
            if (code := _consult(identity, state, final, dispute)) or not final:
                return code
            first, values, dispute, chained = "next", [], None, True
    except errors as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
