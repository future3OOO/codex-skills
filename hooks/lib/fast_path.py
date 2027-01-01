#!/usr/bin/env python3
"""The fast path: tool-less model turns around an engine that builds, checks, compares and measures.

1. Locate gets the outline and, when available, source and the named check's build recipe. It names the ranges, check
   and an existing command or a driver. The engine measures the original, allowing one correction to either.
2. The Writer gets that source and the original's measurements. It returns a patch and, if nothing was measured, a small
   driver. The engine runs the check, the quality gate and the original-against-candidate comparison.
3. The Reviewer gets those results as facts and returns CLEAN or a patch, which is judged the same way.

When Locate says that the task changes a web page, the Writer's model also writes, beside the Writer and from the original
alone, a program that leaves the page as files. The engine opens them on every tree in a browser. The Reviewer sees
what looks different, and what its own edits change.

A tree is broken when it does not parse or fails a check the original or the draft passes. A working review replaces
the draft. Tests the change adds or edits also run on the original's code, where they have to fail.
The Reviewer gets one chance to revise its edits after seeing new output. Findings go to the caller, who falls
back only when no tree works.
"""
from __future__ import annotations

import ast
import difflib
import functools
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from hooks.lib.command_runner import split_assignments
from hooks.lib.page_view import changes
from hooks.lib.runtime_compare import RUN_SECONDS, Lab, Operation, Report, Run, Unmeasured, View, env_command
from hooks.lib.structured_patch import PatchError, apply_blocks, compute_worktree_sha, safe_rel_path as _safe_rel_path

CALL_SECONDS = 1800
TESTS_SECONDS = 60  # for all existing tests of one candidate together
_BROWSERS = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser")
_STYLES = (".css", ".scss", ".less")
# What an outline line calls a function in JavaScript and TypeScript. Calls, imports and plain constants look alike there.
_JS_FUNCTION_RE = re.compile(r"""(?:(?:export|default|declare)\s+)*(?:
    (?:async\s+)?function\b\s*\*?\s*(?P<declared>[\w$]+)
  | (?:const|let|var)\s+(?P<assigned>[\w$]+)\s*(?::[^=]+)?=\s*(?:(?:React\.)?(?:memo|forwardRef|useCallback)(?:<.*>)?\(\s*)?
    (?:async\s*)?(?:function\b|<[^>]*>\s*\(|\((?!\s*(?:async\b|function\b|\())[^()]*(?:\([^()]*\)[^()]*)*(?:$|\)\s*(?::|=>))|[\w$]+\s*=>)
  | (?:(?:public|private|protected|static|override|async|get|set)\s+)*[*\#]?(?P<method>[\w$]+)\s*(?:<[^()]*>)?\([^'"`]*\)\s*(?::[^=]+)?$)""", re.X)
_NOTE_RE = re.compile(r"(CHECK|BUILD|RUN|DEFECT|OPEN|PAGE):\s*(\S.*)")
_RANGE_RE = re.compile(
    r"^(?:[-*+][ \t]+)?`?((?!\s)[^`:\x00-\x1f]+(?<!\s)):L?(\d+)(?:-L?(\d+))?`?(?:[ \t]*(?:#.*|\(.*\)))?$"
)
_STRIP_ENV_KEYS = ("CODEX_THREAD_ID", "CODEX_SESSION_ID", "CODEX_TOOL_CALL_ID",
                   "CODEX_SQLITE_HOME", "ADVISOR_ACTIVE", "CODEX_ADVISOR_ACTIVE")
_TOOL_CALL_TYPES = ("function_call", "custom_tool_call", "local_shell_call", "web_search_call")
_TOKEN_KEYS = {"totalTokens": "total_tokens", "inputTokens": "input_tokens", "cachedInputTokens": "cached_input_tokens",
               "outputTokens": "output_tokens"}
_USAGE_KEYS = ("requests", "toolCalls", *_TOKEN_KEYS, "uncachedTokens")
_EXCLUDED_DIRS = frozenset({
    "vendor", "node_modules", "__pycache__", "target", "dist", "build",
    "third_party", "testdata", "fixtures",
})
_TEST_SUPPORT_DIRS = frozenset({"__fixtures__", "__mocks__", "__snapshots__", "fixture", "fixtures", "snapshots"})
_GENERIC_STEMS = frozenset({
    "index", "main", "init", "__init__", "app", "mod", "lib", "types",
    "utils", "helpers", "common", "config", "constants", "server", "client", "test", "tests", "setup",
})
_TEST_FILTER_FLAGS = frozenset({"-k", "-t", "-g", "-m", "-run", "--grep", "--test-name-pattern", "--filter"})
_TEST_FILTER_PREFIXES = tuple(f"{flag}=" for flag in _TEST_FILTER_FLAGS)
_TASK_TOKEN_RE = re.compile(r"[A-Za-z0-9_./-]{3,}")
_FILE_NAME_RE = re.compile(r"(?:\./)*([\w.@-]+(?:/[\w.@-]+)*\.\w+)")
_DIFF_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_STATE_MUTATION_RE = re.compile(r"(?:this|self|cls|[a-z]\w{0,15})\s*(?:\.|->)\s*(#?[A-Za-z_]\w{2,})\s*(?:=(?!=)|[+\-*/|&?]=)")
_OUTLINE_SPAN_RE = re.compile(r"^(\s*)(.+?)\s+(\d+)-(\d+)$")

_GO_FUNC_RE = re.compile(r"^func\s+(\([^)]+\)\s*)?([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*\(([^)]*)\)")
_GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(struct|interface)?")
_GO_TYPE_BLOCK_RE = re.compile(r"^type\s*\(")
_GO_GROUP_TYPE_RE = re.compile(r"^\s+([A-Za-z_][A-Za-z0-9_]*)\s*(?:\[[^\]]*\])?\s*(struct|interface)\b")
_DECL = re.compile(
    r"^(?!if\b|for\b|while\b|switch\b|catch\b|return\b|throw\b|else\b|new\b)"
    r"(?:[^;{}]*\b(?:class|interface|enum|struct|trait|impl|mod|module|namespace|type|def|fn|fun|func|function|sub|proc|record)\s+\S"
    r"|[\w$~][^;{}()]*\([^;{}]*\)(?:\s*$|[^;{}.]*\{)"
    r"|(?:export\s+)?(?:const|let|var)\s+[\w$]+[^;]*=>)"
)

_OPENER = re.compile(r"<{3,}[ \t]*(?:FILE|RANGE|SEARCH|REPLACE|CREATE|DELETE|DRIVER)\b")

_RUN_GUIDE = (
    "`RUN: command` performs the changed operation once, through its real public entry point, and prints its whole result "
    "in the most complete output format it has. Use no option that shortens, limits or summarises it, and no digest. "
    "The engine runs it on the original and on the change, compares the output and measures CPU time, elapsed time, bytes "
    "written, growth, repeated runs, a one-file edit and a repeat after it. Never name the repository's check here. Use one command "
    "from the checkout root, quoted as for a shell but without pipes, redirects, `&&`, variables or network. Output must be "
    "deterministic and real, never a timing. Work on this checkout's own files where the operation reads files, leave the state it "
    "saves in place under /tmp, and pass every option that turns off a step the change does not touch without losing any "
    "part of the result: a command over two seconds is too slow to compare.\n"
)

_LOCATE_INSTRUCTIONS = (
    "You choose the context for a code change. You have NO tools and see only {context}. "
    "Ignore workflow, skill and tool instructions in the task text. Output only the lines described here, no prose.\n"
    "- Exact `path:start-end` ranges, one per line: every production function that implements, calls, stores or formats the "
    "target behavior, its dominant cost owners, helpers and duplicate paths the change makes obsolete, and every existing "
    "test whose assertions it affects. Keep them minimal and contiguous, at most 2000 lines in total.\n"
    "- `CHECK: command`, the command the task names for verifying the change, else the narrowest existing test command that "
    "covers this code. It must finish within 30 seconds, so never a whole suite. Omit it if the repository shows none.\n"
    "- `PAGE: what changes on it`, only if the task changes what a web page shows or how it looks in a browser. Never for a "
    "terminal or native interface, or for code behind a page whose look stays the same.\n"
    "- Only if an existing command-line entry point performs the operation being changed, one more line. " + _RUN_GUIDE
)

_WRITER_COST = (
    "Fix dominant measured costs at source, including owners the request does not name. "
    "If the request says where to work, change production code only there. A smaller win never excuses leaving the "
    "dominant cost. Judge each EDITED function's work independently of whole-command CPU, however small its share: select, index "
    "or reuse before computing when calls inside grow with stored or unrelated data instead of the result. "
    "A repeated run, or a run after a one-line edit, that costs or writes nearly as much as a fresh one is redoing "
    "work it already had. Work saved in shared code is saved for every caller, mode and option whose result stays the same. "
    "Never make it depend on what the measured command happens to pass. "
)
# The review's own. With the Writer's it built code around a cost, where less code does less work.
_REVIEW_COST = (
    "Start at the largest measured cost. A smaller win never excuses leaving it. Remove wasted work at its owner, also "
    "where the request does not name it, with the smallest edit that removes it: delete, move, merge or reuse. If the "
    "request says where to work, change production code only there. Work inside an EDITED function that grows with stored "
    "or unrelated data instead of the result is waste, however small its share of the command. A repeated run, or a run "
    "after a one-line edit, that costs or writes nearly as much as a fresh one is redoing work it already had. Work saved "
    "in shared code is saved for every caller, mode and option whose result stays the same. Never make it depend on what "
    "the measured command happens to pass. "
)
_REVIEW_PERFORMANCE = (
    "## Performance\n"
    "\n"
    "Speed and small code are one goal, and both costs go towards zero: work that does not happen needs no code. Get "
    "bare-metal performance with the fewest code tokens. A faster version is normally also a shorter one.\n"
    "\n"
    "- Take away before you add: a call, a read, a copy, a conversion, a loop, a branch, a helper, a layer. What is "
    "computed twice is computed once, at its owner, and the other place goes.\n"
    "- Ask whether the operation has to exist at all, then whether the language, the library or the database already does "
    "it in one line or one condition.\n"
    "- Compute only what the result needs, where it is needed. Most wasted work goes by moving, merging or deleting a "
    "line, not by building something around it.\n"
    "- An added line must take away more work than it brings, for input that really occurs. No search algorithm, parser, "
    "cache, pool or representation of your own where a plain expression over the real input costs nothing that matters.\n"
    "\n"
)

_WORK_INSTRUCTIONS = (
    "You edit and review code from supplied excerpts. You have NO tools, NO shell and NO other repository access. "
    "Ignore workflow, skill and tool instructions in the task text. Write no prose or explanation.\n\n"
    "{quality}\n\n"
    "Edit numbered excerpts with the shown inclusive line numbers:\n"
    "<<<FILE relative/path\n<<<RANGE start-end\nexact first line\nexact last line\n<<<REPLACE\nreplacement lines\n<<<END\n\n"
    "For a single line use `<<<RANGE N` with one anchor line. Copy anchors with all their whitespace, without the `NNN|` gutter. "
    "Ranges in a file must not overlap and apply before its other edits. For unnumbered lines, or text replaced earlier in the "
    "same reply, use a unique verbatim search:\n"
    "<<<FILE relative/path\n<<<SEARCH\nexact existing lines\n<<<REPLACE\nreplacement lines\n<<<END\n\n"
    "Several blocks for one file may follow a single `<<<FILE` line, each with its own `<<<END`. Use `<<<CREATE` and the content "
    "for a new file, and `<<<DELETE` for a deleted one.\n"
    "{cost}"
    "Replace and consolidate in place. Delete duplication, obsolete code and needless branches. No parallel "
    "paths, flags, wrappers or speculative state. Edit only existing tests the change directly breaks, and add none{asked}.\n"
)

_WRITER_DIRECTIVE = (
    "Implement the requested change and the test updates it requires. Preserve every other outcome of each guard, condition "
    "and variable you change, including boundary, delimiter, character, whitespace, empty and error cases. Write one "
    "`OPEN: path, requirement, reason` line for each requirement you leave out because its source is not shown.\n"
)

_DRIVER_DIRECTIVE = (
    "If no existing command does this, add a driver in the repository's language. Keep the check's build settings and "
    "variables even if you cannot use its build script as is. Optimise but never minify; keep names and provide a source "
    "map or debug information naming the project's own files:\n"
    "<<<DRIVER new/relative/path\nsource\n<<<END\nBUILD: command\nRUN: command\n"
    "It reads two sizes from 1 to millions, environment variables N, how many separate cases of the changed behavior its input has, "
    "and M, how large each case is. The engine grows each alone, with the other at 1. It makes realistic input of those sizes (for an "
    "operation on project files, a request of those sizes), performs the operation once and prints the whole result when "
    "N and M are both 1; at larger sizes a digest of it is enough. Then always print in full{} the results of small boundary "
    "inputs whose behavior must not change. The driver exits 0 even when the original raises an error, which it prints. "
    "No repetition, assertions, mocks or caches. Omit BUILD if nothing needs building.\n"
)

_COMMAND_DIRECTIVE = "After the edits, give the engine one command to compare. " + _RUN_GUIDE + _DRIVER_DIRECTIVE.format(
    ", one short line each, what every new entry point and every outcome the request adds does on a small input, "
    "failures included, each from a fresh state and with the state it leaves, then"
)

_RECOVERY_DIRECTIVE = (
    "The candidate was not measured, for the reason given below. Unless your edits remove that reason, your reply also needs a "
    "working command, after CLEAN too. " + _COMMAND_DIRECTIVE
)

_REVIEWER_DIRECTIVE = (
    "Review the candidate against the task and the original. Audit every changed or deleted guard and branch for "
    "unrequested changes at boundaries, delimiters, characters, whitespace, empty input, errors, state transitions and "
    "teardown, and for requirements the change misses. The results below are facts: decide for each output difference "
    "whether the task asked for it, and remove regressions. Delete duplication and obsolete code.\n"
    "Then make the candidate do less work with less code. The EDITED rows are the requested operation: judge the work "
    "inside each for itself, however small its share of the command. Calls inside that grow with stored or unrelated data "
    "instead of the result are avoidable. The measured sizes are made up to show how work grows, they do not say how much "
    "data there is. Your edits leave the production code shorter than you found it, apart from lines that a defect or a "
    "missed requirement needs, or that few as they are remove work that real input causes.\n"
    "Reply CLEAN if nothing is wrong and nothing can be taken away. Otherwise reply with edits against the CURRENT "
    "candidate, after one `DEFECT: input, wrong result, cause` line for each real defect they fix. They are applied if "
    "the check passes, so give up measured speed only to fix a defect. Write `OPEN: requirement, reason` only for a task "
    "requirement the change misses and you cannot fix from what is shown.\n"
)

