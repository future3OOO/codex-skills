"""Probe obligations, one readiness judgement and one compact comparison view shared by workflow consumers."""
from __future__ import annotations

import copy
import json
import re
from typing import Callable, Literal, NamedTuple


JsonObject = dict[str, object]
REQUIRED_FIELDS = frozenset({"id", "basis", "behavior", "seam", "expected"})
KINDS = frozenset({"conformance", "contract", "preservation"})
READING_FIELDS = frozenset({"interpretations", "interpretation", "authority"})
# Optional map fields; `cases` holds declared commands not yet captured.
JUDGEMENT_FIELDS = READING_FIELDS | {"kind", "basis", "boundaryInputs", "cases", "dependsOn", "measured", "remaining"}
IDENTIFIER = re.compile(r"^[A-Z][A-Z0-9_-]{1,63}$")
CREATION_SHAPE = '{"authoritativeContract":"text","items":[...]}'
UPDATE_SHAPE = '{"items":[...],"removed":["BM_X"]}'


def parse_input(value: object, *, creation: bool = False) -> JsonObject:
    """Canonical map input boundary: `items` for creation and amendment, translating unambiguous legacy forms."""
    if creation:
        if not isinstance(value, dict):
            raise ValueError(f"preflight input must be a JSON object shaped as {CREATION_SHAPE}")
        if unknown := set(value) - {"authoritativeContract", "items", "behaviorMap"}:
            raise ValueError(f"preflight document has unknown sections: {', '.join(sorted(unknown))}; expected {CREATION_SHAPE}")
        if "items" in value and "behaviorMap" in value:
            raise ValueError(f"ambiguous preflight map: supply items or legacy behaviorMap, not both; expected {CREATION_SHAPE}")
        return {"authoritativeContract": value.get("authoritativeContract"), "items": value.get("items", value.get("behaviorMap"))}
    if isinstance(value, list):
        return {"items": value}
    if not isinstance(value, dict) or not value or (set(value) - {"items", "behaviorMap", "added", "removed"}):
        raise ValueError(f"tdd-map expects {UPDATE_SHAPE}; statuses and dispositions are runner-owned")
    if "behaviorMap" in value and ("items" in value or "added" in value):
        raise ValueError(f"ambiguous tdd-map input: use canonical {UPDATE_SHAPE} (not behaviorMap with items/added)")
    parts = [value[key] for key in ("items", "behaviorMap", "added") if key in value]
    out: JsonObject = {"removed": value["removed"]} if "removed" in value else {}
    if parts:
        out["items"] = [e for p in parts for e in p] if all(isinstance(p, list) for p in parts) else next(p for p in parts if not isinstance(p, list))
    return out


def _text(value: object) -> str | None:
    return (value.strip() or None) if isinstance(value, str) else None


def _strings(value: object) -> list[str] | None:
    """A non-empty list of non-empty strings, else None."""
    if isinstance(value, list) and value and all(_text(item) for item in value):
        return [str(item).strip() for item in value]
    return None


def _recorded_fields(raw: JsonObject) -> JsonObject:
    """Preserve input context; normalize the optional reading choices."""
    fields = {k: raw[k] for k in ("measured", "remaining") if k in raw}
    if raw.get("kind") in KINDS:
        fields["kind"] = raw["kind"]
    if "boundaryInputs" in raw:
        fields["boundaryInputs"] = copy.deepcopy(raw["boundaryInputs"])
    if values := _strings(raw.get("cases")):
        fields["cases"] = values
    if isinstance(raw.get("dependsOn"), list):
        deps = _strings(raw["dependsOn"]) if raw["dependsOn"] else []
        if deps is not None:
            fields["dependsOn"] = list(dict.fromkeys(deps))
    if (values := _strings(raw.get("interpretations"))) and len(values) >= 2:
        fields["interpretations"] = values
        if _text(raw.get("interpretation")) and _text(raw.get("authority")):
            fields.update(interpretation=raw["interpretation"].strip(), authority=raw["authority"].strip())
    return fields


def default_expected(entry: JsonObject) -> str | None:
    """Default `expected` from `behavior` (with ceiling suffix when `remaining` is a nonnegative int)."""
    if not (text := _text(entry.get("behavior"))):
        return None
    remaining = entry.get("remaining")
    return f"{text} (remaining <= {remaining})" if type(remaining) is int and remaining >= 0 else text


def _normalize_raw(raw: object) -> object:
    """Derive omitted `basis` (from kind), `seam` (from the first case) and `expected` (from behavior), infer
    `measured=True` for cost ceilings, and drop redundant `measured=True` on unceilinged preservation."""
    if not isinstance(raw, dict):
        return raw
    out = dict(raw)
    if not _text(out.get("basis")):
        out["basis"] = "the original's result" if out.get("kind") == "preservation" else "the request"
    if not _text(out.get("seam")) and (cases := _strings(out.get("cases"))):
        out["seam"] = cases[0]
    if not _text(out.get("expected")) and (synthesized := default_expected(out)):
        out["expected"] = synthesized
    if out.get("kind") == "preservation" and out.get("measured") is True and "remaining" not in out:
        out.pop("measured", None)
    elif type(out.get("remaining")) is int and out["remaining"] >= 0 and out.get("measured") is None:
        out["measured"] = True
    return out


