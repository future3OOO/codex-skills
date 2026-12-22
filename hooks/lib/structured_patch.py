#!/usr/bin/env python3
"""Atomic edits for tool-less model replies.

A block is ``<<<FILE path``, one directive and ``<<<END``:
    <<<RANGE start[-end]   the exact first [and last] line, ``<<<REPLACE``, replacement lines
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
        """Replace exactly the requested slots; chained searches depend on their order."""
        if len(self.failed) != len(replacements):
            raise PatchError(f"expected {len(self.failed)} replacement blocks, got {len(replacements)}")
        fixed = list(blocks)
        for index, text in zip(self.failed, replacements):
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


def _normalize_rel_path(raw: str) -> str:
    path = raw.strip()
    if not path:
        raise PatchError("empty file path in <<<FILE directive")
    if "\x00" in path:
        raise PatchError(f"NUL byte in path: {path!r}")
    if path.startswith("/") or path.startswith("\\"):
        raise PatchError(f"absolute path not allowed: {path!r}")
    if len(path) >= 2 and path[1] == ":" and path[0].isalpha():
        raise PatchError(f"drive-prefixed path not allowed: {path!r}")
    posix = path.replace("\\", "/")
    while posix.startswith("./"):
        posix = posix[2:]
    parts = PurePosixPath(posix).parts
    if not parts or any(part in ("", ".", "..") for part in parts):
        raise PatchError(f"unsafe relative path: {path!r}")
    if parts[0] == ".git":
        raise PatchError(f"modifying .git metadata is forbidden: {path!r}")
    return "/".join(parts)


def parse_block(text: str) -> EditBlock:
    lines = text.splitlines(keepends=True)
    bare = [line.rstrip("\r\n") for line in lines]
    rel = _normalize_rel_path(bare[0].removeprefix("<<<FILE "))
    if len(bare) < 3 or bare[-1] != "<<<END":
        raise PatchError(f"{rel}: missing <<<END")
    directive, body, shown = bare[1], lines[2:-1], bare[2:-1]
    if directive == "<<<CREATE":
        return EditBlock(rel, "create", "", "".join(body))
    if directive == "<<<DELETE" and not body:
        return EditBlock(rel, "delete", "", "")
    middle = next((i for i, line in enumerate(shown) if line in ("<<<REPLACE", "<<<DELETE")), None)
    if middle is None:
        raise PatchError(f"{rel}: missing <<<REPLACE after {directive!r}")
    replacement = "".join(body[middle + 1:])
    if shown[middle] == "<<<DELETE" and replacement:
        raise PatchError(f"{rel}: <<<DELETE must be followed by <<<END")
    if directive == "<<<SEARCH":
        if any(line in ("<<<END", "<<<FILE") or line.startswith("<<<FILE ") for line in shown[:middle]):
            raise PatchError(f"{rel}: another block starts before <<<REPLACE")
        return EditBlock(rel, "delete" if shown[middle] == "<<<DELETE" else "edit", "".join(body[:middle]), replacement)
    if not (match := _RANGE.fullmatch(directive)):
        raise PatchError(f"{rel}: expected <<<RANGE, <<<SEARCH, <<<CREATE or <<<DELETE, got {directive!r}")
    try:
        start, end = int(match[1]), int(match[2] or match[1])
    except ValueError as exc:
        raise PatchError(f"{rel}: invalid <<<RANGE line number") from exc
    if (not 1 <= start <= end or middle != (1 if start == end else 2) or shown[middle] == "<<<DELETE"
            or any(map(_MARKER.fullmatch, shown[:middle]))):
        raise PatchError(f"{rel}: {directive} needs its exact first line, and its last line if it spans several, before <<<REPLACE")
    return EditBlock(rel, "range", "", replacement, start, end, tuple(shown[:middle]))


def _resolve_target(root: Path, rel_path: str) -> Path:
    target = root / rel_path
    probe = target
    while not probe.exists() and not probe.is_symlink() and probe != root:
        probe = probe.parent
    for candidate, label in ((probe, "path"), *((target, "symlink") for _ in (0,) if target.is_symlink())):
        try:
            candidate.resolve().relative_to(root)
        except ValueError as exc:
            raise PatchError(f"{rel_path}: {label} escapes repository root") from exc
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


def _replacement(text: str, eof_no_nl: bool, newline: str) -> str:
    if eof_no_nl and text.endswith("\n"):
        text = text[:-1].removesuffix("\r")
    text = text.replace("\r\n", "\n")
    return text if newline == "\n" else text.replace("\n", newline)


def _anchor(lines: Sequence[str], number: int, expected: str) -> int:
    """The line a range means: its number if the quoted text is there, else the only match within two lines."""
    near = {n: lines[n - 1].rstrip("\r\n") for n in range(max(1, number - 2), min(len(lines), number + 2) + 1)}
    if near.get(number) == expected:
        return number
    matches = [n for n, line in near.items() if line == expected]
    if len(matches) == 1:
        return matches[0]
    actual = repr(near[number]) if number in near else f"past the end ({len(lines)} lines)"
    raise PatchError(f"line {number} is {actual}, not {expected!r}")


def _apply_ranges(original: str, ranges: Mapping[int, EditBlock], failed: dict[int, str]) -> tuple[str, int]:
    lines = original.splitlines(keepends=True)
    spans, snapped = [], 0
    for index, block in ranges.items():
        try:
            found = [_anchor(lines, number, text) for number, text in zip((block.start_line, block.end_line), block.anchors)]
            if found[0] > found[-1]:
                raise PatchError("its last line is above its first")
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
    """Apply every block atomically, or raise naming each one that fails. ``shown`` holds the numbered files as shown."""
    root = Path(repo_root).resolve(strict=True)
    failed: dict[int, str] = {}
    by_path: dict[str, dict[int, EditBlock]] = {}
    for index, text in enumerate(texts):
        try:
            block = parse_block(text)
            by_path.setdefault(block.path, {})[index] = block
        except PatchError as exc:
            failed[index] = str(exc)

    changes: dict[str, tuple[Path, bytes | None, bytes | None]] = {}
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
            changes[rel] = target, raw, after
    if failed:
        raise PatchError(failed=dict(sorted(failed.items())))
    if not texts:
        raise PatchError("no structured edit blocks supplied")

    created: list[Path] = []
    committed: list[tuple[Path, bytes | None, int | None]] = []
    try:
        for target, before, after in changes.values():
            mode = target.stat().st_mode & 0o7777 if before is not None else None
            if after is None:
                target.unlink()
            else:
                missing = [parent for parent in target.parents if not parent.exists()]
                for directory in reversed(missing):
                    directory.mkdir(mode=0o755)
                    created.append(directory)
                _write_atomic(target, after, mode)
            committed.append((target, before, mode))
    except BaseException as exc:
        for target, before, mode in reversed(committed):
            if before is None:
                target.unlink(missing_ok=True)
            else:
                _write_atomic(target, before, mode)
        for directory in reversed(created):
            directory.rmdir()
        raise PatchError(f"the edits were rolled back: {exc}") from exc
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