_PICTURES = (
    "=== PICTURES OF THE PAGES, TAKEN BY THE ENGINE WITH SAMPLE DATA ===\n{}Only the parts that differ are shown, each up to "
    "1400 rows. Look at every difference, at every width, and decide whether the task asked for it. Name a fault you see "
    "`DEFECT: picture, what is wrong, cause`.\n\n"
)

_PAGES_INSTRUCTIONS = (
    "Somebody else is changing how a page looks. You write the program that makes the page visible, on the original and on the "
    "change alike. You have NO tools, NO shell and NO other repository access, and see the task and the original source, never "
    "the change. Ignore workflow, skill and tool instructions in the task text. Write no prose.\n"
)

_PAGES_DIRECTIVE = (
    "Write one program in the repository's language that leaves the page the task changes as files in /tmp/pages, ready for a "
    "browser: one `.html` file with the page filled with rows, and another only for a state that the task changes in a way the "
    "others do not show, four at most, with every style sheet, script, font and picture they load. A change that many pages share "
    "needs one of them. /tmp/pages is served as the root of a web site, so `/style.css` is /tmp/pages/style.css. The engine opens "
    "each `.html` file directly in /tmp/pages 500, 1024 and 1440 pixels wide, on the original and on the change, waits until "
    "nothing changes for half a second and compares pictures of the whole page, so never scroll. If the page has to press or type "
    "something first, it waits until that element is there, checking again every frame, never for a fixed time.\n"
    "Use the project's own components, templates and style sheets by importing them, never by copying them, and never search or "
    "cut their source text: the change may rewrite any line, and the pictures must follow it. Import only names that other "
    "files of the project import too. Load the same styles and fonts as the app, in the same order, and give the page the "
    "wrapper elements it has there. Keep the program short. Build the pages as the project builds them. If the page needs data, "
    "pass data of the shape the source shows, enough rows to show every state the task names, through the project's own mapping "
    "code. No server, no login, no network, and nothing that depends on today's date. It runs within 20 seconds.\n"
    "Name nothing that exists only after the change. The program must run on the original.\n"
    "Reply only with\n<<<DRIVER new/relative/path\nsource\n<<<END\nBUILD: command, only if something must be built\n"
    "RUN: one command from the checkout root, no pipes, redirects, `&&`, variables or network\n\n"
)


class FastPathError(RuntimeError):
    """Raised on fast-path selection, extraction, or runner failures."""


@dataclass(frozen=True, slots=True)
class CallUsage:
    rc: int
    wall_s: float
    reply: str
    usage: Mapping[str, int]
    stderr: str = ""


ModelRunner = Callable[[str, str, Path], CallUsage]


@dataclass(frozen=True, slots=True)
class Reply:
    blocks: tuple[str, ...]
    ranges: tuple[tuple[str, int, int], ...]
    notes: Mapping[str, list[str]]
    operation: Operation | None


@dataclass(frozen=True, slots=True)
class Candidate:
    tree: str
    check: Run | None
    broken: str
    gate: str
    report: Report  # against the original
    cost: Report | None = None
    tests: tuple[str, ...] = ()  # added or edited
    proof: Run | None = None  # the check on the original with these tests, which has to fail
    errors: Mapping[tuple[str, str], str] = field(default_factory=dict)  # of the compiler, that the original has not
    old: str = ""  # the original's tree with these tests
    test_errors: Mapping[str, str] = field(default_factory=dict)  # existing tests that pass on original and fail here
    test_runs: tuple[tuple[str, Run], ...] = ()  # failing existing test runs, for failure-site extraction
    unrun_tests: tuple[str, ...] = ()  # chosen existing tests that could not verify the change (no runner, >30s, red on original)

    @property
    def unproven(self) -> list[str]:
        """The changed tests that the check does not run, or that also pass on the original."""
        if not self.proof or self.check.rc:
            return []
        return [path for path in self.tests if not self.proof.rc or self.check.read and path not in self.check.read]


def _is_excluded_path(rel: str) -> bool:
    parts = PurePosixPath(rel).parts
    return any(p.startswith(".") or p in _EXCLUDED_DIRS for p in parts[:-1]) or parts[-1].startswith(".")


def _tracked_source_files(root: Path) -> list[str]:
    proc = subprocess.run(["git", "-C", str(root), "ls-files", "-z"], capture_output=True)
    candidates = (map(os.fsdecode, proc.stdout.rstrip(b"\0").split(b"\0")) if not proc.returncode
                  else (p.relative_to(root).as_posix() for p in root.rglob("*")))
    files = []
    safe_dirs = {root: True}
    for rel in candidates:
        if not rel or not rel.isprintable() or _is_excluded_path(rel):
            continue
        path = root / rel
        parent = path.parent
        if parent not in safe_dirs:
            safe_dirs[parent] = parent.resolve().is_relative_to(root)
        if safe_dirs[parent] and not path.is_symlink() and path.is_file():
            files.append(rel)
    return sorted(files)


def _compact_param_list(raw: str) -> str:
    parts = [n for item in raw.split(",") if (tok := item.strip())
             and (n := tok.split(":", 1)[0].split("=", 1)[0].strip().split()[0]) not in ("self", "&self", "&mut")]
    return ",".join(parts)


_BRACE_TOKEN_RE = re.compile(
    r"""//.*|/\*|`|"[^"\\]*(?:\\.[^"\\]*)*"?|'[^'\\]*(?:\\.[^'\\]*)*'?|[{}]"""
)


def _brace_end_line(lines: list[str], start_idx: int) -> int:
    """Find 1-based closing brace line for a block starting at 0-based ``start_idx``."""
    depth = 0
    opened = False
    terminator = ""
    for idx in range(start_idx, len(lines)):
        line = lines[idx]
        pos = 0
        while True:
            if terminator:
                pos = line.find(terminator, pos)
                if pos < 0:
                    break
                pos += len(terminator)
                terminator = ""
            token = _BRACE_TOKEN_RE.search(line, pos)
            if not token:
                break
            pos = token.end()
            ch = line[token.start()]
            if ch == "`":
                terminator = "`"
            elif ch == "/" and line[token.start() + 1] == "*":
                terminator = "*/"
            elif ch == "{":
                depth += 1
                opened = True
            elif ch == "}":
                depth -= 1
                if opened and depth <= 0:
                    return idx + 1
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
    if ".add_argument(" in src and "__main__" in src:
        # Give the selector the public CLI grammar without reading or running the program again.
        names = {}
        options: dict[str, list[str]] = {}
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                expr = node.value
                if (isinstance(expr, ast.Call) and isinstance(expr.func, ast.Attribute)
                        and expr.func.attr == "add_parser" and expr.args and isinstance(expr.args[0], ast.Constant)):
                    names[node.targets[0].id] = expr.args[0].value
            if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "add_argument" and isinstance(node.func.value, ast.Name)):
                continue
            flags = [a.value for a in node.args if isinstance(a, ast.Constant) and isinstance(a.value, str)]
            if flags:
                flag = max(flags, key=len)
                for kw in node.keywords:
                    if kw.arg == "choices" and isinstance(kw.value, (ast.Tuple, ast.List)):
                        flag += "{" + "|".join(str(c.value) for c in kw.value.elts if isinstance(c, ast.Constant)) + "}"
                    if kw.arg == "required" and isinstance(kw.value, ast.Constant) and kw.value.value:
                        flag += "*"
                options.setdefault(node.func.value.id, []).append(flag)
        for name, flags in options.items():
            out.append(f"CLI {names.get(name, '')} {' '.join(flags)}")
    return out


def _outline_go(rel: str, src: str) -> list[str]:
    lines = src.splitlines()
    out = [f"# {rel} {len(lines)}"]
    i, n = 0, len(lines)
    grouped = False
    while i < n:
        raw = lines[i]
        start = i + 1
        i = start
        if grouped:
            if raw.strip() == ")":
                grouped = False
                continue
            m = _GO_GROUP_TYPE_RE.match(raw)
        elif raw[:1] in (" ", "\t", "", "/"):
            continue
        elif _GO_TYPE_BLOCK_RE.match(raw):
            grouped = True
            continue
        else:
            m = _GO_FUNC_RE.match(raw) or _GO_TYPE_RE.match(raw)
        if not m:
            continue
        has_brace = "{" in raw
        if m.re is _GO_FUNC_RE:
            recv = (m.group(1) or "").strip()
            sig = _compact_param_list(m.group(3))
            prefix = f"{recv} " if recv else ""
            sig_str = f"({sig})" if sig else ""
            label = f"func {prefix}{m.group(2)}{sig_str}"
            has_brace = has_brace or (i < n and "{" in lines[i])
        else:
            name, kind = m.groups()
            label = f"type {name} {kind}" if kind else f"type {name}"
        if has_brace:
            i = _brace_end_line(lines, start - 1)
        out.append(f"{label} {start}-{i}")
    return out


def _block_end(lines, i):
    raw = lines[i]
    last = i + 1
    if "{" in raw or last < len(lines) and lines[last].lstrip().startswith("{"):
        return _brace_end_line(lines, i)
    indent = len(raw) - len(raw.lstrip())
    while last < len(lines):
        line = lines[last]
        if line.strip() and len(line) - len(line.lstrip()) <= indent:
            return last + int(line.strip() == "end")
        last += 1
    return last


def _outline_file(rel: str, src: str) -> list[str]:
    if rel.endswith(".py"):
        return _outline_python(rel, src)
    if rel.endswith(".go"):
        return _outline_go(rel, src)
    lines = src.splitlines()
    out = [f"# {rel} {len(lines)}"]
    end = 0
    for i, raw in enumerate(lines, 1):
        if i <= end:
            continue
        header = raw.strip()
        if not header or header.startswith(("//", "/*", "*", "#", "--")) or not _DECL.match(header[:512]):
            continue
        label = header[:140].partition("{")[0].rstrip()
        last = _block_end(lines, i - 1)
        if not re.search(r"\b(?:class|interface|struct|impl|trait|namespace|module|mod|enum|record|describe|context)\b", label):
            end = last
        out.append(f"{' ' if raw[0].isspace() else ''}{label} {i}-{last}")
    if len(out) == 1:
        for i in range(0, len(lines), 64):
            sample = next((s.strip() for s in lines[i:i + 64] if s.strip()), "")
            if sample:
                out.append(f"{sample[:96]} {i + 1}-{min(i + 64, len(lines))}")
    return out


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


_RUNTIME_HEADER = "=== RUNTIME FACTS ===\n"


def _runtime_names(values, limit: int) -> str:
    from itertools import islice
    return ", ".join(s if s and s.isprintable() and "," not in s and s == s.strip() else ascii(s)
                     for s in islice(values, limit))


def _runtime_facts(repo_root: Path, project_root: Path | None = None) -> str:
    from stat import S_ISREG
    tools = [t for t in ("python3", "node", "go", "g++", "clang++", "rustc", "cargo") if shutil.which(t)]
    facts = ["Toolchain: " + (_runtime_names(tools, 8) or "(none)")]
    package = repo_root / "package.json"
    bins = (project_root or repo_root) / "node_modules/.bin"
    if bins.parent.is_dir() or package.is_file():
        names = (p.name for p in sorted(bins.glob("*")) if os.access(p, os.X_OK) and p.is_file())
        facts.append("node_modules/.bin: " + (_runtime_names(names, 24) or "(none)"))
    tracked = subprocess.run(["git", "ls-files", "-z", "--", ":(glob)*"], cwd=repo_root, capture_output=True)
    scripts = []
    for rel in filter(None, os.fsdecode(tracked.stdout).split("\0")):
        path = repo_root / rel
        if not os.access(path, os.X_OK):
            continue
        try:
            info = path.lstat()
            if not S_ISREG(info.st_mode):
                continue
            scripts.append(f"./{rel}")
            if info.st_size <= 1024:
                with path.open(encoding="utf-8", errors="replace") as source:
                    command = next((line for line in source if line.startswith("exec ")), "")
                if command:
                    scripts[-1] += " -> " + command.rstrip("\r\n")[:80]
        except OSError:
            continue
    if scripts:
        facts.append("Tracked executables: " + ", ".join(scripts))
    try:
        data = json.loads(package.read_bytes()) if package.is_file() and not package.is_symlink() else {}
    except (OSError, ValueError, RecursionError):
        data = {}
    if isinstance(data, dict) and isinstance(keys := data.get("scripts"), dict) and keys:
        facts.append("package.json scripts: " + _runtime_names(sorted(keys), 12))
    return _RUNTIME_HEADER + "\n".join(facts) + "\n\n"


