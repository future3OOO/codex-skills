from __future__ import annotations

from pathlib import Path

from .checks import changed_file_failures, evaluate_growth, scan_quality_escapes
from .git_scope import collect_scope
from .findings import RULE_GROWTH
from .snapshot import EvaluationSnapshot

GATE_VERSION = "2026-12-06.1"

# The immediate checks, each stated once: name, the error reported on a find,
# and which gap stream makes an otherwise-clean result unknown.
_SIMPLE_CHECKS = (
    ("no-merge-conflict-markers", "merge conflict markers found in {n} file(s)", "capture"),
    ("no-temp-artifacts", "temporary artifact paths detected in {n} changed file(s)", "capture"),
    ("no-quality-escapes", "quality escapes detected in {n} changed location(s)", "attribution"),
)
# Summary bounds from real reports (longest item 124 characters; PR #33's 139-file
# report renders 3,342 bytes): three items per list, clipped at 160 characters, 4,000
# bytes in all. The JSON result keeps every item.
_SHOWN, _ITEM_CHARS, _SUMMARY_BYTES = 3, 160, 4000


def check(repo: Path, base_ref: str | None, staged_only: bool = False, identity=None) -> dict[str, object]:
    scope = collect_scope(repo, base_ref, staged_only=staged_only, identity=identity)
    errors: list[str] = list(scope["errors"])
    snapshot = EvaluationSnapshot.from_scope(repo, scope)

    conflicts, temps = changed_file_failures(snapshot)
    found = {
        "no-merge-conflict-markers": conflicts,
        "no-temp-artifacts": temps,
        "no-quality-escapes": scan_quality_escapes(snapshot),
    }
    growth_rule = evaluate_growth(snapshot)

    streams = snapshot.gap_streams()
    # The escape scan cannot claim it saw the whole change when hunks are
    # unattributed, capture failed, or a source file's counts were never
    # measured (Git supplied no hunks to inspect); the path-reading rules
    # depend on capture only.
    gaps_for = {
        "capture": streams["capture"],
        "attribution": streams["attribution"] + streams["measurement"] + streams["capture"],
    }

    # A rule that could not see its whole scope is unknown, never a pass; a
    # violation it did see stays a violation.
    checks: list[dict[str, object]] = []
    for name, template, stream in _SIMPLE_CHECKS:
        items = found[name]
        gaps = gaps_for[stream]
        if items:
            errors.append(template.format(n=len(items)))
            checks.append({"name": name, "sample": items, "passed": False, "status": "finding", **({"gaps": list(gaps)} if gaps else {})})
        elif gaps:
            checks.append({"name": name, "sample": [], "passed": None, "status": "incomplete", "gaps": list(gaps)})
        else:
            checks.append({"name": name, "sample": [], "passed": True, "status": "passed"})
    checks.append({"name": "cumulative-growth", "passed": growth_rule.passed, "status": growth_rule.status,
                   **({"gaps": sorted(growth_rule.gaps)} if growth_rule.status == "incomplete" else {})})

    outcome = {item["name"]: item["passed"] for item in checks}

    def hard_rule(*names: str) -> dict[str, object]:
        # A contributing failure is established and an unknown sibling cannot
        # undo it, while an unknown contributing check leaves the rule unestablished.
        results = [outcome[name] for name in names]
        passed = False if False in results else None if None in results else True
        return {"status": "evaluated" if passed is not None else "incomplete", "passed": passed, "checks": list(names)}

    evaluation_gaps: set[str] = set().union(*streams.values(), growth_rule.gaps)
    return {
        "schemaVersion": 2,
        "gateVersion": GATE_VERSION,
        "ok": not errors,
        "repo": str(repo),
        "changedScope": scope["changed_scope"],
        "candidateSource": scope["candidate_source"],
        "candidateTree": scope["candidate_tree"] or None,
        "changedFilesCount": len(snapshot.entries),
        "changedFilesSample": sorted(entry.path for entry in snapshot.entries)[:30],
        "sourceFilesCount": len(snapshot.role_entries("production")),
        "evaluation": {
            "base": {"commit": snapshot.base_identity, "source": snapshot.base_source},
            "candidate": {"identity": snapshot.candidate_identity, "tree": snapshot.candidate_tree or None},
            "growth": growth_rule.evidence,
            "complete": not evaluation_gaps,
            "gaps": sorted(evaluation_gaps),
        },
        "findings": [growth_rule.as_dict(snapshot.base_identity, snapshot.candidate_identity)],
        "checks": checks,
        "hardRules": {
            "cleanup": hard_rule("no-quality-escapes", "no-temp-artifacts"),
            "noMergeConflictMarkers": hard_rule("no-merge-conflict-markers"),
        },
        "errors": errors,
        "warnings": [],
    }


def _some(items: list[str]) -> list[str]:
    """The first items, each clipped, then an explicit count of the rest."""
    shown = [item if len(item) <= _ITEM_CHARS else item[:_ITEM_CHARS - 1] + "…" for item in items[:_SHOWN]]
    return shown + ([f"+{len(items) - _SHOWN} more"] if len(items) > _SHOWN else [])


def format_text(result: dict[str, object]) -> str:
    """A bounded summary for chat: every omission is counted, and the JSON result is the complete report."""
    lines = [
        "Production Code Quality Gate",
        f"verdict: {'pass' if result['ok'] else 'fail'}",
        f"changedScope: {result['changedScope']}",
        f"changedFilesCount: {result['changedFilesCount']}",
        f"sourceFilesCount: {result['sourceFilesCount']}",
        "", "Errors:", *([f"- {error}" for error in _some(result["errors"])] or ["- none"]), "", "Checks:",
    ]
    for check in result["checks"]:
        outcome = "incomplete" if check["status"] == "incomplete" or check["passed"] is None else "pass" if check["passed"] else "fail"
        lines.append(f"- {check['name']}: {outcome}" + (f" ({', '.join(_some(check['sample']))})" if check.get("sample") else ""))
    # Measured growth stays visible even when unbased.
    tokens = result["evaluation"]["growth"]["humanAuthored"]["tokens"]
    warnings = [f"{RULE_GROWTH}: human-authored net growth {tokens} tokens exceeds the 5,000-token review budget"] * (tokens > 5000)
    lines += ["", "Warnings:", *([f"- {warning}" for warning in [*warnings, *_some(result["warnings"])]] or ["- none"])]
    data = "\n".join(lines).encode("utf-8", "surrogateescape")
    if len(data) > _SUMMARY_BYTES:  # a last guard in bytes, cut at a line: every list above is already bounded
        cut = data.rindex(b"\n", 0, _SUMMARY_BYTES - 20)
        data = data[:cut] + b"\n+%d more lines" % data.count(b"\n", cut)
    return data.decode("utf-8", "surrogateescape")
