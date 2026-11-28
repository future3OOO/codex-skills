"""Probe obligations, one readiness judgement and one compact comparison view shared by workflow consumers."""
from __future__ import annotations

import ast
import copy
import hashlib
import json
import re
from collections import Counter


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


def map_errors(value: object, *, allow_runtime: bool) -> list[str]:
    if not isinstance(value, list):
        return ["behaviorMap must be an array"]
    errors, seen = [], set()
    for raw in value:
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
    for raw in value:
        item = {**{key: _text(raw[key]) for key in REQUIRED_FIELDS}, **_recorded_fields(raw)}
        if allow_runtime and "comparison" in raw:
            item["comparison"] = copy.deepcopy(raw["comparison"])
        items.append(item)
    return items


def merge(previous: list[JsonObject], value: JsonObject, keep: list[str] | tuple[str, ...] = ()) -> tuple[list[JsonObject], list[JsonObject]]:
    """`value`'s `items` and `added` over `previous`, without its `removed` ids apart from those in `keep`: an item names
    only what changes (a given field replaces, null removes, an omitted field stays). Returns the updated items, then the map."""
    recorded = {entry["id"]: entry for entry in previous}
    removed = value.get("removed", [])
    if not isinstance(removed, list) or any(not isinstance(name, str) or name not in recorded for name in removed):
        raise ValueError("removed must contain existing probe ids")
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
                        and not ("interpretations" in entry and key in ("interpretation", "authority"))}
                # An item's executable case is its seam unless it names another.
                entry = {key: field for key, field in {"seam": (entry.get("cases") or [None])[0], **kept, **entry}.items() if field is not None}
            merged.append(entry)
    updates = validate_items(merged, allow_runtime=False)
    return updates, [entry for entry in {entry["id"]: entry for entry in [*previous, *updates]}.values() if entry["id"] not in removed or entry["id"] in keep]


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


def _case_question(entry: JsonObject, *, measured: bool | None = None) -> list[str]:
    """Why a case does not yet hold, each reason with its one fix; a reason that names the case ends with its command."""
    if entry.get("kind") not in KINDS:
        return [f"no kind: record tdd-map --input '{{\"items\":[{{\"id\":\"{entry['id']}\",\"kind\":\"contract\"}}]}}' declares conformance, contract or preservation"]
    if readings_unsettled(entry):
        return ["readings unsettled: " + " | ".join(entry["interpretations"]) + " - record interpretation and authority through record tdd-map"]
    run = entry.get("comparison", {})
    if "remaining" in entry and run.get("valid") and run.get("fresh", True):
        counts, credited, name = run.get("counts", {}), run.get("credited", {}), entry["id"]  # a held reading names its fix
        if (own := counts.get(name)) is None:
            return [f"{name} remaining work unmeasured: its case reports {', '.join(counts) or 'no counts'}, none keyed {name}; print "
                    f"WORKFLOW_METRICS={{\"{name}\": COUNT}}" + RERUN]
        held, count = credited.get("held"), max(own[1], credited.get("best", own[1]))
        if held or count > entry["remaining"]:
            return [f"{name} remaining work is {count} (original {own[0]}, approved maximum {entry['remaining']})" + (
                f": reduce it in production code, or run tdd --reject {name} 'MEASUREMENT' to ask its advisor to keep it"
                if own[1] > entry["remaining"] or not held else f"; candidate reading {own[1]} not credited: {held}")]
    if (saving := entry.get("saving")) and run.get("fresh", True) and original_outcome(run) == "passed":
        if not _comparable(saving, run, entry["id"]):
            return [f"the earned {entry['id']} saving on {saving['tree']} needs a comparable measurement: its own meter as it was, or one that covers its workload"]
        if (best := run["counts"][entry["id"]][1]) > saving["best"]:
            return [f"the earned {entry['id']} saving on {saving['tree']} regressed: {saving['best']} -> {best}; restore that removal in the code"]
    if run.get("differs"):
        return ["results differ at " + run["differs"] + ("; print each count on both trees, a zero included" if run["differs"].startswith("WORKFLOW_METRICS")
                                                          else "; change the code until the candidate's result there is the original's")]
    if not producer_proved(entry):
        if run.get("fresh") is False:
            return [run.get("freshnessReason", "comparison inputs changed") + RERUN]
        if run.get("valid") is False and run.get("arms") and run.get("obligation", obligation(entry))[1:4] == obligation(entry)[1:4]:
            outcomes = [arm["outcome"] for arm in run["arms"]]
            fix = ("it fails on the original: fix the case; " + CORRECT
                   if (entry.get("kind") == "preservation" or entry.get("measured")) and outcomes[0] != "passed" else
                   "change the code so the case passes" if outcomes[0] == "passed" and outcomes[-1] == "failed" else
                   "narrow it to finish within 30 s; " + CORRECT if "incomplete" in outcomes else CORRECT)
            return [f"comparison not valid ({', '.join(outcomes)}); {fix}: " + run["command"]]
        return ["no current valid command comparison" + RERUN]
    original, current = original_outcome(run), run["arms"][-1]["outcome"]
    if current != "passed":
        return [f"candidate command {current}; change the code so the case passes: " + run["command"]]
    expected = "passed" if entry["kind"] == "preservation" else "failed"
    # two passing runs prove a saving, or an approved allowance, by the item's own count
    if original != expected and not (measured is not False and original == "passed" and _own_count(entry["id"], run, entry.get("remaining"))):
        return [f"{entry['kind']} needs original {expected}, candidate passed" + ("" if entry["kind"] == "preservation" or measured is False else f", or both passed with the count {entry['id']} lower on the candidate") + f"; original {original}; {CORRECT}: " + run["command"]]
    return []