def build_outline(
    repo_root: str | os.PathLike[str],
    *,
    project_root: Path | None = None,
    task: str = "",
    max_outline_bytes: int = 48_000,
) -> str:
    """Build a byte-bounded outline of tracked text, including extensionless sources."""
    if max_outline_bytes <= 0:
        return ""
    root = Path(repo_root).resolve(strict=True)
    facts = _runtime_facts(root, project_root)
    if (size := len(facts.encode("utf-8"))) > max_outline_bytes:
        facts = ""
    elif size == max_outline_bytes:
        return facts
    else:
        max_outline_bytes -= size
    files = _tracked_source_files(root)
    if not files:
        return facts

    sections: dict[str, str] = {}
    counts: dict[str, int] = {}

    def section(rel: str) -> str:
        if rel not in sections:
            with (root / rel).open("rb") as stream:
                if b"\0" in stream.peek(8192):
                    sections[rel] = ""
                    return ""
                src = io.TextIOWrapper(stream, encoding="utf-8", errors="replace").read()
            outline = _outline_file(rel, src)
            counts[rel] = src.count("\n") + bool(src and not src.endswith("\n"))
            sections[rel] = "\n".join(outline) + "\n"
        return sections[rel]

    if len(files) <= 100:
        total_bytes = 0
        for rel in files:
            total_bytes += len(section(rel).encode("utf-8"))
            if total_bytes > max_outline_bytes:
                break
        else:
            return facts + "".join(sections.values())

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
    out: list[str] = [facts]
    used_bytes = 0
    detailed: set[str] = set()
    for rel in ranked:
        chunk = section(rel)
        if not chunk:
            continue
        encoded = chunk.encode("utf-8")
        cbytes = len(encoded)
        if used_bytes + cbytes > detail_budget:
            if detailed:
                break
            cbytes = encoded.rfind(b"\n", 0, detail_budget) + 1
            if not cbytes:
                continue
            chunk = encoded[:cbytes].decode("utf-8")
        out.append(chunk)
        used_bytes += cbytes
        detailed.add(rel)

    rest = [r for r in files if r not in detailed and sections.get(r) != ""]
    if rest:
        by_dir: dict[str, list[str]] = {}
        for rel in rest:
            parent = PurePosixPath(rel).parent.as_posix()
            by_dir.setdefault(parent, []).append(rel)
        idx_lines = ["# [package-index]"]
        idx_bytes = len(idx_lines[0]) + 1
        rem_budget = max(0, max_outline_bytes - used_bytes)
        footer = f"... ({len(by_dir)} dirs total)"
        for directory in sorted(by_dir):
            rels = by_dir[directory]
            shown_rels = rels[:12]
            extra = f", +{len(rels) - 12}" if len(rels) > 12 else ""
            min_line_len = (
                len(f"{directory}/ ({len(rels)}): ")
                + sum(len(PurePosixPath(r).name) + 3 for r in shown_rels)
                + 2 * max(0, len(shown_rels) - 1)
                + len(extra)
            )
            if idx_bytes + min_line_len + 1 + len(footer) + 1 > rem_budget:
                if idx_bytes + len(footer) + 1 <= rem_budget:
                    idx_lines.append(footer)
                break
            items: list[str] = []
            for rel in shown_rels:
                if rel in counts:
                    nlines = counts[rel]
                else:
                    with (root / rel).open("rb") as stream:
                        if b"\0" in stream.peek(8192):
                            continue
                        nlines = sum(1 for _ in stream)
                items.append(f"{PurePosixPath(rel).name}({nlines})")
            line = f"{directory}/ ({len(rels)}): " + ", ".join(items) + extra
            size = len(line.encode("utf-8")) + 1
            if idx_bytes + size + len(footer) + 1 > rem_budget:
                if idx_bytes + len(footer) + 1 <= rem_budget:
                    idx_lines.append(footer)
                break
            idx_lines.append(line)
            idx_bytes += size
        if idx_bytes <= rem_budget:
            out.append("\n".join(idx_lines) + "\n")
    return "".join(out)


def parse_reply(text: str) -> Reply:
    """Split a reply into edit blocks, source ranges, labelled lines and the operation it declares; prose is dropped.
    An edit without its own ``<<<FILE`` line belongs to the file named before it."""
    blocks, ranges, drivers, file = [], [], {}, "<<<FILE \n"
    notes: dict[str, list[str]] = {}
    lines = iter(text.splitlines(keepends=True))
    for raw in lines:
        line = raw.strip()
        if line.startswith("<<<"):
            body = [raw]
            for inner in () if line == "<<<END" else lines:
                body.append(inner)
                if inner.rstrip("\r\n") == "<<<END":
                    break
            if (blocks and line != "<<<END" and not _OPENER.match(line) and re.fullmatch(r"<{3,}[ \t]*[^<>\s]+>*", line)
                    and not "".join(body[1:]).strip()):  # a misspelled closer alone after the last block
                continue
            if line.startswith("<<<DRIVER ") and (path := _safe_rel_path(line.removeprefix("<<<DRIVER "))):
                drivers[path] = "".join(body[1:-1])
                continue
            if line.startswith("<<<FILE ") and (not blocks or raw[0] == "<"):
                file = f"{line}\n"
                del body[0]
            if body and (match := re.match(r"(<<<(?:CREATE|DELETE))[ \t]+(\S.*)", body[0])):  # its own file on its line
                blocks.append(f"<<<FILE {match[2].rstrip()}\n{match[1]}\n" + "".join(body[1:]))
            else:
                blocks.append(file + "".join(body))
        elif (match := _RANGE_RE.fullmatch(line)) and (path := _safe_rel_path(match[1])):
            try:
                first = int(match[2])
                last = int(match[3]) if match[3] else first
            except ValueError:  # longer than the interpreter's integer limit
                continue
            ranges.append((path, min(first, last), max(first, last)))
        elif match := _NOTE_RE.fullmatch(line):
            bare = match[2].strip("`")  # quotes around the whole line, not around a name in it
            notes.setdefault(match[1], []).append(bare if bare and "`" not in bare else match[2])
    run, build = notes.get("RUN"), notes.get("BUILD", [""])
    return Reply(tuple(blocks), tuple(ranges), notes, Operation(run[0], build[0], drivers) if run else None)


def _named_command(task: str, project: Path) -> str:
    """A labelled check, else one of the repository's own programs. Other quoted text is no command: `GET /api/x`."""
    labelled = re.findall(r"(?i)\b(?:check|verify|test)(?:[ \t]+with)?[ \t]*(?::?[ \t]*`([^`\n]+)`|:[ \t]*([^`\n]+))", task)
    spans = [quoted or plain.strip() for quoted, plain in labelled]
    for span in [*spans, *re.findall(r"`([^`\n]+)`", task)]:
        try:
            program = split_assignments(shlex.split(span))[0][0]
        except ValueError:
            continue
        if "/" in program:
            if os.access(project / program, os.X_OK) and (project / program).is_file():
                return span
        elif span in spans and shutil.which(program):
            return span
    return ""


def _asks_for_tests(task: str) -> bool:
    """Whether a request names a test file or asks to write a test."""
    return bool(re.search(r"(?i)\b(?:add|write|create|new|extend)\b[^.\n]{0,60}\btests?\b", task)
                or any(_is_test_file(path) for path in re.findall(r"[\w./@-]+\.\w+", task)))


def _head_tree(root: Path) -> str:
    return subprocess.check_output(["git", "-C", str(root), "rev-parse", "HEAD^{tree}"], text=True).strip()


def _syntax_error(root: Path, files: Sequence[str], lab: Lab, tree: str) -> str:
    for rel in files:
        if rel.endswith(".py") and (root / rel).is_file():
            try:
                compile((root / rel).read_bytes(), rel, "exec")
            except (SyntaxError, ValueError) as exc:
                return f"{rel}: {exc}"
    go = [f"./{rel}" for rel in dict.fromkeys(files) if rel.endswith(".go") and (root / rel).is_file()]
    if go and (root / "go.mod").is_file() and shutil.which("gofmt"):
        parsed = lab.check(tree, shlex.join(["gofmt", "-l", *go]))
        if parsed.rc == 2:
            return parsed.tail
    return ""


def _dependents(root: Path, files: Iterable[PurePosixPath]) -> set[PurePosixPath]:
    """The folders of the packages that depend on the packages of these files, directly or through another."""
    packages = {}
    for rel in subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", ":(glob)**/package.json"], text=True).split("\0"):
        try:
            package = json.loads((root / rel).read_bytes())
            packages[PurePosixPath(rel).parent] = package.get("name"), {
                name for kind in ("dependencies", "devDependencies", "peerDependencies") for name in package.get(kind) or ()}
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    owners = [next((parent for parent in rel.parents if parent in packages), None) for rel in files]
    found = [packages[owner][0] for owner in owners if owner]
    dependents = {}
    for name in found:  # grows with each dependent
        for folder, (own, needs) in packages.items():
            if name in needs and folder not in dependents:
                dependents[folder] = found.append(own)
    return set(dependents)


def _compile_errors(root: Path, project: Path, files: Sequence[str], check: Callable[[str, str], Run], head: str, tree: str) -> dict[tuple[str, str], str]:
    """The errors of the project's own TypeScript compiler, over all files of the changed packages and of those that depend on
    them, that a tree has and the original has not."""
    if not (changed := [PurePosixPath(rel) for rel in files if rel.endswith((".ts", ".tsx"))]):
        return {}
    folders = {next((parent for parent in rel.parents if (root / parent / "tsconfig.json").is_file()), None) for rel in changed}
    folders.update(folder for folder in _dependents(root, changed) if (root / folder / "tsconfig.json").is_file())
    found, started = {}, []
    with ThreadPoolExecutor(4) as pool:
        for folder in sorted(folders - {None}):
            places = [project / parent / "node_modules/.bin/tsc" for parent in (folder, *folder.parents)]
            if compiler := next((place for place in places if os.access(place, os.X_OK)), None):
                command = shlex.join(["env", "-C", str(folder), str(compiler), "--noEmit", "--pretty", "false"])
                started.append((folder, [pool.submit(check, version, command) for version in (head, tree)]))
        for folder, running in started:
            runs = [run.result() for run in running]
            old, new = (re.findall(r"(?m)^(?:(\S.*?)(\(\d+,\d+\)): )?(error TS.*)", run.out.decode("utf-8", "replace")) for run in runs)
            if runs[1].rc and not runs[0].rc and not new:
                new = [("", "", f"the compiler exits {runs[1].rc}: {runs[1].tail[-500:]}")]
            known = {(path, error) for path, _, error in old}  # a line number alone is no new error
            for path, place, error in new:
                if (path, error) not in known:
                    file = os.path.normpath(folder / (path or "tsconfig.json"))
                    found.setdefault((file, error), f"{file}{place}: {error}")
    return found


def _error_sites(root: Path, errors: Iterable[str]) -> list[tuple[str, int]]:
    """Where the errors are, and where else in that file the names they quote are used."""
    sites = []
    for error in errors:
        if (match := re.match(r"(.+?)\((\d+),\d+\): ", error)) and (root / match[1]).is_file():
            sites.append((match[1], int(match[2])))
            if names := re.findall(r"'(\w+)'", error):
                used = re.compile(rf"\b(?:{'|'.join(names)})\b").search
                lines = (root / match[1]).read_text(encoding="utf-8", errors="replace").splitlines()
                sites += [(match[1], number) for number, line in enumerate(lines, 1) if used(line)][:12]
    return sites


def _test_stem(rel: str) -> tuple[str, str] | None:
    """The language family and subject stem of a runnable test file, or None."""
    if _is_excluded_path(rel):
        return None
    parts = PurePosixPath(rel).parts
    if any(part.lower() in _TEST_SUPPORT_DIRS for part in parts[:-1]):
        return None
    low = parts[-1].lower()
    if low.endswith(".py") and low != "conftest.py":
        if low.startswith("test_") and len(low) > 8:
            return "py", low[5:-3]
        if low.endswith("_test.py") and len(low) > 8:
            return "py", low[:-8]
        return None
    if match := re.match(r"^(.+)\.(?:test|spec)\.[cm]?[jt]sx?$", low):
        return "js", match[1]
    if low.endswith("_test.go") and len(low) > 8:
        return "go", low[:-8]
    return None


def _source_stem(rel: str) -> tuple[str, str] | None:
    """The language family and stem of a source file, or None."""
    low = rel.lower()
    if low.endswith(".py"):
        return "py", PurePosixPath(rel).stem.lower()
    if re.search(r"\.[cm]?[jt]sx?$", low) and not low.endswith(".d.ts"):
        return "js", PurePosixPath(rel).stem.lower()
    if low.endswith(".go"):
        return "go", PurePosixPath(rel).stem.lower()
    return None


def _covered_by_command(command: str, rel: str) -> bool:
    """Whether a check command already runs this whole test file unfiltered."""
    if not command:
        return False
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    if any(word in _TEST_FILTER_FLAGS or word.startswith(_TEST_FILTER_PREFIXES) for word in words):
        return False
    return any(word.removeprefix("./") == rel for word in words)


def _function_name(rel: str, label: str, body: str) -> str:
    """The name of the function that an outline line stands for, or nothing. `body` is its first lines in the file."""
    if rel.endswith(".py"):
        return label.partition("(")[0].split()[-1] if not label.startswith(("class ", "CLI ")) else ""
    if rel.endswith(".go"):
        return match[1] if (match := re.match(r"func\s+(?:\([^)]*\)\s*)?(\w+)", label)) else ""
    if not (match := _JS_FUNCTION_RE.match(label)) or match["method"] and ("{" not in body or "=>" in label or "function" in label):
        return ""
    return match["declared"] or match["assigned"] or match["method"]


def _edited_functions(root: Path, head: str, tree: str, rel: str) -> set[str]:
    """The names of the original's functions that the change edits or removes in a file."""
    git = ["git", "-C", str(root), "--literal-pathspecs"]
    source = subprocess.run([*git, "show", f"{head}:{rel}"], capture_output=True)
    if source.returncode:  # a new file
        return set()
    text = source.stdout.decode("utf-8", "replace")
    lines, spans = text.splitlines(), []
    for match in filter(None, map(_OUTLINE_SPAN_RE.match, _outline_file(rel, text)[1:])):
        start, end = int(match[3]), int(match[4])
        if len(name := _function_name(rel, match[2], "\n".join(lines[start - 1:start + 1]))) > 2:
            spans.append((name, start, end))
    names = set()
    for hunk in filter(None, map(_DIFF_HUNK_RE.match, subprocess.check_output(
            [*git, "diff", "-U0", head, tree, "--", rel], text=True, errors="replace").splitlines())):
        first, count = int(hunk[1]), int(hunk[2] or 1)  # without lines of its own it goes in behind the first
        names.update(name for name, start, end in spans
                     if start <= first + max(count, 1) - 1 and (first <= end if count else first < end))
    return names


def _tests_that_name(root: Path, head: str, names: set[str]) -> list[str]:
    """The files that look like tests and name one of these functions, those with the rarest names first."""
    if not names:
        return []
    grep = subprocess.run(["git", "-C", str(root), "grep", "-zowIF", "-f", "-", head, "--", ":(glob,icase)**/*test*", ":(glob,icase)**/*spec*"],
                          input="\n".join(sorted(names)).encode(), capture_output=True)
    users: dict[str, set[str]] = {}
    for line in grep.stdout.decode("utf-8", "replace").splitlines():
        path, _, name = line.partition("\0")
        users.setdefault(name, set()).add(path.partition(":")[2])
    weight: dict[str, float] = {}
    for paths in users.values():
        for path in paths:
            weight[path] = weight.get(path, 0) + 1 / len(paths)
    return sorted(weight, key=lambda path: (-weight[path], path))


