"""Probe obligations, one readiness judgement and one compact comparison view shared by workflow consumers."""
from __future__ import annotations

from collections import Counter
import copy
import json
import re
from typing import Callable, Literal, NamedTuple


JsonObject = dict[str, object]
REQUIRED_FIELDS = frozenset({"id", "basis", "behavior", "seam", "expected"})
KINDS = frozenset({"conformance", "contract", "preservation"})
READING_FIELDS = frozenset({"interpretations", "interpretation", "authority"})
# Optional map fields; witness and reading updates re-judge retained proof. `cases` holds declared commands not yet captured.
JUDGEMENT_FIELDS = READING_FIELDS | {"kind", "basis", "boundaryInputs", "cases", "measured", "remaining"}
IDENTIFIER = re.compile(r"^[A-Z][A-Z0-9_-]{1,63}$")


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
    if (values := _strings(raw.get("interpretations"))) and len(values) >= 2:
        fields["interpretations"] = values
        if _text(raw.get("interpretation")) and _text(raw.get("authority")):
            fields.update(interpretation=raw["interpretation"].strip(), authority=raw["authority"].strip())
    return fields


def default_expected(entry: JsonObject) -> str | None:
    """Synthesized ceiling expectation when an item omits `expected`."""
    remaining = entry.get("remaining")
    return f"{text} (remaining <= {remaining})" if type(remaining) is int and remaining >= 0 and (text := _text(entry.get("behavior"))) else None


def _normalize_raw(raw: object) -> object:
    """Normalize cost ceilings and drop redundant measured=True on unceilinged preservation items."""
    if not isinstance(raw, dict):
        return raw
    if raw.get("kind") == "preservation" and raw.get("measured") is True and "remaining" not in raw:
        return {key: value for key, value in raw.items() if key != "measured"}
    if type(raw.get("remaining")) is not int or raw["remaining"] < 0:
        return raw
    synthesized = default_expected(raw)
    return {**raw, **({"measured": True} if "measured" not in raw else {}), **({"expected": synthesized} if synthesized and not _text(raw.get("expected")) else {})}