def credit(prior: JsonObject | None, identifier: str, counts: JsonObject, mapped: set[str], accept: bool = False) -> JsonObject:
    """An item's best credited reading: its original count, its best count and the other costs its case reported with it.
    The original run is the first best. A reading below the best is credited only when it sees at least the original
    work the best saw, every other cost its case reported is reported and did not rise, and, below a best that already
    gained on the original, the case reports such a cost; a rise never resets the best.
    `accept`: its advisor decided this reading, credited as it stands."""
    original, count = counts[identifier]
    after = {name: pair[1] for name, pair in counts.items() if name not in mapped}
    prior = prior or {"original": original, "best": original, "costs": {}}
    previous = {**{name: counts[name][0] for name in after}, **prior["costs"]}
    held = (f"measured {original} on the original tree (approved baseline saw {prior['original']}): measure the full original workload (>= {prior['original']}), or run tdd --reject {identifier} 'MEASUREMENT' to dispute the baseline"
            if original < prior["original"] else
            next((f"omits collateral cost {name} (baseline {value}): print {name} in WORKFLOW_METRICS, or run tdd --reject {identifier} 'MEASUREMENT'" if name not in after
                  else f"collateral cost {name} rose {value} -> {after[name]}: remove that rise in production code, or run tdd --reject {identifier} 'MEASUREMENT'"
                  for name, value in previous.items() if name not in mapped and after.get(name, value + 1) > value), None)
            or (f"reports no collateral cost besides map counts: report the operation's other costs in WORKFLOW_METRICS, or run tdd --reject {identifier} 'MEASUREMENT'" if not after and count < prior["best"] < prior["original"] else None))
    if not accept and (held or count >= prior["best"]):
        return {"original": prior["original"], "best": prior["best"], "held": held, "costs": previous}
    return {"original": original, "best": count, "costs": after}


def _own_count(identifier: str, run: JsonObject, remaining: int | None = None) -> str | None:
    """This item's count on both trees: "saving", lower on the candidate, alone earns; "allowed" under a `remaining` allowance."""
    if not (counts := run.get("counts", {}).get(identifier)):
        return None
    original, candidate = counts
    return "saving" if candidate < original else "allowed" if remaining is not None and original <= remaining else None


def _question(entry: JsonObject, proofs: list[JsonObject], keys: bool = False, measured: tuple[str, ...] = ()) -> list[str]:
    if readings_unsettled(entry):
        return _case_question(entry)
    if entry.get("cases"):
        return [f"unexecuted declarations: {len(entry['cases'])}" + RERUN] if keys else ["unexecuted declaration" + RERUN + ": " + command for command in entry["cases"]]
    candidates = [proof for proof in proofs if proof["id"] == entry["id"] and proof.get("comparison")
                  and obligation(proof)[1:] == obligation(entry)[1:]]
    if not candidates:
        return [f"no case is bound: tdd --case {entry['id']} 'COMMAND' declares one"]
    reasons, is_measured = [], entry["id"] in measured
    for proof in candidates:
        reasons.extend(_case_question({**proof, "kind": entry.get("kind"),
                                      **({"remaining": entry["remaining"]} if "remaining" in entry else {})}, measured=is_measured))
        own = proof["comparison"].get("counts", {}).get(entry["id"])  # a measured cost's own count is its claimed saving, whatever its kind
        if (own and (is_measured or entry.get("kind") != "preservation") and " remaining work " not in "; ".join(reasons)
                and not _own_count(entry["id"], proof["comparison"], entry.get("remaining"))):
            reasons.append(f"its count must fall on the candidate: {entry['id']} {own[0]} -> {own[1]}; remove that work in the code")
    if is_measured and " remaining work " not in "; ".join(reasons) and not any(
            _own_count(entry["id"], run, entry.get("remaining"))
            or len(run["arms"]) == 4 and original_outcome(run) == "failed" and run["valid"]
            for proof in candidates if (run := proof["comparison"]).get("valid")):
        refs = {proof["comparison"]["command"] for proof in candidates}
        shared = any(other["id"] != entry["id"] and other["id"] in measured
                     and (other.get("comparison") or {}).get("command") in refs for other in proofs)
        reasons.append(("shares its case with another measured cost and prints no falling count of its own" if shared
                        else "measure its own work on both trees") + f': WORKFLOW_METRICS={{"{entry["id"]}": COUNT, ...}}')
    return list(dict.fromkeys(reasons))