def map_errors(value: object, *, allow_runtime: bool) -> list[str]:
    if not isinstance(value, list):
        return ["items must be an array"]
    errors, seen = [], set()
    for raw in map(_normalize_raw, value):
        if not isinstance(raw, dict):
            errors.append("probe must be an object")
            continue
        identifier = _text(raw.get("id")) or ""
        if not IDENTIFIER.fullmatch(identifier) or identifier in seen:
            errors.append("probe id must be a unique uppercase identifier: " + identifier)
        seen.add(identifier)
        errors.extend(f"probe {identifier} requires {field}" for field in REQUIRED_FIELDS if not _text(raw.get(field)))
        if raw.get("cases") not in (None, []) and _strings(raw["cases"]) is None:
            errors.append(f"probe {identifier} cases must be a list of commands")
        if raw.get("dependsOn") is not None and (not isinstance(raw["dependsOn"], list) or (raw["dependsOn"] and ((deps := _strings(raw["dependsOn"])) is None or any(not IDENTIFIER.fullmatch(dep) for dep in deps)))):
            errors.append(f"probe {identifier} dependsOn must be a list of item ids")
        if "remaining" in raw and (type(raw["remaining"]) is not int or raw["remaining"] < 0 or raw.get("measured") is not True):
            errors.append(f"probe {identifier} remaining requires measured=true and a nonnegative integer ceiling")
        if "measured" in raw and type(raw["measured"]) is not bool:
            errors.append(f"probe {identifier} measured must be a boolean")
        if not allow_runtime:
            if not (isinstance(raw.get("kind"), str) and raw["kind"] in KINDS):
                errors.append(f"probe {identifier} requires kind: conformance, contract or preservation")
            if extra := set(raw) - REQUIRED_FIELDS - JUDGEMENT_FIELDS:
                errors.append(f"probe {identifier} has unknown fields: " + ", ".join(sorted(extra)))
    return errors


def validate_items(value: object, *, allow_runtime: bool) -> list[JsonObject]:
    if errors := map_errors(value, allow_runtime=allow_runtime):
        raise ValueError("; ".join(errors))
    items = []
    for raw in map(_normalize_raw, value):
        item = {**{key: _text(raw[key]) for key in REQUIRED_FIELDS}, **_recorded_fields(raw)}
        if allow_runtime and "comparison" in raw:
            item["comparison"] = copy.deepcopy(raw["comparison"])
        items.append(item)
    return items


def merge(
    previous: list[JsonObject], value: JsonObject, keep: list[str] | tuple[str, ...] = (), *, collect: bool = False,
):
    """`value`'s `items` and `added` over `previous`, without its `removed` ids apart from those in `keep`: an item names
    only what changes (a given field replaces, null removes, an omitted field stays). Returns the updated items, then the map;
    with `collect=True`, returns `(errors, full_entries)` without raising."""
    recorded = {str(entry.get("id") or id(entry)).strip(): entry for entry in previous if isinstance(entry, dict)}
    errors: list[str] = []
    removed = value.get("removed", [])
    if not isinstance(removed, list) or any(not isinstance(name, str) or name not in recorded for name in removed):
        errors.append("removed must contain existing probe ids")
        removed = []
    parts = [value[key] for key in ("items", "added") if key in value]
    if any(not isinstance(part, list) for part in parts):
        merged = next(part for part in parts if not isinstance(part, list))
    else:
        fields, folded = REQUIRED_FIELDS | JUDGEMENT_FIELDS, {}
        for part in parts:
            for entry in part:  # an update that names one item twice changes it once, its entries in order
                key = str(entry.get("id")).strip() if isinstance(entry, dict) else id(entry)
                folded[key] = {**folded[key], **entry} if key in folded else entry
        merged = []
        for entry in folded.values():
            if isinstance(entry, dict):
                prior = recorded.get(str(entry.get("id")).strip(), {})
                kept = {key: prior[key] for key in fields if (prior.get(key) not in (None, []) or (key == "dependsOn" and prior.get(key) == []))
                        and not ("interpretations" in entry and entry["interpretations"] != prior.get("interpretations") and key in ("interpretation", "authority"))
                        and not (key == "expected" and prior.get("expected") == default_expected(prior))}
                # An item's executable case is its seam unless it names another.
                cases = entry.get("cases")
                entry = {key: field for key, field in {"seam": cases[0] if isinstance(cases, list) and cases else None, **kept, **entry}.items() if field is not None}
            merged.append(_normalize_raw(entry))
    errors.extend(map_errors(merged, allow_runtime=False))
    if errors and not collect:
        raise ValueError("; ".join(errors))
    updates = [e for e in merged if isinstance(e, dict)] if errors and isinstance(merged, list) else [] if errors else validate_items(merged, allow_runtime=False)
    full = [entry for key, entry in {**recorded, **{str(e.get("id") or id(e)).strip(): e for e in updates}}.items() if key not in removed or key in keep]
    return (errors, full) if collect else (updates, full)