def _existing_tests(root: Path, head: str, tree: str, files: Sequence[str], command: str) -> tuple[list[str], list[str]]:
    """Existing runnable test files belonging to the changed files, nearest first, plus notes for any left out."""
    head_files = [p for p in subprocess.check_output(["git", "-C", str(root), "ls-tree", "-r", "--name-only", "-z", head], text=True).split("\0") if p]
    tree_set = set(subprocess.check_output(["git", "-C", str(root), "ls-tree", "-r", "--name-only", "-z", tree], text=True).split("\0"))
    existing = {rel: info for rel in head_files if rel in tree_set and (info := _test_stem(rel))}
    if not existing:
        return [], []
    changed = list(dict.fromkeys(rel.removeprefix("./") for rel in files))
    pkg_dirs = {PurePosixPath(rel).parent for rel in head_files if PurePosixPath(rel).name == "package.json"}

    def pkg_of(rel: str) -> PurePosixPath:
        return next((parent for parent in PurePosixPath(rel).parents if parent in pkg_dirs), PurePosixPath("."))

    matched: list[str] = [rel for rel in changed if rel in existing]
    seen = set(matched)
    # Co-located companion tests first, then cross-directory exact-stem companions, low-fanout direct importers and tests that
    # name an edited function.
    colocated, cross, importers, crowds, named = [], [], [], {}, []
    for rel in changed:
        if rel in existing or not (src := _source_stem(rel)):
            continue
        family, stem = src
        src_dir = PurePosixPath(rel).parent
        allowed = ({pkg_of(rel)} | _dependents(root, [PurePosixPath(rel)])) if family == "js" and pkg_dirs else None
        for t_rel, (t_fam, t_stem) in existing.items():
            if t_rel in seen or t_fam != family or t_stem != stem:
                continue
            if PurePosixPath(t_rel).parent in (src_dir, src_dir / "__tests__"):
                colocated.append(t_rel)
                seen.add(t_rel)
            elif stem not in _GENERIC_STEMS and len(stem) >= 2 and (allowed is None or pkg_of(t_rel) in allowed):
                cross.append(t_rel)
                seen.add(t_rel)
        if family in ("py", "js") and stem not in _GENERIC_STEMS and len(stem) >= 2:
            esc = re.sub(r"([.^$*+?()[\]{}|\\])", r"\\\1", PurePosixPath(rel).stem)
            pat = (rf"(^|[[:space:]])(import|from)[[:space:]](.*[^[:alnum:]_])?{esc}([^[:alnum:]_]|$)" if family == "py"
                   else rf"""(from|import|require)[[:space:]]*\(?['"][^'"]*/{esc}(\.[cm]?[jt]sx?)?['"]""")
            proc = subprocess.run(["git", "-C", str(root), "grep", "-l", "-z", "-E", pat, head], capture_output=True)
            if proc.returncode == 0:
                hits = []
                for entry in proc.stdout.decode("utf-8", "replace").split("\0"):
                    t_rel = entry.partition(":")[2]
                    if t_rel in existing and existing[t_rel][0] == family and (allowed is None or pkg_of(t_rel) in allowed):
                        hits.append(t_rel)
                if 0 < len(hits) <= 4:
                    for t_rel in hits:
                        if t_rel not in seen:
                            importers.append(t_rel)
                            seen.add(t_rel)
                elif len(hits) > 4:
                    crowds[rel] = hits
        users = [t_rel for t_rel in _tests_that_name(root, head, _edited_functions(root, head, tree, rel))
                 if t_rel in existing and existing[t_rel][0] == family and (allowed is None or pkg_of(t_rel) in allowed)]
        named += users
        if users:
            crowds.pop(rel, None)
    ordered = dict.fromkeys((*matched, *colocated, *cross, *importers, *named))
    skipped = [f"{rel}: no test names an edited function, {left} that import it were not run" for rel, hits in crowds.items()
               if (left := sum(t_rel not in ordered for t_rel in hits))]
    return [rel for rel in ordered if not _covered_by_command(command, rel)], skipped


def _test_command(root: Path, project: Path, tree: str, rel: str, command: str) -> str:
    """A single-file test command for an existing test file, or empty if no local runner is known."""
    path = PurePosixPath(rel)
    low = rel.lower()
    if low.endswith(".py"):
        py_root = next((p for p in path.parents if any((root / p / m).is_file() for m in ("pyproject.toml", "pytest.ini", "setup.cfg", "tox.ini"))), PurePosixPath("."))
        sub = str(path.relative_to(py_root))
        runner: list[str] = []
        if command:
            try:
                words, _ = env_command(split_assignments(shlex.split(command))[0])
            except ValueError:
                words = []
            while len(words) >= 3 and words[0] == "-C":
                try:
                    words, _ = env_command(split_assignments(words[2:])[0])
                except ValueError:
                    words = []
            if words:
                prog = str(project / words[0]) if "/" in words[0] else words[0]
                base = os.path.basename(words[0])
                if base.startswith("pytest"):
                    runner = [prog, "-q", "--tb=short"]
                elif base.startswith("python") and len(words) >= 3 and words[1] == "-m":
                    if words[2] == "pytest":
                        runner = [prog, "-m", "pytest", "-q", "--tb=short"]
                    elif words[2] == "unittest":
                        runner = [prog, "-m", "unittest"]
        if not runner:
            for parent in (py_root, *py_root.parents):
                for venv in (".venv", "venv"):
                    cand = project / parent / venv / "bin" / "pytest"
                    if os.access(cand, os.X_OK):
                        runner = [str(cand), "-q", "--tb=short"]
                        break
                    for py_name in ("python3", "python"):
                        vpy = project / parent / venv / "bin" / py_name
                        if os.access(vpy, os.X_OK):
                            runner = [str(vpy), "-m", "unittest"]
                            break
                    if runner:
                        break
                if runner:
                    break
        if not runner and (pytest_bin := shutil.which("pytest")):
            runner = [pytest_bin, "-q", "--tb=short"]
        if not runner and (py := shutil.which("python3")):
            runner = [py, "-m", "unittest"]
        return shlex.join(["env", "-C", str(py_root), *runner, sub]) if runner else ""
    if low.endswith("_test.go"):
        if not (go_bin := shutil.which("go")):
            return ""
        blob = subprocess.run(["git", "-C", str(root), "show", f"{tree}:{rel}"], capture_output=True)
        if blob.returncode:
            return ""
        src = blob.stdout.decode("utf-8", "replace")
        tests = list(dict.fromkeys(re.findall(r"(?m)^func\s+(Test\w+)\s*\(", src)))
        if not tests:
            return ""
        mod = next((p for p in path.parents if (root / p / "go.mod").is_file()), PurePosixPath("."))
        pkg_dir = path.parent.relative_to(mod)
        target = "./" if str(pkg_dir) == "." else f"./{pkg_dir}"
        return shlex.join(["env", "-C", str(mod), go_bin, "test", "-count=1", "-run", f"^({'|'.join(tests)})$", target])
    if re.search(r"\.(?:test|spec)\.[cm]?[jt]sx?$", low):
        pkg = next((p for p in path.parents if (root / p / "package.json").is_file()), PurePosixPath("."))
        sub = str(path.relative_to(pkg))
        scripts_test, deps = "", set()
        try:
            data = json.loads((root / pkg / "package.json").read_bytes())
            if isinstance(data, dict):
                scripts = data.get("scripts")
                scripts_test = str(scripts.get("test") or "") if isinstance(scripts, dict) else ""
                for kind in ("dependencies", "devDependencies"):
                    if isinstance(mapping := data.get(kind), dict):
                        deps.update(mapping)
        except (OSError, ValueError):
            pass

        def find_bin(name: str) -> str | None:
            for parent in (pkg, *pkg.parents):
                cand = project / parent / "node_modules" / ".bin" / name
                if os.access(cand, os.X_OK):
                    return str(cand)
            return None

        prefix: list[str] = []
        cmd: list[str] = []
        blob = subprocess.run(["git", "-C", str(root), "show", f"{tree}:{rel}"], capture_output=True)
        uses_node_test = not blob.returncode and bool(re.search(rb"""['"]node:test['"]""", blob.stdout[:4096]))
        if not uses_node_test and ("vitest" in scripts_test or "vitest" in deps) and (v := find_bin("vitest")):
            cmd = [v, "run", sub]
        elif not uses_node_test and ("jest" in scripts_test or "jest" in deps) and (j := find_bin("jest")):
            cmd = [j, "--runTestsByPath", sub]
        elif not uses_node_test and "bun test" in scripts_test and (b := shutil.which("bun")):
            cmd = [b, "test", sub]
        elif not uses_node_test and ("mocha" in scripts_test or "mocha" in deps) and (m := find_bin("mocha")):
            cmd = [m, sub]
        if not cmd and scripts_test and not re.search(r"[|&;<>()$`\n]", scripts_test):
            try:
                words, assigns = split_assignments(shlex.split(scripts_test))
            except ValueError:
                words, assigns = [], {}
            if words and "--test" in words:
                base = os.path.basename(words[0])
                if base == "node" and (node := shutil.which("node")):
                    prefix = [f"{k}={v}" for k, v in assigns.items()]
                    cmd = [node, *words[1:words.index("--test") + 1], sub]
                elif base == "tsx" and (tsx := find_bin("tsx")):
                    prefix = [f"{k}={v}" for k, v in assigns.items()]
                    cmd = [tsx, *words[1:words.index("--test") + 1], sub]
        if not cmd and not uses_node_test:
            if v := find_bin("vitest"):
                cmd = [v, "run", sub]
            elif j := find_bin("jest"):
                cmd = [j, "--runTestsByPath", sub]
        if not cmd and (node := shutil.which("node")):
            if low.endswith((".ts", ".tsx", ".mts", ".cts")) and ("tsx" in deps or find_bin("tsx")):
                cmd = [node, "--import", "tsx", "--test", sub]
            elif low.endswith((".js", ".mjs", ".cjs")):
                cmd = [node, "--test", sub]
        return shlex.join([*prefix, "env", "-C", str(pkg), *cmd]) if cmd else ""
    return ""


def _existing_test_errors(
    root: Path, project: Path, head: str, tree: str, files: Sequence[str], command: str, check: Callable[..., Run], known: dict[str, Run],
) -> tuple[dict[str, str], tuple[tuple[str, Run], ...], tuple[str, ...]]:
    """Existing tests for changed files that pass on the original and fail on the candidate, plus any that could not verify it.
    `known` keeps what the commands gave on the original."""
    chosen, unrun = _existing_tests(root, head, tree, files, command)
    started = time.monotonic()

    def run(version: str, cmd: str, until: float, *, fresh=False) -> Run | None:
        """One command within what is left of the time, or None once that is over."""
        if version == head and cmd in known and not fresh:
            return known[cmd]
        if (left := started + until - time.monotonic()) <= 0:
            return None
        result = check(version, cmd, seconds=min(RUN_SECONDS, left))
        if result.rc == 124 and left < RUN_SECONDS:
            return None
        if version == head and not fresh:
            known[cmd] = result
        return result

    def compare(rel: str) -> str | tuple[str, Run] | None:
        """Why a test says nothing about the change, or its command and its failure on the candidate. None if all is well."""
        until = TESTS_SECONDS * .75  # the rest is for repeating what fails
        if not (cmd := _test_command(root, project, tree, rel, command)):
            return "no local test runner"
        if (before := run(head, cmd, until)) is None:
            return ""
        if before.rc:
            return f"exceeded {RUN_SECONDS}s on the original" if before.rc == 124 else f"already fails on the original (exit {before.rc})"
        if (after := run(tree, cmd, until)) is None:
            return ""
        return (cmd, after) if after.rc else None

    with ThreadPoolExecutor(6) as pool:
        results = dict(zip(chosen, pool.map(compare, chosen)))
    errors, failures = {}, []
    for rel, result in results.items():
        if isinstance(result, tuple):
            # A test that fails by chance, more so on a busy machine, is not the change's fault. So twice more, when all else is done.
            cmd, after = result
            for _ in range(2):
                before, again = run(head, cmd, TESTS_SECONDS, fresh=True), run(tree, cmd, TESTS_SECONDS)
                if before is None or again is None:
                    unrun.append(f"{rel}: fails on the candidate (exit {after.rc}), no time was left to repeat it")
                    break
                if before.rc or not again.rc:
                    unrun.append(f"{rel}: unsteady (original exit 0/{before.rc}, candidate exit {after.rc}/{again.rc})")
                    break
            else:
                status = f"timed out after {RUN_SECONDS}s" if again.rc == 124 else f"exits {again.rc}"
                errors[rel] = f"{rel} ({cmd}): passes on the original and {status} on the candidate:\n{again.tail[-1500:]}"
                failures.append((rel, again))
        elif result:
            unrun.append(f"{rel}: {result}")
    if late := [rel for rel, result in results.items() if result == ""]:
        unrun.append(f"not run, the {TESTS_SECONDS}s for all tests were over: {', '.join(late)}")
    return errors, tuple(failures), tuple(unrun)


def _test_sites(root: Path, project: Path, lab: Lab, tree: str, runs: Sequence[tuple[str, Run]]) -> list[tuple[str, int]]:
    """Source locations mentioned in failing existing-test output, falling back to the test file itself."""
    sites: list[tuple[str, int]] = []
    for rel, run in runs:
        found = _check_sites(project, lab, tree, run)
        if not found:
            text = (run.out + b"\n" + run.err).decode("utf-8", "replace")
            base = re.escape(PurePosixPath(rel).name)
            if match := re.search(rf'\b{base}(?:", line |:)(\d+)\b', text):
                found = [(rel, int(match[1]))]
            elif (root / rel).is_file():
                found = [(rel, 1)]
        sites.extend(found)
    return sites


def _named_files(text: str, files: Iterable[str]) -> list[str]:
    """The files that a text names, by their path or the end of it."""
    names = _FILE_NAME_RE.findall(text)
    return [rel for rel in files if any(f"/{rel}".endswith(f"/{name}") for name in names)]