def binding(proof: JsonObject, run: JsonObject, references: JsonObject, recorded: list[object] | None = None) -> JsonObject:
    """An item's comparison on `run`: its obligation, the case runs it binds and the credit its readings earned."""
    return {**run, "obligation": proof.get("obligation", recorded), "caseRuns": references, **({"credited": proof["credited"]} if "credited" in proof else {})}


def retired_keys(state: JsonObject) -> set[str]:
    """Frozen expectations an indexed author observation retired, and those the verdict being executed retires."""
    return {case["key"] for entry in state.get("findingStates", []) for case in entry.get("retires", []) if case["key"] is not None} | set(state.get("retiring", ()))


def evaluation_map(state: JsonObject, current: JsonObject | None, binding: bool = False) -> JsonObject:
    """Retained proof; storage keeps retired cases so withdrawal restores them, while `binding` readers skip them."""
    retired = retired_keys(state) if binding else ()
    return {key: dict(entry) for key, entry in (current or {}).get("evaluation", {}).items()
            if entry.get("saving") or not retired or case_key(entry["id"], current["runs"][entry["runIndex"]]) not in retired}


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
                     keys: bool = False, measured: tuple[str, ...] = ()) -> list[str]:
    """One command is one case. Output and framework names never determine readiness. `keys`: a testing reply's lines, whose
    case rows carry the commands: a declaration is counted, not quoted."""
    retained = evaluation or []
    lines, rerun_items, rerun_cases = [], 0, 0
    proofs = [*(current or items), *retained]
    for group, retained_item in ((items, False), (retained, True)):
        for entry in group:
            reasons = _case_question(entry) if retained_item else _question(entry, proofs, keys, measured)
            if not reasons:
                continue
            if reasons == ["execution inputs changed or unrecorded" + RERUN]:
                rerun_items += not retained_item
                rerun_cases += retained_item
                continue
            label = ("retained " if retained_item else "") + f"{entry.get('caseKey', entry['id'])} ({entry.get('kind') or 'kind?'})"
            lines.append(label + ": " + "; ".join(reasons))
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
        if _case_question(entry):
            continue
        run = entry["comparison"]
        command, key = run["command"], case_key(entry["id"], run)
        related = {name: case_key(old["id"], prior) for name, old in retained.items()
                   if (prior := runs[old["runIndex"]])["command"] == command and
                   (old["id"] == entry["id"] or old["id"] in present and old["id"] not in binders.get(command, ()))}
        earlier = [name for name, capture in related.items() if capture not in retired and not retained[name].get("saving")]
        if key in retired or key in related.values() or earlier and run.get("support"):
            continue
        for name in earlier:
            del retained[name]
        key = entry["id"] if entry["id"] not in retained else key
        retained[key] = {**copy.deepcopy({key: value for key, value in entry.items() if key != "comparison"}),
                         "runIndex": run["runIndex"]}


