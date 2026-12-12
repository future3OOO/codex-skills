from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass

from .path_policy import PathClass

RULE_GROWTH = "QG54-GROWTH-CUMULATIVE"


def finding_id(rule_id: str, identity: tuple[str, ...]) -> str:
    joined = "\x1f".join((rule_id, *identity))
    return hashlib.sha256(joined.encode("utf-8", errors="surrogateescape")).hexdigest()[:16]


def pass_condition(kind: str, requires: tuple[str, ...], statement: str) -> dict[str, object]:
    """A discriminated, mechanically rerunnable pass condition: the kind a
    consumer switches on, the anchors and scopes a rerun needs, and the
    human-readable statement. Free text alone cannot be rerun."""
    return {"kind": kind, "requires": list(requires), "statement": statement}


@dataclass(frozen=True)
class Hunk:
    """One diff hunk, kept whole: separate hunks are never joined."""

    added: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class SnapshotEntry:
    """One changed path with its stored classification, text, hunks, and measurement gaps."""

    path: str
    classification: PathClass
    base_text: str | None
    current_text: str | None
    hunks: tuple[Hunk, ...]
    gaps: tuple[str, ...]

    def added_lines(self) -> list[tuple[int, str]]:
        return [line for hunk in self.hunks for line in hunk.added]


@dataclass(frozen=True)
class Finding:
    """One evaluated rule: its identity, region, evidence, and completeness.

    `status` uses the binding rule vocabulary — `passed`, `finding`,
    `incomplete`, or `not-evaluated` — and is `incomplete` whenever the rule's
    required scope had gaps, so a rule that could not see everything can never
    read as a clean pass. `passed` is the intrinsic check result (null while
    unknown); a null-state finding is active when emitted. `identity` carries
    the rule-family anchors; paths and line numbers in `region` are display
    provenance, never identity.
    """

    rule_id: str
    severity: str
    status: str
    passed: bool | None
    identity: tuple[str, ...]
    region: dict[str, object]
    evidence: dict[str, object]
    action: str
    pass_condition: dict[str, object]
    gaps: tuple[str, ...]

    def finding_id(self) -> str:
        return finding_id(self.rule_id, self.identity)

    def as_dict(self, base: str, candidate: str) -> dict[str, object]:
        serialized = {
            "ruleId": self.rule_id,
            "findingId": self.finding_id(),
            "severity": self.severity,
            "status": self.status,
            "passed": self.passed,
            "base": base,
            "candidate": candidate,
            "region": self.region,
            "evidence": self.evidence,
            "action": self.action,
            "passCondition": self.pass_condition,
            "completeness": {"complete": not self.gaps, "gaps": sorted(self.gaps)},
        }
        # A JSON round trip hands the caller its own copy, so later mutation of
        # the returned structure can never reshape the evaluated finding.
        return json.loads(json.dumps(serialized, sort_keys=True))
