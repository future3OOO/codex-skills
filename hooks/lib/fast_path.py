#!/usr/bin/env python3
"""Two-call tool-less fast-path engine atop ``structured_patch``.

Pipeline:
1. ``build_outline`` — stdlib AST walk of tracked Python files (compact signatures + spans).
2. Call 1 (Selector) — 1 tool-less model request returning ``path:start-end`` ranges.
3. ``extract_ranges`` — mechanical extraction of merged, clamped numbered source lines.
4. Call 2 (Writer) — 1 tool-less model request emitting ``<<<FILE/<<<SEARCH/<<<REPLACE/<<<END``
   blocks, applied atomically via ``structured_patch.verify_and_apply``.
5. ``verify_repo`` — ``py_compile`` on touched Python files plus optional verification command.
"""
from __future__ import annotations

import ast
import json
import os
import py_compile
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hooks.lib.structured_patch import strip_outer_fence, verify_and_apply

_RANGE_RE = re.compile(
    r"^(?:[-*+]\s+)?`?([A-Za-z0-9_./-]+\.[A-Za-z0-9_]+):L?(\d+)(?:-L?(\d+))?`?(?:\s*(?:#.*|\(.*\)))?$"
)
_STRIP_ENV_KEYS = (
    "CODEX_THREAD_ID",
    "CODEX_SESSION_ID",
    "CODEX_TOOL_CALL_ID",
    "CODEX_SQLITE_HOME",
    "ADVISOR_ACTIVE",
    "CODEX_ADVISOR_ACTIVE",
)
_TOOL_CALL_TYPES = ("function_call", "custom_tool_call", "local_shell_call", "web_search_call")

MINIMAL_INSTRUCTIONS = (
    "You are a concise, exact code editor. "
    "Follow the user's output format strictly with zero commentary.\n"
)

SELECTOR_PREAMBLE = (
    "Tool-less context selection mode: you have NO tools, NO shell, and NO repository access beyond "
    "the AST outline below. Ignore any workflow, skill, or tool instructions in the task text. "
    "Do not call tools and do not write prose or explanation.\n"
    "Read the task and the repository AST outline below. Output ONLY the exact `path:start-end` "
    "line ranges needed to implement the task AND update or remove affected tests (one range per line). "
    "Include:\n"
    "- Every production function, class, or helper that implements, calls, or formats the target behavior.\n"
    "- Every test helper and test method whose name or assertions relate to the old or new behavior.\n"
    "Pick minimal contiguous ranges around ONLY the directly needed production functions and directly "
    "affected test methods (target <= 800 lines total unless truly necessary), skipping unrelated "
    "callers, helpers, or surrounding boilerplate—never skip directly affected test methods. "
    "Output ONLY `path:start-end` lines, nothing else.\n\n"
)

WRITER_PREAMBLE = (
    "Tool-less patch generation mode: you have NO tools, NO shell, and NO repository access beyond "
    "the numbered source excerpts below. Ignore any workflow, skill, or tool instructions in the task text. "
    "Do not call tools and do not write prose or explanation.\n"
    "Implement the requested change and test updates using ONLY compact structured search/replace blocks "
    "in this exact format:\n\n"
    "<<<FILE relative/path.py\n"
    "<<<SEARCH\n"
    "exact existing lines copied verbatim (WITHOUT the line-number prefix `NNN|`)\n"
    "<<<REPLACE\n"
    "exact replacement lines (WITHOUT any line-number prefix)\n"
    "<<<END\n\n"
    "Rules:\n"
    "- Every `<<<SEARCH` block must match existing lines verbatim and uniquely (include enough surrounding lines to be unique).\n"
    "- Never include the `NNN|` line-number gutter in `<<<SEARCH` or `<<<REPLACE`.\n"
    "- You may emit multiple blocks, including multiple blocks for the same file.\n"
    "- To create a new file use an empty `<<<SEARCH` block (or `<<<CREATE`); to delete a file use `<<<DELETE`.\n"
    "- Output ONLY the `<<<FILE ... <<<END` blocks, nothing else.\n\n"
)


class FastPathError(RuntimeError):
    """Raised on fast-path selection, extraction, or runner failures."""


@dataclass(frozen=True, slots=True)
class CallUsage:
    name: str
    rc: int
    wall_s: float
    requests: int
    tool_calls: int
    total_tokens: int
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    uncached_tokens: int
    reply: str
    base_instructions_bytes: int = 0
    rollout_files: tuple[str, ...] = ()
    stderr: str = ""


