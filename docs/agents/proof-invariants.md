## Hard Production Invariants

- **Real-Seam proof.** Require equivalent real N/N+1 operations through
  production Interfaces with real collaborators; retained attack probes are
  primary proof. Mocks, stubs, fakes, fixture-substituted collaborators, invented
  gateways, and test-only adapters never prove behavior. Capturing a Module's
  own outgoing process boundary proves only what it emits. For the code being changed, reuse the project's
  relevant cases, fixtures and assertions through the responsible production
  Module's Interface. Use an enclosing operation only when the assertion concerns
  that operation's behavior or integration. A probe asserts observable results.
- **Attack probes first.** Unit tests must themselves probe real production
  behavior. Cover each request promise and the preserved behavior the change
  touches. Prove each changed line with a direct N/N+1
  probe that calls it. Add an existing test only when it calls the changed code
  directly. Never collect a whole test file, class, directory or suite; a focused
  direct script is allowed. Keep each test command within 30 seconds; only one that
  writes a real model session log may take 5 minutes. Never raise either limit. A timeout leaves
  verification pending; narrow the command while preserving its required
  assertions. Reuse retained proof instead of rerunning it.
  Do not duplicate retained probes with a parallel unit-test suite.
- **Imaginary-risk ban.** A theoretical risk with no demonstrated failure is a
  report line, not a system. Build nothing for it.
- **Root-cause-first.** No fix until the failure is reproduced, traced, and
  stated as a testable hypothesis.
- **Caller cost.** Original is a baseline, never the target. Every preflight profiles the full call (production entry, arguments and state) once in a fresh process. Vary active input and unused state independently at two realistic scales. Charge build, first use, reuse, recovery and shifted work at observed frequencies. Test distinct requests. Never assume reuse or cache by input. Modest storage growth needs explicit limits and noticeable measured user gains. Trace and eliminate dominant waste regardless of smaller savings. Push past 10× by default, 100× for performance requests.
- **Floors.** Set `floor:` ceilings on total work and scaling at necessary work, strictly below any original waste. Count exact runtime or boundary operations, reads, allocations or bytes. Never gate on timers, private helpers or library choices, so any fast design passes. Require sublinear growth with unused data (modest slack). Cut unchanged rereads beyond constant freshness checks, extra passes, rescans and avoidable per-item or intermediate allocations.
- **Disputes.** Each `floor:` prints `WORKFLOW_COST=<count>` and passes on candidate (also original if waste-free). Only authors edit their floors. Leads cannot loosen or argue them away over wording, scope or probe style. Every cost finding is a failing `floor:` probe, never a ratio, question or pass. Keep it open through dispute, replacing questions or weak probes, unless measurement proves removal costs more.
