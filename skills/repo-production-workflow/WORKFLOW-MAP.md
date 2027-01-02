# Production workflow map

The executable workflow owns phase order, readiness, formats and continuation.
Use the current runtime output; this document does not restate its protocol.
The [workflow skill](SKILL.md) owns the lead's calls and delivery;
[the full pass](FULL-PASS.md) owns the lead's proof, method and review obligations.

## State Interface

Follow each reply's `next` ([the lead's four calls](SKILL.md#the-leads-four-calls)). `status` reports
current state; `evidence` exposes a judgment's runs on both versions.

State records continuity and proof. It never authorizes Git or proves semantic
completeness. The request and original operations govern preserved behavior.

## Hook roles

The only hook is the read-only `SessionStart(compact)` re-arm, which prints the
pass's summary. Nothing observes edits: every read of the pass judges what it holds
against the live code and `.workflow-probes/` folder, so an edit of either reopens
what was judged on another.

## Delivery is separate

Follow the workflow skill and global rules for Git delivery. Workflow completion
changes state; it does not commit, push, merge or authorize those operations.
