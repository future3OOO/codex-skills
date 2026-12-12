from __future__ import annotations

import codecs
import contextlib
import functools
import re
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

from hooks.lib.state_store import read_blobs

from .git_scope import git_read
from .findings import Hunk, SnapshotEntry
from .path_policy import classify_path


_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# Each growth bucket's role; human-authored is the first three.
SIZE_ROLES = {"production": "production", "test": "test", "test-support": "testSupport", "generated": "generated"}
GROWTH_FIELDS = ("added", "deleted", "tokens", "branches")


@dataclass(frozen=True)
class EvaluationSnapshot:
    """The one immutable base-to-candidate evaluation every detector reads.

    Classification, base and candidate text, hunk boundaries, growth, and
    completeness are resolved once here so no detector re-derives them. Every
    byte comes from the captured base commit and candidate tree objects, so a
    worktree that keeps moving cannot produce a mixed snapshot.
    """

    base_identity: str
    base_source: str
    candidate_source: str
    candidate_tree: str
    changed_scope: str
    entries: tuple[SnapshotEntry, ...]
    unattributed: tuple[str, ...]
    capture_gaps: tuple[str, ...]
    # GROWTH_FIELDS per size role, and the files whose size is an estimate.
    sizes: dict[str, list[int]]
    estimated: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_path", {entry.path: entry for entry in self.entries})
        object.__setattr__(self, "_lines", {})
        # Each entry's gaps read once, by role: every scope a rule draws on is a
        # union of roles (the source roles are exactly the size roles).
        roles = {}
        for entry in self.entries:
            roles.setdefault(entry.classification.role, set()).update(entry.gaps)
        object.__setattr__(self, "_role_gaps", roles)
        object.__setattr__(self, "_streams", {
            "capture": self.capture_gaps,
            "attribution": tuple(f"{path}: diff hunks matched no changed file" for path in self.unattributed),
            "measurement": tuple(self.role_gaps(*SIZE_ROLES)),
            "measurement_all": tuple(self.role_gaps(*roles)),
        })

    @classmethod
    def from_scope(cls, repo: Path, scope: dict[str, object]) -> "EvaluationSnapshot":
        base = str(scope["base_commit"])
        tree = str(scope["candidate_tree"])
        hunks = _collect_hunks(str(scope["raw_diff"]))
        blobs, renamed, counts, binary, special = (
            scope[key] for key in ("blobs", "renamed", "counts", "binary", "special"))
        classes = {path: classify_path(path) for path in {*blobs, *renamed.values()}}
        # Candidate text is read for every entry: a temp artifact is detected by
        # its presence, whatever its suffix. Base text serves source-role rules
        # and the size of a source base path, which for a rename is the old path.
        wanted = {oid for path, (old, new) in blobs.items()
                  for side, name, oid in ((1, path, new), (0, renamed.get(path, path), old))
                  if oid.strip("0") and (side, name) not in special
                  and (side or classes[path].source or classes[name].source)}
        texts = read_blobs(repo, list(wanted))
        # Entry text keeps Git's text-mode reading: universal newlines.
        text = {oid: texts[oid].replace("\r\n", "\n").replace("\r", "\n")
                for oid in wanted if texts.get(oid) is not None}
        missing = wanted - text.keys()
        sizes, estimated = _measure(blobs, renamed, classes, text, counts)
        def render(side, name, oid):
            # A gitlink or a directory replacing a file has a Git display, not blob contents.
            if (side, name) in special:
                output, error = git_read(repo, ["show", f"{(base, tree)[side]}:{name}"])
                return None if error else output
            return text.get(oid)

        entries = tuple(SnapshotEntry(
            path=path,
            classification=classes[path],
            base_text=render(0, renamed.get(path, path), old) if classes[path].source else None,
            current_text=render(1, path, new),
            hunks=hunks.get(path, ()),
            # Git reports "-" counts for a file it treats as binary; a number
            # here would let an unmeasured file report as measured.
            gaps=(*((f"{path}: Git reported no line counts (binary)",) if path in binary else ()),
                  *((f"{path}: blob could not be read",) if (new in missing and (1, path) not in special)
                    or (old in missing and (0, renamed.get(path, path)) not in special
                        and (classes[path].source or classes[renamed.get(path, path)].source)) else ())),
        ) for path, (old, new) in sorted(blobs.items()))
        return cls(
            sizes=sizes,
            estimated=estimated,
            base_identity=base,
            base_source=str(scope["base_source"]),
            candidate_source=str(scope["candidate_source"]),
            candidate_tree=tree,
            changed_scope=str(scope["changed_scope"]),
            entries=entries,
            unattributed=tuple(sorted(set(hunks) - set(blobs))),
            capture_gaps=tuple(str(error) for error in scope["errors"]),
        )

    @property
    def candidate_identity(self) -> str:
        if not self.candidate_tree:
            return self.candidate_source
        kind = "git-tree" if self.candidate_source == "index" else "worktree-snapshot"
        return f"{kind}:{self.candidate_tree}"

    def entry(self, rel_path: str) -> SnapshotEntry | None:
        return self._by_path.get(rel_path)

    def role_entries(self, *roles: str) -> list[SnapshotEntry]:
        return [entry for entry in self.entries if entry.classification.role in roles]

    def lines(self, text: str) -> list[str]:
        """A text's lines, split once per snapshot whichever rule reads it."""
        if text not in self._lines:
            self._lines[text] = text.splitlines()
        return self._lines[text]

    def role_gaps(self, *roles: str) -> list[str]:
        return sorted(set().union(*(self._role_gaps.get(role, ()) for role in roles)))

    def growth(self) -> dict[str, object]:
        """Per bucket, Git's added, deleted and net lines, reported, and the size
        delivery-governance defines: net language tokens and branch points."""
        rows = [*self.sizes.values(), [sum(column) for column in zip(*list(self.sizes.values())[:3])]]
        return {**{key: {**dict(zip(GROWTH_FIELDS, row)), "net": row[0] - row[1]}
                   for key, row in zip([*SIZE_ROLES.values(), "humanAuthored"], rows)},
                "estimated": list(self.estimated)}

    def gap_streams(self) -> dict[str, tuple[str, ...]]:
        """The one completeness source every rule draws from: capture-level
        failures, unattributed diff hunks, and the per-entry measurement gaps
        (all entries, and the source subset the hunk-reading rules depend on)."""
        return self._streams


