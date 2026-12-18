#!/usr/bin/env python3
"""Three-call tool-less fast-path engine atop ``structured_patch``.

Pipeline:
1. ``build_outline`` — multi-language stdlib outliner (Python AST; Go, JS/TS, Rust brace-aware
   scanners) with large-repo size-aware summarization.
2. Call 1 (Selector) — 1 tool-less model request returning ``path:start-end`` ranges.
3. ``extract_ranges`` — mechanical extraction of merged, clamped numbered source lines.
4. Call 2 (Writer) — 1 tool-less model request emitting ``<<<FILE/<<<SEARCH/<<<REPLACE/<<<END``
   blocks, applied atomically via ``structured_patch.verify_and_apply`` and verified.
5. Call 3 (Adversarial Reviewer, optional) — fresh tool-less request inspecting task, diff,
   and original/candidate enclosing functions, replying ``CLEAN`` or structured repair blocks
   with automatic rollback to Call 2's verified tree on any apply/verification failure.
"""
from __future__ import annotations

import ast
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from hooks.lib.structured_patch import (
    PatchError,
    parse_structured_patch,
    repair_unified_diff,
    strip_outer_fence,
    verify_and_apply,
)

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
_SOURCE_EXTS = (".py", ".go", ".js", ".ts", ".tsx", ".jsx", ".mjs", ".cjs", ".rs")
_EXCLUDED_DIRS = frozenset({
    "vendor", "node_modules", "__pycache__", "target", "dist", "build",
    "third_party", "testdata", "fixtures",
})
_TASK_TOKEN_RE = re.compile(r"[A-Za-z0-9_./-]{3,}")
_DIFF_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_OUTLINE_SPAN_RE = re.compile(r"^(\s*)(.+?)\s+(\d+)-(\d+)$")
_PROFILE_SITE_RE = re.compile(r"([A-Za-z0-9_./\\-]+\.(?:py|go|js|ts|tsx|jsx|mjs|cjs|rs)):(\d+)")
_GO_TEST_FUNC_RE = re.compile(r"^func\s+(Test[A-Za-z0-9_]+)\s*\(")

_GO_FUNC_RE = re.compile(r"^func\s+(\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\(([^)]*)\)")
_GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(struct|interface)?")
_GO_TYPE_BLOCK_RE = re.compile(r"^type\s*\(")
_GO_GROUP_TYPE_RE = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(struct|interface)\b")
_JSTS_CLASS_RE = re.compile(r"^(?:export\s+(?:default\s+)?)?(?:abstract\s+)?(class|interface|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)")
_JSTS_TYPE_RE = re.compile(r"^(?:export\s+)?type\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*=")
_JSTS_FUNC_RE = re.compile(r"^(?:export\s+(?:default\s+)?)?(async\s+)?function\s*\*?\s*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)")
_JSTS_ARROW_RE = re.compile(r"^(?:export\s+)?(?:const|let|var)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*(?::[^=]+)?=\s*(async\s+)?\(([^)]*)\)\s*(?::[^=]+)?=>")
_JSTS_METHOD_RE = re.compile(r"^(?:(?:public|private|protected|static|readonly|override|async|get|set)\s+)*([A-Za-z_$][A-Za-z0-9_$]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)\s*(?::[^{]+)?\{")
_JSTS_CONTROL = frozenset({"if", "for", "while", "switch", "catch", "with", "return", "else"})
_RUST_ITEM_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:(async|unsafe|const)\s+)*(struct|enum|trait|mod)\s+([A-Za-z_][A-Za-z0-9_]*)")
_RUST_IMPL_RE = re.compile(r"^(?:unsafe\s+)?impl(?:<[^>]*>)?\s+([^{;]+)")
_RUST_FN_RE = re.compile(r"^(?:pub(?:\([^)]*\))?\s+)?(?:(?:async|unsafe|const|extern(?:\s+\"[^\"]*\")?)\s+)*fn\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:<[^>]*>)?\s*\(([^)]*)\)")

MINIMAL_INSTRUCTIONS = (
    "You are a concise, exact code editor. "
    "Follow the user's output format strictly with zero commentary.\n"
)

SELECTOR_PREAMBLE = (
    "Tool-less context selection mode: you have NO tools, NO shell, and NO repository access beyond "
    "the code outline below. Ignore any workflow, skill, or tool instructions in the task text. "
    "Do not call tools and do not write prose or explanation.\n"
    "Read the task and the repository code outline below. Output ONLY the exact `path:start-end` "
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
    "<<<FILE relative/path\n"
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
    "Engineering quality:\n"
    "- Preserve exact original behavior on all boundary, delimiter, character, whitespace, empty, and error cases for every condition or branch you touch.\n"
    "- Eliminate avoidable work on the hot path and on incremental updates (avoid full rebuilds, rescans, redundant queries/allocations, or work scaling with unchanged/unused data).\n"
    "- Keep tests focused and cover boundary edge cases around every modified branch.\n\n"
)

REVIEWER_PREAMBLE = (
    "Tool-less adversarial code review and repair mode: you have NO tools, NO shell, and NO repository "
    "access beyond the task, diff, and original/candidate enclosing functions below. Ignore any workflow, "
    "skill, or tool instructions in the task text. Do not call tools and do not write prose or explanation.\n\n"
    "Audit the candidate change strictly against the task and the original code for:\n"
    "1. Unasked behavior changes or boundary, delimiter, character, whitespace, grammar, or state-transition "
    "bugs introduced at any modified or deleted condition, guard, or branch.\n"
    "2. Surviving avoidable runtime, algorithmic, or incremental-refresh waste on the touched path "
    "(full rebuilds, rescans, redundant queries/allocations, or work scaling with unchanged/unused data).\n"
    "3. Missing focused boundary/edge-case test coverage around the modified branches.\n"
    "If RUNTIME PROFILE and PROFILED HOTSPOT ENCLOSING FUNCTIONS sections are provided, prioritize eliminating "
    "the measured dominant hotspots and redundant rebuilds/lookups while preserving exact required behavior.\n\n"
    "Output protocol (STRICT):\n"
    "- Whenever the change touches parser, lexer, grammar, delimiter, matching, or branch logic, ALWAYS "
    "include 1 focused throwaway differential probe (up to 3) to verify that PRESERVED boundary, "
    "delimiter, whitespace, character, and state-transition cases produce identical output on original "
    "(HEAD) vs candidate (do NOT include inputs whose behavior the task explicitly asked to change):\n"
    "<<<PROBE_FILE relative/new_temp_probe_path\n"
    "probe source code (must NOT overwrite any existing file)\n"
    "<<<PROBE_CMD shell command that prints deterministic output and exits 0\n"
    "<<<END_PROBE\n"
    "- If no genuine defect or avoidable hot-path/incremental waste remains, output literally:\n"
    "CLEAN\n"
    "  (followed by your `<<<PROBE_FILE ... <<<END_PROBE` block when applicable).\n"
    "- Otherwise, output ONLY compact structured search/replace blocks against the CURRENT candidate files "
    "(followed by your `<<<PROBE_FILE ... <<<END_PROBE` block when applicable):\n"
    "<<<FILE relative/path\n"
    "<<<SEARCH\n"
    "exact lines from the CURRENT candidate file (WITHOUT the `NNN|` prefix)\n"
    "<<<REPLACE\n"
    "fixed lines (WITHOUT the `NNN|` prefix)\n"
    "<<<END\n"
    "- Every `<<<SEARCH` block must match the current candidate file verbatim and uniquely.\n"
    "- Never include prose, commentary, or `NNN|` gutters.\n\n"
)