ModelRunner = Callable[[str, str, Path], CallUsage]


def _tracked_python_files(root: Path) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files", "--", "*.py"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        return sorted(p for p in proc.stdout.splitlines() if p and (root / p).is_file())
    return sorted(
        p.relative_to(root).as_posix()
        for p in root.rglob("*.py")
        if ".git" not in p.parts and "__pycache__" not in p.parts and p.is_file()
    )


def _format_args(args: ast.arguments, *, in_class: bool = False) -> str:
    pos = [a.arg for a in args.posonlyargs]
    reg = [a.arg for a in args.args]
    if in_class and not pos and reg and reg[0] == "self":
        reg = reg[1:]
    parts = list(pos)
    if pos:
        parts.append("/")
    parts.extend(reg)
    if args.vararg:
        parts.append("*" + args.vararg.arg)
    elif args.kwonlyargs:
        parts.append("*")
    parts.extend(a.arg for a in args.kwonlyargs)
    if args.kwarg:
        parts.append("**" + args.kwarg.arg)
    return ",".join(parts)


def build_outline(repo_root: str | os.PathLike[str]) -> str:
    """Build a compact AST outline (signatures + line spans, no bodies) of tracked Python files."""
    root = Path(repo_root).resolve(strict=True)
    out: list[str] = []

    def emit(nodes: Sequence[ast.stmt], indent: str, in_class: bool = False) -> None:
        for node in nodes:
            if isinstance(node, ast.ClassDef):
                start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                end = node.end_lineno or node.lineno
                out.append(f"{indent}class {node.name} {start}-{end}")
                emit(node.body, indent + " ", True)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                start = min([node.lineno, *(d.lineno for d in node.decorator_list)])
                end = node.end_lineno or node.lineno
                kw = "async def " if isinstance(node, ast.AsyncFunctionDef) else ("" if in_class else "def ")
                sig = _format_args(node.args, in_class=in_class)
                sig_str = f"({sig})" if sig else ""
                out.append(f"{indent}{kw}{node.name}{sig_str} {start}-{end}")

    for rel in _tracked_python_files(root):
        src = (root / rel).read_text(encoding="utf-8", errors="replace")
        nlines = len(src.splitlines())
        try:
            tree = ast.parse(src, filename=rel)
        except SyntaxError:
            out.append(f"# {rel} {nlines} [syntax-error]")
            continue
        out.append(f"# {rel} {nlines}")
        emit(tree.body, "")

    return ("\n".join(out) + "\n") if out else ""


def _safe_rel_path(raw: str) -> str | None:
    posix = raw.strip().replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    if not posix or posix.startswith("/") or "\x00" in posix:
        return None
    parts = PurePosixPath(posix).parts
    if not parts or any(part in ("", ".", "..") for part in parts) or parts[0] == ".git":
        return None
    return "/".join(parts)


def parse_ranges(text: str) -> list[tuple[str, int, int]]:
    """Strictly parse ``path:start-end`` (or ``path:line``) range lines from selector output."""
    cleaned = strip_outer_fence(text)
    parsed: list[tuple[str, int, int]] = []
    for raw in cleaned.splitlines():
        line = raw.strip()
        if not line:
            continue
        m = _RANGE_RE.match(line)
        if not m:
            continue
        rel = _safe_rel_path(m.group(1))
        if rel is None:
            continue
        start = int(m.group(2))
        end = int(m.group(3)) if m.group(3) is not None else start
        if end < start:
            start, end = end, start
        parsed.append((rel, start, end))
    return parsed