def _measure(blobs, renamed, classes, text, counts) -> tuple[dict[str, list[int]], tuple[str, ...]]:
    """GROWTH_FIELDS per size role. Lines are Git's, under the entry's role.
    Tokens and branch points count each side under its own path's role and
    reader, so a file renamed across roles leaves one and joins the other and
    moved code counts at both ends. Sides of one blob, role and name rule net out
    before any lexing, and each net blob is lexed once; a side no reader reads,
    or whose parse lizard abandons, is estimated and listed."""
    sizes, net, estimated = {role: [0, 0, 0, 0] for role in SIZE_ROLES}, {}, set()
    for path, (old, new) in blobs.items():
        if classes[path].role in sizes:
            for field, count in enumerate(counts.get(path, (0, 0))):
                sizes[classes[path].role][field] += count
        for sign, oid, side in ((1, new, path), (-1, old, renamed.get(path, path))):
            if classes[side].role in sizes and oid in text:
                # Only ordinary filenames are equivalent to their lowercase suffix for reader lookup.
                name = side[side.rfind("."):].lower() if "." in side else ""
                if "\n" in side or not side.isascii():
                    name = side
                reader = _reader(name) or (_reader(".ts") if classes[side].language == "javascript" else None)
                # JSX and TSX share a reader with filename-dependent semantics; other reader aliases share the parse.
                mode = name if reader and "jsx" in reader.language_names else "." + reader.ext[0] if reader else ""
                found = net.setdefault((oid, classes[side].role, mode), [0, set()])
                found[0] += sign
                found[1].add(side)
    size = functools.cache(_size)
    for (oid, role, suffix), (sign, sides) in net.items():
        tokens, branches, estimate = size(text[oid], suffix) if sign else (0, 0, _reader(suffix) is None)
        if estimate:
            estimated.update(sides)
        sizes[role][2] += sign * tokens
        sizes[role][3] += sign * branches
    return sizes, tuple(sorted(estimated))