def item(items: list[JsonObject], identifier: str) -> JsonObject:
    try:
        return next(entry for entry in items if entry["id"] == identifier)
    except StopIteration as exc:
        raise ValueError("probe id is not in the recorded map: " + identifier) from exc


def readings_unsettled(entry: JsonObject) -> bool:
    return bool(entry.get("interpretations")) and not (entry.get("interpretation") and entry.get("authority"))


def growth_spec(execution: JsonObject, command: list[str] | tuple[str, ...] | None = None) -> tuple[int, int, float] | None:
    """A growth command's SMALL, LARGE and MAX_POWER, else None; given `command`, one word must hold `{size}`."""
    value = execution.get("assignments", {}).get("WORKFLOW_GROWTH")
    if value is None:
        return None
    try:
        small, large, power = str(value).split(",")
        result = int(small), int(large), float(power)
    except (ValueError, TypeError):
        raise ValueError("WORKFLOW_GROWTH requires SMALL,LARGE,MAX_POWER") from None
    if not 0 < result[0] < result[1] or not 0 <= result[2] <= 10:
        raise ValueError("growth requires 0 < SMALL < LARGE and 0 <= MAX_POWER <= 10")
    if command is not None and not any("{size}" in word for word in command):
        raise ValueError("WORKFLOW_GROWTH command must carry {size}")
    return result


def work_errors(run: JsonObject) -> list[str]:
    """The author-declared growth bound; other observed work is reported, never judged."""
    arms, errors = run.get("arms", []), []
    if not arms or arms[-1].get("outcome") != "passed" or not arms[-1].get("work") or not (sizes := growth_spec(run["execution"])):
        return errors
    def increased(first: JsonObject, last: JsonObject, ratio: float, metrics=("cpuSeconds",)) -> None:
        for metric in metrics:
            x, y = first.get(metric), last.get(metric)
            if x is not None and y is not None and y > x * ratio and (metric != "cpuSeconds" or y - x * ratio > max(.02, x * .2)):
                errors.append(f"growth: {metric} {x:g} -> {y:g} (limit {x * ratio:g})")
    if len(arms) != 4:
        errors.append("growth case lacks both sizes")
    elif all(arm.get("outcome") == "passed" for arm in arms[2:]):
        ratio = (sizes[1] / sizes[0]) ** sizes[2]
        increased(arms[2].get("work", {}), arms[-1]["work"], ratio)
        try:
            small, large = (arm.get("metrics") for arm in arms[2:])
            if not isinstance(small, dict) or not isinstance(large, dict) or small.keys() != large.keys():
                raise ValueError("growth metrics must be matching objects of finite nonnegative numbers")
            increased(small, large, ratio, small)
        except (ValueError, KeyError, TypeError) as exc:
            errors.append("growth metrics unavailable: " + str(exc))
    return errors


def original_outcome(run: JsonObject) -> str:
    """A growth case's original is judged by its own declared bound when both of its arms ran and produced measurements."""
    if "WORKFLOW_GROWTH" not in run.get("execution", {}).get("assignments", {}):
        return run["arms"][0]["outcome"]
    if len(run["arms"]) != 4:
        return "unmeasured"
    small, large = run["arms"][1], run["arms"][0]
    errors = work_errors({**run, "arms": [small, large, small, large]}) if small["outcome"] == large["outcome"] == "passed" else ["unmeasured"]
    return "unmeasured" if any(not error.startswith("growth: ") for error in errors) else "failed" if errors else "passed"


RERUN = "; tdd reruns it"  # the fix of a reason the next bare tdd settles
CORRECT = "edit the case and rerun tdd (or replace it: tdd --case CASEKEY 'NEW')"


def metric_gap(left: JsonObject, right: JsonObject) -> str | None:
    missing = left.get("metrics", {}).keys() ^ right.get("metrics", {}).keys()
    if missing or ("metrics" in left) != ("metrics" in right):
        return "WORKFLOW_METRICS on one tree only: " + (", ".join(sorted(missing)) or "the line itself")
    return None


def _workload_measured(run: JsonObject, identifier: str, *, require_all_metrics: bool = False) -> bool:
    """Both arms ran cleanly and observed this item's metric on both trees (regardless of reporting/projection diffs)."""
    arms = run.get("arms", ())
    return (not run.get("bindingError") and not run.get("timedOut") and len(arms) == 2
            and all(arm["outcome"] == "passed" and not arm.get("protocolError") and identifier in arm.get("metrics", {}) for arm in arms)
            and run.get("counts", {}).get(identifier) == [arm["metrics"][identifier] for arm in arms]
            and (not require_all_metrics or metric_gap(*arms) is None)
            and not work_errors(run))