def normalize_ranges(
    repo_root: str | os.PathLike[str],
    ranges: Sequence[tuple[str, int, int]],
    *,
    max_total_lines: int = 4000,
) -> list[tuple[str, int, int]]:
    """Validate paths against ``repo_root``, clamp to file lengths, merge overlaps, and cap lines."""
    root = Path(repo_root).resolve(strict=True)
    grouped: dict[str, list[tuple[int, int]]] = {}
    line_counts: dict[str, int] = {}
    file_order: list[str] = []

    for raw_path, start, end in ranges:
        rel = _safe_rel_path(raw_path)
        if rel is None:
            continue
        target = root / rel
        try:
            resolved = target.resolve(strict=True)
            resolved.relative_to(root)
        except (OSError, ValueError):
            continue
        if not resolved.is_file():
            continue
        if rel not in line_counts:
            line_counts[rel] = len(resolved.read_text(encoding="utf-8", errors="replace").splitlines())
            grouped[rel] = []
            file_order.append(rel)
        total = line_counts[rel]
        if total == 0:
            continue
        s = max(1, min(start, total))
        e = max(s, min(end, total))
        grouped[rel].append((s, e))

    merged: list[tuple[str, int, int]] = []
    remaining = max(1, max_total_lines)
    for rel in file_order:
        spans = sorted(grouped[rel])
        collapsed: list[tuple[int, int]] = []
        for s, e in spans:
            if collapsed and s <= collapsed[-1][1] + 1:
                collapsed[-1] = (collapsed[-1][0], max(collapsed[-1][1], e))
            else:
                collapsed.append((s, e))
        for s, e in collapsed:
            if remaining <= 0:
                break
            span_len = e - s + 1
            if span_len > remaining:
                e = s + remaining - 1
                span_len = remaining
            merged.append((rel, s, e))
            remaining -= span_len
    return merged


def extract_ranges(
    repo_root: str | os.PathLike[str],
    ranges: Sequence[tuple[str, int, int]],
    *,
    max_total_lines: int = 4000,
) -> tuple[str, list[tuple[str, int, int]]]:
    """Extract exact numbered source lines for normalized ranges; returns ``(text, normalized)``."""
    root = Path(repo_root).resolve(strict=True)
    normalized = normalize_ranges(root, ranges, max_total_lines=max_total_lines)
    if not normalized:
        raise FastPathError("no valid repository ranges selected")

    file_lines: dict[str, list[str]] = {}
    chunks: list[str] = []
    for rel, start, end in normalized:
        if rel not in file_lines:
            file_lines[rel] = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        lines = file_lines[rel]
        body = [f"{ln}|{lines[ln - 1]}" for ln in range(start, end + 1)]
        chunks.append(f"=== {rel}:{start}-{end} ===\n" + "\n".join(body))
    return "\n\n".join(chunks) + "\n", normalized


def parse_rollout_usage(rollout_path: Path) -> dict[str, int]:
    """Extract exact request, tool-call, and token counts from a Codex rollout JSONL."""
    requests = 0
    tool_calls = 0
    base_instructions_bytes = 0
    last_usage: dict[str, int] | None = None
    for line in rollout_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        payload = ev.get("payload") or {}
        etype = ev.get("type")
        if etype == "session_meta":
            bi = payload.get("base_instructions")
            bi_text = bi.get("text", "") if isinstance(bi, dict) else (bi if isinstance(bi, str) else "")
            base_instructions_bytes = len(bi_text.encode("utf-8"))
        elif etype == "response_item" and payload.get("type") in _TOOL_CALL_TYPES:
            tool_calls += 1
        elif etype == "event_msg" and payload.get("type") == "token_count":
            tu = (payload.get("info") or {}).get("total_token_usage")
            if tu and tu != last_usage:
                requests += 1
                last_usage = tu
    inp = int(last_usage.get("input_tokens", 0)) if last_usage else 0
    cached = int(last_usage.get("cached_input_tokens", 0)) if last_usage else 0
    out = int(last_usage.get("output_tokens", 0)) if last_usage else 0
    tot = int(last_usage.get("total_tokens", 0)) if last_usage else 0
    return {
        "requests": requests,
        "tool_calls": tool_calls,
        "total_tokens": tot,
        "input_tokens": inp,
        "cached_input_tokens": cached,
        "output_tokens": out,
        "uncached_tokens": inp - cached + out,
        "base_instructions_bytes": base_instructions_bytes,
    }