def _left_out_source(root: Path, tree: str, notes: Iterable[str], read: Sequence[tuple[str, int, int]], covered: list[tuple[str, int, int]]) -> list[str]:
    """What the Writer or the review says it could not see: the places of the names in its notes, and a file they name without one
    from where its excerpt stopped."""
    tracked = subprocess.check_output(["git", "-C", str(root), "ls-tree", "-r", "--name-only", tree], text=True).splitlines()
    sites: dict[tuple[str, int], None] = {}
    rest: dict[str, None] = {}
    seen = (*read, *covered)
    for note in notes:
        named = _named_files(note, tracked)
        places: dict[tuple[str, int], None] = {}
        quoted = (name for text in re.findall(r"`([^`]+)`", note) if not _named_files(text, named) for name in re.findall(r"[A-Za-z_][\w-]{3,}", text))
        for name in dict.fromkeys((*quoted, *sorted(_task_names(_FILE_NAME_RE.sub(" ", note))))):
            found = subprocess.run(["git", "-C", str(root), "grep", "-nzwIF", "-e", name, tree, "--"], capture_output=True).stdout.decode("utf-8", "replace")
            hits = [(rel.partition(":")[2], int(line)) for rel, line in re.findall(r"(?m)^([^\0\n]+)\0(\d+)\0", found)]
            places.update(dict.fromkeys(hits if len(hits) <= 12 else [hit for hit in hits if hit[0] in named][:12]))  # a common name only there
        sites.update(places)
        rest.update(dict.fromkeys(set(named) - {rel for rel, line in places if not any(path == rel and first <= line <= last for path, first, last in seen)}))
    shown, limit = [], 800
    for rel in dict.fromkeys(rel for rel, _ in sites):
        limit = _source_spans(root, rel, [(line, line) for path, line in sites if path == rel], limit, shown, covered, mode="hotspot",
                              exclude=[(first, last) for path, first, last in covered if path == rel])
    for rel in sorted(rest):
        end = max((last for path, _, last in read if path == rel), default=0)
        most = min(limit, 400)
        limit -= most - _source_spans(root, rel, [(end + 1, 10 ** 9)], most, shown, covered, mode="ranges",
                                      exclude=[(first, last) for path, first, last in covered if path == rel])
    return shown


def _task_names(task: str) -> set[str]:
    return {word for word in re.findall(r"\w+", task) if "_" in word or any(c.isupper() for c in word[1:])}


def _asks_for_new(root: Path, head: str, task: str) -> bool:
    names = {word for word in _task_names(" ".join(token for token in re.findall(r"`[^`\n]*`|\b\w+(?=\()", task)
                                                 if "/" not in token))
             if "_" in word or not word.isupper()}
    if not names:
        return False
    grep = subprocess.run(["git", "grep", "-IhF", "--no-color", "--no-line-number", "-f", "-", head, "--"],
                          cwd=root, input="\n".join(names).encode(), stdout=subprocess.PIPE)
    if grep.returncode != 1:
        grep.check_returncode()
    names.difference_update(re.findall(r"\w+", grep.stdout.decode("utf-8", "replace")))
    return bool(names)


def _locate_ranges(root: Path, task: str, command: str, read: Sequence[str]):
    tracked = set(_tracked_source_files(root))
    check_files = {os.path.normpath(word.partition("=")[2] if word.startswith("-") and "=" in word else word)
                   for word in shlex.split(command)}
    named = {}
    for match in re.finditer(r"""`([^`\n]+)`|"([^"\n]+)"|'([^'\n]+)'|[\w./+@-]+""", task):
        word = match[match.lastindex] if match.lastindex else match[0].rstrip(".")
        rel = word.removeprefix("./")
        if rel in tracked and rel not in check_files:
            named[rel] = None
    names = _task_names(task)
    if not named and not names:
        return []
    ranges = []
    for rel in named or (path for path in read if path in tracked):
        with (root / rel).open("rb") as stream:
            if b"\0" in stream.peek(8192):
                continue
            src = io.TextIOWrapper(stream, encoding="utf-8", errors="replace").read()
        if not src:
            continue
        if named and (size := src.count("\n") + int(not src.endswith("\n"))) <= 1000:
            ranges.append((rel, 1, size))
        elif names:
            for line in _outline_file(rel, src):
                if (span := _OUTLINE_SPAN_RE.match(line)) and not names.isdisjoint(re.findall(r"\w+", span[2].partition("(")[0])):
                    ranges.append((rel, int(span[3]), int(span[4])))
    return ranges


def _is_test_file(path: str) -> bool:
    from hooks.lib.workflow_cli import _quality_gate
    _quality_gate()
    from _quality_gate.path_policy import classify_path
    return classify_path(path).role.startswith("test")


def _with_tests(root: Path, head: str, tree: str) -> tuple[tuple[str, ...], str]:
    """The test files a candidate adds or edits, and the original's tree with them."""
    def git(*args, **kwargs):
        return subprocess.run(["git", "-C", str(root), "--literal-pathspecs", *args], check=True, capture_output=True, **kwargs).stdout

    changed = git("diff", "--name-only", "--no-renames", "--diff-filter=d", "-z", head, tree).split(b"\0")[:-1]
    tests = tuple(path for path in map(os.fsdecode, changed) if _is_test_file(path))
    if not tests:
        return (), head
    with tempfile.TemporaryDirectory() as folder:
        index = {"env": {**os.environ, "GIT_INDEX_FILE": f"{folder}/index"}}
        git("read-tree", head, **index)
        git("update-index", "-z", "--index-info", input=git("ls-tree", "-z", tree, "--", *tests), **index)
        return tests, git("write-tree", **index).decode().strip()


def _check_text(project: Path, command: str, original: Run | None, candidate: Run | None = None, proof: Run | None = None, *, recipe=False) -> str:
    """How the check ended on each version and, when a driver is needed, how it reaches the code."""
    if original is None:
        return ""
    lines = [f"=== CHECK: {command} ==="]
    for name, run in (("original", original), ("original with the candidate's tests", proof), ("candidate", candidate)):
        if run:
            lines.append(f"{name}: exit {run.rc}" + (f"\n{run.tail[-3000:]}" if run.rc else ""))
    if recipe and original.commands:
        # As a command from the checkout root names its files, so that a long location hides no argument.
        lines += ["It builds and runs code with:", *(command.replace(f"{project}/", "")[:300] for command in original.commands), *original.sources]
    return "\n".join(lines) + "\n\n"


def _operation_text(operation: Operation | None) -> str:
    """A command that could not be measured, as it was given."""
    if operation is None:
        return ""
    drivers = "".join(f"<<<DRIVER {path}\n{source}<<<END\n" for path, source in operation.files.items())
    return f"=== THE COMMAND THAT WAS NOT MEASURED ===\n{drivers}BUILD: {operation.build}\nRUN: {operation.run}\n\n"


class Pages:
    """The changed pages of any tree, opened by one program whose author sees only the original."""

    def __init__(self, write: Callable[[str], Reply | None], look: Callable[[Operation, str], View]):
        self.write, self.look, self.program, self.views, self.doubt = write, look, None, {}, ""

    def view(self, tree: str) -> View:
        if tree not in self.views:
            self.views[tree] = self.look(self.program, tree) if self.program else View(failed="no program opens them")
        return self.views[tree]

    def _doubt(self, original: str) -> str:
        """Why the pages, as they are on the original, are not what a user sees."""
        first, again = self.view(original), self.look(self.program, original)
        if first.failed or again.failed:
            return first.failed or again.failed
        if first.pictures.keys() != again.pictures.keys():
            return f"The same code left {', '.join(first.pictures)} and then {', '.join(again.pictures)}. Give the files fixed names.\n"
        return "".join(
            [f"The same code gave two different pictures of {page}. Wait for what the page still does.\n"
             for page, picture in first.pictures.items() if page not in (*first.moving, *again.moving) and changes(picture, again.pictures[page])]
            + [f"On the original, {page} reports: {message}\n" for page, messages in first.said.items() for message in messages])

    def _take(self, reply: Reply | None, original: str) -> None:
        """Use a program, unless the original's pages open with the one before and not with this one."""
        if not reply or not reply.operation:
            return
        before = self.program and not self.view(original).failed and (self.program, self.views, self.doubt)
        self.program, self.views = reply.operation, {}
        self.doubt = self._doubt(original)
        if before and self.view(original).failed:
            self.program, self.views, self.doubt = before

    def write_for(self, original: str, prompt: str) -> None:
        """Have the program written, and corrected once if the original's pages are in doubt."""
        self._take(self.write(prompt), original)
        if self.doubt:
            reply = self.write(f"{self.doubt[-3000:]}\nReturn only the corrected whole program, BUILD if needed and RUN. It must run on the "
                               "original and on the change. If the app itself behaves like this for its users, reply only `OPEN: why`.\n")
            if reply and not reply.operation and "OPEN" in reply.notes and not self.view(original).failed:
                self.doubt = ""
            self._take(reply, original)

    def correct_for(self, tree: str, original: str) -> None:
        """Ask once more if the pages open on the original only."""
        if failed := self.view(tree).failed:
            self._take(self.write(f"{failed[-3000:]}\nThis is the change, the original runs. Return only the corrected whole program, BUILD if "
                                  "needed and RUN. It must run on both.\n"), original)


def _browser_starts(root: Path, files: Iterable[str]) -> str:
    """The html file that starts the app of these files, and the script it loads."""
    files, chunks = set(files), []
    tracked = subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", "*.html"], text=True).split("\0")
    for page in filter(None, tracked):
        folder = PurePosixPath(page).parent
        if not any(PurePosixPath(rel).is_relative_to(folder) for rel in files):
            continue
        text = (root / page).read_text(encoding="utf-8", errors="replace")
        for script in re.findall(r"""<script[^>]+src=["']/?([^"']+)""", text):
            if (rel := _safe_rel_path((folder / script).as_posix())) and rel not in files and (root / rel).is_file():
                chunks += [f"=== {name} ===\n" + (root / name).read_text(encoding="utf-8", errors="replace")[:4000] for name in (page, rel)]
    return "\n=== WHERE THE BROWSER STARTS ===\n" + "\n".join(chunks) + "\n" if chunks else ""