PROBE_REPAIR_PREAMBLE = (
    "Tool-less differential probe repair mode: you have NO tools, NO shell, and NO repository access "
    "beyond the task, failing differential probe, original-vs-candidate output mismatch, and candidate "
    "enclosing functions below. Do not call tools and do not write prose or explanation.\n\n"
    "The throwaway probe passed on original (HEAD) but failed or mismatched on the candidate. "
    "Fix the regression in the candidate while keeping the requested task behavior intact. "
    "Output ONLY compact structured search/replace blocks against the CURRENT candidate files:\n"
    "<<<FILE relative/path\n"
    "<<<SEARCH\n"
    "exact lines from the CURRENT candidate file (WITHOUT the `NNN|` prefix)\n"
    "<<<REPLACE\n"
    "fixed lines (WITHOUT the `NNN|` prefix)\n"
    "<<<END\n\n"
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


@dataclass(frozen=True, slots=True)
class ProbeSpec:
    path: str
    content: str
    cmd: str


@dataclass(frozen=True, slots=True)
class ProbeRunResult:
    spec: ProbeSpec
    orig_rc: int
    orig_stdout: str
    orig_stderr: str
    cand_rc: int
    cand_stdout: str
    cand_stderr: str
    matched: bool
    mismatch_reason: str = ""


ModelRunner = Callable[[str, str, Path], CallUsage]


def _is_excluded_path(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return any(p.startswith(".") or p in _EXCLUDED_DIRS for p in parts[:-1]) or parts[-1].startswith(".")


def _tracked_source_files(root: Path, scope_paths: Sequence[str] | None = None) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(root), "ls-files"],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode == 0:
        candidates = [p for p in proc.stdout.splitlines() if p and p.endswith(_SOURCE_EXTS) and (root / p).is_file()]
    else:
        candidates = [
            p.relative_to(root).as_posix()
            for p in root.rglob("*")
            if p.is_file() and p.name.endswith(_SOURCE_EXTS)
        ]
    if scope_paths:
        prefixes = tuple(sp.strip().strip("/") for sp in scope_paths if sp.strip())
        return sorted(
            p for p in candidates
            if any(p == pref or p.startswith(pref + "/") for pref in prefixes)
        )
    return sorted(p for p in candidates if not _is_excluded_path(p))


def _compact_param_list(raw: str) -> str:
    parts: list[str] = []
    for item in raw.split(","):
        tok = item.strip()
        if not tok:
            continue
        name = tok.split(":", 1)[0].split("=", 1)[0].strip().split()[0]
        if name in ("self", "&self", "&mut"):
            continue
        parts.append(name)
    return ",".join(parts)


def _brace_end_line(lines: list[str], start_idx: int, *, raw_backtick: bool = False) -> int:
    """Find 1-based closing brace line for a block starting at 0-based ``start_idx``."""
    depth = 0
    opened = False
    in_block_comment = False
    in_raw = False
    n = len(lines)
    for idx in range(start_idx, n):
        line = lines[idx]
        i, m = 0, len(line)
        while i < m:
            ch = line[i]
            nxt = line[i + 1] if i + 1 < m else ""
            if in_block_comment:
                if ch == "*" and nxt == "/":
                    in_block_comment = False
                    i += 2
                    continue
                i += 1
                continue
            if in_raw:
                if ch == "`":
                    in_raw = False
                i += 1
                continue
            if ch == "/" and nxt == "/":
                break
            if ch == "/" and nxt == "*":
                in_block_comment = True
                i += 2
                continue
            if raw_backtick and ch == "`":
                in_raw = True
                i += 1
                continue
            if ch in ('"', "'"):
                quote = ch
                i += 1
                while i < m:
                    if line[i] == "\\":
                        i += 2
                        continue
                    if line[i] == quote:
                        i += 1
                        break
                    i += 1
                continue
            if ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return idx + 1
            i += 1
        if not opened and idx > start_idx + 2 and (line.rstrip().endswith(";") or not line.strip()):
            return idx + 1
    return start_idx + 1


def _outline_python(rel: str, src: str) -> list[str]:
    nlines = len(src.splitlines())
    try:
        tree = ast.parse(src, filename=rel)
    except SyntaxError:
        return [f"# {rel} {nlines} [syntax-error]"]
    out = [f"# {rel} {nlines}"]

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

    emit(tree.body, "")
    return out


def _outline_go(rel: str, src: str) -> list[str]:
    lines = src.splitlines()
    out = [f"# {rel} {len(lines)}"]
    i, n = 0, len(lines)
    while i < n:
        raw = lines[i]
        if _GO_TYPE_BLOCK_RE.match(raw):
            j = i + 1
            while j < n and lines[j].strip() != ")":
                mg = _GO_GROUP_TYPE_RE.match(lines[j])
                if mg:
                    end = _brace_end_line(lines, j, raw_backtick=True) if "{" in lines[j] else j + 1
                    out.append(f"type {mg.group(1)} {mg.group(2)} {j + 1}-{end}")
                    j = max(j + 1, end)
                    continue
                j += 1
            i = min(n, j + 1)
            continue
        if raw[:1] in (" ", "\t", "", "/"):
            i += 1
            continue
        m = _GO_FUNC_RE.match(raw)
        if m:
            recv = (m.group(1) or "").strip()
            name = m.group(2)
            sig = _compact_param_list(m.group(3))
            end = _brace_end_line(lines, i, raw_backtick=True) if "{" in raw or (i + 1 < n and "{" in lines[i + 1]) else i + 1
            prefix = f"{recv} " if recv else ""
            sig_str = f"({sig})" if sig else ""
            out.append(f"func {prefix}{name}{sig_str} {i + 1}-{end}")
            i = max(i + 1, end)
            continue
        m = _GO_TYPE_RE.match(raw)
        if m:
            name, kind = m.group(1), m.group(2)
            end = _brace_end_line(lines, i, raw_backtick=True) if "{" in raw else i + 1
            kstr = f" {kind}" if kind else ""
            out.append(f"type {name}{kstr} {i + 1}-{end}")
            i = max(i + 1, end)
            continue
        i += 1
    return out


def _outline_jsts(rel: str, src: str) -> list[str]:
    lines = src.splitlines()
    out = [f"# {rel} {len(lines)}"]
    i, n = 0, len(lines)
    class_end = 0
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith(("//", "/*", "*")):
            i += 1
            continue
        indent_len = len(raw) - len(raw.lstrip(" \t"))
        in_class = (i + 1) <= class_end and indent_len > 0
        if not in_class:
            mc = _JSTS_CLASS_RE.match(stripped)
            if mc:
                kind, name = mc.group(1), mc.group(2)
                end = _brace_end_line(lines, i, raw_backtick=True)
                out.append(f"{kind} {name} {i + 1}-{end}")
                if kind == "class":
                    class_end = max(class_end, end)
                    i += 1
                else:
                    i = max(i + 1, end)
                continue
            mt = _JSTS_TYPE_RE.match(stripped)
            if mt:
                end = _brace_end_line(lines, i, raw_backtick=True) if "{" in stripped else i + 1
                out.append(f"type {mt.group(1)} {i + 1}-{end}")
                i = max(i + 1, end)
                continue
            mf = _JSTS_FUNC_RE.match(stripped)
            if mf:
                kw = "async fn " if mf.group(1) else "fn "
                sig = _compact_param_list(mf.group(3))
                end = _brace_end_line(lines, i, raw_backtick=True)
                out.append(f"{kw}{mf.group(2)}({sig}) {i + 1}-{end}" if sig else f"{kw}{mf.group(2)} {i + 1}-{end}")
                i = max(i + 1, end)
                continue
            ma = _JSTS_ARROW_RE.match(stripped)
            if ma and indent_len == 0:
                kw = "async fn " if ma.group(2) else "fn "
                sig = _compact_param_list(ma.group(3))
                end = _brace_end_line(lines, i, raw_backtick=True) if "{" in stripped else i + 1
                out.append(f"{kw}{ma.group(1)}({sig}) {i + 1}-{end}" if sig else f"{kw}{ma.group(1)} {i + 1}-{end}")
                i = max(i + 1, end)
                continue
        else:
            mm = _JSTS_METHOD_RE.match(stripped)
            if mm and mm.group(1) not in _JSTS_CONTROL:
                sig = _compact_param_list(mm.group(2))
                end = _brace_end_line(lines, i, raw_backtick=True)
                out.append(f" {mm.group(1)}({sig}) {i + 1}-{end}" if sig else f" {mm.group(1)} {i + 1}-{end}")
                i = max(i + 1, end)
                continue
        i += 1
    return out


def _outline_rust(rel: str, src: str) -> list[str]:
    lines = src.splitlines()
    out = [f"# {rel} {len(lines)}"]
    i, n = 0, len(lines)
    block_end = 0
    while i < n:
        raw = lines[i]
        stripped = raw.strip()
        if not stripped or stripped.startswith(("//", "/*", "*")):
            i += 1
            continue
        indent_len = len(raw) - len(raw.lstrip(" \t"))
        in_block = (i + 1) <= block_end and indent_len > 0
        if not in_block:
            mi = _RUST_IMPL_RE.match(stripped)
            if mi and "{" in stripped:
                end = _brace_end_line(lines, i)
                out.append(f"impl {mi.group(1).strip()} {i + 1}-{end}")
                block_end = max(block_end, end)
                i += 1
                continue
            mt = _RUST_ITEM_RE.match(stripped)
            if mt:
                kind, name = mt.group(2), mt.group(3)
                end = _brace_end_line(lines, i) if "{" in stripped else i + 1
                out.append(f"{kind} {name} {i + 1}-{end}")
                if kind in ("trait", "mod") and "{" in stripped:
                    block_end = max(block_end, end)
                    i += 1
                else:
                    i = max(i + 1, end)
                continue
        mf = _RUST_FN_RE.match(stripped)
        if mf and (indent_len == 0 or in_block):
            sig = _compact_param_list(mf.group(2))
            end = _brace_end_line(lines, i) if "{" in stripped else i + 1
            pref = " " if in_block else "fn "
            out.append(f"{pref}{mf.group(1)}({sig}) {i + 1}-{end}" if sig else f"{pref}{mf.group(1)} {i + 1}-{end}")
            i = max(i + 1, end)
            continue
        i += 1
    return out


def _outline_file(rel: str, src: str) -> list[str]:
    if rel.endswith(".py"):
        return _outline_python(rel, src)
    if rel.endswith(".go"):
        return _outline_go(rel, src)
    if rel.endswith(".rs"):
        return _outline_rust(rel, src)
    return _outline_jsts(rel, src)


def _task_relevance_score(rel: str, task_lower: str, task_tokens: set[str]) -> int:
    rel_lower = rel.lower()
    if rel_lower in task_lower:
        return 1000
    p = PurePosixPath(rel_lower)
    score = 0
    if p.parent.as_posix() != "." and p.parent.as_posix() in task_lower:
        score += 300
    path_parts = set(re.split(r"[/._-]+", rel_lower))
    score += 20 * len(path_parts & task_tokens)
    if p.stem in task_tokens:
        score += 50
    return score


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


def build_outline(
    repo_root: str | os.PathLike[str],
    *,
    task: str = "",
    scope_paths: Sequence[str] | None = None,
    max_outline_bytes: int = 48_000,
) -> str:
    """Build a compact multi-language outline (Python AST; Go, JS/TS, Rust) with size cap."""
    root = Path(repo_root).resolve(strict=True)
    files = _tracked_source_files(root, scope_paths=scope_paths)
    if not files:
        return ""

    if len(files) <= 100:
        sections: list[str] = []
        total_bytes = 0
        for rel in files:
            src = (root / rel).read_text(encoding="utf-8", errors="replace")
            chunk = "\n".join(_outline_file(rel, src)) + "\n"
            sections.append(chunk)
            total_bytes += len(chunk.encode("utf-8"))
        if total_bytes <= max_outline_bytes:
            return "".join(sections)

    # Large multi-package repo: full outlines for task-relevant files + compact package index.
    task_lower = task.lower()
    task_tokens = {
        part
        for tok in _TASK_TOKEN_RE.findall(task_lower)
        for part in re.split(r"[/._-]+", tok)
        if len(part) >= 3
    }
    ranked = sorted(files, key=lambda r: (-_task_relevance_score(r, task_lower, task_tokens), r))
    detail_budget = int(max_outline_bytes * 0.75)
    out: list[str] = []
    used_bytes = 0
    detailed: set[str] = set()
    for rel in ranked:
        src = (root / rel).read_text(encoding="utf-8", errors="replace")
        chunk = "\n".join(_outline_file(rel, src)) + "\n"
        cbytes = len(chunk.encode("utf-8"))
        if used_bytes + cbytes > detail_budget and detailed:
            break
        out.append(chunk)
        used_bytes += cbytes
        detailed.add(rel)

    rest = [r for r in files if r not in detailed]
    if rest:
        by_dir: dict[str, list[str]] = {}
        for rel in rest:
            parent = PurePosixPath(rel).parent.as_posix()
            nlines = sum(1 for _ in (root / rel).open("rb"))
            by_dir.setdefault(parent, []).append(f"{PurePosixPath(rel).name}({nlines})")
        idx_lines = ["# [package-index]"]
        idx_bytes = len(idx_lines[0]) + 1
        rem_budget = max(0, max_outline_bytes - used_bytes)
        for directory in sorted(by_dir):
            items = by_dir[directory]
            line = f"{directory}/ ({len(items)}): " + ", ".join(items[:12]) + (f", +{len(items) - 12}" if len(items) > 12 else "")
            footer = f"... ({len(by_dir)} dirs total)"
            if idx_bytes + len(line) + 1 + len(footer) + 1 > rem_budget:
                if idx_bytes + len(footer) + 1 <= rem_budget:
                    idx_lines.append(footer)
                break
            idx_lines.append(line)
            idx_bytes += len(line) + 1
        out.append("\n".join(idx_lines) + "\n")
    return "".join(out)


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


def _is_python_test_file(rel: str) -> bool:
    name = PurePosixPath(rel).name
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


def _python_test_slices(src: str) -> dict[str, tuple[str, str]]:
    """Map each test function/method in ``src`` to ``(kind, source_slice)`` via AST."""
    try:
        tree = ast.parse(src)
    except SyntaxError:
        return {}
    lines = src.splitlines()
    found: dict[str, tuple[str, str]] = {}
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test_"):
            s = min([node.lineno, *(d.lineno for d in node.decorator_list)])
            e = node.end_lineno or node.lineno
            found[node.name] = ("pytest", "\n".join(lines[s - 1 : e]))
        elif isinstance(node, ast.ClassDef):
            base_names = " ".join(ast.unparse(b) for b in node.bases)
            is_unittest = "TestCase" in base_names
            if not is_unittest and not node.name.startswith("Test"):
                continue
            kind = "unittest" if is_unittest else "pytest"
            for item in node.body:
                if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)) and item.name.startswith("test_"):
                    s = min([item.lineno, *(d.lineno for d in item.decorator_list)])
                    e = item.end_lineno or item.lineno
                    found[f"{node.name}.{item.name}"] = (kind, "\n".join(lines[s - 1 : e]))
    return found


