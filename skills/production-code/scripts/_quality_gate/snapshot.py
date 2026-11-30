from __future__ import annotations

import codecs
import contextlib
import functools
import json
import re
import subprocess
import tempfile
from collections import Counter, deque
from dataclasses import dataclass
from pathlib import Path

from hooks.lib.state_store import read_blobs

from .git_scope import git_read
from .findings import BaselineFile, Hunk, SnapshotEntry
from .path_policy import PathClass, classify_path


# The fixed disposition carrier: a git-dir path is readable during capture
# and never part of any candidate tree, so records there are out-of-tree.
DISPOSITIONS_CARRIER = "qg54-dispositions.json"


def _disposition_records(repo: Path, located: str | None, base: str, tree: str) -> tuple[dict[str, object], ...]:
    """Disposition records from the fixed out-of-tree carrier, decoded and
    shape-checked, with their commits resolved during capture. Trust,
    finding state, and severity stay with the owner rules. `located` is the
    carrier path the base's rev-parse resolved, if it ran; a record naming the
    verified base commit or the captured tree resolves to it without Git."""
    if located is None:  # no base rev-parse ran, so no base is established either
        located, failure, base = *git_read(repo, ["rev-parse", "--git-path", DISPOSITIONS_CARRIER]), ""
        if failure:
            return ()
    carrier = repo / located.strip()  # an absolute git path replaces the repo
    try:
        payload = json.loads(carrier.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return ()
    except (OSError, ValueError) as exc:  # undecodable bytes or JSON
        return ({"invalidDocument": f"dispositions carrier ignored: {exc}"},)
    records = payload.get("records") if isinstance(payload, dict) else None
    if not isinstance(records, list):
        return ({"invalidDocument": "dispositions carrier has no records array"},)
    def resolve(ref: object, kind: str, known: str) -> str:
        return known if known and ref == known else git_read(repo, ["rev-parse", "--verify", f"{ref}^{{{kind}}}"])[0].strip()

    return tuple({**record, "resolvedBase": resolve(record.get("base", ""), "commit", base),
                  "resolvedCandidateTree": resolve(record.get("candidate", ""), "tree", tree)}
                 if isinstance(record, dict) else {"invalidDocument": "record is not an object"} for record in records)


def _graph_facts(payload: object, base: str, tree: str, paths: list[str]) -> tuple[str, tuple[dict, ...]]:
    if not isinstance(payload, dict) or (payload.get("base"), payload.get("candidate")) != (base, tree) or not payload.get("repo"):
        return "no current graph identity; structural checks are incomplete", ()
    kinds = ["File", "Function", "Method", "Class", "Interface", "Struct", "Enum", "Property"]
    # Encode literal word starts uniformly: upstream's read-only scanner also
    # scans string contents (e.g. a file named copy.py).
    literals = ["\"" + "".join("\\u%04x" % ord(char) if char.isascii() and (char.isalpha() or char == "_")
                         and (index == 0 or not (path[index - 1].isalnum() or path[index - 1] == "_"))
                         else json.dumps(char)[1:-1] for index, char in enumerate(path)) + "\"" for path in paths]
    query = ("MATCH (n) WHERE n.filePath IN " + "[" + ",".join(literals) + "]" + " AND (" +
             " OR ".join("n.id STARTS WITH '" + kind + ":'" for kind in kinds) + ") "
             "OPTIONAL MATCH (n)-[r:CodeRelation]->(m) WHERE r.type = 'CALLS' "
             "WITH n, collect(m.id) AS calls RETURN collect({id:n.id, name:n.name, file:n.filePath, "
             "startLine:n.startLine, endLine:n.endLine, calls:calls}) AS symbols")
    try:
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8") as output:
            result = subprocess.run(["gitnexus", "cypher", "-r", str(payload["repo"]), query],
                                    stdout=output, stderr=subprocess.PIPE, text=True, timeout=30)
            output.seek(0)
            text = output.read()
        if result.returncode:
            raise ValueError((result.stderr or text)[-300:])
        data = json.loads(text)
        if isinstance(data, dict) and "complete_result" in data:
            path = Path(data["complete_result"])
            try:
                data = json.loads(path.read_text())
            finally:
                path.unlink(missing_ok=True)
        if not isinstance(data, dict) or data.get("row_count") != 1:
            raise ValueError("query returned no symbol collection")
        nodes = json.loads(data["markdown"].splitlines()[2][1:-1].strip())
        if not isinstance(nodes, list):
            raise ValueError("query returned no symbol list")
        return "", tuple({**node, "calls": node.get("calls") or []} for node in nodes)
    except (OSError, ValueError, KeyError, IndexError, subprocess.TimeoutExpired) as exc:
        return "graph query failed; structural checks are incomplete: " + str(exc), ()


_HUNK_HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

# Baseline capture bounds: how many owner files may be read PER ROLE, so one
# role cannot spend another's budget, and how large one may be. They live with
# the capture because the cap must prevent the read.
MAX_INDEX_FILES = 4000
MAX_INDEX_FILE_BYTES = 500_000

# Roles whose implementation the exact rules read and whose base-tree files are
# captured as owner evidence: an exact copy of an existing helper is the same
# defect wherever it lives; generated and vendored code is never an owner.
BASELINE_ROLES = ("production", "test", "test-support")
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
    baseline: tuple[BaselineFile, ...]
    baseline_gaps: tuple[str, ...]
    # Owner-discovery gaps outside the production role: the reuse advisory
    # scores production owners only, so a test owner it never reads cannot
    # make its verdict unknown.
    baseline_role_gaps: tuple[str, ...]
    # Where each renamed base path lives in the candidate. A renamed path has
    # no entry of its own, so without this its content could neither be found
    # nor be proven gone.
    renamed_to: dict[str, str]
    unattributed: tuple[str, ...]
    capture_gaps: tuple[str, ...]
    # Caller-supplied evidence, parsed once and frozen here with everything
    # else a detector reads.
    gitnexus_warnings: tuple[str, ...]
    # The two external data Interfaces #77 versions, captured and frozen: the
    # graph evidence's snapshot binding (empty gap when it names this exact
    # snapshot and covers real symbols) and the disposition records read from
    # the fixed out-of-tree carrier with their commits resolved.
    graph_gap: str
    graph_files: frozenset[str]
    disposition_records: tuple[dict[str, object], ...]
    # GROWTH_FIELDS per size role, and the files whose size is an estimate.
    sizes: dict[str, list[int]]
    estimated: tuple[str, ...]
    # Each file's graph symbols that carry a line extent, in graph order.
    symbols_by_file: dict[str, tuple[dict[str, object], ...]]
    graph_symbols: tuple[dict[str, object], ...] = ()

    def symbols(self, path: str) -> tuple[dict[str, object], ...]:
        return self.symbols_by_file.get(path, ())

    def __post_init__(self) -> None:
        object.__setattr__(self, "_by_path", {entry.path: entry for entry in self.entries})
        # Each base file where the candidate holds it (a renamed one under its
        # new path) and at its base path, for per-path reads.
        object.__setattr__(self, "_baseline", {
            "candidate": {self.renamed_to.get(base.path, base.path): base for base in self.baseline},
            "base": {base.path: base for base in self.baseline}})
        object.__setattr__(self, "_lines", {})
        # Each entry's gaps read once, by role: every scope a rule draws on is a
        # union of roles (the source roles are exactly the size roles).
        roles = {}
        for entry in self.entries:
            roles.setdefault(entry.classification.role, set()).update(entry.gaps)
        object.__setattr__(self, "_role_gaps", roles)
        object.__setattr__(self, "_streams", {
            "capture": self.capture_gaps,
            "baseline": self.baseline_gaps,
            "baseline_roles": self.baseline_role_gaps,
            "attribution": tuple(f"{path}: diff hunks matched no changed file" for path in self.unattributed),
            "measurement": tuple(self.role_gaps(*SIZE_ROLES)),
            "measurement_all": tuple(self.role_gaps(*roles)),
        })

    @classmethod
    def from_scope(
        cls,
        repo: Path,
        scope: dict[str, object],
        repo_context_packet: str = "",
        gitnexus_context_json: str = "",
    ) -> "EvaluationSnapshot":
        base = str(scope["base_commit"])
        tree = str(scope["candidate_tree"])
        hunks = _collect_hunks(str(scope["raw_diff"]))
        blobs, renamed, counts, binary, special = (
            scope[key] for key in ("blobs", "renamed", "counts", "binary", "special"))
        classes = {path: classify_path(path) for path in {*blobs, *renamed.values()}}
        warnings = []
        try:
            graph_data = json.loads(gitnexus_context_json) if gitnexus_context_json.strip() else {}
        except json.JSONDecodeError as exc:
            graph_data = {}
            warnings.append("gitnexus context JSON ignored: " + str(exc))
        # Candidate text is read for every entry: a temp artifact is detected by
        # its presence, whatever its suffix. Base text serves source-role rules
        # and the size of a source base path, which for a rename is the old path.
        wanted = {oid for path, (old, new) in blobs.items()
                  for side, name, oid in ((1, path, new), (0, renamed.get(path, path), old))
                  if oid.strip("0") and (side, name) not in special
                  and (side or classes[path].source or classes[name].source)}
        roles = {classes[path].role for path in blobs} & set(BASELINE_ROLES)
        baseline, baseline_gaps, baseline_role_gaps, texts = _baseline_index(repo, base, roles, wanted, classes)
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
        paths = sorted({entry.path for entry in entries if entry.current_text is not None} |
                       {file.path for file in baseline if file.text is not None})
        graph_gap, graph_symbols = _graph_facts(graph_data, base, tree, paths)
        graph_files, by_file = set(), {}
        for node in graph_symbols:
            graph_files.add(node["file"])
            if type(node.get("startLine")) is int and type(node.get("endLine")) is int:
                by_file.setdefault(node["file"], []).append(node)
        return cls(
            gitnexus_warnings=tuple(warnings),
            graph_gap=graph_gap,
            graph_files=frozenset(graph_files),
            symbols_by_file={path: tuple(nodes) for path, nodes in by_file.items()},
            graph_symbols=graph_symbols,
            disposition_records=_disposition_records(repo, scope["git_paths"].get(DISPOSITIONS_CARRIER), base, tree),
            sizes=sizes,
            estimated=estimated,
            base_identity=base,
            base_source=str(scope["base_source"]),
            candidate_source=str(scope["candidate_source"]),
            candidate_tree=tree,
            changed_scope=str(scope["changed_scope"]),
            entries=entries,
            baseline=baseline,
            baseline_gaps=baseline_gaps,
            baseline_role_gaps=baseline_role_gaps,
            renamed_to={old: new for new, old in renamed.items()},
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

    def baseline_file(self, path: str, side: str) -> BaselineFile | None:
        """The base file at a base path, or held at a candidate path."""
        return self._baseline[side].get(path)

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
        failures, baseline discovery gaps, unattributed diff hunks, and the
        per-entry measurement gaps (all entries, and the source subset the
        hunk-reading rules depend on)."""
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


def _baseline_index(
    repo: Path, base: str, roles: set[str], wanted: set[str], classes: dict[str, PathClass],
) -> tuple[tuple[BaselineFile, ...], tuple[str, ...], tuple[str, ...], dict[str, str | None]]:
    """Capture existing owners across every directory and language of each changed role.

    Existing per-role file and per-file size caps apply before blob reads.
    Unread objects remain gaps; the candidate cannot select its own competitors.
    One object read serves these owners and the `wanted` entry blobs, each once.
    """
    listed, failure = git_read(repo, ["ls-tree", "-r", "-l", "-z", base]) if base else ("", "")
    files, selected, reads = [], {}, Counter()
    gaps = {"production": [f"reuse baseline listing failed: {failure}"] if failure else [], "other": []}
    for record in listed.split("\0"):
        meta, _, path = record.partition("\t")
        fields = meta.split()
        if fields[1:2] != ["blob"]:
            continue
        classification = classes.get(path) or classify_path(path)
        if not classification.source:
            continue
        role = classification.role
        if role in roles:
            bucket = gaps["production" if role == "production" else "other"]
            if int(fields[3]) > MAX_INDEX_FILE_BYTES:
                bucket.append(f"{path}: reuse baseline exceeds {MAX_INDEX_FILE_BYTES} bytes")
            elif reads[role] >= MAX_INDEX_FILES:
                bucket.append(f"reuse baseline discovery stopped at {MAX_INDEX_FILES} files")
            else:
                reads[role] += 1
                selected[path] = fields[2], bucket
        files.append((path, role, classification.language))
    captured = read_blobs(repo, [*wanted, *(oid for oid, _ in selected.values())])
    for path, (oid, bucket) in selected.items():
        if captured.get(oid) is None:
            bucket.append(f"{path}: reuse baseline could not be read")
    return (tuple(BaselineFile(path, role, language, captured.get(selected[path][0]) if path in selected else None)
                  for path, role, language in files),
            tuple(dict.fromkeys(gaps["production"])), tuple(dict.fromkeys(gaps["other"])), captured)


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