def metric_only(entry: JsonObject, run: JsonObject, is_measured: bool) -> bool:
    """True when this item judges only its bound metric: a measured item with explicit `dependsOn`."""
    return is_measured and "dependsOn" in entry and _workload_measured(run, entry["id"], require_all_metrics=True)


class Issue(NamedTuple):
    message: str
    action: Literal["lead", "declare", "measure", "stale", "ceiling", "metric"] = "lead"
    index: int | None = None
    command: str = ""

    @property
    def runnable(self) -> bool:
        return self.action in {"declare", "stale", "measure"}

    def line(self, command: str = "") -> str:
        index = f" (runIndex {self.index})" if self.index is not None else ""
        return self.message + index + (": " + (command or self.command) if self.command else "")


def _changes_result(entry: JsonObject, is_measured: bool | None = None) -> bool:
    """True when this item requests an output change (`contract`, or unmeasured `conformance`), not a cost count on kept output."""
    measured = (entry.get("measured") is True) if is_measured is None else is_measured
    return entry.get("kind") == "contract" or (entry.get("kind") == "conformance" and not measured)


def matches_result(entry: JsonObject, is_measured: bool | None = None) -> bool:
    """Whether this item must reproduce the original's WORKFLOW_RESULT whole, the one rule preflight refuses a case shared with a
    requested output change by and TDD judges by: a requested output change, or a measured item with `dependsOn`, is judged
    by its exit and count instead."""
    measured = (entry.get("measured") is True) if is_measured is None else is_measured
    return not (_changes_result(entry, measured) or measured and "dependsOn" in entry)


def shared_changes(entry: JsonObject, run: JsonObject, entries: list[JsonObject]) -> tuple[str, ...]:
    """The requested output changes whose case is this whole-result item's command: their outputs may sit in its result."""
    return tuple(sorted({other["id"] for other in entries if _changes_result(other) and other["id"] != entry["id"]
                         and (other.get("comparison") or {}).get("command") == run.get("command")})) if matches_result(entry) else ()


def _proof_issue(entry: JsonObject, run: JsonObject, is_measured: bool, *, check_count: bool = True, shared: tuple[str, ...] = ()) -> Issue | None:
    """Sole owner of per-requirement proof judgment on a recorded run (excluding map metadata and numeric ceilings).
    A requested change is judged by its exit and count, never by equality with the defective original's result."""
    idx, arms = run.get("runIndex"), run.get("arms", ())
    if metric_only(entry, run, is_measured):
        return None
    if (not matches_result(entry, is_measured) and arms and not run.get("timedOut") and not run.get("bindingError")
            and all(arm.get("outcome") == "passed" and not arm.get("protocolError") for arm in arms) and not work_errors(run)):
        if gap := metric_gap(arms[0], arms[-1]):  # judged by exit and count, never by the original's result: a count printed on one tree only is the case's
            run = {**{key: value for key, value in run.items() if key != "resultRefs"}, "differs": gap}
        elif run.get("resultRefs"):
            run = {**{key: value for key, value in run.items() if key != "differs"}, "valid": True}
    if run.get("differs"):
        refs = run.get("resultRefs", [])
        detail = f" (resultRef expected {refs[0]} vs observed {refs[1]})" if len(refs) == 2 else ""
        return Issue(f"results differ{detail} at " + run["differs"] + ("; print each count on both trees, a zero included" if run["differs"].startswith("WORKFLOW_METRICS")
                                                                      else f"; its case also proves {', '.join(shared)}: keep that change and give {entry['id']} a case whose "
                                                                           f"result holds only kept behavior (tdd --case CASEKEY 'NEW'), or tdd --dispute {entry['id']} 'REASON'"
                                                                      if shared and refs else "; change the code until the candidate's result there is the original's"
                                                                      if matches_result(entry, is_measured) else "; " + CORRECT), index=idx)
    bound = entry if entry.get("comparison") is run else {**entry, "comparison": run}
    if not producer_proved(bound):
        if run.get("valid") is False and arms and run.get("obligation", obligation(entry))[1:4] == obligation(entry)[1:4]:
            outcomes = [arm["outcome"] for arm in arms]
            fix = ("it fails on the original: fix the case; " + CORRECT
                   if (entry.get("kind") == "preservation" or is_measured) and outcomes[0] != "passed" else
                   "change the code so the case passes" if outcomes[0] == "passed" and outcomes[-1] == "failed" else
                   "narrow it to finish within 30 s; " + CORRECT if "incomplete" in outcomes else CORRECT)
            return Issue(f"comparison not valid ({', '.join(outcomes)}); {fix}", command=run["command"])
        return Issue("no current valid command comparison" + RERUN, "measure", idx, run.get("command", ""))
    original, current = original_outcome(run), arms[-1]["outcome"]
    if current != "passed":
        return Issue(f"candidate command {current}; change the code so the case passes", command=run["command"])
    expected = "passed" if entry.get("kind") == "preservation" else "failed"
    if original != expected and not (is_measured and original == "passed" and (not check_count or _own_count(entry["id"], run, entry.get("remaining")))):
        return Issue(f"{entry['kind']} needs original {expected}, candidate passed" + ("" if entry.get("kind") == "preservation" or not is_measured else f", or both passed with the count {entry['id']} lower on the candidate") + f"; original {original}; {CORRECT}", command=run["command"])
    return None