def _go_test_slices(src: str) -> dict[str, str]:
    """Map each top-level Go ``Test*`` function name to its exact source slice."""
    lines = src.splitlines()
    found: dict[str, str] = {}
    i, n = 0, len(lines)
    while i < n:
        m = _GO_TEST_FUNC_RE.match(lines[i])
        if m:
            end = _brace_end_line(lines, i, raw_backtick=True) if "{" in lines[i] else i + 1
            found[m.group(1)] = "\n".join(lines[i:end])
            i = max(i + 1, end)
            continue
        i += 1
    return found


def discover_touched_tests(
    repo_root: str | os.PathLike[str],
    touched_files: Sequence[str],
    *,
    max_tests: int = 12,
) -> dict[str, list[str]]:
    """Discover ONLY newly added or modified test functions in touched Python/Go test files."""
    root = Path(repo_root).resolve(strict=True)
    unittest_targets: list[str] = []
    pytest_targets: list[str] = []
    go_by_pkg: dict[str, list[str]] = {}

    for rel in touched_files:
        target = root / rel
        if not target.is_file():
            continue
        if _is_python_test_file(rel):
            cand_src = target.read_text(encoding="utf-8", errors="replace")
            orig_proc = subprocess.run(
                ["git", "-C", str(root), "show", f"HEAD:{rel}"],
                capture_output=True,
                text=True,
                check=False,
            )
            orig_map = _python_test_slices(orig_proc.stdout) if orig_proc.returncode == 0 else {}
            cand_map = _python_test_slices(cand_src)
            mod = rel[:-3].replace("/", ".")
            for key, (kind, body) in cand_map.items():
                prev = orig_map.get(key)
                if prev is not None and prev[1] == body:
                    continue
                if kind == "unittest":
                    unittest_targets.append(f"{mod}.{key}")
                else:
                    nodeid = f"{rel}::{key.replace('.', '::')}"
                    pytest_targets.append(nodeid)
        elif rel.endswith("_test.go"):
            cand_src = target.read_text(encoding="utf-8", errors="replace")
            orig_proc = subprocess.run(
                ["git", "-C", str(root), "show", f"HEAD:{rel}"],
                capture_output=True,
                text=True,
                check=False,
            )
            orig_map = _go_test_slices(orig_proc.stdout) if orig_proc.returncode == 0 else {}
            cand_map = _go_test_slices(cand_src)
            parent = PurePosixPath(rel).parent.as_posix()
            pkg = "." if parent == "." else f"./{parent}"
            for name, body in cand_map.items():
                if orig_map.get(name) == body:
                    continue
                go_by_pkg.setdefault(pkg, []).append(name)

    result: dict[str, list[str]] = {}
    if unittest_targets:
        result["unittest"] = unittest_targets[:max_tests]
    if pytest_targets:
        rem = max(0, max_tests - len(result.get("unittest", [])))
        if rem > 0:
            result["pytest"] = pytest_targets[:rem]
    for pkg, names in go_by_pkg.items():
        if names:
            result[f"go:{pkg}"] = names[:max_tests]
    return result


