# Production workflow map

The executable workflow owns phase order, readiness, formats and continuation.
Use the current runtime output; this document does not restate its protocol.
The [workflow skill](SKILL.md) owns the lead's method and review obligations.

## State Interface

Use the runtime's emitted [continuation](SKILL.md#continuation). Status reports current state;
checkpoint supplies the role's source-bound package and commands; evidence exposes
retained execution details. Follow the returned continuation.

State records continuity and proof. It never authorizes Git or proves semantic
completeness. The request and original operations govern preserved behavior.

## Hook roles

The only hook is the read-only `SessionStart(compact)` re-arm, which prints the
pass's summary. Nothing observes edits: every read of the pass judges its evidence
against the live candidate tree, so an edit that changes a reviewable path reopens
the steps whose tree it changed.

## Delivery is separate

Follow the workflow skill and global rules for Git delivery. Workflow completion
changes state; it does not commit, push, merge or authorize those operations.