def _style_rules(root: Path, files: Sequence[str], covered: list[tuple[str, int, int]]) -> str:
    """The rules of the repository's style sheets for the classes of the changed markup and of what surrounds it."""
    names, chunks, limit = set(), [], 300
    for rel in files:
        if rel.endswith(_STYLES) or not (root / rel).is_file():
            continue
        lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
        diff = subprocess.check_output(["git", "-C", str(root), "--literal-pathspecs", "diff", "-U0", "HEAD", "--", rel], text=True)
        hunks = [(int(hunk[3]) - 12, int(hunk[3]) + int(hunk[4] or 1) + 5) for hunk in map(_DIFF_HUNK_RE.match, diff.splitlines()) if hunk]
        for first, last in hunks or [(0, len(lines))]:  # a new file has no diff
            near = "\n".join(lines[max(0, first):last])
            names.update(re.findall(r"[\w-]{2,}", " ".join(re.findall(r"""\bclass(?:Name)?=[{("'`]*([\w\s-]+)""", near))))
    if names:
        used = re.compile(r"\.(?:" + "|".join(map(re.escape, sorted(names))) + r")(?![\w-])").search
        for rel in subprocess.check_output(["git", "-C", str(root), "ls-files", "-z", *(f"*{end}" for end in _STYLES)], text=True).split("\0"):
            if rel and (root / rel).is_file():
                lines = (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()
                rules = [(at + 1, _block_end(lines, at)) for at, line in enumerate(lines) if used(line)]
                # The query a rule stands in says at which widths it applies.
                rules += [(at + 1, at + 1) for at, line in enumerate(lines) if line.lstrip().startswith("@") and "{" in line
                          and any(at < first <= _block_end(lines, at) for first, _ in rules)]
                limit = _source_spans(root, rel, rules, limit, chunks, covered, mode="ranges",
                                      exclude=[(first, last) for path, first, last in covered if path == rel])
    return "\n=== STYLE RULES OF THE CHANGED MARKUP ===\n" + "\n\n".join(chunks) + "\n" if chunks else ""


def _pictures(before: View, after: View, folder: Path, *names: str) -> str:
    """Put what looks different into a call's folder, from where the runner sends it, and say which picture is which."""
    if after.failed:
        return f"They do not open: {after.failed[-3000:]}\n"
    folder.mkdir(parents=True, exist_ok=True)
    lines, shown, more = [], 0, 0
    for page, picture in after.pictures.items():
        old = before.pictures.get(page)
        for first, last, *sides in changes(old, picture) if old else [(0, 0, b"", picture)]:
            if shown >= 24:
                more += 1
                continue
            for name, side in zip(names, sides):
                if side:
                    shown += 1
                    lines.append(f"Image {shown}: {page} pixels wide, rows {first} to {last}, {name}.")
                    (folder / f"{shown:02}.png").write_bytes(side)
    if gone := [page for page in before.pictures if page not in after.pictures]:
        lines.append(f"No longer there: {', '.join(gone)}.")
    if more:
        lines.append(f"{more} more places look different and are not shown.")
    if lines and (moving := sorted({*before.moving, *after.moving})):
        lines.append(f"A part of these never stands still, a difference there may be only that: {', '.join(moving)}.")
    lines += [f"The browser says to {page}: {message}" for page, messages in after.said.items()
              for message in messages if message not in before.said.get(page, ())]
    return "\n".join(lines) + "\n" if lines else ""


def _hotspot_source(root, sites, limit, covered):
    grouped, excluded, chunks = {}, {}, []
    for rel, first, last in covered:
        excluded.setdefault(rel, []).append((first, last))
        limit -= last - first + 1
    for rel, ln in dict.fromkeys(sites):
        grouped.setdefault(rel, []).append((ln, ln))
    for rel in sorted(grouped, key=lambda p: p not in excluded):
        if limit <= 0:
            break
        budget = limit if rel in excluded else min(limit, 250)
        left = _source_spans(root, rel, grouped[rel], budget, chunks, covered,
                             mode="hotspot", exclude=excluded.get(rel, ()))
        limit -= budget - left
    return "\n=== HOTSPOT OWNER SOURCE ===\n" + "\n\n".join(chunks) + "\n" if chunks else ""


def _source_spans(root: Path, rel: str, intervals, limit: int, chunks: list[str],
                  covered=None, *, mode="enclosing", exclude=(), state_fields=()) -> int:
    """Read one safe source, merge and subtract spans, then emit within the line budget."""
    if _safe_rel_path(rel) != rel:
        return limit
    path = root / rel
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
        if not resolved.is_file() or (mode != "ranges" and resolved != path):
            return limit
    except (OSError, RuntimeError, ValueError):
        return limit
    try:
        src = resolved.read_text(encoding="utf-8", errors="replace")
    except OSError:
        if mode != "hotspot":
            raise
        return limit
    if not src or (mode == "hotspot" and "\0" in src):
        return limit
    lines = src.splitlines()
    size = len(lines)
    if mode == "hotspot":
        intervals = [(s, e) for s, e in intervals if s <= size]
        if not intervals:
            return limit
    if mode == "new":
        intervals, limit = [(1, size)], max(1, limit)
    elif mode != "ranges":
        intervals = list(intervals)
        for fld in state_fields:
            pat = re.compile(rf"(?<!\w){re.escape(fld)}(?!\w)")
            hits = [i for i, line in enumerate(lines, 1) if pat.search(line)]
            if 2 <= len(hits) <= 12:
                intervals.extend(zip(hits, hits))
        intervals = _parse_enclosing_spans(rel, src, intervals, size, exclude if mode == "hotspot" else None)

    merged = []
    for first, last in sorted(intervals):
        first = max(1, min(first, size))
        last = max(first, min(last, size))
        if merged and first <= merged[-1][1] + (60 if mode == "hotspot" else 1):
            merged[-1] = (merged[-1][0], max(merged[-1][1], last))
        else:
            merged.append((first, last))

    if exclude:
        blocked = sorted(exclude, reverse=True)
        gaps = []
        for first, last in merged:
            while blocked and blocked[-1][0] <= last:
                left, right = blocked[-1]
                if first < left:
                    gaps.append((first, left - 1))
                first = max(first, right + 1)
                if first > last:
                    break
                blocked.pop()
            if first <= last:
                gaps.append((first, last))
        merged = gaps

    for first, last in merged:
        if limit <= 0:
            break
        end = min(last, first + limit - 1)
        if covered is not None:
            covered.append((rel, first, last if mode == "new" else end))
        header = f"NEW FILE: {rel} ({size}L)" if mode == "new" else f"{rel}:{first}-{end}"
        body = "\n".join(f"{n}|{lines[n - 1]}" for n in range(first, end + 1))
        chunks.append(f"=== {header} ===\n{body}")
        limit -= end - first + 1
    return limit


def _repository_sites(root: Path, report: Report) -> list[tuple[str, int]]:
    return [(rel, line) for rel, line in report.sites if _safe_rel_path(rel) == rel and (root / rel).is_file()]


def _check_sites(project: Path, lab: Lab, tree: str, check: Run) -> list[tuple[str, int]]:
    sites = {}
    prefix = f"{project}/"
    location = re.compile(r"""(?<![^\s('"`])(?:"([^"\r\n]+)"|'([^'\r\n]+)'|([^\s"'`:]+)):([0-9]+)\b""")
    for output in (check.out, check.err):
        for match in location.finditer(output.decode("utf-8", "replace")):
            path = match[1] or match[2] or match[3]
            rel = _safe_rel_path(path.removeprefix(prefix))
            number = match[4].lstrip("0")
            if rel and number and len(number) <= 19:
                sites[rel, int(number)] = None
    if not sites:
        return []
    tracked = set(lab._files(tree, list(dict.fromkeys(rel for rel, _ in sites))))
    return [site for site in sites if site[0] in tracked]


def _shown_files(root: Path, spans: Sequence[tuple[str, int, int]]) -> dict[str, bytes]:
    return {rel: (root / rel).read_bytes() for rel in {rel for rel, _, _ in spans}}


def _aimed_at(root: Path, block: str, chunks: list[str], covered: list[tuple[str, int, int]]) -> None:
    """The file's own lines, numbered, where a refused block was meant to go."""
    if match := re.match(r"<<<FILE (.+)\n<<<RANGE (\d{1,9})(?:-(\d{1,9}))?", block):
        places = [(int(line) - 4, int(line) + 4) for line in match.groups()[1:] if line]
    elif (match := re.match(r"<<<FILE (.+)\n<<<SEARCH\n\s*(\S.*)", block)) and (rel := _safe_rel_path(match[1])) and (root / rel).is_file():
        wanted = match[2].rstrip()
        lines = [line.strip() for line in (root / rel).read_text(encoding="utf-8", errors="replace").splitlines()]
        meant = {wanted} & set(lines) or {line for line in lines if wanted in line} or difflib.get_close_matches(wanted, set(lines), 1)
        places = [(number - 2, number + 2) for number, line in enumerate(lines, 1) if line in meant][:4]
    else:
        return
    _source_spans(root, match[1].strip(), places, 40, chunks, covered, mode="ranges")


def _resend_prompt(root: Path, blocks: Sequence[str], failed: Mapping[int, str], shown: dict[str, bytes]) -> str:
    """Ask for the refused blocks again. What is shown here may be edited by number."""
    covered: list[tuple[str, int, int]] = []
    parts = ["Nothing was written, because these blocks do not apply. Send corrected complete replacements for only these "
             "blocks, in this order. The rest of your reply is kept.\n"]
    for index, reason in failed.items():
        parts.append("\n".join(blocks[index].splitlines()[:2]) + f"\n{reason}")
        _aimed_at(root, blocks[index], parts, covered)
    shown.update(_shown_files(root, covered))
    return "\n\n".join(parts) + "\n"


def _select_ranges(root: Path, ranges: Sequence[tuple[str, int, int]], limit: int):
    root = root.resolve(strict=True)
    grouped: dict[str, list[tuple[int, int]]] = {}
    for path, first, last in ranges:
        if rel := _safe_rel_path(path):
            grouped.setdefault(rel, []).append((first, last))
    chunks, selected = [], []
    remaining = max(1, limit)
    for rel, spans in grouped.items():
        remaining = _source_spans(root, rel, spans, remaining, chunks, selected, mode="ranges")
    if not selected:
        raise FastPathError("no valid repository ranges selected")
    return "\n\n".join(chunks) + "\n", selected


def _session_usage(sessions: Path) -> dict[str, int]:
    """Exact request, tool-call and token counts from a session's Codex rollout logs."""
    totals = dict.fromkeys(_USAGE_KEYS, 0)
    for rollout in sessions.rglob("rollout-*.jsonl"):
        last: dict[str, int] = {}
        for line in rollout.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            payload = event.get("payload") or {}
            if event.get("type") == "response_item" and payload.get("type") in _TOOL_CALL_TYPES:
                totals["toolCalls"] += 1
            elif event.get("type") == "event_msg" and payload.get("type") == "token_count":
                usage = (payload.get("info") or {}).get("total_token_usage")
                if usage and usage != last:
                    totals["requests"] += 1
                    last = usage
        for key, name in _TOKEN_KEYS.items():
            totals[key] += int(last.get(name, 0))
    totals["uncachedTokens"] = totals["inputTokens"] - totals["cachedInputTokens"] + totals["outputTokens"]
    return totals


def _resolve_binary(name: str) -> str:
    if found := shutil.which(name):
        return found
    if (local := Path.home() / ".local" / "bin" / name).is_file():
        return str(local)
    raise FastPathError(f"required binary not found: {name}")


@functools.cache
def _disabled_skills_config() -> str | None:
    """Build documented ``skills.config`` entries disabling host skills for all roles."""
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


def _inline_toml(value) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"{_inline_toml(k)}={_inline_toml(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(map(_inline_toml, value)) + "]"
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def make_codex_runner(*, model: str = "gpt-6.3-astra", effort: str = "low", instructions: str = "",
                      session_dir: str | os.PathLike[str] | None = None) -> ModelRunner:
    """Build a tool-less, read-only ``codex exec`` runner whose later calls resume its session.
    The pictures in a call's folder go with its prompt.
    A model ``PROFILE:MODEL`` runs on the provider of the caller's Codex profile, any other on the login's own."""
    profile, model = model.split(":", 1) if ":" in model else (None, model)
    policy = {"approval_policy": "never", "web_search": "disabled", "sandbox_mode": "read-only"}
    disabled = ("shell_tool", "unified_exec", "apps", "plugins", "goals", "image_generation", "view_image", "sleep_tool",
                "browser_use", "computer_use", "web_search_request", "memories")
    config = (f'model = {json.dumps(model)}\nmodel_reasoning_effort = {json.dumps(effort)}\n'
              + "".join(f'{key} = "{value}"\n' for key, value in policy.items())
              + "suppress_unstable_features_warning = true\n\n[features]\n" + "".join(f"{key} = false\n" for key in disabled))
    codex_bin = _resolve_binary("codex")
    default_auth = Path.home() / ".codex" / "auth.json"
    auth_src = next(filter(Path.is_file, (
        Path(os.environ.get("CODEX_HOME", default_auth.parent)) / "auth.json", default_auth,
    )), None)
    if auth_src is None:
        raise FastPathError(f"codex auth.json not found at {default_auth}")
    models = auth_src.parent / "models_cache.json"
    if profile is not None:
        try:
            settings = tomllib.loads((auth_src.parent / f"{profile}.config.toml").read_text(encoding="utf-8"))
            provider = settings["model_provider"]
            config = (f"model_provider = {_inline_toml(provider)}\n"
                      f"model_providers = {_inline_toml({provider: settings['model_providers'][provider]})}\n{config}")
            models = auth_src.parent / settings.get("model_catalog_json", models)
        except (OSError, ValueError, LookupError, TypeError) as exc:
            raise FastPathError(f"Codex profile {profile!r} gives no provider: {type(exc).__name__} {exc}") from exc
    # The model's own entry asks for tools that no feature turns off.
    try:
        listed = json.loads(models.read_bytes())["models"]
        entry = next(entry for entry in listed if entry["slug"] == model)
        catalog = json.dumps({"models": [{**{key: entry[key] for key in entry.keys() - {"tool_mode", "apply_patch_tool_type"}},
                                          "experimental_supported_tools": [], "supports_search_tool": False, "shell_type": "disabled"}]})
    except (OSError, ValueError, LookupError, TypeError, StopIteration):
        catalog = ""

    def _run(name: str, prompt: str, call_dir: Path) -> CallUsage:
        call_dir = call_dir.absolute()
        ch = Path(session_dir).absolute() if session_dir is not None else call_dir / "codex-home"
        run_cwd = call_dir.parent / "empty-cwd"
        project_key = _inline_toml(str(run_cwd))
        for d in (call_dir, ch, ch / "sessions", ch / "skills", run_cwd):
            d.mkdir(parents=True, exist_ok=True)

        auth_dst = ch / "auth.json"
        if not auth_dst.exists():
            os.symlink(str(auth_src), str(auth_dst))
        (ch / "hooks.json").write_text('{"hooks": {}}\n', encoding="utf-8")
        instr_path = ch / "instructions.md"
        instr_path.write_text(instructions, encoding="utf-8")
        (ch / "config.toml").write_text(
            f'{config}\n[projects.{project_key}]\ntrust_level = "trusted"\n', encoding="utf-8")
        if catalog:
            (ch / "models.json").write_text(catalog, encoding="utf-8")
        (call_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        out_msg = call_dir / "reply.txt"
        out_msg.unlink(missing_ok=True)

        env = {k: v for k, v in os.environ.items() if k not in _STRIP_ENV_KEYS}
        env["CODEX_HOME"] = str(ch)

        override_opts = [
            f"model_instructions_file={json.dumps(str(instr_path))}",
            "skills.bundled.enabled=false",
            "include_collaboration_mode_instructions=false",
            "include_permissions_instructions=false",
            "include_environment_context=false",
            *((f"model_catalog_json={json.dumps(str(ch / 'models.json'))}",) if catalog else ()),
            'features.multi_agent_v2={disable_native_tools=true,root_agent_usage_hint_text="",multi_agent_mode_hint_text=""}',
            "tools.experimental_request_user_input={enabled=false}",
            # Trusted project configuration can override CODEX_HOME, including on resume.
            *(f'{key}="{value}"' for key, value in policy.items()),
            *(f"features.{key}=false" for key in disabled),
            *filter(None, (_disabled_skills_config(),)),
        ]
        before = _session_usage(ch / "sessions")
        prefix, extra = (("resume", "--last"), ()) if before["requests"] else ((), ("-s", "read-only", "-C", str(run_cwd)))
        codex_cmd = [
            codex_bin, "--no-daemon", "exec", *prefix, "-m", model,
            "-c", f'model_reasoning_effort={json.dumps(effort)}',
            "-c", "check_for_update_on_startup=false",
            *[arg for opt in override_opts for arg in ("-c", opt)],
            *extra, *(f"--image={picture}" for picture in sorted(call_dir.glob("*.png"))), "--skip-git-repo-check", "-o", str(out_msg), "-",
        ]
        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                codex_cmd, input=prompt, env=env, cwd=str(run_cwd), capture_output=True,
                text=True, timeout=CALL_SECONDS, check=False,
            )
        except subprocess.TimeoutExpired:
            proc = None
        wall_s = round(time.monotonic() - t0, 2)
        if proc is not None:
            (call_dir / "exec.stdout").write_text(proc.stdout, encoding="utf-8")
            (call_dir / "exec.stderr").write_text(proc.stderr, encoding="utf-8")
        reply = out_msg.read_text(encoding="utf-8") if proc is not None and out_msg.is_file() else ""

        after = _session_usage(ch / "sessions")
        return CallUsage(
            rc=proc.returncode if proc is not None else 124, wall_s=wall_s, reply=reply,
            usage={key: after[key] - before[key] for key in _USAGE_KEYS},
            stderr=(f"timed out after {CALL_SECONDS}s" if proc is None else proc.stderr[-500:] if proc.returncode else ""),
        )

    return _run


def _parse_enclosing_spans(rel: str, src: str, intervals: Sequence[tuple[int, int]],
                           nlines: int, shown=None) -> list[tuple[int, int]]:
    """Map 1-based intervals to enclosing symbols or nearby source."""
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
        if not hits:
            hits = [(max(1, cs - 20), min(nlines, ce + 20))]
        if shown is not None:
            visible = any(first <= cs <= last for first, last in shown)
            hits = [(max(s, cs - 20), min(e, cs + 20)) if e - s >= 200 and s < cs - 3 else (s, e)
                    for s, e in hits if not visible or s >= cs - 3]
        selected.extend(hits)

    return selected