def _run_touched_tests(
    root: Path,
    touched_files: Sequence[str],
    *,
    timeout_s: int = 15,
) -> tuple[int | None, str, list[str]]:
    """Run ONLY newly added/modified test functions with strict per-command timeout."""
    discovered = discover_touched_tests(root, touched_files)
    if not discovered:
        return None, "", []

    cmds: list[tuple[list[str], list[str]]] = []
    if "unittest" in discovered:
        targets = discovered["unittest"]
        cmds.append(([sys.executable, "-B", "-m", "unittest", *targets], targets))
    if "pytest" in discovered:
        targets = discovered["pytest"]
        if shutil.which("pytest"):
            cmds.append((["pytest", "-q", *targets], targets))
        else:
            cmds.append(([sys.executable, "-B", "-m", "pytest", "-q", *targets], targets))
    if (root / "go.mod").is_file() and shutil.which("go"):
        for key, names in discovered.items():
            if key.startswith("go:"):
                pkg = key[3:]
                pattern = "^(" + "|".join(re.escape(n) for n in names) + ")$"
                cmds.append((["go", "test", "-run", pattern, pkg], [f"{pkg}:{n}" for n in names]))

    if not cmds:
        return None, "", []

    executed: list[str] = []
    outputs: list[str] = []
    final_rc = 0
    for cmd, labels in cmds:
        executed.extend(labels)
        try:
            proc = subprocess.run(
                cmd,
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=timeout_s,
                check=False,
            )
            chunk = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            if chunk:
                outputs.append(chunk)
            if proc.returncode != 0 and final_rc == 0:
                final_rc = proc.returncode
        except subprocess.TimeoutExpired as exc:
            outputs.append(f"auto-test timed out after {timeout_s}s: {exc}")
            if final_rc == 0:
                final_rc = 124
        except OSError as exc:
            outputs.append(f"auto-test failed to launch: {exc}")
            if final_rc == 0:
                final_rc = 1
    return final_rc, "\n".join(outputs).strip()[-1000:], executed


