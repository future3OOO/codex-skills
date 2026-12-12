# Bundled Quality Gate Policy

The bundled gate is generic, non-mutating, and risk-calibrated across
JavaScript, TypeScript, Python, shell, and common source files. It is
changed-scope evidence, not a substitute for repository lint, typecheck,
tests, build, or domain-specific gates.

- The gate evaluates one immutable base-to-candidate snapshot (schema v2) and
  reads only the changed paths' captured tree objects; the result carries
  `evaluation` (base/candidate identity plus growth), `checks`, `hardRules` and
  `findings`.
- Hard failures include merge-conflict markers, temporary artifacts,
  fake-green suppressions, empty or broad catch/pass patterns, unsafe type
  shortcuts, and TODO/FIXME/HACK in changed source.
- Growth is warning-only: `QG54-GROWTH-CUMULATIVE` reports cumulative
  production, test, test-support, generated, and human-authored size
  (delivery-governance; files no lexer reads are estimated and listed) and Git's
  line counts, warning when human-authored tokens exceed the review budget.
  There are no per-file size blockers, same-directory shrink credits, or
  additive-ratio failures.
- Incomplete required scope never reads clean: missing base refs, capture
  failures, binary (unmeasured) counts and unattributed hunks propagate
  `incomplete` to affected checks and hard rules.
- An immediate check's `sample` lists every location it found.
- Text mode prints a bounded summary (errors first, then up to three items per
  list, items clipped at 160 characters, 4,000 bytes), then the whole JSON on
  one line: redirect a direct run to a file; the workflow's next step keeps it out of chat.
- Checks are path-aware through one stored classification per entry (role,
  parser language, human-authored/source status, exclusion reason, binary and
  temp-artifact flags). Production source remains strict; tests still fail
  suppression, broad catch/pass, TODO/FIXME/HACK, and `|| true` patterns.
- The evaluated hard rules are `cleanup` and `noMergeConflictMarkers`.
  Duplication and owner competition are review judgments (`code-quality`), not
  gate rules.
- Legacy debt outside the changed surface does not block. Touched debt is fixed
  or recorded as a concrete blocker.