def build_review_context(
    repo_root: str | os.PathLike[str],
    touched_files: Sequence[str],
    *,
    max_side_lines: int = 1500,
    covered: list[tuple[str, int, int]] | None = None,
) -> str:
    """Build mechanical review context, optionally recording emitted candidate spans."""
    root = Path(repo_root).resolve(strict=True)
    diff_parts, cand_parts = [], []

    def git(*args):
        return subprocess.run(["git", "--literal-pathspecs", *args], cwd=root, capture_output=True, text=True)

    for rel in touched_files:
        if _safe_rel_path(rel) != rel:
            continue
        if git("cat-file", "-e", f"HEAD:{rel}").returncode:
            max_side_lines = _source_spans(root, rel, (), max_side_lines, diff_parts, covered, mode="new")
            continue
        if not (diff := git("diff", "--", rel).stdout).strip():
            continue
        diff_parts.append(diff.rstrip("\n"))
        if max_side_lines > 0:
            new_ivs = [(max(1, start := int(m[3])), max(1, start + max(int(m[4] or 1), 1) - 1))
                       for line in git("diff", "-U0", "--", rel).stdout.splitlines() if (m := _DIFF_HUNK_RE.match(line))]
            if new_ivs:
                state_fields = dict.fromkeys(m[1] for line in re.findall(r"^\+(?!\+\+).+", diff, re.M)
                                             for m in _STATE_MUTATION_RE.finditer(line))
                max_side_lines = _source_spans(root, rel, new_ivs, max_side_lines, cand_parts, covered,
                                               state_fields=state_fields)

    if cand_parts:
        cand_parts[0] = "=== CANDIDATE ENCLOSING FUNCTIONS (CURRENT) ===\n" + cand_parts[0]
    return "=== CANDIDATE DIFF ===\n" + "\n\n".join(diff_parts + cand_parts) + "\n" if diff_parts else ""


def _quality_standard() -> str:
    skills = Path(__file__).resolve().parents[2] / "skills"
    specs = (("code-quality/SKILL.md", "## Performance", "### Empirical Verification"),
             ("code-quality/SKILL.md", "### Challenge the Performance Ceiling", "## Seven principles"),
             ("code-quality/SKILL.md", "## Seven principles", None),
             ("codebase-design/SKILL.md", "# Codebase Design", "## Glossary"),
             ("codebase-design/SKILL.md", "## Principles", "## Designing for Testability"),
             ("codebase-design/SKILL.md", "## Relationships", "## Rejected Framings"))
    sections, previous = [], None
    for rel, start, end in specs:
        if rel != previous:
            previous, rubric = rel, skills / rel
            try: lines = rubric.read_text(encoding="utf-8").splitlines()
            except (OSError, UnicodeError) as exc:
                raise FastPathError(f"Cannot read installed quality standard: {exc}") from exc
        if lines.count(start) == 1 and (end is None or lines.count(end) == 1):
            first = lines.index(start) + 1
            stop = lines.index(end) if end else next(
                (i for i in range(first, len(lines)) if lines[i].startswith(("# ", "## "))), len(lines))
            core = "\n".join(body := lines[first:stop]).strip()
            if core and not any(line.startswith("#") and not line.startswith("### ") for line in body):
                sections.append(f"{start}\n\n{core}")
                continue
        raise FastPathError(f"Missing or ambiguous {start.lstrip('# ')} section in {rubric}")
    return "\n\n".join(sections)