def _case_issue(entry: JsonObject, *, measured: bool | None = None, shared: tuple[str, ...] = ()) -> Issue | None:
    """Judge the case once, keeping the action separate from its display references."""
    is_measured = (entry.get("measured") is True) if measured is None else measured
    if entry.get("kind") not in KINDS:
        return Issue(f"no kind: record tdd-map --input '{{\"items\":[{{\"id\":\"{entry['id']}\",\"kind\":\"contract\"}}]}}' declares conformance, contract or preservation")
    if readings_unsettled(entry):
        return Issue("readings unsettled: " + " | ".join(entry["interpretations"]) + " - record interpretation and authority through record tdd-map")
    run = entry.get("comparison", {})
    idx = run.get("runIndex")
    if run.get("fresh") is False:
        return Issue(run.get("freshnessReason", "comparison inputs changed") + RERUN, "stale", idx, run["command"])
    if "remaining" in entry and (run.get("valid") or _workload_measured(run, entry["id"])):
        counts, name = run.get("counts", {}), entry["id"]
        if (own := counts.get(name)) is None:
            return Issue(f"{name} remaining work unmeasured: its case reports {', '.join(counts) or 'no counts'}, none keyed {name}; print "
                         f"WORKFLOW_METRICS={{\"{name}\": COUNT}}" + RERUN, "metric", idx)
        if own[1] > entry["remaining"]:
            return Issue(f"{name} remaining work is {own[1]} (original {own[0]}, approved maximum {entry['remaining']}); "
                         "reduce that work in the implementation", "ceiling", idx)
    return _proof_issue(entry, run, is_measured, shared=shared)


def _case_question(entry: JsonObject, *, measured: bool | None = None) -> list[str]:
    issue = _case_issue(entry, measured=measured)
    return [issue.line()] if issue else []


def _own_count(identifier: str, run: JsonObject, remaining: int | None = None) -> str | None:
    """This item's count on both trees: "saving", lower on the candidate, alone earns; "allowed" under a `remaining` allowance."""
    if not (counts := run.get("counts", {}).get(identifier)):
        return None
    original, candidate = counts
    return "saving" if candidate < original else "allowed" if remaining is not None and original <= remaining else None


def _question(entry: JsonObject, proofs: list[JsonObject], measured: tuple[str, ...]) -> list[Issue]:
    if readings_unsettled(entry):
        return [_case_issue(entry)]
    declarations = [Issue("unexecuted declaration" + RERUN, "declare", command=command) for command in entry.get("cases", ())]
    candidates = [proof for proof in proofs if proof["id"] == entry["id"] and proof.get("comparison")
                  and obligation(proof)[1:] == obligation(entry)[1:]]
    if not candidates:
        return declarations or [Issue(f"no case is bound: tdd --case {entry['id']} 'COMMAND' declares one")]
    reasons, is_measured = [], (entry["id"] in measured or entry.get("measured") is True)
    for proof in candidates:
        run = proof["comparison"]
        issue = _case_issue(proof, measured=is_measured, shared=shared_changes(entry, run, proofs))
        if issue:
            reasons.append(issue)
            if issue.runnable or issue.action in {"ceiling", "metric"}:
                continue
        own = run.get("counts", {}).get(entry["id"])
        if own and (is_measured or entry.get("kind") != "preservation") and not _own_count(entry["id"], run, entry.get("remaining")):
            reasons.append(Issue(f"its count must fall on the candidate: {entry['id']} {own[0]} -> {own[1]}; remove that work in the code", index=run.get("runIndex")))
    if is_measured and not reasons and not any(  # an item with an open reason is already open: no second line for it
            _own_count(entry["id"], run, entry.get("remaining"))
            or len(run["arms"]) == 4 and original_outcome(run) == "failed" and run["valid"]
            for run in (proof["comparison"] for proof in candidates)):
        refs = {proof["comparison"]["command"] for proof in candidates}
        shared = any(other["id"] != entry["id"] and other["id"] in measured
                     and (other.get("comparison") or {}).get("command") in refs for other in proofs)
        reasons.append(Issue(("shares its case with another measured cost and prints no falling count of its own" if shared
                              else "measure its own work on both trees") + f': WORKFLOW_METRICS={{"{entry["id"]}": COUNT, ...}}'))
    return list(dict.fromkeys([*declarations, *reasons]))


