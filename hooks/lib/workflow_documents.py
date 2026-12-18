from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path
from .state_store import utc_timestamp

JsonObject = dict[str, object]


def load_json(path: str, *, label: str, unique: bool = False):
    try:
        raw = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
        value = json.loads(raw, object_pairs_hook=_unique if unique else None)
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"cannot read {label} JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"{label} input must be a JSON object")
    return value


def _unique(pairs: list[tuple[str, object]]) -> JsonObject:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"document repeats field: {key}")
        result[key] = value
    return result


FINDINGS_SHAPE = ('{"findings":[{"claim":"what is wrong, and what decides it","probe":"COMMAND"},'
                  '{"claim":"...","decision":"the question to settle"},{"claim":"why","withdraws":"R1"},{"claim":"a report line"}]}'
                  ', and with a repair "repair":"/a/path/outside/the/checkout/repair.diff"')
VERDICT_SHAPE = ('{"verdict":"commit-ready|fix-before-commit|context-mismatch","findings":'
                 '[{"claim":"what is wrong, and what decides it","probe":"COMMAND"},'
                 '{"claim":"...","decision":"the question to settle"},{"claim":"why","withdraws":"F1"},'
                 '{"claim":"a report line"}],"repair":"/a/path/outside/the/checkout/repair.diff"}')


def _validate_findings(value: object, *, shape: str = FINDINGS_SHAPE) -> JsonObject:
    findings = value.get("findings", []) if isinstance(value, dict) else None
    if not isinstance(findings, list) or set(value) - {"findings", "repair"}:
        raise ValueError(f"findings take the shape {shape}")
    errors = []
    for position, item in enumerate(findings, 1):
        extra = set(item) & {"probe", "decision", "withdraws"} if isinstance(item, dict) else set()
        if (not isinstance(item, dict) or not _text(item.get("claim")) or set(item) - {"claim", "probe", "decision", "withdraws"}
                or len(extra) > 1 or not all(_text(item[key]) for key in extra)):
            errors.append(f"finding {position} takes a claim and at most one of probe, decision and withdraws, each as text")
    if "repair" in value and not _text(value["repair"]):
        errors.append("repair is the path of the one diff that repairs every finding")
    if errors:
        raise ValueError("; ".join(errors))
    return {"findings": [{key: item[key].strip() for key in item} for item in findings], **({"repair": value["repair"].strip()} if "repair" in value else {})}


def findings_document(source: str) -> JsonObject:
    """The final advisor's findings, from a path, `-` or inline JSON: each claim with its probe's
    command, its decision question, the earlier finding of its own it withdraws, or nothing more (a report line);
    and the path of one repair diff. Every error is returned at once."""
    if source.lstrip().startswith("{"):
        try:
            value = json.loads(source, object_pairs_hook=_unique)
        except json.JSONDecodeError as exc:
            raise ValueError(f"cannot read findings JSON: {exc}") from exc
    else:
        value = load_json(source, label="findings", unique=True)
    return _validate_findings(value)


def parse_verdict_reply(text: str, verdicts: tuple[str, ...]) -> tuple[str, JsonObject, str]:
    """Parse a final-review reply ending with one `WORKFLOW_VERDICT=<JSON>` line (with an optional enclosing code fence)."""
    lines = text.splitlines(keepends=True)
    hits = [i for i, line in enumerate(lines) if line.lstrip().startswith("WORKFLOW_VERDICT=")]
    if not hits:
        raise ValueError("reply must end with one WORKFLOW_VERDICT=<JSON> line")
    if len(hits) > 1:
        raise ValueError("reply has multiple WORKFLOW_VERDICT= lines")
    idx = hits[0]
    fenced = idx > 0 and lines[idx - 1].strip().startswith("```")
    prose_end = idx - 1 if fenced else idx
    if fenced:
        close = next((j for j in range(len(lines) - 1, idx, -1) if lines[j].strip()), None)
        if close is None or lines[close].strip() != "```":
            raise ValueError("unclosed code fence around WORKFLOW_VERDICT=")
        payload_lines = lines[idx:close]
    else:
        payload_lines = lines[idx:]
    payload = payload_lines[0].lstrip()[len("WORKFLOW_VERDICT="):] + "".join(payload_lines[1:])
    try:
        value = json.loads(payload, object_pairs_hook=_unique)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"cannot read WORKFLOW_VERDICT JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise ValueError(f"WORKFLOW_VERDICT must be a JSON object: {VERDICT_SHAPE}")
    word = value.get("verdict")
    if not isinstance(word, str) or word not in verdicts:
        raise ValueError("verdict must be " + ", ".join(verdicts))
    doc = _validate_findings({k: v for k, v in value.items() if k != "verdict"}, shape=VERDICT_SHAPE)
    return word, doc, "".join(lines[:prose_end]).strip()