def map_errors(value: object, *, allow_runtime: bool) -> list[str]:
    if not isinstance(value, list):
        return ["behaviorMap must be an array"]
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
                kept = {key: prior[key] for key in fields if prior.get(key) not in (None, [])
                        and not ("interpretations" in entry and key in ("interpretation", "authority"))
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
    def increased(first: JsonObject, last: JsonObject, ratio: float, metrics=("processes", "cpuSeconds")) -> None:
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
CORRECT = "tdd --correct ID[,ID] 'CASE' 'NEW' replaces the case for each item named, tdd --retire 'CASE' drops it"


def has_saving(entry: JsonObject) -> bool:
    """Protected open-ended earned floor: only measured items without an approved `remaining` ceiling."""
    return entry.get("measured") is True and "remaining" not in entry and isinstance(entry.get("saving"), dict) and entry["saving"].get("best") is not None


def metric_gap(left: JsonObject, right: JsonObject) -> str | None:
    missing = left.get("metrics", {}).keys() ^ right.get("metrics", {}).keys()
    if missing or ("metrics" in left) != ("metrics" in right):
        return "WORKFLOW_METRICS on one tree only: " + (", ".join(sorted(missing)) or "the line itself")
    return None


def _one_sided_report(run: JsonObject, identifier: str) -> bool:
    """Only the diagnostic schema failed; the original workload measured this item on both trees."""
    arms = run.get("arms", ())
    return (not run.get("valid") and not run.get("bindingError") and not run.get("timedOut")
            and len(arms) == 2 and bool(run.get("differs"))
            and all(arm["outcome"] == "passed" and not arm.get("protocolError") and identifier in arm.get("metrics", {}) for arm in arms)
            and run.get("counts", {}).get(identifier) == [arm["metrics"][identifier] for arm in arms]
            and arms[0].get("resultRef") == arms[1].get("resultRef") and run["differs"] == metric_gap(*arms))


class Issue(NamedTuple):
    message: str
    action: Literal["lead", "declare", "measure", "stale", "ceiling", "metric"] = "lead"
    index: int | None = None
    command: str = ""
    archived: bool = False

    @property
    def runnable(self) -> bool:
        return self.action in {"declare", "stale", "measure"}

    def line(self, command: str = "") -> str:
        index = f" (runIndex {self.index})" if self.index is not None else ""
        return self.message + index + (": " + (command or self.command) if self.command else "")


def _case_issue(entry: JsonObject, *, measured: bool | None = None) -> Issue | None:
    """Judge the frozen case once, keeping the action separate from its display references."""
    is_measured = (entry.get("measured") is True) if measured is None else measured
    protected = has_saving(entry)
    if entry.get("kind") not in KINDS:
        return Issue(f"no kind: record tdd-map --input '{{\"items\":[{{\"id\":\"{entry['id']}\",\"kind\":\"contract\"}}]}}' declares conformance, contract or preservation")
    if readings_unsettled(entry):
        return Issue("readings unsettled: " + " | ".join(entry["interpretations"]) + " - record interpretation and authority through record tdd-map")
    run = entry.get("comparison", {})
    idx = run.get("runIndex")
    if run.get("fresh") is False:
        return Issue(run.get("freshnessReason", "comparison inputs changed") + RERUN, "stale", idx, run["command"], bool(run.get("measuring")))
    if "remaining" in entry and (run.get("valid") or _one_sided_report(run, entry["id"])):
        counts, name = run.get("counts", {}), entry["id"]
        if (own := counts.get(name)) is None:
            return Issue(f"{name} remaining work unmeasured: its case reports {', '.join(counts) or 'no counts'}, none keyed {name}; print "
                         f"WORKFLOW_METRICS={{\"{name}\": COUNT}}" + RERUN, "metric", idx)
        if own[1] > entry["remaining"]:
            return Issue(f"{name} remaining work is {own[1]} (original {own[0]}, approved maximum {entry['remaining']}); "
                         "reduce that work in the implementation", "ceiling", idx)
    if protected and original_outcome(run) == "passed":
        saving = entry["saving"]
        own = run.get("counts", {}).get(entry["id"])
        if not _comparable(saving, run, entry["id"]):
            obs_ref, exp_ref = run["arms"][0].get("resultRef"), saving.get("originalRef")
            parts = [*([] if own and own[0] == saving["original"] else [f"expected original {saving['original']} vs observed original {own[0] if own else 'none'}"]),
                     *([] if obs_ref == exp_ref else [f"resultRef expected {exp_ref or 'none'} vs observed {obs_ref or 'none'}"])]
            return Issue(f"the earned {entry['id']} saving on {saving['tree'][:12]} needs a comparable measurement ({', '.join(parts)}): {CORRECT}", index=idx)
        if (best := own[1]) > saving["best"]:
            return Issue(f"the earned {entry['id']} saving on {saving['tree'][:12]} regressed: {saving['best']} -> {best} (original {own[0]}); restore that removal in the code", index=idx)
    if run.get("differs"):
        refs = run.get("resultRefs", [])
        detail = f" (resultRef expected {refs[0]} vs observed {refs[1]})" if len(refs) == 2 else ""
        return Issue(f"results differ{detail} at " + run["differs"] + ("; print each count on both trees, a zero included" if run["differs"].startswith("WORKFLOW_METRICS")
                                                                      else "; change the code until the candidate's result there is the original's"), index=idx)
    if not producer_proved(entry):
        if run.get("valid") is False and run.get("arms") and run.get("obligation", obligation(entry))[1:4] == obligation(entry)[1:4]:
            outcomes = [arm["outcome"] for arm in run["arms"]]
            fix = ("restore the protected saving in production code" if protected else
                   "it fails on the original: fix the case; " + CORRECT
                   if (entry.get("kind") == "preservation" or is_measured) and outcomes[0] != "passed" else
                   "change the code so the case passes" if outcomes[0] == "passed" and outcomes[-1] == "failed" else
                   "narrow it to finish within 30 s; " + CORRECT if "incomplete" in outcomes else CORRECT)
            return Issue(f"comparison not valid ({', '.join(outcomes)}); {fix}", command=run["command"])
        return Issue("no current valid command comparison" + RERUN, "measure", idx, run.get("command", ""), bool(run.get("measuring")))
    original, current = original_outcome(run), run["arms"][-1]["outcome"]
    if current != "passed":
        return Issue(f"candidate command {current}; change the code so the case passes", command=run["command"])
    expected = "passed" if entry["kind"] == "preservation" else "failed"
    if original != expected and not (is_measured and original == "passed" and _own_count(entry["id"], run, entry.get("remaining"))):
        fix = "restore the protected saving in production code" if protected else CORRECT
        return Issue(f"{entry['kind']} needs original {expected}, candidate passed" + ("" if entry["kind"] == "preservation" or not is_measured else f", or both passed with the count {entry['id']} lower on the candidate") + f"; original {original}; {fix}", command=run["command"])
    return None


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
        issue = _case_issue({**proof, "kind": entry.get("kind"),
                             **({"remaining": entry["remaining"]} if "remaining" in entry else {})}, measured=is_measured)
        if issue:
            reasons.append(issue)
            if issue.runnable or issue.action in {"ceiling", "metric"}:
                continue
        own = run.get("counts", {}).get(entry["id"])
        if own and (is_measured or entry.get("kind") != "preservation") and not _own_count(entry["id"], run, entry.get("remaining")):
            reasons.append(Issue(f"its count must fall on the candidate: {entry['id']} {own[0]} -> {own[1]}; remove that work in the code", index=run.get("runIndex")))
    if is_measured and not any(issue.runnable or issue.action in {"ceiling", "metric"} for issue in reasons) and not any(
            _own_count(entry["id"], run, entry.get("remaining"))
            or len(run["arms"]) == 4 and original_outcome(run) == "failed" and run["valid"]
            for proof in candidates if (run := proof["comparison"]).get("valid")):
        refs = {proof["comparison"]["command"] for proof in candidates}
        shared = any(other["id"] != entry["id"] and other["id"] in measured
                     and (other.get("comparison") or {}).get("command") in refs for other in proofs)
        reasons.append(Issue(("shares its case with another measured cost and prints no falling count of its own" if shared
                              else "measure its own work on both trees") + f': WORKFLOW_METRICS={{"{entry["id"]}": COUNT, ...}}'))
    return list(dict.fromkeys([*declarations, *reasons]))


def binding(proof: JsonObject, run: JsonObject, references: JsonObject, recorded: list[object] | None = None) -> JsonObject:
    """An item's live comparison on `run`: its obligation and bound case runs, without archived `measuring` bytes."""
    return {**{k: v for k, v in run.items() if k != "measuring"}, "obligation": proof.get("obligation", recorded), "caseRuns": references}


def retired_keys(state: JsonObject) -> set[str]:
    """Frozen expectations an indexed author observation retired, and those the verdict being executed retires."""
    return {case["key"] for entry in state.get("findingStates", []) for case in entry.get("retires", []) if case["key"] is not None} | set(state.get("retiring", ()))


def evaluation_map(state: JsonObject, current: JsonObject | None, binding: bool = False) -> JsonObject:
    """Retained proof; storage keeps retired cases so withdrawal restores them, while `binding` readers skip them."""
    retired = retired_keys(state) if binding else ()
    return {key: dict(entry) for key, entry in (current or {}).get("evaluation", {}).items()
            if has_saving(entry) or not retired or case_key(entry["id"], current["runs"][entry["runIndex"]]) not in retired}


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


def open_obligations(items: list[JsonObject], evaluation: list[JsonObject] | None = None, current: list[JsonObject] | None = None,
                     keys: bool = False, measured: tuple[str, ...] = (), *, work: dict[str, list[Issue]] | None = None,
                     display: Callable[[str, str], str] | None = None) -> list[str]:
    """Project each adjudicated case into receipt lines and, for dispatch, the work still owed by item."""
    lines, rerun_items, rerun_cases = [], 0, 0
    proofs = [*(current if current is not None else items), *(evaluation or [])]
    for group, retained in ((items, False), (evaluation or [], True)):
        for entry in group:
            name = entry["id"]
            if retained:
                issue = _case_issue(entry)
                reasons = [issue] if issue else []
            else:
                reasons = _question(entry, proofs, measured)
            if not reasons:
                continue
            if work is not None:
                work[name] = list(dict.fromkeys([*work.get(name, ()), *reasons]))
            if all(issue.action == "stale" for issue in reasons):
                rerun_items += not retained
                rerun_cases += retained
                continue
            label = ("retained " if retained else "") + f"{entry.get('caseKey', name)} ({entry.get('kind') or 'kind?'})"
            details = []
            if keys and (declared := sum(issue.action == "declare" for issue in reasons)):
                details.append(f"unexecuted declarations: {declared}" + RERUN)
            details.extend(issue.line(display(name, issue.command) if display and issue.command else "") for issue in reasons
                           if not keys or issue.action != "declare")
            lines.append(label + ": " + "; ".join(details))
    if rerun_items or rerun_cases:
        lines.append(f"{rerun_items} items and {rerun_cases} cases need a rerun{RERUN}")
    return lines


def release(items: list[JsonObject], owner: JsonObject, run: JsonObject, runs: list[JsonObject], named: set[tuple[str, str]]) -> None:
    """A command proved under `owner` leaves every other item it does not satisfy; an item it proves keeps it, and a
    kept-behaviour item keeps one that passes on the original, and one `named` for it (item, command): each its own verdict."""
    source = run["command"]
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


def retain_evaluation(items: list[JsonObject], required: list[JsonObject], retained: JsonObject, runs: list[JsonObject], retired: set[str]) -> None:
    """Retain each first proved command and every later distinct one. A proved recapture of a command replaces its earlier captures
    under its item and under map items no longer bound to the command, except a retired one and except when it names support:
    candidate bytes of a pass-start test file never displace a frozen capture."""
    binders = {}  # per command, the map items bound to it
    for case in current_cases(items, runs):
        binders.setdefault(case["comparison"]["command"], set()).add(case["id"])
    present = {entry["id"] for entry in items}
    for entry in required:
        run = entry.get("comparison", {})
        if _case_question(entry) and not (entry.get("measured") and _one_sided_report(run, entry["id"])):
            continue
        command, key = run["command"], case_key(entry["id"], run)
        related = {name: case_key(old["id"], prior) for name, old in retained.items()
                   if (prior := runs[old["runIndex"]])["command"] == command and
                   (old["id"] == entry["id"] or old["id"] in present and old["id"] not in binders.get(command, ()))}
        earlier = [name for name, capture in related.items() if capture not in retired and not retained[name].get("measured")]
        if key in retired or key in related.values() or earlier and run.get("support"):
            continue
        for name in earlier:
            del retained[name]
        key = entry["id"] if entry["id"] not in retained else key
        retained[key] = {**copy.deepcopy({key: value for key, value in entry.items() if key != "comparison"}),
                         "runIndex": run["runIndex"]}


def retain_savings(
    retained: JsonObject, items: list[JsonObject], runs: list[JsonObject], candidate: str, result, evaluate_tree=None, accepted=(), replay_units=None,
) -> None:
    """Single mechanical settlement seam: ceilinged items enforce `<= remaining`; open-ended items protect earned best."""
    live_by_id = {entry["id"]: entry for entry in items}
    for entry in items:
        if isinstance(comp := entry.get("comparison"), dict):
            comp.pop("credited", None)
    for name, entry in list(retained.items()):
        if (live := live_by_id.get(entry["id"])) is not None:
            entry.update(remaining=live["remaining"]) if "remaining" in live else entry.pop("remaining", None)
        if not has_saving(entry):
            entry.pop("saving", None)
    cases, loaded = current_cases(items, runs), {}
    once = lambda key, load: loaded[key] if key in loaded else loaded.setdefault(key, load())
    passed_run = lambda run: bool(run and run.get("valid") and run["arms"][-1]["outcome"] == "passed" and not run.get("differs"))
    green = lambda case: producer_proved(case) and (r := case["comparison"])["candidateTree"] == candidate and r["arms"][-1]["outcome"] == "passed"
    def valid_measured_run(entry: JsonObject, run: JsonObject) -> bool:
        live = live_by_id.get(entry["id"], entry)
        return all((entry.get("measured") is True, live.get("measured") is True, entry.get("kind") in KINDS,
                    not readings_unsettled(entry), not run.get("differs"),
                    green({**entry, "comparison": run}), original_outcome(run) == "passed",
                    entry["id"] in run.get("counts", ())))
    def earn(entry: JsonObject, run: JsonObject, *, best: int | float | None = None, tree: str | None = None) -> None:
        original, cand = run["counts"][entry["id"]]
        entry["saving"] = dict(original=original, best=cand if best is None else best, tree=tree or candidate,
                               originalRef=run["arms"][0].get("resultRef"))
    def contains(wider, narrower) -> bool:
        if type(wider) is not type(narrower):
            return False
        if isinstance(narrower, dict):
            return all(key in wider and contains(wider[key], value) for key, value in narrower.items())
        if isinstance(narrower, list):
            # JSON members can be arrays or objects. Count repeated observations separately.
            return Counter(json.dumps(v, sort_keys=True) for v in narrower) <= Counter(json.dumps(v, sort_keys=True) for v in wider)
        return wider == narrower

    def capture(run):
        keys = tuple(arm.get("key") for arm in run["arms"])
        return run["captureKey"], keys if all(keys) else run["runIndex"]

    def covers(older_run: JsonObject, new_run: JsonObject, oid: str, old_ref) -> bool:
        if older_run["originalTree"] != new_run["originalTree"]:
            return False
        sizes = growth_spec(older_run.get("execution", {}))
        if sizes and sizes[:2] != (growth_spec(new_run.get("execution", {})) or ())[:2]:
            return False
        after_ref = new_run["arms"][0].get("resultRef")
        if old_ref is not None and old_ref != after_ref:
            if after_ref is None:
                return False
            newer, older = (once(("ref", ref), lambda ref=ref: result(ref)) for ref in (after_ref, old_ref))
            if older is None or not contains(newer, older):
                return False
        # A conditional dependency may be frozen from an earlier tree. These
        # executions say nothing about differing versions they never exercised.
        for source, other in ((older_run, new_run), (new_run, older_run)):
            pins = source.get("measuring", {})
            other_pins = other.get("measuring", {})
            if pins and pins != other_pins:
                unread = set(pins).difference(*(arm.get("reads", ()) for arm in source["arms"]))
                if any(pins[path] != other_pins.get(path) for path in unread):
                    return False
        # The original and candidate can load different meter dependencies.
        if (older_run["candidateTree"] == new_run["candidateTree"] and len(older_run["arms"]) == len(new_run["arms"])
                and all(a.get("key") and a["key"] == b.get("key") for a, b in zip(older_run["arms"], new_run["arms"]))):
            return True
        if replay_units is None:
            return False

        def observed(run, tree):
            if tree != run["candidateTree"]:
                if evaluate_tree is None:
                    return None
                run = once(("scope-tree", capture(run), tree), lambda: evaluate_tree(run, tree))
                if not passed_run(run):
                    return None
            keys = tuple(arm.get("key") for arm in run["arms"])
            if not all(keys):
                return None
            return once(("scope", keys), lambda: replay_units(run))

        for tree in dict.fromkeys((older_run["candidateTree"], new_run["candidateTree"])):
            before = observed(older_run, tree)
            if before is None:
                return False
            after = observed(new_run, tree)
            if after is None or before[0] != after[0] or len(before[1]) != len(after[1]):
                return False
            if not all(isinstance(a.get(oid), list) and a[oid] and contains(b.get(oid), a[oid])
                       for a, b in zip(before[1], after[1])):
                return False
        return True

    def rebind(oid, source, replacement, guard=None):
        proof = live_by_id.get(oid, {}).get("comparison") or {}
        refs = proof.get("caseRuns", {})
        old_cmd, new_cmd = source["command"], replacement["command"]
        if old_cmd not in refs:
            return
        live = capture(runs[refs[old_cmd]])
        same = live == capture(source)
        if old_cmd != new_cmd and new_cmd in refs and capture(runs[refs[new_cmd]]) == capture(replacement):
            if same or (guard is not None and (oid, live) in once("frozen-bindings", lambda: {
                    (e["id"], capture(runs[e["runIndex"]])) for e in retained.values()})):
                live_by_id[oid]["comparison"] = binding(proof, replacement, {cmd: idx for cmd, idx in refs.items() if cmd != old_cmd})
                return
        if guard is not None and same:
            live_by_id[oid]["comparison"] = binding(proof, guard, {**refs, old_cmd: guard["runIndex"]})

    def settle_entry(name: str, older: JsonObject, replacement: JsonObject, *, saving_best=None, saving_tree=None) -> None:
        oid, source = older["id"], runs[older["runIndex"]]
        dup = next((k for k, o in retained.items() if o is not older and o["id"] == oid and o["runIndex"] == replacement["runIndex"]), None)
        drop = (dup if name == oid else name) if dup is not None else None
        keep = (older if drop == dup else retained[dup]) if drop is not None else older
        if dup is not None and has_saving(other := retained[dup]):
            floor = other["saving"]
            if not _comparable(floor, replacement, oid):
                return
            if floor["best"] < (replacement["counts"][oid][1] if saving_best is None else saving_best):
                saving_best, saving_tree = floor["best"], floor["tree"]
        rebind(oid, source, replacement)
        if drop is not None:
            del retained[drop]
        keep["runIndex"] = replacement["runIndex"]
        if "remaining" not in keep and (saving_best is not None or _own_count(oid, replacement) == "saving"):
            earn(keep, replacement, best=saving_best, tree=saving_tree)
        else:
            keep.pop("saving", None)

    non_measured = [case for case in cases if not case.get("measured")]
    functional_ok = all(green(case) and not _case_question(case) for case in non_measured)
    by_item: dict[str, list[JsonObject]] = {}
    incomplete = []
    for entry, run in (*((c, c["comparison"]) for c in cases), *((e, runs[e["runIndex"]]) for e in retained.values())):
        if valid_measured_run(entry, run):
            by_item.setdefault(entry["id"], []).append(runs[run["runIndex"]])
        elif (functional_ok and "runIndex" in entry and entry.get("measured") and run["candidateTree"] == candidate
              and _one_sided_report(run, entry["id"])):
            incomplete.append((entry, run))
    for oid, group in by_item.items():
        indexed = {run["runIndex"]: run for run in group}
        by_item[oid] = [indexed[i] for i in sorted(indexed, reverse=True)]
    # A complete report can corroborate the old workload's own reading on these
    # trees. Keep that workload frozen. Only covers() can replace its capture.
    repaired = False
    for entry, old in incomplete:
        oid = entry["id"]
        replacement = next((r for r in by_item.get(oid, ()) if r["originalTree"] == old["originalTree"]
                            and len(r["arms"]) == 2 and r["counts"][oid] == old["counts"][oid]
                            and all(a.get("resultRef") == b.get("resultRef") and a["metrics"].keys() <= b["metrics"].keys()
                                    for a, b in zip(old["arms"], r["arms"]))), None)
        if replacement is None:
            continue
        guard = {**old, "runIndex": len(runs), "behaviorId": oid, "valid": True, "comparison": "preserved",
                 "exitCode": 0, "counts": {oid: old["counts"][oid]}}
        guard["reportCorrection"] = {"difference": guard.pop("differs"), "arms": [arm["key"] for arm in replacement["arms"]]}
        runs.append(guard)
        entry["runIndex"] = guard["runIndex"]
        rebind(oid, old, replacement, guard)
        repaired = True
    if repaired:
        cases = current_cases(items, runs)
    if functional_ok and all(green(case) for case in cases if case.get("measured")):
        for entry in retained.values():
            run, prior = runs[entry["runIndex"]], entry.get("saving")
            if "remaining" not in entry and valid_measured_run(entry, run) and _own_count(entry["id"], run) == "saving" and not (
                    has_saving(entry) and (not _comparable(prior, run, entry["id"]) or run["counts"][entry["id"]][1] >= prior["best"])):
                earn(entry, run)
    if functional_ok and evaluate_tree is not None and non_measured:
        passed_on_tree = {(r["command"], r["candidateTree"]) for r in runs if passed_run(r)}
        for older in retained.values():
            if not has_saving(older) or (earned := older["saving"])["tree"] == candidate:
                continue
            older_run, own = runs[older["runIndex"]], runs[older["runIndex"]].get("counts", {}).get(older["id"])
            if older_run["candidateTree"] == candidate and _comparable(earned, older_run, older["id"]) and own and own[1] <= earned["best"]:
                continue
            for case in non_measured:
                if ((crun := case["comparison"])["command"], earned["tree"]) not in passed_on_tree and (
                        checked := once(("beh", earned["tree"], crun["command"], crun.get("probeTree")), lambda crun=crun, tree=earned["tree"]: evaluate_tree(crun, tree))) is not None and not passed_run(checked):
                    older.pop("saving", None)
                    if valid_measured_run(older, older_run) and _own_count(older["id"], older_run) == "saving":
                        earn(older, older_run)
                    break
    for name, older in list(retained.items()):
        oid, older_run = older["id"], runs[older["runIndex"]]
        if older.get("measured") is not True or not (candidates := [r for r in by_item.get(oid, ()) if r["runIndex"] != older_run["runIndex"]]):
            continue
        if oid in accepted:
            if "remaining" in older and (fit := next((r for r in candidates if r["counts"][oid][1] <= older["remaining"]), None)):
                settle_entry(name, older, fit)
            else:
                settle_entry(name, older, candidates[0])
            continue
        if not functional_ok:
            continue
        if "remaining" in older:
            rem, older_own = older["remaining"], older_run.get("counts", {}).get(oid)
            if older_own is not None and (hit := next((r for r in candidates if r["counts"][oid][1] <= rem and _own_count(oid, r, rem)
                    and covers(older_run, r, oid, older_run["arms"][0].get("resultRef"))), None)):
                settle_entry(name, older, hit)
            continue
        if not has_saving(older):
            continue
        earned = older["saving"]
        for new_run in candidates:
            if new_run["command"] == older_run["command"] and _comparable(earned, new_run, oid):
                continue
            covered = covers(older_run, new_run, oid, earned.get("originalRef"))
            target = next((e for e in retained.values() if e["id"] == oid and e["runIndex"] == new_run["runIndex"]), None)
            if not covered and (new_run["runIndex"] != (live_by_id[oid].get("comparison") or {}).get("runIndex") or not target):
                continue
            if earned["tree"] == candidate:
                if covered:
                    settle_entry(name, older, new_run)
                break
            if evaluate_tree is not None and (checked := once(("meter", earned["tree"], new_run["runIndex"]), lambda new_run=new_run, tree=earned["tree"]: evaluate_tree(new_run, tree))) is not None:
                if passed_run(checked) and (prev_own := (checked.get("counts") or {}).get(oid)) is not None:
                    previous = prev_own[1]
                    rises = new_run["counts"][oid][1] > previous
                    old_count = older_run.get("counts", {}).get(oid)
                    missed_rise = (older_run["candidateTree"] == candidate and _comparable(earned, older_run, oid)
                                   and old_count[1] > earned["best"] and not rises)
                    if covered and not missed_rise:
                        settle_entry(name, older, new_run, **(dict(saving_best=previous, saving_tree=earned["tree"]) if rises else {}))
                    elif target and previous < min(new_run["counts"][oid][1], (target.get("saving") or {}).get("best", float("inf"))):
                        # A measured improvement on the earlier tree belongs to the new
                        # case. It doesn't buy retirement of a workload it can't witness.
                        earn(target, new_run, best=previous, tree=earned["tree"])
                break
    if not functional_ok:
        return
    for entry in items:
        oid, rem, proof = entry["id"], entry.get("remaining"), entry.get("comparison") or {}
        if entry.get("measured") is True and rem is not None and len(case_runs := proof.get("caseRuns") or {}) > 1 and (
                best_run := next((r for r in by_item.get(oid, ()) if r["command"] in case_runs and r["counts"][oid][1] <= rem), None)):
            kept = {cmd: ridx for cmd, ridx in case_runs.items() if cmd == best_run["command"] or (
                oid not in accepted and not covers(runs[ridx], best_run, oid, runs[ridx]["arms"][0].get("resultRef")))}
            if len(kept) < len(case_runs):
                entry["comparison"] = binding(proof, runs[kept[best_run["command"]]], kept)


def _comparable(saving: JsonObject, run: JsonObject, identifier: str) -> bool:
    """A measurement of the earned workload: its original count and stored original result."""
    counts = run.get("counts", {}).get(identifier)
    return bool(counts) and counts[0] == saving["original"] and run["arms"][0].get("resultRef") == saving.get("originalRef")


def item_keys(items: list[JsonObject], runs: list[JsonObject], named: set[str], valid: bool = False) -> dict[str, list[str]]:
    """Project the named items' bindings once, keeping only valid captures on settlement."""
    return {entry["id"]: sorted(case_key(entry["id"], runs[i]) for i in set(entry.get("comparison", {}).get("caseRuns", {}).values())
                                if not valid or runs[i].get("valid")) for entry in items if entry["id"] in named} if named else {}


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
    """One compact exit-code comparison, shared by receipts, evidence reads and review input; detail adds its item and its first failed arm's line."""
    arms = run.get("arms", ())
    failed = next((arm for arm in arms if arm.get("outcome") != "passed"), None) if detail and show_output else None
    return {"comparison": run.get("comparison", "incomplete"), "valid": run.get("valid", False),
            "runIndex": run.get("runIndex"), "command": run.get("command"),
            **({"behaviorId": run["behaviorId"]} if detail and run.get("behaviorId") else {}),
            **{key: run[key] for key in ("differs", "counts") if run.get(key)},
            **({"failedOnSameCode": True} if run.get("failedOnSameCode") else {}),
            "probeTree": run.get("probeTree"),
            "sensitive": run.get("sensitive", False),
            "arms": [{"source": "original" if index < (len(arms) + 1) // 2 else "current", "tree": arm.get("requestedTree", arm.get("sourceTree")),
                      "outcome": arm.get("outcome"), "exitCode": arm.get("exitCode"), "timedOut": arm.get("timedOut", False),
                      **({"resultRef": arm["resultRef"]} if arm.get("resultRef") else {}),
                      **({"outputTail": failure_line(arm)} if arm is failed else {})}
                     for index, arm in enumerate(arms)],
            **({"limitations": [run["bindingError"]]} if run.get("bindingError") else {})}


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