def binding(proof: JsonObject, run: JsonObject, references: JsonObject, recorded: list[object] | None = None) -> JsonObject:
    """An item's live comparison on `run`: its obligation and bound case runs."""
    return {**run, "obligation": proof.get("obligation", recorded), "caseRuns": references}


def retired_keys(state: JsonObject) -> set[str]:
    """The cases an indexed author observation retired, and those the verdict being executed retires."""
    return {case["key"] for entry in state.get("findingStates", []) for case in entry.get("retires", []) if case["key"] is not None} | set(state.get("retiring", ()))


def current_cases(items: list[JsonObject], runs: list[JsonObject], retired: set[str] = frozenset()) -> list[JsonObject]:
    """Project current command bindings from the existing run history."""
    cases = []
    for entry in items:
        proof = entry.get("comparison", {})
        references = proof.get("caseRuns", {})
        latest = {}
        for index in sorted(set(references.values())):
            run = runs[index]
            latest[run["command"]] = run
        for run in latest.values():
            cases.append({**entry, "comparison": binding(proof, run, references, obligation(entry))})
    return [case for case in cases if not case.get("comparison") or case_key(case["id"], case["comparison"]) not in retired] if retired else cases


def open_obligations(items: list[JsonObject], current: list[JsonObject] | None = None,
                     keys: bool = False, measured: tuple[str, ...] = (), *, work: dict[str, list[Issue]] | None = None,
                     display: Callable[[str, str], str] | None = None) -> list[str]:
    """Project each adjudicated case into receipt lines, one per failure with the items and runs it holds, and, for dispatch,
    the work still owed by item."""
    stale = 0
    groups: dict[tuple[str, str], tuple[list[str], list[str], list[int]]] = {}  # (message, command): labels, item ids, run indices
    proofs = current if current is not None else items
    item_reasons = {entry["id"]: _question(entry, proofs, measured) for entry in items}
    present_ids = {entry["id"] for entry in items}
    open_ids = {name for name, rs in item_reasons.items() if rs}
    unmet = lambda dep: dep not in present_ids or dep in open_ids
    while newly := {e["id"] for e in items if e["id"] not in open_ids and any(map(unmet, e.get("dependsOn", ())))}:
        open_ids |= newly
    for entry in items:
        name = entry["id"]
        reasons = item_reasons[name] or [Issue(f"prerequisite {'open' if d in present_ids else 'missing'}: {d}") for d in entry.get("dependsOn", ()) if unmet(d)]
        if not reasons:
            continue
        if work is not None:
            work[name] = reasons
        if all(issue.action == "stale" for issue in reasons):
            stale += 1
            continue
        label = f"{name} ({entry.get('kind') or 'kind?'})"
        if keys and (declared := sum(issue.action == "declare" for issue in reasons)):
            reasons = [Issue(f"unexecuted declarations: {declared}" + RERUN), *(issue for issue in reasons if issue.action != "declare")]
        for issue in reasons:
            labels, names, indices = groups.setdefault((issue.message, issue.command), ([], [], []))
            if label not in labels:
                labels.append(label)
                names.append(name)
            if issue.index is not None and issue.index not in indices:
                indices.append(issue.index)
    lines = [", ".join(labels) + ": " + message + (f" (runIndex {', '.join(map(str, sorted(indices)))})" if indices else "")
             + (": " + (display(names[0] if len(set(names)) == 1 else "", command) if display else command) if command else "")
             for (message, command), (labels, names, indices) in groups.items()]
    if stale:
        lines.append(f"{stale} items need a rerun{RERUN}")
    return lines


def release(items: list[JsonObject], owner: JsonObject, run: JsonObject, runs: list[JsonObject], named: set[tuple[str, str]]) -> None:
    """A command proved under `owner` leaves every other item it does not satisfy; an item it proves keeps it, and a
    kept-behaviour item keeps one that passes on the original, and one `named` for it (item, command): each its own verdict."""
    source = run["command"]
    if owner.get("measured") is not True and (proof := owner.get("comparison")) and len(proof.get("caseRuns") or {}) > 1:
        kept_own = {
            cmd: idx for cmd, idx in proof["caseRuns"].items()
            if cmd == source or not (
                (old := runs[idx]).get("timedOut") or old.get("bindingError")
                or any(a.get("protocolError") for a in old.get("arms", ()))
                or owner.get("kind") == "preservation" and original_outcome(old) != "passed"
            )
        }
        if len(kept_own) < len(proof["caseRuns"]):
            owner["comparison"] = binding(proof, run, kept_own)
    for entry in items:
        cases = current_cases([entry], runs) if entry is not owner and (entry.get("comparison") or {}).get("caseRuns") else []
        kept = {case["comparison"]["command"]: case["comparison"]["runIndex"] for case in cases
                if case["comparison"]["command"] != source or not _case_question(case)
                or (entry["id"], source) in named
                or entry.get("kind") == "preservation" and original_outcome(case["comparison"]) == "passed"}
        if len(kept) < len(cases):
            proof = entry.pop("comparison")
            if kept:
                entry["comparison"] = binding(proof, runs[max(kept.values())], kept)