def validate_design_declaration(value: object) -> JsonObject:
    if not isinstance(value, dict) or value.get("schemaVersion") != 1:
        raise ValueError("governed design declaration requires schemaVersion 1")
    status = value.get("status")
    if status == "present":
        if not set(value) <= {"schemaVersion", "status", "sha256"}:
            raise ValueError("present governed design declaration has unknown or missing fields")
        digest = value.get("sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("present governed design declaration requires a SHA-256 digest")
        return {"schemaVersion": 1, "status": "present", "sha256": digest}
    if status == "absent":
        if set(value) != {"schemaVersion", "status", "reason"} or not _text(value.get("reason")):
            raise ValueError("absent governed design declaration requires only a non-empty reason")
        return {"schemaVersion": 1, "status": "absent", "reason": str(value["reason"])}
    raise ValueError("governed design declaration status must be present or absent")


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _git_oid(value: object) -> bool:
    return isinstance(value, str) and re.fullmatch(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", value) is not None


def _resolved_graph(value: object) -> JsonObject:
    if not isinstance(value, dict) or value.get("status") != "resolved":
        raise ValueError("the producer returned no resolved graph result; rerun Repo Context Forge")
    if value.get("unresolved_checks") != []:
        raise ValueError("the producer left graph checks unresolved; rerun Repo Context Forge")
    entries = value.get("entries")
    if not isinstance(entries, list):
        raise ValueError("the resolved graph result has no entries list")
    # How many checks a packet plans is the producer's decision, and a packet that
    # planned none still resolved. Demanding facts here would invent a refusal for
    # every surface Repo Context Forge legitimately had nothing to ask about.
    # A present file GitNexus does not index (a lockfile) resolves as "unindexed" with
    # no identity; that is the producer's resolved answer for a file_context check.
    for entry in entries:
        if not isinstance(entry, dict) or not all(_text(entry.get(field)) for field in ("kind", "file", "target")):
            raise ValueError("a graph entry is unresolved or missing its identity")
        if entry.get("status") == "unindexed" and entry.get("kind") == "file_context":
            continue
        if entry.get("status") != "resolved" or not _text(entry.get("resolved_identity")):
            raise ValueError("a graph entry is unresolved or missing its identity")
    if any(type(value.get(metric)) is not int for metric in
           ("elapsed_ms", "process_count", "graph_call_count", "output_bytes")):
        raise ValueError("the resolved graph result is missing its execution metrics")
    revision = value.get("producer_revision")
    if not isinstance(revision, dict) or not _text(revision.get("commit")):
        raise ValueError("the resolved graph result names no producer revision")
    return value


def validate_advisor_projection(
    value: object, *, candidate_tree: str | None = None,
) -> JsonObject:
    fields = {
        "schemaVersion", "producerRevision", "sourceRepo", "sourceBaseOid",
        "committedHeadOid", "expectedCandidateTree", "indexedCandidateTree",
        "targets", "graph", "coverageGaps",
    }
    if (
        not isinstance(value, dict)
        or set(value) != fields
        or type(value.get("schemaVersion")) is not int
        or value.get("schemaVersion") != 1
    ):
        raise ValueError("advisor projection requires the installed schemaVersion 1 shape")
    revision = value.get("producerRevision")
    if (
        not isinstance(revision, dict)
        or set(revision) != {"commit", "dirty"}
        or not isinstance(revision.get("dirty"), bool)
        or not _git_oid(revision.get("commit"))
    ):
        raise ValueError("advisor projection requires canonical producer provenance")
    source_repo = value.get("sourceRepo")
    if not (_text(source_repo) or source_repo == {"gap": "source_repo_unavailable"}):
        raise ValueError("advisor projection requires canonical source repository provenance")
    for field in (
        "sourceBaseOid", "committedHeadOid", "expectedCandidateTree",
        "indexedCandidateTree",
    ):
        if not _git_oid(value.get(field)):
            raise ValueError(f"advisor projection requires a canonical Git OID for {field}")
    if value["expectedCandidateTree"] != value["indexedCandidateTree"]:
        raise ValueError("advisor projection candidate trees do not match")
    if candidate_tree is not None and value["expectedCandidateTree"] != candidate_tree:
        raise ValueError("advisor projection does not describe the active candidate tree")
    for field in ("targets", "coverageGaps"):
        if not isinstance(value.get(field), list) or not all(isinstance(item, dict) for item in value[field]):
            raise ValueError(f"advisor projection {field} must be an array of objects")
    graph = value.get("graph")
    if not isinstance(graph, dict) or set(graph) != {
        "status", "references", "requiredOmissions", "optionalOmissionCount",
    } or graph.get("status") != "resolved":
        raise ValueError("advisor projection graph has an invalid or unresolved shape")
    references = graph.get("references")
    if not isinstance(references, list) or not all(_text(item) for item in references):
        raise ValueError("advisor projection graph references must be text")
    if graph.get("requiredOmissions") != [] or type(graph.get("optionalOmissionCount")) is not int or graph["optionalOmissionCount"] < 0:
        raise ValueError("advisor projection graph omissions are invalid")
    return dict(value)


def graph_evidence_document(
    path: str,
    *,
    slug: str,
    workflow_id: str,
    source_root: str,
    canonical_source_repo: str | None,
    snapshot: JsonObject | None = None,
) -> JsonObject:
    packet = load_json(path, label="packet")
    real_root = os.path.realpath(source_root)
    target = packet.get("target_state") if isinstance(packet.get("target_state"), dict) else {}
    reported = target.get("source_repo")
    if not _text(reported) or os.path.realpath(str(reported)) != real_root:
        raise ValueError(f"the packet was produced for {reported!r}, not {source_root}")
    committed_head = target.get("head_sha")
    source_base = packet["git"].get("merge_base") if isinstance(packet.get("git"), dict) else None
    if not _git_oid(committed_head) or not _git_oid(source_base):
        raise ValueError("the packet requires canonical Git committed head and merge base OIDs")
    gitnexus = packet.get("gitnexus")
    graph = _resolved_graph(gitnexus.get("analysis") if isinstance(gitnexus, dict) else None)
    authority = graph.get("authority")
    graph_source = authority.get("source_repository") if isinstance(authority, dict) else None
    if not _text(graph_source) or os.path.realpath(str(graph_source)) != real_root:
        raise ValueError(f"the graph was produced for {graph_source!r}, not {source_root}")
    snapshot_candidate = None
    if snapshot is not None:
        if not _text(snapshot.get("base")) or not _text(snapshot.get("candidate")):
            raise ValueError("a snapshot binding requires its base commit and candidate tree")
        snapshot_candidate = str(snapshot["candidate"]).strip()
    projection = validate_advisor_projection(
        packet.get("advisorProjection"), candidate_tree=snapshot_candidate,
    )
    # The advisor reads which files changed, which symbols, and why each file
    # was selected; ranking signals, symbol ranges, and analysis-worktree paths
    # cost 154KB on one pass and never reached an envelope. The wrapper forwards
    # this projection whole.
    projection["targets"] = [
        {
            "path": target.get("path"), "surface_role": target.get("surface_role"),
            "rank": target.get("rank"),
            "changed_symbols": [
                symbol.get("name") for symbol in target.get("changed_symbols") or []
                if isinstance(symbol, dict)
            ],
            "why_selected": target.get("why_selected"),
        }
        for target in projection["targets"]
    ]
    expected_source_repo: object = (
        canonical_source_repo
        if canonical_source_repo is not None
        else {"gap": "source_repo_unavailable"}
    )
    for field, label, expected in (
        ("sourceRepo", "", expected_source_repo),
        ("sourceBaseOid", "source base ", source_base),
        ("committedHeadOid", "committed head ", committed_head),
    ):
        if projection[field] != expected:
            raise ValueError(f"the advisor projection was produced for {label}{projection[field]!r}, not {expected!r}")
    document = {
        "schemaVersion": 1,
        "slug": slug,
        "workflowId": workflow_id,
        "graph": graph,
        "coverage_plan": packet.get("coverage_plan"),
        "advisorProjection": projection,
        "recordedAt": utc_timestamp(),
    }
    return document