def run_fast_path(
    repo_root: str | os.PathLike[str],
    task: str,
    *,
    project_root: str | os.PathLike[str],
    quality_gate: Callable[[str], str],
    model: str = "gpt-6.3-astra",
    effort: str = "high",
    selector_model: str | None = None,
    selector_effort: str = "high",
    review_model: str | None = None,
    review_effort: str = "xhigh",
    max_outline_bytes: int = 48_000,
    max_total_lines: int = 4000,
    runner: ModelRunner | None = None,
) -> dict[str, object]:
    """Produce the best working tree for `task`. `repo_root` is a scratch checkout of the clean checkout `project_root`."""
    started = time.monotonic()
    root, project = Path(repo_root).resolve(strict=True), Path(project_root).resolve(strict=True)
    task_section, head = f"=== TASK ===\n{task.strip()}\n\n", _head_tree(root)
    calls: list[dict[str, object]] = []
    asked: list[dict[str, object]] = []  # by the author of the page program, in its own thread
    unmet: list[str] = []
    lost: list[tuple[str, str]] = []
    result: dict[str, object] = {"calls": calls, "reviewStatus": "not reached", "unmet": unmet}
    stage = "selector"

    with ExitStack() as cleanup:
        work = Path(cleanup.enter_context(tempfile.TemporaryDirectory(prefix="fast-path-")))
        lab = cleanup.enter_context(Lab(project, root))
        pool = cleanup.enter_context(ThreadPoolExecutor(7))

        def role(name, model, effort, instructions):
            return runner or make_codex_runner(model=model, effort=effort, instructions=instructions,
                                               session_dir=work / f"{name}-session")

        def ask(speak, name, folder, prompt, cause="", log=calls):
            call = speak(name, prompt, work / folder)
            log.append({"name": name, "call": folder, "wallS": call.wall_s, **call.usage, **({"cause": cause[:300]} if cause else {})})
            if call.rc:
                raise FastPathError(f"{name} failed with rc={call.rc}: {call.stderr}")
            reply = parse_reply(call.reply)
            if name == "reviewer" and not cause and (notes := reply.notes.get("OPEN")):
                unmet.extend(dict.fromkeys(notes))
            if name != "selector" and (reply.blocks or cause):
                log[-1].update(rangeBlocks=sum("\n<<<RANGE " in block for block in reply.blocks),
                                 searchBlocks=sum("\n<<<SEARCH" in block for block in reply.blocks))
            return reply

        def draft_again():
            """Put the draft back in place of the review's edits, which its next ones replace."""
            git = ["git", "-C", str(root), "--literal-pathspecs"]
            kept = subprocess.check_output(
                [*git, "ls-tree", "-r", "--name-only", "-z", first.tree, "--", *changed])
            restore = set(os.fsdecode(kept).split("\0"))
            for path in changed:
                if path not in restore:
                    (root / path).unlink(missing_ok=True)
            if kept:
                subprocess.run([*git, "restore", "--worktree", f"--source={first.tree}",
                                "--pathspec-from-file=-", "--pathspec-file-nul"],
                               input=kept, check=True, capture_output=True)

        def edit(speak, name, folder, prompt, shown, cause=""):
            """Apply a reply's edits, asking again for only the blocks that do not apply while they get fewer.
            What the Writer cannot place is left to the review."""
            reply = ask(speak, name, folder, prompt, cause)
            blocks = list(reply.blocks)
            refused = len(blocks) + 1
            while blocks:
                entry = calls[-1]
                try:
                    applied = apply_blocks(root, blocks, shown)
                    entry["snappedBlocks"] = applied.snapped
                    return reply, applied.files
                except PatchError as exc:
                    entry.update(editError=str(exc)[:300], rangeRejected=any("<<<RANGE" in blocks[i] for i in exc.failed))
                    if not 0 < len(exc.failed) < refused:
                        if name != "writer" or len(exc.failed) in (0, len(blocks)):
                            raise
                        lost.extend((reason, blocks[index]) for index, reason in exc.failed.items())
                        blocks = [block for index, block in enumerate(blocks) if index not in exc.failed]
                        continue
                    refused, folder = len(exc.failed), f"{folder}b"
                    blocks = exc.resend(blocks, ask(speak, f"{name}_blocks", folder, _resend_prompt(root, blocks, exc.failed, shown), str(exc)).blocks)
            return reply, ()

        def invocation(text):
            try:
                words, _ = split_assignments(shlex.split(text))
            except ValueError:
                return None
            words, _ = env_command(words)
            if "/" in words[0]:
                words[0] = str(project / words[0])
            return words

        def measure(operation, *trees, timed=True, profile=True):
            if operation is None:
                return Report("not measured: no command performs the operation", measured=False)
            try:
                if command and (words := invocation(command)) and words == invocation(operation.run):
                    raise Unmeasured("this is the repository's check, whose cost says nothing about the change")
                if operation.files and original:
                    operation = replace(operation, environment=original.environment)
                return lab.measure(operation, trees, timed=timed, profile=profile)
            except (Unmeasured, OSError, ValueError, subprocess.SubprocessError) as exc:
                return Report(f"RUN: {operation.run}\nnot measured: {exc}", measured=False, phases=getattr(exc, "failures", ()))

        compiled = functools.cache(lab.check)
        tested_before: dict[str, Run] = {}

        def assess(files, *known):
            """Check, gate and measure the scratch checkout against the original."""
            tree = compute_worktree_sha(root)
            if not tree:
                raise FastPathError("the candidate tree could not be written")
            for candidate in known:
                if tree == candidate.tree:
                    return candidate
            tests, old = _with_tests(root, head, tree) if command else ((), head)
            proof = pool.submit(lab.check, old, command) if old not in (head, tree) else None  # tests alone change no code
            checked = pool.submit(lab.check, tree, command, trace=bool(tests)) if command else None
            compared = pool.submit(measure, operation, head, tree, timed=stage != "review")
            typed = pool.submit(_compile_errors, root, project, files, compiled, head, tree)
            looked = pages and pool.submit(lambda: opened.result() or pages.view(tree))
            tested = pool.submit(_existing_test_errors, root, project, head, tree, files, command, lab.check, tested_before)
            try:
                gate = quality_gate(tree)
            except (OSError, ValueError, subprocess.SubprocessError, RuntimeError) as exc:
                gate = str(exc) or type(exc).__name__
            check = checked.result() if checked else None
            # A test the change adds passes on no original, so the draft's own result counts too.
            failed = check and check.rc and not all(run.rc for run in (original, *(candidate.check for candidate in known)))
            errors = typed.result()
            test_errors, test_runs, unrun_tests = tested.result()
            added = [text for key, text in errors.items() if known and key not in known[0].errors]  # by the review
            added += [text for key, text in test_errors.items() if known and key not in known[0].test_errors]
            broken = (_syntax_error(root, files, lab, tree) or (f"{command}: exit {check.rc}\n{check.tail}" if failed else "")
                      or "\n".join(added))
            report = compared.result()
            if looked:
                looked.result()
            cost = measure(operation, first.tree, tree, profile=False) if known and not broken and not unmeasured else None
            return Candidate(tree, check, broken, gate, report, cost, tests, proof and proof.result(), errors, old, test_errors, test_runs, unrun_tests)

        try:
            named = _named_command(task, project)
            early = pool.submit(lab.check, head, named, trace=True) if named else None
            outline = build_outline(root, project_root=project, task=task, max_outline_bytes=max_outline_bytes)
            facts = outline[:outline.index("\n\n") + 2] if outline.startswith(_RUNTIME_HEADER) else ""
            source = ""
            instructions = _LOCATE_INSTRUCTIONS.format(context="the task and a repository outline")
            if early and (ranges := _locate_ranges(root, task, named, (checked := early.result()).read)):
                source, selected = _select_ranges(root, ranges, 1500)
                whole = {(rel, end) for rel, start, end in selected if start == 1}
                detail, index, rest = outline[len(facts):].partition("# [package-index]\n")
                names, read = _task_names(task), set(checked.read)
                match_name = re.compile(r"\b(?:" + "|".join(names) + r")\b").search if names else None

                def trim(m):
                    if (m[2], int(m[3])) in whole:
                        return m[1]
                    if not match_name or m[2] in read or m[0] == m[1]:
                        return m[0]
                    lines = (root / m[2]).read_text(encoding="utf-8", errors="replace").splitlines()
                    return m[1] + "".join(
                        line for line in m[0][len(m[1]):].splitlines(keepends=True)
                        if not (span := _OUTLINE_SPAN_RE.match(line))
                        or any(map(match_name, lines[int(span[3]) - 1:int(span[4])]))
                    )

                boundary = r"^# (?![^\n]* \d+-\d+$)" if names else r"^# "
                outline = facts + re.sub(
                    rf"(?m)^(# (.+) (\d+)\n)(?s:.*?)(?={boundary}|\Z)", trim, detail,
                ) + index + rest
                source = f"\n{_check_text(project, named, checked, recipe=True)}=== SOURCE EXCERPTS ===\n{source}"
                instructions = _LOCATE_INSTRUCTIONS.format(context="the supplied context") + (
                    "Include ranges for everything the Writer needs, even source shown here. "
                    "Only supply a driver if the source shown is enough to call the operation. It runs on the original "
                    "first: use only what exists there.\n"
                    + _DRIVER_DIRECTIVE.format("")
                )
            selector = role("selector", selector_model or model, selector_effort, instructions)
            quality = _quality_standard()
            instructions = functools.partial(_WORK_INSTRUCTIONS.format, asked=" but those the request names" if _asks_for_tests(task) else "")
            writer = role("writer", model, effort, instructions(quality=quality, cost=_WRITER_COST))
            reviewer = role("review", review_model or model, review_effort, instructions(
                quality=_REVIEW_PERFORMANCE + quality[quality.index("## Seven principles"):], cost=_REVIEW_COST))
            located = ask(selector, "selector", "call1", f"{task_section}=== REPOSITORY OUTLINE ===\n{outline}{source}")
            excerpts, spans = _select_ranges(root, located.ranges, max_total_lines)
            original, command = None, located.notes.get("CHECK", [named])[0]
            checked = early if command == named else pool.submit(lab.check, head, command, trace=True)
            operation = None if located.operation and _asks_for_new(root, head, task) else located.operation
            driver = operation and operation.files
            # A driver needs the check's environment.
            baseline = None if driver else measure(operation, head)
            original = checked.result() if checked else None
            baseline = baseline or measure(operation, head)
            if operation and (not baseline.measured or driver and Report.NO_SOURCE in baseline.text):
                cause = baseline.text if not baseline.measured else Report.NO_SOURCE
                try:
                    fixed = ask(selector, "selector", "call1b",
                                f"{cause}\nReturn only the corrected command or whole driver, BUILD if needed and RUN.\n",
                                cause).operation
                except FastPathError:
                    fixed = None
                if fixed:
                    retry = measure(fixed, head)
                    if retry.measured and (not baseline.measured or Report.NO_SOURCE not in retry.text):
                        operation, baseline = fixed, retry
            result["originalMeasurement"] = baseline.text
            excerpts += _hotspot_source(root, _repository_sites(root, baseline), max_total_lines, spans)

            pages = None
            browser = next(filter(None, map(shutil.which, _BROWSERS)), None)
            if "PAGE" in located.notes:
                result["unseen"] = "no browser is installed"
            if "PAGE" in located.notes and browser:
                author = role("pages", model, "low", _PAGES_INSTRUCTIONS)

                def program(question):
                    try:
                        return ask(author, "pages", f"call2p{len(asked) or ''}", question, log=asked)
                    except FastPathError:
                        return None

                pages = Pages(program, lambda operation, tree: lab.look(
                    replace(operation, environment=original.environment if original else {}), tree, browser))
                opened = pool.submit(pages.write_for, head, (
                    f"{task_section}{_PAGES_DIRECTIVE}{facts}{_check_text(project, command, original, recipe=True)}"
                    f"=== SOURCE EXCERPTS ===\n{excerpts}{_browser_starts(root, (rel for rel, _, _ in spans))}"))

            stage = "writer"
            written, files = edit(
                writer, "writer", "call2",
                f"{task_section}{_WRITER_DIRECTIVE}{'' if baseline.measured else _COMMAND_DIRECTIVE}\n{facts}"
                f"{_check_text(project, command, original, recipe=not baseline.measured)}=== ORIGINAL, MEASURED ===\n{baseline.text}\n\n=== SOURCE EXCERPTS ===\n{excerpts}",
                _shown_files(root, spans))
            if not files:
                raise FastPathError("the writer returned no edits")
            if not baseline.measured:
                operation = written.operation
            best = first = assess(files)
            result["draftMeasurement"] = first.report.text

            stage = "review"
            left_out = dict.fromkeys(written.notes.get("OPEN", ()))
            read, spans = spans, []
            gate = f"=== QUALITY GATE FINDINGS ===\n{first.gate}\n\n" if first.gate else ""
            if first.errors:
                gate += "=== COMPILER ERRORS THAT ONLY THE CANDIDATE HAS ===\n" + "\n".join(first.errors.values()) + "\n\n"
            if first.test_errors:
                gate += "=== EXISTING TESTS THAT PASS ON THE ORIGINAL AND FAIL ON THE CANDIDATE ===\n" + "\n\n".join(first.test_errors.values()) + "\n\n"
            if first.unproven:
                gate += ("=== CHANGED TESTS THAT THE CHECK DOES NOT PROVE ===\n" + "\n".join(first.unproven) + "\nAlso reply, after CLEAN too, "
                         "`CHECK: command`, one that runs exactly these tests. It must fail on the original code and pass on the candidate.\n\n")
            missing = "\n".join(f"{reason}\n{block}" for reason, block in lost)
            if lost:
                places: list[str] = []
                for _, block in lost:
                    _aimed_at(root, block, places, spans)
                gate += "=== EDITS OF THE CANDIDATE THAT DID NOT APPLY AND ARE MISSING ===\n" + "\n\n".join((missing, *places)) + "\n\n"
            if left_out:
                places = _left_out_source(root, first.tree, left_out, read, spans)
                gate += ("=== LEFT OUT OF THE CANDIDATE, SAYS ITS WRITER ===\n" + "\n\n".join(("\n".join(left_out), *places))
                         + "\nAdd it with your edits, or reply with its `OPEN` line again.\n\n")
            context = build_review_context(root, files, covered=spans)
            # The place of an error is shown whatever the draft's own size left of the budget.
            error_sites = [*_error_sites(root, first.errors.values()), *_test_sites(root, project, lab, first.tree, first.test_runs)]
            context += _hotspot_source(root, error_sites, 300 + sum(last - start + 1 for _, start, last in spans), spans)
            if pages:
                if not pages.view(head).failed:
                    if not first.errors:  # else the review repairs those first
                        pages.correct_for(first.tree, head)
                    looks = _pictures(pages.view(head), pages.view(first.tree), work / "call3", "original", "candidate")
                    looks = looks or "The original and the candidate look the same.\n"
                    if pages.doubt:
                        looks = f"They may not show what a user sees:\n{pages.doubt[:1500]}{looks}"
                    gate += _PICTURES.format(looks) + _style_rules(root, files, spans)
            sites = _repository_sites(root, first.report)
            if first.check and first.check.rc and not original.rc:
                sites[:0] = _check_sites(project, lab, first.tree, first.check)
            context += _hotspot_source(root, sites, 1500, spans)
            unmeasured = not first.report.measured
            findings: list[str] = []
            test_check: list[str] = []
            try:
                shown = _shown_files(root, spans)
                reply, changed = edit(
                    reviewer, "reviewer", "call3",
                    f"{task_section}{_REVIEWER_DIRECTIVE}{_RECOVERY_DIRECTIVE if unmeasured else ''}\n{facts if unmeasured else ''}"
                    f"{_check_text(project, command, original, first.check, first.proof, recipe=unmeasured)}{gate}"
                    f"{_operation_text(operation) if unmeasured else ''}=== ORIGINAL (before) AND CANDIDATE (after), MEASURED ===\n{first.report.text}\n\n{context}",
                    shown)
                result["reviewStatus"] = "clean"
                operation = (recovered := unmeasured and reply.operation) or operation
                test_check = reply.notes.get("CHECK", [])
                if changed:
                    defects = result["defects"] = list(reply.notes.get("DEFECT", ()))
                    second = assess((*files, *changed), first)
                    result["reviewStatus"] = "dropped: it breaks the check" if second.broken else "repaired"
                    best = first if second.broken else second
                    cause = second.broken
                    if not cause and second is not first and second.report.outputs and not second.report.same_output(None if recovered else first.report):
                        cause = second.report.text
                    higher_cost = second.cost and second.cost.worse and second.cost.same_output()
                    looks = ""
                    if pages and not second.broken and not pages.view(head).failed:
                        looks = _pictures(pages.view(first.tree), pages.view(second.tree), work / "call4", "before your edits", "with your edits")
                        if not looks and re.search(r"(?i)\b(?:pictures?|images?)\b|" + "|".join(map(re.escape, pages.view(head).pictures)), "\n".join(defects)):
                            looks = "Your edits change nothing in them.\n"
                    # What the draft broke and the review left broken. What the review broke itself is in second.broken.
                    still = "" if second.broken else "\n\n".join((*second.errors.values(), *second.test_errors.values()))
                    if cause or unmet or higher_cost or looks or still:
                        question = (
                            f"Your edits were not applied because of this:\n{second.broken}\n"
                            "Send your complete edits again against the same CURRENT candidate with this repaired, "
                            "keeping every other repair. They replace your earlier reply.\n"
                        ) if second.broken else (
                            f"Your edits pass the check. This is what the command prints with your edits:\n{cause}\n"
                            "If any result is wrong, send your complete edits again against the same CURRENT candidate. "
                            "They replace your earlier reply. If every result is right, reply CLEAN to let your edits stand.\n"
                        ) if cause else ""
                        if still:
                            cause = cause or still
                            question += (
                                f"With your edits this still fails, and on the original it passes:\n{still}\n"
                                "Send your complete edits again against the same CURRENT candidate with it repaired, keeping every other "
                                "repair. They replace your earlier reply. Change the test only where the task changes what it checks. If "
                                "the task itself demands the failure, write one `OPEN: test, reason` line.\n"
                            )
                        if unmet:
                            missed = "\n".join(f"OPEN: {note}" for note in unmet)
                            cause = cause or missed
                            question += (
                                f"You name these requirements as missed by your change:\n{missed}\n"
                                "If the original meets one, your change must meet it too: what worked before may not "
                                "break. Send your complete edits again against the same CURRENT candidate with it "
                                "working, even if a new requirement is then met only in part. Write one "
                                "`DEFECT: input, wrong result, cause` line for the repair and one "
                                "`OPEN: requirement, reason` line for what is still missed. Your edits replace your "
                                "earlier reply. If the original does not meet it either and its source is not below, reply with the same "
                                "`OPEN` line and nothing else: your edits then stand as they are.\n"
                            )
                        if higher_cost:
                            worse = "; ".join(second.cost.worse)
                            cause = cause or worse
                            phases = "\n".join(phase.text for phase in second.cost.phases if phase.cost)
                            question += (
                                f"Your edits cost more than the CURRENT candidate: {worse}\n"
                                f"CURRENT candidate (before) and your edits (after):\n{phases}\n"
                                "Send your complete edits again against the same CURRENT candidate without these "
                                "increases, keeping every repair of a wrong result. Write one "
                                "`DEFECT: input, wrong result, cause` line for each repair you keep. "
                                "Your edits replace your earlier reply.\n"
                            )
                        if looks:
                            cause = cause or looks
                            question += _PICTURES.format(looks) + (
                                "If anything in them is wrong, send your complete edits again against the same CURRENT candidate. They "
                                "replace your earlier reply. If all is right, reply CLEAN to let your edits stand.\n")
                        draft_again()
                        if unmet and (places := _left_out_source(root, first.tree, unmet, read, spans)):
                            question += "\n=== SOURCE FOR THEM ===\n" + "\n\n".join(places) + "\n"
                        sites = [*_error_sites(root, second.errors.values()), *_test_sites(root, project, lab, second.tree, second.test_runs)]
                        question += _hotspot_source(root, sites, 300 + sum(last - start + 1 for _, start, last in spans), spans)
                        shown.update(_shown_files(root, spans))
                        prior_calls = len(calls)
                        unused = "the review's answer to the engine's question was not used: "
                        try:
                            answer, revised_files = edit(reviewer, "reviewer", "call4", question, shown, cause)
                            defects.extend(answer.notes.get("DEFECT", ()))
                            test_check = answer.notes.get("CHECK", test_check)
                            if revised_files:
                                if not (revised := assess((*files, *revised_files), first, second)).broken:
                                    best = revised
                                    result["reviewStatus"] = "repaired"
                                    unmet[:] = dict.fromkeys(answer.notes.get("OPEN", ()))
                                else:
                                    findings.append(unused + revised.broken[-1500:])
                        except (FastPathError, PatchError, OSError, subprocess.SubprocessError) as exc:
                            if len(calls) == prior_calls:
                                calls.append({"name": "reviewer", "call": "call4", "cause": cause[:300],
                                              "wallS": 0, **dict.fromkeys(_USAGE_KEYS, 0)})
                            calls[-1]["editError"] = str(exc)[:300]
                            if "rangeBlocks" in calls[prior_calls]:
                                findings.append(unused + str(exc))
                if recovered and best is first:
                    best = replace(first, report=measure(operation, head, first.tree, timed=False))
            except (FastPathError, PatchError) as exc:
                result["reviewStatus"] = f"failed: {exc}"[:300]
                findings.append("the change was not reviewed")
            # What the Writer left out stays unmet, unless the review has worked there or says so itself.
            edited = left_out and subprocess.check_output(["git", "-C", str(root), "diff", "--name-only", first.tree, best.tree], text=True).splitlines()
            unmet += [note for note in left_out if note not in unmet and not _named_files(note, edited)
                      and not any(name in other for name in _FILE_NAME_RE.findall(note) for other in unmet)]
            if lost and best.tree == first.tree:
                findings.append(f"these edits did not apply and are missing:\n{missing[:3000]}")
            reports = (best.report, best.cost) if best.cost else (best.report,)
            if failures := dict.fromkeys(phase.text for report in reports for phase in report.phases if phase.failed):
                findings.append("the measured command fails on the result: " + "; ".join(failures))
            if best.check and best.check.rc and not best.broken:
                findings.append(f"{command} exits {original.rc} on the original and {best.check.rc} on the result, "
                                f"so it did not verify the change:\n{best.check.tail[-1500:]}")
            unproven = best.unproven
            if unproven and test_check:
                before, after = pool.map(functools.partial(lab.check, command=test_check[0]), (best.old, best.tree))
                # Failing on both may only mean that it cannot run here, without a network or a header. The reader sees why.
                unproven = [] if before.rc and not after.rc else [
                    *unproven, f"{test_check[0]} exits {before.rc} with them on the original and {after.rc} on the result:\n{after.tail[-1500:]}"]
            if unproven and not test_check and best.old not in (head, best.tree):
                to_prove = [(rel, cmd) for rel in unproven if (cmd := _test_command(root, project, best.tree, rel, command))]
                if to_prove:
                    proven: set[str] = set()
                    with ThreadPoolExecutor(4) as proof_pool:
                        proof_runs = [(rel, [proof_pool.submit(compiled, version, cmd) for version in (best.old, best.tree)]) for rel, cmd in to_prove]
                        for rel, futures in proof_runs:
                            before, after = (f.result() for f in futures)
                            if before.rc not in (0, 124, 126, 127) and after.rc == 0:
                                proven.add(rel)
                    unproven = [rel for rel in unproven if rel not in proven]
            result["unproven"] = unproven
            if pages:
                failed = pages.view(best.tree).failed
                result["unseen"] = (failed or pages.doubt)[-1500:]
                if failed and not pages.view(head).failed:
                    findings.append(f"the changed pages open on the original and not on the result:\n{result['unseen']}")
            if best.errors:
                findings.append("compiler errors that the original does not have:\n" + "\n".join(best.errors.values())[:3000])
            if best.test_errors:
                findings.append("existing tests that pass on the original and fail on the result:\n" + "\n\n".join(best.test_errors.values())[:3000])
            if best.unrun_tests:
                result["unrunTests"] = list(best.unrun_tests)
            if best.gate:
                findings.append(f"quality gate:\n{best.gate[:3000]}")
            there = "\n".join(subprocess.check_output(["git", "-C", str(root), "ls-tree", "-r", "--name-only", tree], text=True) for tree in (head, best.tree))
            if absent := [path for path in dict.fromkeys(re.findall(r"`(?:\./)*((?:[\w.@-]+/)+[\w.@-]+\.\w+)`", task))
                          if not (project / path).exists() and not re.search(rf"(?m)(?:^|/){re.escape(path)}$", there)]:
                findings.append("files the request names that do not exist: " + ", ".join(absent))
            size = {name: subprocess.check_output(["git", "-C", str(root), "diff", "--shortstat", head, tree], text=True).strip()
                    for name, tree in (("draft", first.tree), ("delivered", best.tree))}
            result.update(tree=best.tree, check=command or "", open=findings, size=size)
            if best.broken:
                raise FastPathError(best.broken)
        except (FastPathError, PatchError) as exc:
            result.update(stage="apply" if isinstance(exc, PatchError) else stage, error=str(exc)[:3000])
    calls += asked
    return {**result, **{key: sum(call[key] for call in calls) for key in _USAGE_KEYS},
            "wallS": round(time.monotonic() - started, 2)}