def case_key(identifier: str, run: JsonObject) -> str:
    """Identify the recorded case, independent of later replay inputs."""
    return identifier + ":" + run["captureKey"]


def obligation(entry: JsonObject) -> list[object]:
    return [entry.get(key) for key in ("kind", "behavior", "seam", "expected")]


def producer_proved(entry: JsonObject) -> bool:
    """Bind proof to behavior, Seam and expected result; kind is revisable judgment."""
    comparison = entry.get("comparison")
    return (isinstance(comparison, dict) and comparison.get("valid") is True and comparison.get("fresh", True) is True
            and bool(comparison.get("command")) and bool(comparison.get("arms"))
            and isinstance(recorded := comparison.get("obligation", obligation(entry)), list)
            and recorded[1:4] == obligation(entry)[1:4])


def bounded_excerpt(text: str, *, limit: int = 400) -> str:
    """Head+tail excerpt bounded to `limit` UTF-8 bytes, keeping any final WORKFLOW_METRICS= line whole."""
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    metrics = next((line for line in reversed(lines) if line.startswith("WORKFLOW_METRICS=")), "")
    body = " | ".join(lines if len(lines) <= 4 else (*lines[:2], "…", *lines[-2:]))
    encoded = (f"{body} | {metrics}" if metrics and metrics not in body else body).encode("utf-8", "replace")
    if len(encoded) <= limit:
        return encoded.decode("utf-8", "ignore")
    tail = b" ... " + (metrics.encode("utf-8", "replace") if metrics else encoded[-max(1, (limit - 5) // 2):])
    return (encoded[:limit - len(tail)] + tail if limit > len(tail) else tail[5:]).decode("utf-8", "ignore")


def failure_line(arm: JsonObject) -> str:
    """A language-neutral bounded excerpt of a failed arm (first 2 and last 2 lines), with full output path when saved."""
    text = bounded_excerpt(str(arm.get("output") or arm.get("bindingError") or arm.get("outcome", "")))
    return f"{text} (full output: {arm['outputFile']})" if arm.get("outputFile") else text


def rejection_view(record: JsonObject) -> JsonObject:
    """A rejection with its output bounded; a spilled output stays whole in the evidence it names."""
    return {**{key: value for key, value in record.items() if key != "output"},
            **({"output": bounded_excerpt(str(record["output"]))} if record.get("output") else {})}


def group_rejections(rows: list[JsonObject]) -> list[JsonObject]:
    """Group bounded rejection/refusal receipt rows sharing identical full non-target payload once under `targets`."""
    grouped: dict[str, tuple[JsonObject, list[object], object]] = {}
    for row in rows:
        # Key on pre-truncation payload so distinct outputs sharing head+tail never merge.
        key_body = {key: value for key, value in row.items() if key not in ("target", "claim")}
        body = {key: value for key, value in rejection_view(row).items() if key not in ("target", "claim")}
        grouped.setdefault(json.dumps(key_body, sort_keys=True), (body, [], row.get("claim")))[1].append(row.get("target"))
    return [
        {**body, **({"targets": targets} if len(targets) > 1 else {"target": targets[0], **({"claim": claim} if claim is not None else {})})}
        for body, targets, claim in grouped.values()
    ]


def comparison_view(run: JsonObject, *, detail: bool = False, show_output: bool = True) -> JsonObject:
    """One compact exit-code comparison, shared by receipts, evidence reads and review input; detail adds its item and
    its first failed arm's line. A measured comparison carries each side's observed work (CPU seconds)."""
    arms = run.get("arms", ())
    failed = next((arm for arm in arms if arm.get("outcome") != "passed"), None) if detail and show_output else None
    return {"comparison": run.get("comparison", "incomplete"), "valid": run.get("valid", False),
            "runIndex": run.get("runIndex"), "command": run.get("command"),
            **{key: run[key] for key in ("differs", "counts") if run.get(key)},
            **({"work": {side: {"cpuSeconds": round(cpu, 3)} if (cpu := (arm.get("work") or {}).get("cpuSeconds")) is not None else {}
                         for side, arm in (("original", arms[0]), ("candidate", arms[-1]))}} if run.get("counts") and arms else {}),
            **({"failedOnSameCode": True} if run.get("failedOnSameCode") else {}),
            "probeTree": run.get("probeTree"),
            "sensitive": run.get("sensitive", False),
            "arms": [{"source": "original" if index < (len(arms) + 1) // 2 else "current", "tree": arm.get("requestedTree", arm.get("sourceTree")),
                      "outcome": arm.get("outcome"), "exitCode": arm.get("exitCode"), "timedOut": arm.get("timedOut", False),
                      **({"resultRef": arm["resultRef"]} if arm.get("resultRef") else {}),
                      **({"outputTail": failure_line(arm)} if arm is failed else {})}
                     for index, arm in enumerate(arms)],
            **({"limitations": [run["bindingError"]]} if run.get("bindingError") else {})}


def proxy_divergence(run: JsonObject, identifier: str) -> str | None:
    """A non-blocking diagnostic: the bound count fell by at least a quarter on a workload clearing the 0.05 s CPU noise
    floor, while the case's relative CPU saving stayed under 40% of the count's, so the count is no faithful proxy for
    the work the caller pays for. Measured: such bindings delivered 18-24% CPU against 67-100% count savings."""
    counts, arms = (run.get("counts") or {}).get(identifier), run.get("arms") or ()
    cpu = [(arm.get("work") or {}).get("cpuSeconds") for arm in arms[:1] + arms[-1:]]
    if not counts or not counts[0] or len(cpu) < 2 or None in cpu or cpu[0] < .05:
        return None
    saved, paid = 1 - counts[1] / counts[0], 1 - cpu[1] / cpu[0]
    if saved < .25 or paid >= .4 * saved:
        return None
    return f"{identifier} {counts[0]:g} -> {counts[1]:g} ({-saved:+.0%}) while case CPU {cpu[0]:.3f}s -> {cpu[1]:.3f}s ({-paid:+.0%})"


def compact(value: object) -> object:
    """An evidence value with every comparison inside it replaced by its detailed view."""
    show_output = True
    def visit(item):
        nonlocal show_output
        if isinstance(item, dict):
            if isinstance(item.get("arms"), list):
                view = comparison_view(item, detail=True, show_output=show_output)
                if show_output and any("outputTail" in arm for arm in view["arms"]):
                    show_output = False
                return view
            return {key: visit(field) for key, field in item.items()}
        return [visit(field) for field in item] if isinstance(item, list) else item
    return visit(value)


def proof_signature(document: JsonObject | None) -> str:
    """Structural fingerprint of bound comparison outcomes, independent of evidence IDs or timestamps."""
    if not isinstance(document, dict):
        return ""
    runs = document.get("runs") or []
    rows = sorted([[e.get("id"), sorted((cmd, (r := runs[i]).get("valid"), r.get("differs"), r.get("counts"),
                                  [(a.get("key"), a.get("outcome"), a.get("resultRef")) for a in r.get("arms", ())])
                                 for cmd, i in ((e.get("comparison") or {}).get("caseRuns") or {}).items()
                                 if isinstance(i, int) and 0 <= i < len(runs))]
            for e in (document.get("behaviorMap") or []) if isinstance(e, dict)], key=lambda row: str(row[0] or ""))
    return json.dumps([document.get("candidateTree"), rows], sort_keys=True, separators=(",", ":"))


def settle_finding_proof(
    finding_states: list[JsonObject], items: list[JsonObject], runs: list[JsonObject],
    *, measured: tuple[str, ...] = (), retired: set[str] | None = None, candidate: str | None = None,
) -> dict[tuple[str, str], JsonObject]:
    """Compute mechanical `proof` settlements from TDD's authoritative obligations without mutating state: a finding
    whose obligation is named map items settles once none of them has open work on the candidate."""
    owed = [e for e in finding_states if e.get("material") is not False and e.get("status") == "pending" and e.get("proof")]
    if not owed:
        return {}
    fresh = lambda run: {**run, "fresh": False} if candidate is not None and run.get("candidateTree") != candidate else run
    observations = [{**case, "comparison": fresh(case["comparison"])} for case in current_cases(items, runs, retired or set())]
    work: dict[str, list[Issue]] = {}
    open_obligations(items, observations, measured=measured, work=work)
    by_id = {entry["id"]: entry for entry in items}
    updates: dict[tuple[str, str], JsonObject] = {}
    for orig in owed:
        entry = copy.deepcopy(orig)
        entry["proof"] = [name for name in entry["proof"] if name not in by_id or name in work]
        if not entry["proof"]:
            entry.pop("proof", None)
            entry["status"] = "pending" if entry.get("decision") or entry.get("bindings") else "resolved"
        if entry != orig:
            updates[(str(orig.get("intakeEvidenceId", "")), str(orig.get("findingId", "")))] = entry
    return updates


def recorded_map(
    tdd_document: JsonObject | None, preflight_document: JsonObject | None = None
) -> list[JsonObject] | None:
    """The current map: TDD evidence's, else the recorded preflight's, else none."""
    value = tdd_document.get("behaviorMap") if isinstance(tdd_document, dict) else None
    fallback = preflight_document if preflight_document is not None else tdd_document
    if value is None and isinstance(fallback, dict):
        inner = fallback.get("document")
        value = inner.get("behaviorMap") if isinstance(inner, dict) else None
    items = validate_items(value, allow_runtime=True) if value is not None else None
    for entry in items or []:
        proof = entry.get("comparison")
        if proof and "runIndex" in proof and tdd_document and isinstance(tdd_document.get("runs"), list):
            entry["comparison"] = {**tdd_document["runs"][proof["runIndex"]], **proof}
    return items
