#!/usr/bin/env python3
"""Atomic structured search/replace patcher and deterministic unified-diff repair.

Two zero-round-trip patch formats for tool-less model replies:
1. Compact structured edit blocks:
       <<<FILE relative/path.py
       <<<SEARCH
       exact existing lines
       <<<REPLACE
       replacement lines
       <<<END
   File creation uses an empty ``<<<SEARCH`` block (or ``<<<CREATE``); file
   deletion uses ``<<<DELETE`` (optionally preceded by ``<<<SEARCH`` to verify
   exact content). Validation is exact, line-aligned, and unique-match only;
   application is two-phase and rolls back atomically on any failure.
2. Deterministic unified-diff repair (``repair_unified_diff``):
   Recomputes exact ``@@ -old_start,old_len +new_start,new_len @@`` headers
   (including cumulative ``new_start`` shifts across hunks), restores missing
   leading spaces on blank context lines, and guarantees a trailing newline.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_FENCE_OPEN_RE = re.compile(r"^```[A-Za-z0-9_+-]*[ \t]*$")
_HUNK_HEADER_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(.*)$")
_DIFF_META_PREFIXES = (
    "index ", "old mode ", "new mode ", "deleted file mode ", "new file mode ",
    "copy from ", "copy to ", "rename from ", "rename to ",
    "similarity index ", "dissimilarity index ", "Binary files ", "GIT binary patch",
)


class PatchError(ValueError):
    """Base error for structured or unified patch failures."""


class PatchParseError(PatchError):
    """Raised when patch text cannot be parsed."""


class PatchApplyError(PatchError):
    """Raised when a patch fails validation or application."""


@dataclass(frozen=True, slots=True)
class EditBlock:
    path: str
    action: str  # "edit" | "create" | "delete"
    search: str
    replace: str


@dataclass(frozen=True, slots=True)
class ApplyResult:
    applied_blocks: int
    files_modified: tuple[str, ...]
    files_created: tuple[str, ...]
    files_deleted: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class VerifyApplyResult:
    ok: bool
    mode: str
    repaired: bool
    files: tuple[str, ...]
    tree_sha: str | None = None
    error: str = ""


def strip_outer_fence(text: str) -> str:
    """Remove a single outer Markdown code fence if the entire payload is fenced."""
    lines = text.splitlines(keepends=True)
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    if end - start >= 2:
        first = lines[start].rstrip("\r\n")
        last = lines[end - 1].rstrip("\r\n")
        if _FENCE_OPEN_RE.match(first) and last.strip() == "```":
            return "".join(lines[start + 1 : end - 1])
    return text


def _normalize_rel_path(raw: str) -> str:
    path = raw.strip()
    if not path:
        raise PatchParseError("empty file path in <<<FILE directive")
    if "\x00" in path:
        raise PatchParseError(f"NUL byte in path: {path!r}")
    if path.startswith("/") or path.startswith("\\"):
        raise PatchParseError(f"absolute path not allowed: {path!r}")
    if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
        raise PatchParseError(f"drive-prefixed path not allowed: {path!r}")
    posix = path.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    parts = PurePosixPath(posix).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise PatchParseError(f"unsafe relative path: {path!r}")
    if parts[0] == ".git":
        raise PatchParseError(f"modifying .git metadata is forbidden: {path!r}")
    return "/".join(parts)


def parse_structured_patch(text: str) -> list[EditBlock]:
    """Parse ``<<<FILE`` / ``<<<SEARCH`` / ``<<<REPLACE`` / ``<<<END`` blocks."""
    cleaned = strip_outer_fence(text)
    lines = cleaned.splitlines(keepends=True)
    blocks: list[EditBlock] = []
    i = 0
    total = len(lines)

    while i < total:
        raw = lines[i]
        stripped = raw.rstrip("\r\n")
        if not stripped.strip():
            i += 1
            continue
        if not stripped.startswith("<<<FILE "):
            raise PatchParseError(
                f"line {i + 1}: expected '<<<FILE <path>', got {stripped!r}"
            )
        rel_path = _normalize_rel_path(stripped[len("<<<FILE ") :])
        i += 1
        if i >= total:
            raise PatchParseError(f"line {i}: unexpected EOF after <<<FILE {rel_path}")

        directive = lines[i].rstrip("\r\n")
        if directive == "<<<CREATE":
            i += 1
            rep_lines: list[str] = []
            while i < total and lines[i].rstrip("\r\n") != "<<<END":
                rep_lines.append(lines[i])
                i += 1
            if i >= total:
                raise PatchParseError(f"{rel_path}: missing <<<END for <<<CREATE block")
            i += 1
            blocks.append(EditBlock(rel_path, "create", "", "".join(rep_lines)))
            continue

        if directive == "<<<DELETE":
            i += 1
            if i >= total or lines[i].rstrip("\r\n") != "<<<END":
                raise PatchParseError(f"{rel_path}: <<<DELETE must be followed by <<<END")
            i += 1
            blocks.append(EditBlock(rel_path, "delete", "", ""))
            continue

        if directive != "<<<SEARCH":
            raise PatchParseError(
                f"line {i + 1}: expected <<<SEARCH, <<<CREATE, or <<<DELETE after <<<FILE {rel_path}"
            )
        i += 1
        search_lines: list[str] = []
        while i < total and lines[i].rstrip("\r\n") not in ("<<<REPLACE", "<<<DELETE"):
            cur_dir = lines[i].rstrip("\r\n")
            if cur_dir in ("<<<END", "<<<FILE") or cur_dir.startswith("<<<FILE "):
                raise PatchParseError(
                    f"line {i + 1}: unexpected {cur_dir!r} before <<<REPLACE in {rel_path}"
                )
            search_lines.append(lines[i])
            i += 1
        if i >= total:
            raise PatchParseError(f"{rel_path}: missing <<<REPLACE or <<<DELETE")

        sep = lines[i].rstrip("\r\n")
        i += 1
        if sep == "<<<DELETE":
            if i >= total or lines[i].rstrip("\r\n") != "<<<END":
                raise PatchParseError(f"{rel_path}: <<<DELETE must be followed by <<<END")
            i += 1
            blocks.append(EditBlock(rel_path, "delete", "".join(search_lines), ""))
            continue

        replace_lines: list[str] = []
        while i < total and lines[i].rstrip("\r\n") != "<<<END":
            replace_lines.append(lines[i])
            i += 1
        if i >= total:
            raise PatchParseError(f"{rel_path}: missing <<<END")
        i += 1
        blocks.append(
            EditBlock(rel_path, "edit", "".join(search_lines), "".join(replace_lines))
        )

    if not blocks:
        raise PatchParseError("no structured edit blocks found")
    return blocks


def _resolve_target(root: Path, rel_path: str) -> Path:
    target = root / rel_path
    probe = target
    while not probe.exists() and not probe.is_symlink() and probe != root:
        probe = probe.parent
    for candidate, label in ((probe, "path"), *((target, "symlink") for _ in (0,) if target.is_symlink())):
        try:
            candidate.resolve().relative_to(root)
        except ValueError as exc:
            raise PatchApplyError(f"{rel_path}: {label} escapes repository root") from exc
    return target


def _find_line_aligned_matches(content: str, needle: str) -> tuple[list[tuple[int, int]], bool]:
    """Return exact line-aligned ``(start, end)`` spans and whether EOF-no-newline matched."""
    matches: list[tuple[int, int]] = []
    pos = 0
    nlen = len(needle)
    while True:
        idx = content.find(needle, pos)
        if idx == -1:
            break
        end = idx + nlen
        if (idx == 0 or content[idx - 1] == "\n") and (
            needle.endswith("\n") or end == len(content) or content[end] == "\n"
        ):
            matches.append((idx, end))
        pos = idx + 1
    if matches:
        return matches, False

    if needle.endswith("\n") and not content.endswith("\n"):
        trimmed = needle[:-1]
        if trimmed and content.endswith(trimmed):
            start = len(content) - len(trimmed)
            if start == 0 or content[start - 1] == "\n":
                return [(start, len(content))], True
    return [], False


def _write_atomic(target: Path, data: bytes, mode: int | None) -> None:
    fd, tmp_name = tempfile.mkstemp(dir=target.parent, prefix=".fastpatch-", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        if mode is not None:
            os.chmod(tmp_path, mode)
        os.replace(tmp_path, target)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def apply_structured_patch(
    repo_root: str | os.PathLike[str],
    text_or_blocks: str | Sequence[EditBlock],
    *,
    dry_run: bool = False,
) -> ApplyResult:
    """Validate and atomically apply structured search/replace blocks to ``repo_root``."""
    root = Path(repo_root).resolve(strict=True)
    if not root.is_dir():
        raise PatchApplyError(f"repository root is not a directory: {root}")

    blocks = (
        parse_structured_patch(text_or_blocks)
        if isinstance(text_or_blocks, str)
        else list(text_or_blocks)
    )
    if not blocks:
        raise PatchParseError("no structured edit blocks supplied")

    # Phase 1: Pure in-memory validation and staging.
    originals: dict[str, str | None] = {}
    staged: dict[str, str | None] = {}
    targets: dict[str, Path] = {}
    order: list[str] = []

    for idx, block in enumerate(blocks, 1):
        rel = _normalize_rel_path(block.path)
        if rel not in staged:
            target = _resolve_target(root, rel)
            targets[rel] = target
            order.append(rel)
            if target.exists():
                if not target.is_file():
                    raise PatchApplyError(f"block {idx} ({rel}): target is not a regular file")
                try:
                    text = target.read_bytes().decode("utf-8")
                except (OSError, UnicodeDecodeError) as exc:
                    raise PatchApplyError(f"{rel}: cannot read UTF-8 text: {exc}") from exc
                originals[rel] = text
                staged[rel] = text
            else:
                originals[rel] = None
                staged[rel] = None

        current = staged[rel]

        if block.action == "create":
            if current is not None:
                raise PatchApplyError(f"block {idx} ({rel}): cannot create existing file")
            staged[rel] = block.replace
            continue

        # Match the logical lines seen by the writer, but splice only the original byte span.
        logical = current.replace("\r\n", "\n").replace("\r", "\n") if current else current
        search = block.search.replace("\r\n", "\n")
        if block.action == "delete":
            if current is None:
                raise PatchApplyError(f"block {idx} ({rel}): cannot delete missing file")
            if block.search:
                if logical != search and not (
                    not logical.endswith("\n") and (logical + "\n") == search
                ):
                    raise PatchApplyError(
                        f"block {idx} ({rel}): DELETE verification SEARCH did not match file content"
                    )
            staged[rel] = None
            continue

        if not block.search:
            if current is None or current == "":
                staged[rel] = block.replace
                continue
            raise PatchApplyError(
                f"block {idx} ({rel}): empty SEARCH block on existing non-empty file"
            )

        if current is None:
            raise PatchApplyError(f"block {idx} ({rel}): target file does not exist")

        matches, eof_no_nl = _find_line_aligned_matches(logical, search)
        if not matches:
            raise PatchApplyError(f"block {idx} ({rel}): exact SEARCH block not found")
        if len(matches) > 1:
            raise PatchApplyError(
                f"block {idx} ({rel}): SEARCH block is ambiguous ({len(matches)} exact matches)"
            )
        start, end = matches[0]
        replacement = block.replace
        if eof_no_nl and replacement.endswith("\n"):
            replacement = replacement[:-1].removesuffix("\r")
        if "\r" in current:
            # Each CRLF before a logical offset adds one byte to the source span.
            first = logical.count("\n", 0, start)
            last = logical.count("\n", start, end) + first
            newline = "\n"
            for i, match in enumerate(re.finditer(r"\r\n?|\n", current)):
                if i <= first:
                    newline = match.group()
                if i >= last:
                    break
                if i < first and match.group() == "\r\n":
                    start += 1
                end += len(match.group()) - 1
            replacement = replacement.replace("\r\n", "\n").replace("\n", newline)
        else:
            replacement = replacement.replace("\r\n", "\n")
        staged[rel] = current[:start] + replacement + current[end:]

    created: list[str] = []
    modified: list[str] = []
    deleted: list[str] = []
    for rel in order:
        before = originals[rel]
        after = staged[rel]
        if before == after:
            continue
        if before is None and after is not None:
            created.append(rel)
        elif before is not None and after is None:
            deleted.append(rel)
        else:
            modified.append(rel)

    result = ApplyResult(
        applied_blocks=len(blocks),
        files_modified=tuple(modified),
        files_created=tuple(created),
        files_deleted=tuple(deleted),
    )
    if dry_run:
        return result

    # Phase 2: Transactional disk commit with full rollback on any OS failure.
    created_dirs: list[Path] = []
    committed: list[tuple[Path, str | None, int | None]] = []

    try:
        for rel in order:
            before = originals[rel]
            after = staged[rel]
            if before == after:
                continue
            target = targets[rel]
            mode = target.stat().st_mode & 0o7777 if before is not None else None

            if after is None:
                target.unlink()
                committed.append((target, before, mode))
            else:
                missing_parents: list[Path] = []
                parent = target.parent
                while not parent.exists():
                    missing_parents.append(parent)
                    parent = parent.parent
                for directory in reversed(missing_parents):
                    directory.mkdir(mode=0o755)
                    created_dirs.append(directory)
                _write_atomic(target, after.encode("utf-8"), mode)
                committed.append((target, before, mode))
    except BaseException as exc:
        for target, orig_data, orig_mode in reversed(committed):
            try:
                if orig_data is None:
                    target.unlink(missing_ok=True)
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    _write_atomic(target, orig_data.encode("utf-8"), orig_mode)
            except OSError:
                pass
        for directory in reversed(created_dirs):
            try:
                directory.rmdir()
            except OSError:
                pass
        raise PatchApplyError(f"atomic commit failed and rolled back: {exc}") from exc

    return result


def _is_file_header_pair(lines: list[str], idx: int) -> bool:
    return (
        idx + 1 < len(lines)
        and lines[idx].startswith(("--- a/", "--- /dev/null"))
        and lines[idx + 1].startswith(("+++ b/", "+++ /dev/null"))
    )


def _is_hunk_boundary(lines: list[str], idx: int) -> bool:
    cur = lines[idx]
    return cur.startswith("diff --git ") or bool(_HUNK_HEADER_RE.match(cur)) or _is_file_header_pair(lines, idx)


def repair_unified_diff(text: str) -> str:
    """Deterministically repair unified diff hunk headers, blank context lines, and EOF newline."""
    cleaned = strip_outer_fence(text)
    if not cleaned.strip():
        return ""

    raw_lines = [line.rstrip("\r") for line in cleaned.splitlines()]
    out: list[str] = []
    i = 0
    total = len(raw_lines)
    is_new_file = False
    is_deleted_file = False
    delta = 0

    while i < total:
        line = raw_lines[i]
        if line.startswith("diff --git "):
            is_new_file = False
            is_deleted_file = False
            delta = 0
            out.append(line)
            i += 1
            continue

        if _is_file_header_pair(raw_lines, i) or (
            line.startswith("--- ") and i + 1 < total and raw_lines[i + 1].startswith("+++ ")
        ):
            is_new_file = line.startswith("--- /dev/null")
            is_deleted_file = raw_lines[i + 1].startswith("+++ /dev/null")
            delta = 0
            out.append(line)
            out.append(raw_lines[i + 1])
            i += 2
            continue

        m = _HUNK_HEADER_RE.match(line)
        if not m:
            if line.startswith(_DIFF_META_PREFIXES) or line.strip():
                out.append(line)
            i += 1
            continue

        old_start = int(m.group(1))
        declared_old = int(m.group(2)) if m.group(2) is not None else 1
        declared_new = int(m.group(4)) if m.group(4) is not None else 1
        tail = m.group(5)
        i += 1

        body: list[str] = []
        while i < total and not _is_hunk_boundary(raw_lines, i):
            body.append(raw_lines[i])
            i += 1

        trailing_empty = 0
        while body and body[-1] == "":
            body.pop()
            trailing_empty += 1

        normalized_body: list[str] = []
        old_len = 0
        new_len = 0
        for bline in body:
            if bline == "":
                normalized_body.append(" ")
                old_len += 1
                new_len += 1
            elif bline[0] == " ":
                normalized_body.append(bline)
                old_len += 1
                new_len += 1
            elif bline[0] == "-":
                normalized_body.append(bline)
                old_len += 1
            elif bline[0] == "+":
                normalized_body.append(bline)
                new_len += 1
            else:
                normalized_body.append(bline)

        while trailing_empty > 0 and old_len < declared_old and new_len < declared_new:
            normalized_body.append(" ")
            old_len += 1
            new_len += 1
            trailing_empty -= 1

        if is_new_file or (old_len == 0 and old_start == 0):
            adj_old_start = 0
            adj_new_start = 1 if new_len > 0 else 0
        elif is_deleted_file:
            adj_old_start = old_start
            adj_new_start = 0
        elif old_len == 0 and new_len > 0:
            adj_old_start = old_start
            adj_new_start = old_start + delta + 1
        elif new_len == 0 and old_len > 0:
            adj_old_start = old_start
            adj_new_start = max(0, old_start + delta - 1)
        else:
            adj_old_start = old_start
            adj_new_start = old_start + delta

        delta += new_len - old_len
        out.append(f"@@ -{adj_old_start},{old_len} +{adj_new_start},{new_len} @@{tail}")
        out.extend(normalized_body)

    return "\n".join(out) + "\n"


def detect_patch_format(text: str) -> str:
    """Detect whether ``text`` is a ``structured`` edit payload or ``unified`` diff."""
    cleaned = strip_outer_fence(text)
    for line in cleaned.splitlines():
        if not line.strip():
            continue
        if line.startswith("<<<FILE "):
            return "structured"
        if line.startswith(("diff --git ", "--- ")):
            return "unified"
        break
    if "\n<<<FILE " in cleaned or cleaned.startswith("<<<FILE "):
        return "structured"
    if "diff --git " in cleaned or ("--- " in cleaned and "+++ " in cleaned and "@@ -" in cleaned):
        return "unified"
    raise PatchParseError("unable to detect structured or unified diff format")


def _unified_diff_files(diff_text: str) -> tuple[str, ...]:
    lines = diff_text.splitlines()
    files: dict[str, None] = {}
    for i in range(len(lines) - 1):
        if _is_file_header_pair(lines, i):
            for header in lines[i:i + 2]:
                path = header[4:].split("\t", 1)[0]
                if path != "/dev/null":
                    files[path[2:]] = None
    return tuple(files)


def _has_zero_context_hunk(diff_text: str) -> bool:
    """Return True if any hunk in ``diff_text`` lacks a leading or trailing context line."""
    lines = diff_text.splitlines()
    i, total = 0, len(lines)
    while i < total:
        if not _HUNK_HEADER_RE.match(lines[i]):
            i += 1
            continue
        i += 1
        first: str | None = None
        last: str | None = None
        while i < total and not _is_hunk_boundary(lines, i):
            if not lines[i].startswith("\\ "):
                if first is None:
                    first = lines[i]
                last = lines[i]
            i += 1
        if first is not None and (not first.startswith(" ") or not last.startswith(" ")):
            return True
    return False


def compute_worktree_sha(repo_root: str | os.PathLike[str]) -> str | None:
    """Compute the full Git tree SHA of ``repo_root`` without mutating ``.git/index``."""
    root = Path(repo_root).resolve(strict=True)
    probe = subprocess.run(["git", "-C", str(root), "rev-parse", "--git-dir"], capture_output=True, text=True, check=False)
    if probe.returncode != 0:
        return None
    git_dir = Path(probe.stdout.strip())
    if not git_dir.is_absolute():
        git_dir = (root / git_dir).resolve()
    fd, tmp_index = tempfile.mkstemp(prefix=".fastpatch-idx-", dir=git_dir)
    os.close(fd)
    try:
        os.unlink(tmp_index)
        env = {**os.environ, "GIT_INDEX_FILE": tmp_index}
        for sub in (("read-tree", "HEAD"), ("add", "-A")):
            if subprocess.run(["git", "-C", str(root), *sub], env=env, capture_output=True, text=True, check=False).returncode != 0:
                return None
        res = subprocess.run(["git", "-C", str(root), "write-tree"], env=env, capture_output=True, text=True, check=False)
        return res.stdout.strip() or None if res.returncode == 0 else None
    finally:
        try:
            os.unlink(tmp_index)
        except OSError:
            pass


def verify_and_apply(
    repo_root: str | os.PathLike[str],
    patch_text: str,
    *,
    apply: bool = True,
) -> VerifyApplyResult:
    """Auto-detect, repair if unified diff, validate, and optionally apply to ``repo_root``."""
    try:
        mode = detect_patch_format(patch_text)
    except PatchError as exc:
        return VerifyApplyResult(ok=False, mode="unknown", repaired=False, files=(), error=str(exc))

    if mode == "structured":
        try:
            res = apply_structured_patch(repo_root, patch_text, dry_run=not apply)
        except PatchError as exc:
            return VerifyApplyResult(ok=False, mode="structured", repaired=False, files=(), error=str(exc))
        files = res.files_modified + res.files_created + res.files_deleted
        tree_sha = compute_worktree_sha(repo_root) if apply else None
        return VerifyApplyResult(ok=True, mode="structured", repaired=False, files=files, tree_sha=tree_sha)

    repaired_text = repair_unified_diff(patch_text)
    repaired = repaired_text != patch_text
    cmd = ["git", "-C", str(Path(repo_root).resolve()), "apply"]
    if _has_zero_context_hunk(repaired_text):
        cmd.append("--unidiff-zero")
    if not apply:
        cmd.append("--check")
    proc = subprocess.run(
        cmd,
        input=repaired_text,
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip() or f"git apply exited {proc.returncode}"
        return VerifyApplyResult(
            ok=False,
            mode="unified",
            repaired=repaired,
            files=_unified_diff_files(repaired_text),
            error=err,
        )
    tree_sha = compute_worktree_sha(repo_root) if apply else None
    return VerifyApplyResult(
        ok=True,
        mode="unified",
        repaired=repaired,
        files=_unified_diff_files(repaired_text),
        tree_sha=tree_sha,
    )