def _size(text: str, suffix: str) -> tuple[int, int, bool]:
    """Language tokens and branch points of one file whose name ends in
    `suffix` as lizard 1.26.1 reads it, and whether they are an estimate:
    comments and layout never count, decisions outside functions do. A name no
    reader reads goes through the C-like reader; where lizard cannot load or
    abandons the parse, a word-and-symbol count of the whole file stands in."""
    lizard, found = _lizard(), _reader(suffix)
    if lizard is not None:
        context = lizard[1]("x" + suffix)
        reader = (found or lizard[2])(context)
        tokens = reader.generate_tokens(text)
        for step in lizard[3]:
            tokens = step(tokens, reader)
        with contextlib.suppress(RecursionError):  # an abandoned parse leaves the whole file to the estimate below
            deque(reader(tokens, reader), maxlen=0)  # drained in C, not a Python loop per token
            return context.fileinfo.token_count, sum(function.cyclomatic_complexity - 1 for function in (
                *context.fileinfo.function_list, context.global_pseudo_function)), found is None
    decided = Counter(word[0] in {"if", "for", "while", "case", "catch", "&&", "||", "?"}
                      for word in re.finditer(r"\w+|&&|\|\||\S", text))
    return decided.total(), decided[True], True


@functools.cache
def _lizard():
    """lizard's reader lookup, file builder, C-like reader and token steps,
    imported once; None where lizard or the Pygments it imports is absent."""
    try:
        from lizard_core.extensions import get_extensions
        from lizard_core.file_info_builder import FileInfoBuilder
        from lizard_languages import CLikeReader, get_reader_for
    except ImportError:
        return None
    return get_reader_for, FileInfoBuilder, CLikeReader, get_extensions([])


@functools.cache
def _reader(suffix: str):
    """lizard's reader for a name's text after its last dot; .mts and .cts,
    which it has none for, read as TypeScript. None where it has none or
    cannot load."""
    return lizard[0](suffix) if (lizard := _lizard()) else None


def _collect_hunks(raw_diff: str) -> dict[str, tuple[Hunk, ...]]:
    """One hunk-preserving walk of the captured diff, keyed by literal path."""
    collected: dict[str, list[Hunk]] = {}
    base_path = key = ""
    current_line = 0
    added: list[tuple[int, str]] = []
    in_hunk = False

    def close() -> None:
        nonlocal in_hunk, added
        if in_hunk:
            collected.setdefault(key, []).append(Hunk(tuple(added)))
        in_hunk, added = False, []

    # Split on Git's actual record delimiter only: splitlines() would also
    # break on vertical tab, form feed, and Unicode separators inside a
    # changed payload line, dropping the remainder without its +/- prefix.
    for line in raw_diff.split("\n"):
        if line.startswith("diff --git "):
            close()
            base_path = key = ""
            continue
        # File headers only precede the first hunk. Inside a hunk, "--- x" is a
        # deleted line whose own text began with "-- ", not a header.
        if not in_hunk and line.startswith("--- "):
            base_path = _diff_path(line[len("--- ") :])
            continue
        if not in_hunk and line.startswith("+++ "):
            # A deleted file has no "+++ b/" path; its hunks belong to the path
            # that was removed, which is the path the change set records.
            key = _diff_path(line[len("+++ ") :]) or base_path
            continue
        match = _HUNK_HEADER.match(line)
        if match:
            close()
            current_line = int(match.group(3))
            in_hunk = True
            continue
        if not in_hunk:
            continue
        if line.startswith("+"):
            added.append((current_line, line[1:]))
            current_line += 1
        elif line.startswith(" "):  # diff.interHunkContext joins near hunks with context even under -U0
            current_line += 1
    close()
    return {path: tuple(items) for path, items in collected.items()}


def _diff_path(value: str) -> str:
    # Git terminates a header path holding spaces with one tab; nothing else
    # may be trimmed, or a literal-whitespace filename loses its identity.
    value = value.removesuffix("\t")
    if value == "/dev/null":
        return ""
    # Only Git's quoted headers need a C-escape decode.
    if value.startswith('"') and value.endswith('"'):
        value = codecs.escape_decode(value[1:-1].encode("utf-8", "surrogateescape"))[0].decode(
            "utf-8", "surrogateescape")
    return value[2:] if value[:2] in {"a/", "b/"} else value