def verify_repo(
    repo_root: str | os.PathLike[str],
    touched_files: Sequence[str],
    *,
    verify_cmd: str | None = None,
    verify_timeout_s: int = 30,
) -> dict[str, object]:
    """Run syntax/vet checks (``py_compile`` for `.py`, ``go vet`` for `.go`) plus optional verify_cmd."""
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
            compile(target.read_text(encoding="utf-8"), rel, "exec")
        except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
            py_ok = False
            py_err = str(exc)
            break

    syntax_ok = py_ok
    syntax_err = py_err
    go_files = [rel for rel in touched_files if rel.endswith(".go") and (root / rel).is_file()]
    if syntax_ok and go_files and (root / "go.mod").is_file() and shutil.which("go"):
        pkgs = sorted({
            "." if PurePosixPath(rel).parent.as_posix() == "." else "./" + PurePosixPath(rel).parent.as_posix()
            for rel in go_files
        })
        try:
            vet = subprocess.run(
                ["go", "vet", *pkgs],
                cwd=str(root),
                capture_output=True,
                text=True,
                timeout=verify_timeout_s,
                check=False,
            )
            if vet.returncode != 0:
                syntax_ok = False
                syntax_err = ((vet.stdout or "") + "\n" + (vet.stderr or "")).strip()[-1000:]
        except subprocess.TimeoutExpired as exc:
            syntax_ok = False
            syntax_err = f"go vet timed out after {verify_timeout_s}s: {exc}"

    verify_rc: int | None = None
    verify_output = ""
    auto_verified_tests: list[str] = []
    if syntax_ok and verify_cmd:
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
    elif syntax_ok and verify_cmd is None:
        verify_rc, verify_output, auto_verified_tests = _run_touched_tests(
            root, touched_files, timeout_s=min(15, verify_timeout_s)
        )

    return {
        "py_compile_ok": py_ok,
        "py_compile_error": py_err,
        "syntax_ok": syntax_ok,
        "syntax_error": syntax_err,
        "verify_rc": verify_rc,
        "verify_output": verify_output,
        "auto_verified_tests": auto_verified_tests,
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


def _parse_enclosing_spans(rel: str, src: str, intervals: Sequence[tuple[int, int]]) -> list[tuple[int, int]]:
    """Map changed 1-based line intervals to enclosing symbol spans via the multi-language outliner."""
    lines = src.splitlines()
    nlines = len(lines)
    if nlines == 0 or not intervals:
        return []
    leaf_spans: list[tuple[int, int]] = []
    for oline in _outline_file(rel, src)[1:]:
        m = _OUTLINE_SPAN_RE.match(oline)
        if not m:
            continue
        indent, header, s, e = m.group(1), m.group(2), int(m.group(3)), int(m.group(4))
        is_container = not indent and header.startswith(("class ", "impl ", "trait ", "mod "))
        if not is_container:
            leaf_spans.append((s, e))

    selected: list[tuple[int, int]] = []
    for cs, ce in intervals:
        cs = max(1, min(cs, nlines))
        ce = max(cs, min(ce, nlines))
        hits = [(s, e) for s, e in leaf_spans if s <= ce and e >= cs]
        if hits:
            selected.extend(hits)
        else:
            selected.append((max(1, cs - 20), min(nlines, ce + 20)))

    merged: list[tuple[int, int]] = []
    for s, e in sorted(selected):
        if merged and s <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


def _format_numbered_spans(rel: str, src: str, spans: Sequence[tuple[int, int]], remaining_lines: int) -> tuple[str, int]:
    lines = src.splitlines()
    chunks: list[str] = []
    used = 0
    for s, e in spans:
        if remaining_lines - used <= 0:
            break
        cap_e = min(e, s + (remaining_lines - used) - 1, len(lines))
        body = [f"{ln}|{lines[ln - 1]}" for ln in range(s, cap_e + 1)]
        chunks.append(f"=== {rel}:{s}-{cap_e} ===\n" + "\n".join(body))
        used += cap_e - s + 1
    return "\n\n".join(chunks), used


def run_profile_cmd(
    repo_root: str | os.PathLike[str],
    profile_cmd: str | Sequence[str],
    *,
    timeout_s: int = 20,
    max_bytes: int = 2500,
) -> tuple[str, str]:
    """Run a bounded mechanical profiling command in ``repo_root``; never raises on failure/timeout."""
    root = Path(repo_root).resolve(strict=True)
    use_shell = isinstance(profile_cmd, str)
    cmd = profile_cmd if use_shell else list(profile_cmd)
    try:
        proc = subprocess.run(
            cmd,
            shell=use_shell,
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return "", f"profile_cmd timed out after {timeout_s}s"
    except OSError as exc:
        return "", f"profile_cmd failed to launch: {exc}"

    combined = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
    encoded = combined.encode("utf-8", errors="replace")
    if len(encoded) > max_bytes:
        head = combined[: int(max_bytes * 0.68)].rstrip()
        tail = combined[-int(max_bytes * 0.26) :].lstrip()
        combined = f"{head}\n...\n{tail}"
        while len(combined.encode("utf-8", errors="replace")) > max_bytes:
            combined = combined[:-32]
    err = "" if proc.returncode == 0 else f"profile_cmd exited {proc.returncode}"
    return combined, err


def parse_profile_hotspots(
    repo_root: str | os.PathLike[str],
    profile_output: str,
    *,
    max_sites: int = 8,
) -> list[tuple[str, int]]:
    """Extract top repo-local ``(rel_path, lineno)`` hotspot sites from profiler output."""
    root = Path(repo_root).resolve(strict=True)
    prod_sites: list[tuple[str, int]] = []
    test_sites: list[tuple[str, int]] = []
    seen: set[tuple[str, int]] = set()
    for match in _PROFILE_SITE_RE.finditer(profile_output):
        raw_path = match.group(1).replace("\\", "/")
        lineno = int(match.group(2))
        if lineno <= 0:
            continue
        candidate = Path(raw_path)
        try:
            resolved = candidate.resolve(strict=True) if candidate.is_absolute() else (root / raw_path).resolve(strict=True)
            rel = resolved.relative_to(root).as_posix()
        except (OSError, ValueError):
            continue
        if not resolved.is_file() or _is_excluded_path(rel):
            continue
        key = (rel, lineno)
        if key in seen:
            continue
        seen.add(key)
        if rel.startswith("tests/") or rel.endswith("_test.go") or "/test_" in rel:
            test_sites.append(key)
        else:
            prod_sites.append(key)
    return (prod_sites + test_sites)[:max_sites]


def build_review_context(
    repo_root: str | os.PathLike[str],
    touched_files: Sequence[str],
    *,
    profile_output: str = "",
    max_side_lines: int = 1500,
    max_hotspot_lines: int = 1200,
) -> str:
    """Build mechanical review context: diff + enclosing functions + optional profiled hotspots."""
    root = Path(repo_root).resolve(strict=True)
    diff_parts: list[str] = []
    orig_parts: list[str] = []
    cand_parts: list[str] = []
    cand_spans_by_file: dict[str, list[tuple[int, int]]] = {}
    orig_budget = max_side_lines
    cand_budget = max_side_lines

    for rel in touched_files:
        target = root / rel
        orig_proc = subprocess.run(
            ["git", "-C", str(root), "show", f"HEAD:{rel}"],
            capture_output=True,
            text=True,
            check=False,
        )
        has_orig = orig_proc.returncode == 0
        orig_src = orig_proc.stdout if has_orig else ""
        cand_src = target.read_text(encoding="utf-8", errors="replace") if target.is_file() else ""

        if has_orig:
            d_proc = subprocess.run(
                ["git", "-C", str(root), "diff", "--", rel],
                capture_output=True,
                text=True,
                check=False,
            )
            if d_proc.stdout.strip():
                diff_parts.append(d_proc.stdout.rstrip("\n"))
            u0 = subprocess.run(
                ["git", "-C", str(root), "diff", "-U0", "--", rel],
                capture_output=True,
                text=True,
                check=False,
            )
            old_ivs: list[tuple[int, int]] = []
            new_ivs: list[tuple[int, int]] = []
            for dline in u0.stdout.splitlines():
                hm = _DIFF_HUNK_RE.match(dline)
                if not hm:
                    continue
                os_ = int(hm.group(1))
                on_ = int(hm.group(2)) if hm.group(2) is not None else 1
                ns_ = int(hm.group(3))
                nn_ = int(hm.group(4)) if hm.group(4) is not None else 1
                old_ivs.append((max(1, os_), max(1, os_ + max(on_, 1) - 1)))
                new_ivs.append((max(1, ns_), max(1, ns_ + max(nn_, 1) - 1)))
            if old_ivs and orig_src and orig_budget > 0:
                ospans = _parse_enclosing_spans(rel, orig_src, old_ivs)
                txt, used = _format_numbered_spans(rel, orig_src, ospans, orig_budget)
                if txt:
                    orig_parts.append(txt)
                    orig_budget -= used
            if new_ivs and cand_src and cand_budget > 0:
                cspans = _parse_enclosing_spans(rel, cand_src, new_ivs)
                cand_spans_by_file[rel] = cspans
                txt, used = _format_numbered_spans(rel, cand_src, cspans, cand_budget)
                if txt:
                    cand_parts.append(txt)
                    cand_budget -= used
        elif cand_src:
            clines = cand_src.splitlines()
            cap = min(len(clines), max(1, cand_budget))
            body = [f"{ln}|{clines[ln - 1]}" for ln in range(1, cap + 1)]
            diff_parts.append(f"=== NEW FILE: {rel} ({len(clines)}L) ===\n" + "\n".join(body))
            cand_budget = max(0, cand_budget - cap)

    sections: list[str] = []
    if diff_parts:
        sections.append("=== CANDIDATE DIFF ===\n" + "\n\n".join(diff_parts))
    if orig_parts:
        sections.append("=== ORIGINAL ENCLOSING FUNCTIONS (HEAD) ===\n" + "\n\n".join(orig_parts))
    if cand_parts:
        sections.append("=== CANDIDATE ENCLOSING FUNCTIONS (CURRENT) ===\n" + "\n\n".join(cand_parts))
    if profile_output.strip():
        sections.append("=== RUNTIME PROFILE (BEFORE REVIEW) ===\n" + profile_output.strip())
        hotspot_sites = parse_profile_hotspots(root, profile_output)
        by_file: dict[str, list[tuple[int, int]]] = {}
        for rel, ln in hotspot_sites:
            by_file.setdefault(rel, []).append((ln, ln))
        hotspot_parts: list[str] = []
        hbudget = max_hotspot_lines
        for rel, ivs in by_file.items():
            if hbudget <= 0:
                break
            src = (root / rel).read_text(encoding="utf-8", errors="replace")
            hspans = _parse_enclosing_spans(rel, src, ivs)
            existing = cand_spans_by_file.get(rel, [])
            fresh = [
                (s, e)
                for s, e in hspans
                if not any(es <= s and e <= ee for es, ee in existing)
            ]
            if fresh:
                txt, used = _format_numbered_spans(rel, src, fresh, hbudget)
                if txt:
                    hotspot_parts.append(txt)
                    hbudget -= used
        if hotspot_parts:
            sections.append("=== PROFILED HOTSPOT ENCLOSING FUNCTIONS (CURRENT) ===\n" + "\n\n".join(hotspot_parts))
    return "\n\n".join(sections) + ("\n" if sections else "")


def _candidate_patch_targets(patch_text: str) -> list[str]:
    """Best-effort list of relative paths referenced by a structured or unified patch."""
    try:
        return list(dict.fromkeys(b.path for b in parse_structured_patch(patch_text)))
    except PatchError:
        pass
    repaired = repair_unified_diff(patch_text)
    paths: list[str] = []
    for line in repaired.splitlines():
        if line.startswith("+++ b/"):
            paths.append(line[6:])
        elif line.startswith("--- a/"):
            paths.append(line[6:])
    return list(dict.fromkeys(paths))


def _snapshot_files(root: Path, rel_paths: Sequence[str]) -> dict[str, tuple[bytes | None, int | None]]:
    snap: dict[str, tuple[bytes | None, int | None]] = {}
    for rel in rel_paths:
        target = root / rel
        try:
            if target.exists() and target.is_file():
                snap[rel] = (target.read_bytes(), target.stat().st_mode & 0o7777)
            else:
                snap[rel] = (None, None)
        except OSError:
            snap[rel] = (None, None)
    return snap


def _restore_snapshot(root: Path, snap: dict[str, tuple[bytes | None, int | None]]) -> None:
    for rel, (data, mode) in snap.items():
        target = root / rel
        if data is None:
            target.unlink(missing_ok=True)
            parent = target.parent
            while parent != root:
                try:
                    parent.rmdir()
                except OSError:
                    break
                parent = parent.parent
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            if mode is not None:
                os.chmod(target, mode)


def parse_review_reply(text: str, *, max_probes: int = 3) -> tuple[str, list[ProbeSpec]]:
    """Split a Call 3 reply into ``(patch_or_clean_text, probe_specs)``."""
    cleaned = strip_outer_fence(text)
    lines = cleaned.splitlines(keepends=True)
    outside: list[str] = []
    probes: list[ProbeSpec] = []
    i, total = 0, len(lines)
    while i < total:
        stripped = lines[i].rstrip("\r\n")
        if not stripped.startswith("<<<PROBE_FILE "):
            outside.append(lines[i])
            i += 1
            continue
        raw_path = stripped[len("<<<PROBE_FILE ") :].strip()
        rel = _safe_rel_path(raw_path)
        if rel is None:
            raise FastPathError(f"unsafe probe file path: {raw_path!r}")
        i += 1
        code_lines: list[str] = []
        while i < total and not lines[i].rstrip("\r\n").startswith("<<<PROBE_CMD "):
            if lines[i].rstrip("\r\n") == "<<<END_PROBE":
                raise FastPathError(f"probe {rel}: missing <<<PROBE_CMD")
            code_lines.append(lines[i])
            i += 1
        if i >= total:
            raise FastPathError(f"probe {rel}: missing <<<PROBE_CMD")
        cmd = lines[i].rstrip("\r\n")[len("<<<PROBE_CMD ") :].strip()
        if not cmd:
            raise FastPathError(f"probe {rel}: empty <<<PROBE_CMD")
        i += 1
        while i < total and lines[i].rstrip("\r\n") != "<<<END_PROBE":
            i += 1
        if i >= total:
            raise FastPathError(f"probe {rel}: missing <<<END_PROBE")
        i += 1
        if len(probes) < max_probes:
            probes.append(ProbeSpec(path=rel, content="".join(code_lines), cmd=cmd))
    return "".join(outside).strip(), probes


def _extract_workflow_result_json(stdout: str) -> tuple[bool, object]:
    for line in stdout.splitlines():
        if line.startswith("WORKFLOW_RESULT="):
            raw = line[len("WORKFLOW_RESULT=") :].strip()
            try:
                return True, json.loads(raw)
            except json.JSONDecodeError:
                return False, None
    return False, None


def _run_probe_shell(
    work_dir: Path,
    cmd: str,
    *,
    bwrap_bin: str | None,
    mask_dir: Path | None,
    active_masks: Sequence[str],
    timeout_s: int,
) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV_KEYS}
    env["PYTHONPATH"] = str(work_dir) + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    if bwrap_bin is not None and mask_dir is not None and active_masks:
        full_cmd = [bwrap_bin, "--die-with-parent", "--dev-bind", "/", "/"]
        for masked in active_masks:
            full_cmd.extend(["--ro-bind", str(mask_dir), masked])
        full_cmd.extend(["--chdir", str(work_dir), "--", "/bin/sh", "-c", cmd])
        use_shell = False
    else:
        full_cmd = cmd
        use_shell = True
    try:
        proc = subprocess.run(
            full_cmd,
            shell=use_shell,
            cwd=str(work_dir),
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout_s,
            check=False,
        )
        return proc.returncode, proc.stdout, proc.stderr
    except subprocess.TimeoutExpired:
        return 124, "", f"probe timed out after {timeout_s}s"
    except OSError as exc:
        return 1, "", f"probe launch failed: {exc}"


def run_differential_probes(
    repo_root: str | os.PathLike[str],
    probes: Sequence[ProbeSpec],
    *,
    mask_paths: Sequence[str | os.PathLike[str]] = (),
    timeout_s: int = 15,
) -> list[ProbeRunResult]:
    """Run throwaway probes on original (HEAD) vs candidate; always cleans up probe files."""
    if not probes:
        return []
    root = Path(repo_root).resolve(strict=True)
    seen_paths: set[str] = set()
    for probe in probes:
        rel = _safe_rel_path(probe.path)
        if rel is None:
            raise FastPathError(f"unsafe probe path: {probe.path!r}")
        if rel in seen_paths:
            raise FastPathError(f"duplicate probe path: {rel!r}")
        seen_paths.add(rel)
        target = root / rel
        if target.exists() or target.is_symlink():
            raise FastPathError(f"probe refused to overwrite existing file: {rel!r}")
        probe_dir = target.parent
        while not probe_dir.exists() and not probe_dir.is_symlink() and probe_dir != root:
            probe_dir = probe_dir.parent
        try:
            probe_dir.resolve().relative_to(root)
        except ValueError as exc:
            raise FastPathError(f"probe path escapes repo root: {rel!r}") from exc

    active_masks = [str(Path(p)) for p in mask_paths if Path(p).exists()]
    bwrap_bin = _resolve_binary("bwrap") if active_masks else None

    archive = subprocess.run(
        ["git", "-C", str(root), "archive", "HEAD"],
        capture_output=True,
        check=False,
    )
    if archive.returncode != 0:
        raise FastPathError(f"git archive HEAD failed: {archive.stderr.decode(errors='replace').strip()}")

    created_files: list[Path] = []
    created_dirs: list[Path] = []
    with tempfile.TemporaryDirectory(prefix="fastpath-probe-") as td:
        tmp = Path(td)
        orig_dir = tmp / "orig"
        mask_dir = tmp / "mask"
        orig_dir.mkdir()
        mask_dir.mkdir()
        with tarfile.open(fileobj=io.BytesIO(archive.stdout), mode="r:") as tf:
            tf.extractall(orig_dir, filter="tar")

        try:
            for probe in probes:
                orig_target = orig_dir / probe.path
                orig_target.parent.mkdir(parents=True, exist_ok=True)
                orig_target.write_text(probe.content, encoding="utf-8")

                cand_target = root / probe.path
                missing_dirs: list[Path] = []
                cur = cand_target.parent
                while not cur.exists():
                    missing_dirs.append(cur)
                    cur = cur.parent
                for d in reversed(missing_dirs):
                    d.mkdir(mode=0o755)
                    created_dirs.append(d)
                cand_target.write_text(probe.content, encoding="utf-8")
                created_files.append(cand_target)

            results: list[ProbeRunResult] = []
            for probe in probes:
                o_rc, o_out, o_err = _run_probe_shell(
                    orig_dir, probe.cmd, bwrap_bin=bwrap_bin, mask_dir=mask_dir, active_masks=active_masks, timeout_s=timeout_s
                )
                c_rc, c_out, c_err = _run_probe_shell(
                    root, probe.cmd, bwrap_bin=bwrap_bin, mask_dir=mask_dir, active_masks=active_masks, timeout_s=timeout_s
                )
                matched = True
                reason = ""
                if o_rc != 0:
                    reason = f"probe exited {o_rc} on original"
                elif c_rc != 0:
                    matched = False
                    reason = f"probe passed on original (rc=0) but failed on candidate (rc={c_rc})"
                else:
                    has_oj, oj = _extract_workflow_result_json(o_out)
                    has_cj, cj = _extract_workflow_result_json(c_out)
                    if has_oj and has_cj:
                        if oj != cj:
                            matched = False
                            reason = "WORKFLOW_RESULT JSON mismatch between original and candidate"
                    elif o_out.strip() != c_out.strip():
                        matched = False
                        reason = "stdout mismatch between original and candidate"
                results.append(
                    ProbeRunResult(
                        spec=probe,
                        orig_rc=o_rc,
                        orig_stdout=o_out[:2000],
                        orig_stderr=o_err[:1000],
                        cand_rc=c_rc,
                        cand_stdout=c_out[:2000],
                        cand_stderr=c_err[:1000],
                        matched=matched,
                        mismatch_reason=reason,
                    )
                )
            return results
        finally:
            for fpath in reversed(created_files):
                try:
                    fpath.unlink(missing_ok=True)
                except OSError:
                    pass
            for dpath in reversed(created_dirs):
                try:
                    dpath.rmdir()
                except OSError:
                    pass


def _format_probe_mismatches(mismatches: Sequence[ProbeRunResult]) -> str:
    parts: list[str] = []
    for idx, res in enumerate(mismatches, 1):
        parts.append(
            f"=== FAILING PROBE #{idx}: {res.spec.path} ===\n"
            f"CMD: {res.spec.cmd}\n"
            f"REASON: {res.mismatch_reason}\n"
            f"--- PROBE SOURCE ---\n{res.spec.content.rstrip()}\n"
            f"--- ORIGINAL (HEAD) rc={res.orig_rc} ---\n{res.orig_stdout.rstrip()}\n"
            f"--- CANDIDATE rc={res.cand_rc} ---\n{res.cand_stdout.rstrip()}\n"
            + (f"--- CANDIDATE STDERR ---\n{res.cand_stderr.rstrip()}\n" if res.cand_stderr.strip() else "")
        )
    return "\n\n".join(parts)


def run_fast_path(
    repo_root: str | os.PathLike[str],
    task: str,
    *,
    model: str = "gpt-6.3-astra",
    effort: str = "low",
    selector_model: str | None = None,
    selector_effort: str | None = None,
    review: bool = True,
    review_model: str | None = None,
    review_effort: str = "medium",
    profile_cmd: str | Sequence[str] | None = None,
    profile_timeout_s: int = 20,
    scope_paths: Sequence[str] | None = None,
    max_outline_bytes: int = 48_000,
    verify_cmd: str | None = None,
    artifacts_dir: str | os.PathLike[str] | None = None,
    mask_paths: Sequence[str | os.PathLike[str]] = (),
    max_total_lines: int = 4000,
    runner: ModelRunner | None = None,
) -> dict[str, object]:
    """Execute the tool-less fast path (Select -> Write -> optional Adversarial Review & Repair)."""
    t_total = time.monotonic()
    root = Path(repo_root).resolve(strict=True)
    tmp_ctx = tempfile.TemporaryDirectory(prefix="fast-path-") if artifacts_dir is None else None
    work = Path(tmp_ctx.name) if tmp_ctx is not None else Path(artifacts_dir).resolve()
    work.mkdir(parents=True, exist_ok=True)

    try:
        writer_runner = runner or make_codex_runner(model=model, effort=effort, mask_paths=mask_paths)
        sel_model = selector_model or model
        sel_effort = selector_effort or effort
        selector_runner = (
            writer_runner
            if runner is not None or (sel_model == model and sel_effort == effort)
            else make_codex_runner(model=sel_model, effort=sel_effort, mask_paths=mask_paths)
        )
        rev_model = review_model or model
        reviewer_runner = (
            writer_runner
            if runner is not None or (rev_model == model and review_effort == effort)
            else make_codex_runner(model=rev_model, effort=review_effort, mask_paths=mask_paths)
        )
        outline = build_outline(root, task=task, scope_paths=scope_paths, max_outline_bytes=max_outline_bytes)
        outline_bytes = len(outline.encode("utf-8"))
        (work / "outline.txt").write_text(outline, encoding="utf-8")

        # Call 1: Tool-less context selector
        sel_prompt = f"{SELECTOR_PREAMBLE}=== TASK ===\n{task.strip()}\n\n=== REPOSITORY OUTLINE ===\n{outline}"
        call1 = selector_runner("selector", sel_prompt, work / "call1")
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
            "syntax_ok": False,
            "syntax_error": "",
            "verify_rc": None,
            "verify_output": "",
            "auto_verified_tests": [],
        }
        review_status = "skipped"
        review_reverted = False
        review_error = ""
        profile_before = ""
        profile_after = ""
        profile_error = ""
        profile_hotspots: list[str] = []
        probe_count = 0
        probe_mismatches = 0
        probe_repaired = False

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
            call2 = writer_runner("writer", writer_prompt, work / "call2")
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

        # Call 3: Fresh tool-less adversarial reviewer & direct structured patcher
        if (
            review
            and applied
            and verify_res["syntax_ok"]
            and verify_res["verify_rc"] in (None, 0)
        ):
            if profile_cmd:
                profile_before, profile_error = run_profile_cmd(root, profile_cmd, timeout_s=profile_timeout_s)
                if profile_before:
                    (work / "profile_before.txt").write_text(profile_before + "\n", encoding="utf-8")
                    profile_hotspots = [f"{p}:{ln}" for p, ln in parse_profile_hotspots(root, profile_before)]
            review_ctx = build_review_context(root, touched_files, profile_output=profile_before)
            (work / "review_context.txt").write_text(review_ctx, encoding="utf-8")
            rev_prompt = f"{REVIEWER_PREAMBLE}=== TASK ===\n{task.strip()}\n\n{review_ctx}"
            call3 = reviewer_runner("reviewer", rev_prompt, work / "call3")
            calls.append(call3)
            if call3.rc != 0:
                review_status = "reverted"
                review_reverted = True
                review_error = f"reviewer failed with rc={call3.rc}: {call3.stderr}"
            else:
                try:
                    patch_body, probes = parse_review_reply(call3.reply)
                except FastPathError as exc:
                    patch_body, probes = "", []
                    review_status = "reverted"
                    review_reverted = True
                    review_error = str(exc)

                if not review_reverted:
                    cleaned_patch = strip_outer_fence(patch_body).strip()
                    if not cleaned_patch or cleaned_patch.upper() == "CLEAN":
                        review_status = "clean"
                    else:
                        pre_targets = _candidate_patch_targets(patch_body)
                        snap = _snapshot_files(root, list(dict.fromkeys([*touched_files, *pre_targets])))
                        r_res = verify_and_apply(root, patch_body, apply=True)
                        if not r_res.ok:
                            _restore_snapshot(root, snap)
                            review_status = "reverted"
                            review_reverted = True
                            review_error = r_res.error
                        else:
                            combined_touched = tuple(dict.fromkeys([*touched_files, *r_res.files]))
                            post_verify = verify_repo(root, combined_touched, verify_cmd=verify_cmd)
                            if not post_verify["syntax_ok"] or post_verify["verify_rc"] not in (None, 0):
                                _restore_snapshot(root, snap)
                                review_status = "reverted"
                                review_reverted = True
                                review_error = str(post_verify["syntax_error"] or post_verify["verify_output"] or "post-review verification failed")
                            else:
                                review_status = "repaired"
                                touched_files = combined_touched
                                tree_sha = r_res.tree_sha
                                verify_res = post_verify

                if probes and not review_reverted:
                    probe_count = len(probes)
                    try:
                        probe_results = run_differential_probes(root, probes, mask_paths=mask_paths)
                    except FastPathError as exc:
                        probe_results = []
                        if not review_error:
                            review_error = f"probe skipped: {exc}"
                    failing = [pr for pr in probe_results if not pr.matched]
                    probe_mismatches = len(failing)
                    if failing:
                        mismatch_txt = _format_probe_mismatches(failing)
                        (work / "probe_mismatches.txt").write_text(mismatch_txt, encoding="utf-8")
                        cand_ctx = build_review_context(root, touched_files)
                        repair_prompt = (
                            f"{PROBE_REPAIR_PREAMBLE}=== TASK ===\n{task.strip()}\n\n"
                            f"{mismatch_txt}\n\n{cand_ctx}"
                        )
                        call3b = reviewer_runner("probe_repair", repair_prompt, work / "call3b")
                        calls.append(call3b)
                        if call3b.rc == 0 and call3b.reply.strip():
                            p3b_targets = _candidate_patch_targets(call3b.reply)
                            snap3b = _snapshot_files(root, list(dict.fromkeys([*touched_files, *p3b_targets])))
                            r3b = verify_and_apply(root, call3b.reply, apply=True)
                            if not r3b.ok:
                                _restore_snapshot(root, snap3b)
                                review_error = f"probe repair failed to apply: {r3b.error}"
                            else:
                                touched3b = tuple(dict.fromkeys([*touched_files, *r3b.files]))
                                v3b = verify_repo(root, touched3b, verify_cmd=verify_cmd)
                                rerun = run_differential_probes(root, [f.spec for f in failing], mask_paths=mask_paths)
                                still_failing = [pr for pr in rerun if not pr.matched]
                                if (
                                    not v3b["syntax_ok"]
                                    or v3b["verify_rc"] not in (None, 0)
                                    or len(still_failing) >= len(failing)
                                ):
                                    _restore_snapshot(root, snap3b)
                                    review_error = str(
                                        v3b["syntax_error"]
                                        or v3b["verify_output"]
                                        or f"probe repair left {len(still_failing)}/{len(failing)} mismatches"
                                    )
                                else:
                                    probe_repaired = True
                                    review_status = "repaired"
                                    touched_files = touched3b
                                    tree_sha = r3b.tree_sha
                                    verify_res = v3b

                if profile_cmd and review_status == "repaired":
                    profile_after, after_err = run_profile_cmd(root, profile_cmd, timeout_s=profile_timeout_s)
                    if profile_after:
                        (work / "profile_after.txt").write_text(profile_after + "\n", encoding="utf-8")
                    if after_err and not profile_error:
                        profile_error = after_err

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
            "syntax_ok": verify_res["syntax_ok"],
            "syntax_error": verify_res["syntax_error"],
            "verify_rc": verify_res["verify_rc"],
            "verify_output": verify_res["verify_output"],
            "auto_verified_tests": verify_res.get("auto_verified_tests", []),
            "review_status": review_status,
            "review_reverted": review_reverted,
            "review_error": review_error,
            "probe_count": probe_count,
            "probe_mismatches": probe_mismatches,
            "probe_repaired": probe_repaired,
            "profile_before": profile_before,
            "profile_after": profile_after,
            "profile_error": profile_error,
            "profile_hotspots": profile_hotspots,
            "calls": [_call_summary(c) for c in calls],
        }
        if artifacts_dir is not None:
            (work / "result.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
        return result
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
