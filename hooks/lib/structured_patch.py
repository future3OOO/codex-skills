#!/usr/bin/env python3
"""Validated edits for tool-less model replies.

A block is ``<<<FILE path``, one directive and ``<<<END``:
    <<<RANGE start[-end]   the exact first [and last] line or all of them, ``<<<REPLACE``, replacement lines
    <<<SEARCH              exact existing lines, ``<<<REPLACE``, replacement lines
    <<<CREATE              the new file's content (an empty ``<<<SEARCH`` also creates)
    <<<DELETE              nothing, or ``<<<SEARCH`` content that verifies the file first
A file's ranges use the numbering it was shown with and apply before its other edits. A range whose quoted line is not
at its number uses the one line within two of it that matches. Either every block applies or nothing is written.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

_RANGE = re.compile(r"<<<RANGE ([0-9]+)(?:-([0-9]+))?")
_MARKER = re.compile(r"<<<(?:(?:FILE|RANGE) .*|FILE|RANGE|SEARCH|REPLACE|CREATE|DELETE|END)")


class PatchError(ValueError):
    """A rejected edit. ``failed`` maps the index of each block that did not apply to its reason."""

    def __init__(self, reason: str = "", failed: Mapping[int, str] | None = None):
        self.failed = dict(failed or {})
        super().__init__(reason or "; ".join(self.failed.values()))

    def resend(self, blocks: Sequence[str], replacements: Sequence[str]) -> list[str]:
        """Put each replacement in its refused block's place. If the count differs, a file's next refused block is
        meant, one more is a new edit, and a refused block without a replacement stays refused."""
        fixed, waiting = list(blocks), list(self.failed)
        for text in replacements:
            file = text.partition("\n")[0]
            index = next((i for i in waiting if len(replacements) == len(self.failed) or blocks[i].startswith(file + "\n")), None)
            if index is None:
                fixed.append(text)
            else:
                waiting.remove(index)
                fixed[index] = text
        return fixed


@dataclass(frozen=True, slots=True)
class EditBlock:
    path: str
    action: str  # "edit" | "range" | "create" | "delete"
    search: str
    replace: str
    start_line: int = 0
    end_line: int = 0
    anchors: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Applied:
    files: tuple[str, ...]
    snapped: int = 0


def safe_rel_path(raw: str) -> str | None:
    posix = raw.strip().replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    if "\x00" in posix or posix.startswith("/") or (posix[1:2] == ":" and posix[0].isalpha()):
        return None
    parts = PurePosixPath(posix).parts
    if not parts or ".." in parts or parts[0] == ".git":
        return None
    return "/".join(parts)


def parse_block(text: str) -> EditBlock:
    lines = text.splitlines(keepends=True)
    raw = lines[0].rstrip("\r\n").removeprefix("<<<FILE ")
    if (rel := safe_rel_path(raw)) is None:
        raise PatchError(f"unsafe relative path: {raw!r}")
    if len(lines) < 3 or lines.pop().rstrip("\r\n") != "<<<END":
        raise PatchError(f"{rel}: missing <<<END")
    directive = lines[1].rstrip("\r\n")
    if directive == "<<<CREATE":
        return EditBlock(rel, "create", "", "".join(lines[2:]))
    if directive == "<<<DELETE" and len(lines) == 2:
        return EditBlock(rel, "delete", "", "")
    middle = next((i for i in range(2, len(lines)) if lines[i].rstrip("\r\n") in ("<<<REPLACE", "<<<DELETE")), None)
    if middle is None:
        raise PatchError(f"{rel}: missing <<<REPLACE after {directive!r}")
    replacement = "".join(lines[middle + 1:])
    shown = [line.rstrip("\r\n") for line in lines[2:middle + 1]]
    if shown[-1] == "<<<DELETE" and replacement:
        raise PatchError(f"{rel}: <<<DELETE must be followed by <<<END")
    if directive == "<<<SEARCH":
        if any(line in ("<<<END", "<<<FILE") or line.startswith("<<<FILE ") for line in shown[:-1]):
            raise PatchError(f"{rel}: another block starts before <<<REPLACE")
        return EditBlock(rel, "delete" if shown[-1] == "<<<DELETE" else "edit", "".join(lines[2:middle]), replacement)
    if not (match := _RANGE.fullmatch(directive)):
        raise PatchError(f"{rel}: expected <<<RANGE, <<<SEARCH, <<<CREATE or <<<DELETE, got {directive!r}")
    try:
        start, end = int(match[1]), int(match[2] or match[1])
    except ValueError as exc:
        raise PatchError(f"{rel}: invalid <<<RANGE line number") from exc
    quoted = shown[:-1] or [""] * (start == end)  # an empty line quotes as nothing
    if start == end and len(set(quoted)) == 1:
        del quoted[1:]
    if (not 1 <= start <= end or len(quoted) not in (min(2, end - start + 1), end - start + 1) or shown[-1] == "<<<DELETE"
            or any(map(_MARKER.fullmatch, quoted))):
        raise PatchError(f"{rel}: {directive} needs its exact first line, and its last line if it spans several, before <<<REPLACE")
    return EditBlock(rel, "range", "", replacement, start, end, tuple(quoted))


def _resolve_target(root: Path, rel_path: str) -> Path:
    target = root / rel_path
    try:
        target.resolve().relative_to(root)
    except ValueError as exc:
        raise PatchError(f"{rel_path}: path escapes repository root") from exc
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


def _replacement(text: str, eof_no_nl: bool, newline: str) -> str:
    if eof_no_nl and text.endswith("\n"):
        text = text[:-1].removesuffix("\r")
    text = text.replace("\r\n", "\n")
    return text if newline == "\n" else text.replace("\n", newline)


def _anchor(lines: Sequence[str], number: int, expected: str) -> int:
    """The line a range means: its number if the quoted text is there, else the only match within two lines.
    A blank line is no such text."""
    near = {n: lines[n - 1].rstrip("\r\n") for n in range(max(1, number - 2), min(len(lines), number + 2) + 1)}
    if near.get(number) == expected:
        return number
    matches = [n for n, line in near.items() if line == expected and line.strip()]
    if len(matches) == 1:
        return matches[0]
    actual = repr(near[number]) if number in near else f"past the end ({len(lines)} lines)"
    raise PatchError(f"line {number} is {actual}, not {expected!r}")


def _apply_ranges(original: str, ranges: Mapping[int, EditBlock], failed: dict[int, str]) -> tuple[str, int]:
    lines = original.splitlines(keepends=True)
    spans, snapped = [], 0
    for index, block in ranges.items():
        try:
            found = [_anchor(lines, number, text) for number, text in
                     zip((block.start_line, block.end_line), (block.anchors[0], block.anchors[-1]))]
            if found[0] > found[-1]:
                raise PatchError("its last line is above its first")
            if len(block.anchors) > 2 and [line.rstrip("\r\n") for line in lines[found[0] - 1:found[-1]]] != list(block.anchors):
                raise PatchError("its quoted lines are not the file's")
            spans.append((found[0], found[-1], index))
            snapped += found[0] != block.start_line or found[-1] != block.end_line
        except PatchError as exc:
            failed[index] = f"{block.path}: <<<RANGE {block.start_line}-{block.end_line}: {exc}"
    spans.sort()
    kept = []
    for first, last, index in spans:
        if kept and first <= kept[-1][1]:
            failed[index] = f"{ranges[index].path}: <<<RANGE {first}-{last} overlaps {kept[-1][0]}-{kept[-1][1]}"
        else:
            kept.append((first, last, index))

    # Descending splices leave every earlier boundary and its preceding line intact.
    for first, last, index in reversed(kept):
        source = lines[first - 1] if first == 1 or lines[first - 1].endswith(("\n", "\r")) else lines[first - 2]
        newline = source[len(source.rstrip("\r\n")):] or "\n"
        replacement = _replacement(ranges[index].replace, not lines[last - 1].endswith(("\n", "\r")), newline)
        lines[first - 1:last] = replacement.splitlines(keepends=True)
    return "".join(lines), snapped


def _apply_edit(current: str | None, block: EditBlock) -> str | None:
    if block.action == "create" or block.action == "edit" and not block.search:
        if current or current is not None and block.action == "create":
            raise PatchError("cannot create a file that exists")
        return block.replace
    if current is None:
        raise PatchError("the file does not exist")
    # Match the logical lines seen by the writer, but splice only the original byte span.
    logical = current.replace("\r\n", "\n").replace("\r", "\n")
    search = block.search.replace("\r\n", "\n")
    if block.action == "delete":
        if search and logical != search and (logical.endswith("\n") or logical + "\n" != search):
            raise PatchError("the content to delete does not match")
        return None
    matches, eof_no_nl = _find_line_aligned_matches(logical, search)
    if len(matches) != 1:
        raise PatchError(f"<<<SEARCH matches {len(matches)} places: {search.splitlines()[0][:80]!r}")
    start, end = matches[0]
    newline = "\n"
    if "\r" in current:
        # Each CRLF before a logical offset adds one byte to the source span.
        first = logical.count("\n", 0, start)
        last = logical.count("\n", start, end) + first
        for i, match in enumerate(re.finditer(r"\r\n?|\n", current)):
            if i <= first:
                newline = match.group()
            if i >= last:
                break
            if i < first and match.group() == "\r\n":
                start += 1
            end += len(match.group()) - 1
    return current[:start] + _replacement(block.replace, eof_no_nl, newline) + current[end:]


def apply_blocks(repo_root: str | os.PathLike[str], texts: Sequence[str], shown: Mapping[str, bytes]) -> Applied:
    """Validate every block before writing. ``shown`` holds the numbered files as shown."""
    root = Path(repo_root).resolve(strict=True)
    failed: dict[int, str] = {}
    by_path: dict[str, dict[int, EditBlock]] = {}
    for index, text in enumerate(texts):
        try:
            block = parse_block(text)
            by_path.setdefault(block.path, {})[index] = block
        except PatchError as exc:
            failed[index] = str(exc)

    changes: dict[str, tuple[Path, int | None, bytes | None]] = {}
    snapped = 0
    for rel, blocks in by_path.items():
        try:
            target = _resolve_target(root, rel)
            raw = target.read_bytes() if target.is_file() else None
            if raw is None and target.exists():
                raise PatchError(f"{rel}: not a regular file")
            text = None if raw is None else raw.decode("utf-8")
        except (OSError, ValueError) as exc:
            failed.update(dict.fromkeys(blocks, str(exc)))
            continue
        if ranges := {index: block for index, block in blocks.items() if block.action == "range"}:
            if text is None or raw != shown.get(rel):
                failed.update(dict.fromkeys(ranges, f"{rel}: not shown with line numbers, or changed since; use <<<SEARCH"))
            else:
                text, count = _apply_ranges(text, ranges, failed)
                snapped += count
        for index, block in blocks.items():
            if block.action != "range":
                try:
                    text = _apply_edit(text, block)
                except PatchError as exc:
                    failed[index] = f"{rel}: {exc}"
        if (after := None if text is None else text.encode("utf-8")) != raw:
            try:
                changes[rel] = target, target.stat().st_mode & 0o7777 if raw is not None and after is not None else None, after
            except OSError as exc:
                failed.update(dict.fromkeys(blocks, str(exc)))
    if failed:
        raise PatchError(failed=dict(sorted(failed.items())))
    if not texts:
        raise PatchError("no structured edit blocks supplied")

    try:
        for target, mode, after in changes.values():
            target.unlink(missing_ok=True)
            if after is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with os.fdopen(os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
                handle.write(after)
            if mode is not None:
                target.chmod(mode)
    except OSError as exc:
        raise PatchError(str(exc)) from exc
    return Applied(tuple(changes), snapped)


def compute_worktree_sha(repo_root: str | os.PathLike[str]) -> str | None:
    """The Git tree of the checkout's files, written through a copy of its index."""
    git = ["git", "-C", str(repo_root)]
    with tempfile.TemporaryDirectory(prefix="fast-index-") as folder:
        env = {**os.environ, "GIT_INDEX_FILE": shutil.copy2(Path(repo_root, ".git/index"), folder)}
        if subprocess.run([*git, "add", "-A"], env=env, capture_output=True).returncode:
            return None
        written = subprocess.run([*git, "write-tree"], env=env, capture_output=True, text=True)
        return written.stdout.strip() or None