def _resolve_binary(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    local = Path.home() / ".local" / "bin" / name
    if local.is_file():
        return str(local)
    raise FastPathError(f"required binary not found: {name}")


def _disabled_skills_config() -> str | None:
    """Build documented ``skills.config`` entries disabling host skills for tool-less runs."""
    names: set[str] = set()
    for root in (Path.home() / ".agents" / "skills", Path.home() / ".codex" / "skills"):
        if not root.is_dir():
            continue
        for skill_md in root.rglob("SKILL.md"):
            name = skill_md.parent.name
            try:
                for line in skill_md.read_text(encoding="utf-8", errors="replace").splitlines()[:15]:
                    if line.startswith("name:"):
                        parsed = line.split(":", 1)[1].strip().strip("\"'")
                        if parsed:
                            name = parsed
                        break
            except OSError:
                pass
            if name:
                names.add(name)
    if not names:
        return None
    return "skills.config=[" + ",".join(f"{{name={json.dumps(n)},enabled=false}}" for n in sorted(names)) + "]"


def make_codex_runner(
    *,
    model: str = "gpt-6.3-astra",
    effort: str = "low",
    mask_paths: Sequence[str | os.PathLike[str]] = (),
    timeout_s: int = 300,
) -> ModelRunner:
    """Build an isolated tool-less ``codex exec`` runner with optional ``bwrap`` read-only masks."""
    codex_bin = _resolve_binary("codex")
    active_masks = [str(Path(p)) for p in mask_paths if Path(p).exists()]
    bwrap_bin = _resolve_binary("bwrap") if active_masks else None
    auth_src = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")) / "auth.json"
    if not auth_src.is_file():
        auth_src = Path.home() / ".codex" / "auth.json"
    if not auth_src.is_file():
        raise FastPathError(f"codex auth.json not found at {auth_src}")

    def _run(name: str, prompt: str, call_dir: Path) -> CallUsage:
        ch = call_dir / "codex-home"
        empty_cwd = call_dir / "empty-cwd"
        mask_dir = call_dir / "empty-mask"
        for d in (ch, ch / "sessions", ch / "skills", empty_cwd, mask_dir):
            d.mkdir(parents=True, exist_ok=True)

        auth_dst = ch / "auth.json"
        if not auth_dst.exists():
            os.symlink(str(auth_src), str(auth_dst))
        (ch / "hooks.json").write_text('{"hooks": {}}\n', encoding="utf-8")
        instr_path = ch / "instructions.md"
        instr_path.write_text(MINIMAL_INSTRUCTIONS, encoding="utf-8")
        (ch / "config.toml").write_text(
            f'model = "{model}"\n'
            f'model_reasoning_effort = "{effort}"\n'
            'approval_policy = "never"\n'
            'sandbox_mode = "read-only"\n'
            'web_search = "disabled"\n'
            'suppress_unstable_features_warning = true\n'
            '\n[features]\n'
            'apps = false\n'
            'plugins = false\n'
            'goals = false\n'
            'image_generation = false\n'
            'view_image = false\n'
            'sleep_tool = false\n'
            'shell_tool = false\n'
            'unified_exec = false\n'
            'browser_use = false\n'
            'computer_use = false\n'
            'web_search_request = false\n'
            'memories = false\n'
            f'\n[projects."{empty_cwd}"]\ntrust_level = "trusted"\n',
            encoding="utf-8",
        )
        (call_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        out_msg = call_dir / "reply.txt"

        env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV_KEYS}
        env["CODEX_HOME"] = str(ch)

        override_opts = [
            f"model_instructions_file={json.dumps(str(instr_path))}",
            "skills.bundled.enabled=false",
            "include_collaboration_mode_instructions=false",
            'features.multi_agent_v2={disable_native_tools=true,root_agent_usage_hint_text="",multi_agent_mode_hint_text=""}',
            "tools.experimental_request_user_input={enabled=false}",
            "features.memories=false",
            "features.plugins=false",
            "features.apps=false",
            "features.goals=false",
            "features.image_generation=false",
            "features.view_image=false",
            "features.sleep_tool=false",
        ]
        disabled_skills = _disabled_skills_config()
        if disabled_skills is not None:
            override_opts.append(disabled_skills)
        codex_cmd = [
            codex_bin, "--no-daemon", "exec",
            "-m", model,
            "-c", f'model_reasoning_effort="{effort}"',
            "-c", "check_for_update_on_startup=false",
            *[arg for opt in override_opts for arg in ("-c", opt)],
            "-s", "read-only",
            "--skip-git-repo-check",
            "--disable", "shell_tool",
            "--disable", "unified_exec",
            "-C", str(empty_cwd),
            "-o", str(out_msg),
            "-",
        ]
        if bwrap_bin is not None:
            cmd = [bwrap_bin, "--die-with-parent", "--dev-bind", "/", "/"]
            for masked in active_masks:
                cmd.extend(["--ro-bind", str(mask_dir), masked])
            cmd.extend(["--chdir", str(empty_cwd), "--", *codex_cmd])
        else:
            cmd = codex_cmd

        t0 = time.monotonic()
        proc = subprocess.run(
            cmd,
            input=prompt,
            env=env,
            cwd=str(empty_cwd),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        wall_s = round(time.monotonic() - t0, 2)
        (call_dir / "exec.stdout").write_text(proc.stdout, encoding="utf-8")
        (call_dir / "exec.stderr").write_text(proc.stderr, encoding="utf-8")
        reply = out_msg.read_text(encoding="utf-8") if out_msg.is_file() else ""

        rollouts = sorted((ch / "sessions").rglob("rollout-*.jsonl"), key=lambda p: p.stat().st_mtime)
        agg = {
            "requests": 0, "tool_calls": 0, "total_tokens": 0,
            "input_tokens": 0, "cached_input_tokens": 0,
            "output_tokens": 0, "uncached_tokens": 0,
        }
        base_instr_bytes = 0
        for rl in rollouts:
            u = parse_rollout_usage(rl)
            for key in agg:
                agg[key] += u[key]
            base_instr_bytes = max(base_instr_bytes, u["base_instructions_bytes"])
        return CallUsage(
            name=name,
            rc=proc.returncode,
            wall_s=wall_s,
            requests=agg["requests"],
            tool_calls=agg["tool_calls"],
            total_tokens=agg["total_tokens"],
            input_tokens=agg["input_tokens"],
            cached_input_tokens=agg["cached_input_tokens"],
            output_tokens=agg["output_tokens"],
            uncached_tokens=agg["uncached_tokens"],
            reply=reply,
            base_instructions_bytes=base_instr_bytes,
            rollout_files=tuple(str(r) for r in rollouts),
            stderr=proc.stderr[-500:] if proc.returncode != 0 else "",
        )

    return _run


def verify_repo(
    repo_root: str | os.PathLike[str],
    touched_files: Sequence[str],
    *,
    verify_cmd: str | None = None,
    verify_timeout_s: int = 30,
) -> dict[str, object]:
    """Run ``py_compile`` on touched Python files plus an optional verification command."""
    root = Path(repo_root).resolve(strict=True)
    py_ok = True
    py_err = ""
    for rel in touched_files:
        if not rel.endswith(".py"):
            continue
        target = root / rel
        if not target.is_file():
            continue
        try:
            py_compile.compile(str(target), doraise=True)
        except py_compile.PyCompileError as exc:
            py_ok = False
            py_err = str(exc)
            break

    verify_rc: int | None = None
    verify_output = ""
    if py_ok and verify_cmd:
        try:
            proc = subprocess.run(
                verify_cmd,
                shell=True,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=verify_timeout_s,
                check=False,
            )
            verify_rc = proc.returncode
            verify_output = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1000:]
        except subprocess.TimeoutExpired as exc:
            verify_rc = 124
            verify_output = f"verify_cmd timed out after {verify_timeout_s}s: {exc}"

    return {
        "py_compile_ok": py_ok,
        "py_compile_error": py_err,
        "verify_rc": verify_rc,
        "verify_output": verify_output,
    }


def _call_summary(call: CallUsage) -> dict[str, object]:
    return {
        "name": call.name,
        "rc": call.rc,
        "wall_s": call.wall_s,
        "requests": call.requests,
        "tool_calls": call.tool_calls,
        "total_tokens": call.total_tokens,
        "input_tokens": call.input_tokens,
        "cached_input_tokens": call.cached_input_tokens,
        "output_tokens": call.output_tokens,
        "uncached_tokens": call.uncached_tokens,
        "base_instructions_bytes": call.base_instructions_bytes,
        "rollout_files": list(call.rollout_files),
    }


def run_fast_path(
    repo_root: str | os.PathLike[str],
    task: str,
    *,
    model: str = "gpt-6.3-astra",
    effort: str = "low",
    verify_cmd: str | None = None,
    artifacts_dir: str | os.PathLike[str] | None = None,
    mask_paths: Sequence[str | os.PathLike[str]] = (),
    max_total_lines: int = 4000,
    runner: ModelRunner | None = None,
) -> dict[str, object]:
    """Execute the full 2-call tool-less fast path on ``repo_root``."""
    t_total = time.monotonic()
    root = Path(repo_root).resolve(strict=True)
    tmp_ctx = tempfile.TemporaryDirectory(prefix="fast-path-") if artifacts_dir is None else None
    work = Path(tmp_ctx.name) if tmp_ctx is not None else Path(artifacts_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)

    try:
        model_runner = runner or make_codex_runner(model=model, effort=effort, mask_paths=mask_paths)
        outline = build_outline(root)
        outline_bytes = len(outline.encode("utf-8"))
        (work / "outline.txt").write_text(outline, encoding="utf-8")

        # Call 1: Tool-less context selector
        sel_prompt = f"{SELECTOR_PREAMBLE}=== TASK ===\n{task.strip()}\n\n=== REPOSITORY OUTLINE ===\n{outline}"
        call1 = model_runner("selector", sel_prompt, work / "call1")
        raw_ranges = parse_ranges(call1.reply)
        calls: list[CallUsage] = [call1]

        extracted = ""
        normalized_ranges: list[tuple[str, int, int]] = []
        truncated_ranges = 0
        extracted_bytes = 0
        applied = False
        apply_mode = ""
        apply_error = ""
        touched_files: tuple[str, ...] = ()
        tree_sha: str | None = None
        verify_res: dict[str, object] = {
            "py_compile_ok": False,
            "py_compile_error": "",
            "verify_rc": None,
            "verify_output": "",
        }

        if call1.rc != 0:
            apply_error = f"selector failed with rc={call1.rc}: {call1.stderr}"
        elif not raw_ranges:
            apply_error = "selector returned no valid path:start-end ranges"
        else:
            try:
                uncapped = normalize_ranges(root, raw_ranges, max_total_lines=10_000_000)
                extracted, normalized_ranges = extract_ranges(root, raw_ranges, max_total_lines=max_total_lines)
                truncated_ranges = max(0, sum(e - s + 1 for _, s, e in uncapped) - sum(e - s + 1 for _, s, e in normalized_ranges))
                extracted_bytes = len(extracted.encode("utf-8"))
                (work / "extracted.txt").write_text(extracted, encoding="utf-8")
            except FastPathError as exc:
                apply_error = str(exc)

        # Call 2: Tool-less structured patch writer
        if not apply_error:
            writer_prompt = f"{WRITER_PREAMBLE}=== TASK ===\n{task.strip()}\n\n=== SOURCE EXCERPTS ===\n{extracted}"
            call2 = model_runner("writer", writer_prompt, work / "call2")
            calls.append(call2)
            if call2.rc != 0:
                apply_error = f"writer failed with rc={call2.rc}: {call2.stderr}"
            else:
                res = verify_and_apply(root, call2.reply, apply=True)
                applied = res.ok
                apply_mode = res.mode
                apply_error = res.error
                touched_files = res.files
                tree_sha = res.tree_sha
                if applied:
                    verify_res = verify_repo(root, touched_files, verify_cmd=verify_cmd)

        wall_s = round(time.monotonic() - t_total, 2)
        result: dict[str, object] = {
            "requests": sum(c.requests for c in calls),
            "tool_calls": sum(c.tool_calls for c in calls),
            "total_tokens": sum(c.total_tokens for c in calls),
            "input_tokens": sum(c.input_tokens for c in calls),
            "cached_input_tokens": sum(c.cached_input_tokens for c in calls),
            "output_tokens": sum(c.output_tokens for c in calls),
            "uncached_tokens": sum(c.uncached_tokens for c in calls),
            "base_instructions_bytes": max((c.base_instructions_bytes for c in calls), default=0),
            "wall_s": wall_s,
            "outline_bytes": outline_bytes,
            "extracted_bytes": extracted_bytes,
            "selected_ranges": [f"{p}:{s}-{e}" for p, s, e in normalized_ranges],
            "truncated_lines": truncated_ranges,
            "applied": applied,
            "apply_mode": apply_mode,
            "apply_error": apply_error,
            "touched_files": list(touched_files),
            "tree_sha": tree_sha,
            "py_compile_ok": verify_res["py_compile_ok"],
            "py_compile_error": verify_res["py_compile_error"],
            "verify_rc": verify_res["verify_rc"],
            "verify_output": verify_res["verify_output"],
            "calls": [_call_summary(c) for c in calls],
        }
        if artifacts_dir is not None:
            (work / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