def retain_savings(retained: JsonObject, items: list[JsonObject], runs: list[JsonObject], candidate: str, result, source) -> None:
    """Each retained measurement earns its own best on a functionally correct candidate. A newer saving of an item retires
    an archived older one it covers: the older's measuring logic unchanged over inputs extended to at least its original
    count (the meters' `source`, preserving the prior loop inputs), an original `result` holding the older's, and a best no higher than
    the older's yet no lower than the older's own reading of this candidate, or equal to its best where the older cannot
    read the candidate. Unknown coverage, a narrower, disjoint or rise-hiding one retires nothing, and an archive that
    rose holds its item open. A saving records its meter's logic when earned; each result and meter loads once."""
    if not any(e["id"] in runs[e["runIndex"]].get("counts", ()) for e in retained.values()):
        return
    cases, loaded = current_cases(items, runs), {}
    def once(key, load):
        return loaded[key] if key in loaded else loaded.setdefault(key, load())
    def logic(entry):  # its saving's meter logic, recorded once: one read per meter command and archived bytes
        saving, run = entry["saving"], runs[entry["runIndex"]]
        if "logic" not in saving:
            saving["logic"] = once((run["command"], json.dumps(run.get("measuring", {}), sort_keys=True)), lambda: meter_logic(source(run)))
        return saving["logic"]
    # Missing another optimization budget cannot erase savings on a functionally correct candidate.
    if all(producer_proved(case) and (run := case["comparison"])["candidateTree"] == candidate and run["arms"][-1]["outcome"] == "passed"
           and (case.get("measured") or not _case_question(case)) for case in cases):
        for entry in retained.values():
            run, prior = runs[entry["runIndex"]], entry.get("saving")
            if run["candidateTree"] == candidate and run["valid"] and _own_count(entry["id"], run):
                original, best = run["counts"][entry["id"]]
                if not (prior and (not _comparable(prior, run, entry["id"]) or best >= prior["best"])):
                    entry["saving"] = dict(original=original, best=best, tree=candidate, originalRef=run["arms"][0].get("resultRef"))
                    logic(entry)
    bound = {case_key(case["id"], case["comparison"]) for case in cases}
    savings = [(name, entry) for name, entry in retained.items() if entry.get("saving")]
    def holds(newer, older):  # its original results hold the older's: a dict, results by input, its entries; an unknown one holds nothing
        if None in (refs := (newer["originalRef"], older["originalRef"])) or refs[0] == refs[1]:
            return None not in refs
        wider, narrower = (once(ref, lambda ref=ref: result(ref)) for ref in refs)
        return narrower.items() <= wider.items() if isinstance(wider, dict) and isinstance(narrower, dict) else wider is not None and wider == narrower
    loops = lambda logic: Counter((key.partition(":")[0], value) for key, value in logic.items() if key != "code")
    def covers(wider, narrower):  # the same code, each literal loop's inputs including the other's, each as often, in any order
        return bool(wider and narrower) and wider["code"] == narrower["code"] and not loops(narrower) - loops(wider)
    for position, (name, older) in enumerate(savings):
        latest, earned = runs[older["runIndex"]], older["saving"]
        now = latest.get("counts", {}).get(older["id"], (0, None))[1] if latest["candidateTree"] == candidate and latest["valid"] else None
        if case_key(older["id"], latest) not in bound and any(
                newer["id"] == older["id"] and newer["saving"]["original"] >= earned["original"]
                and (newer["saving"]["best"] == earned["best"] if now is None else now <= newer["saving"]["best"] <= earned["best"])
                and (runs[newer["runIndex"]]["arms"] == latest["arms"]
                     or covers(logic(newer), logic(older))) and holds(newer["saving"], earned) for _, newer in savings[position + 1:]):
            del retained[name]


def meter_logic(source: bytes | None) -> JsonObject | None:
    """Measuring code with its literal loop inputs indexed separately, so extending a loop can preserve the old inputs;
    a changed predicate, subscript, query or other measured expression remains a change to the code."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, TypeError):  # no source, or none Python reads: unknown
        return None
    inputs = {}
    for index, node in enumerate(node for node in ast.walk(tree) if isinstance(node, ast.For)):
        if isinstance(node.iter, (ast.Tuple, ast.List)) and all(isinstance(item, ast.Constant) for item in node.iter.elts):
            inputs.update((f"{index}:{pos}", ast.dump(item)) for pos, item in enumerate(node.iter.elts))
            node.iter.elts.clear()
    return {**inputs, "code": hashlib.sha256(ast.dump(tree).encode()).hexdigest()}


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


def failure_line(arm: JsonObject) -> str:
    """A language-neutral bounded excerpt of a failed arm (first 2 and last 2 lines), with full output path when saved."""
    lines = [line.strip() for line in str(arm.get("output") or arm.get("bindingError") or arm.get("outcome", "")).splitlines() if line.strip()]
    excerpt = " | ".join(lines if len(lines) <= 4 else [*lines[:2], "…", *lines[-2:]])
    encoded = excerpt.encode("utf-8", "replace")
    text = ((encoded[:196] + b" ... " + encoded[-199:]) if len(encoded) > 400 else encoded).decode("utf-8", "ignore")
    return f"{text} (full output: {arm['outputFile']})" if arm.get("outputFile") else text


def rejection_view(record: JsonObject) -> JsonObject:
    """The ledger retains the full command output."""
    return {**{key: value for key, value in record.items() if key != "output"},
            **({"output": " ".join(record["output"].split()).encode("utf-8", "replace")[:300].decode("utf-8", "ignore")} if record.get("output") else {})}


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
