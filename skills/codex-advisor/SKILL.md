---
name: codex-advisor
description: Consult the Codex advisor at the workflow preflight and final-review checkpoints through the sole local wrapper; a governed pass's next step runs each consult.
---

# Codex advisor

## Checkpoints

### `preflight-advice`

Investigate the request and original source before the lead edits. The pass's next step
submits `.workflow-probes/contract.md`. The advisor designs against
[Production Preflight's contract and architecture rules](../production-preflight/SKILL.md#the-contract),
checking preservation against executed original results and challenging change expectations and costs.

The advisor has full access and writes the probes. It derives required work and outcomes
using the proposed owners and reuse paths as inputs, writes each probe and its manifest line
into the folder, sharing the real behavior command's observations and native counts, and
replies with its design and settled readings. The workflow judges the folder on the
original and approves a manifest of probes in order there, whatever the reply says: one that
is out of order goes back once in the same call, and the next call resumes
the same session with what was wrong. `dispute` resumes that session with the lead's text and
the folder's diff since approval; unchanged probes keep the ruling, and approval moves to
the probes the advisor leaves. A resumed
consult carries only sections changed since its session last received them, ignoring tree
and evidence ids.

Preflight records the governing-design declaration: the durable design artifact of a
planned stack, read from the `designPath` that `paths --workflow-id` names; a single-PR
pass has none and records absence. A design deepened after that consult is carried
and bound by the next `dispute`, whether or not its probes change.
Final review reuses that declaration in each look's own advisor session, which later
consults of that look resume. Declare absence rather than
manufacture a trivial design document. The declaration travels verbatim.
An architecture choice is settled by evidence, not by the consult.

A design artifact carries: the chosen architecture and rationale; every
architecture family exploration or planning produced, with the technical
rejection reason for each rejected family; the verified exploration findings
that constrain the design and how each was measured; and every unverified
falsifiable prediction explicitly marked unresolved. The design is a falsifiable
hypothesis, not an immutable authority: deepen it append-only in the same
unpushed workflow and carry the current file to each consult — a changed
declaration records as new workflow evidence while the ledger keeps every prior
version. The wrapper sends the declaration and the complete design body as
framed evidence, and the advisor never owns dispositions.

`AGENTS.md` governs architecture-family decisions (imaginary-risk ban and
premise/occurrence checks). Any selection or rejection resting on an unmeasured
falsifiable prediction stays explicitly unresolved until the smallest real-Seam
measurement settles it; the advisor settles the contract in the single preflight consult.

### `final-review`

Request approval after implementation and the quality gate, in two looks, each a fresh session. This
independent checkpoint verifies the candidate by running code rather than trusting the lead's
verdict. The wrapper sends the recorded original request once, the context
projection, the current governing-design declaration (a deepened design records as new
evidence), the contract, each probe's result (in full only when it does not pass), the finding ledger, and one
diff of code and folder, each deleted file as its header and line count.
The consult runs in the lead checkout with full execution access and its installed estate.
The wrapper supplies and cleans an original snapshot at passStartOid and a scratch directory
for the repair diff. This is trusted access.

The final advisor writes its probes into the folder and ends its reply with `WORKFLOW_VERDICT=<JSON>`
carrying its verdict, findings and optional repair path: the launcher judges the folder, applies an
accepted repair to the lead's checkout and returns the result. Every failing recorded probe comes
with its repair; a decision question is only for a blocker that no recorded probe shows and that
needs the user or cannot be repaired safely. An unusable
reply is returned once in the same session, and a second rejection fails closed with the error carried
to the resumed visit. `context-mismatch` is reserved for candidate/projection identity mismatch and
advances nothing.

## Failure and disposition

If transport is genuinely unavailable, record the preflight result as
`unavailable` with the measured reason; it cannot approve recording. There is no unavailable exception for the final
review. No nonce, skip file, stamp, attestation, or audited exception authorizes
completion.

A finding closes when its probe passes; reuse shared real-caller observations before writing new probes, and keep unresolved actionable findings open with a targeted behavior probe or verified repair.
