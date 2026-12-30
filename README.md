# codex-skills

Codex Git project — the source tree for the Codex estate (`~/.codex/`).

Terminology, matching the sibling projects:

- `codex-skills` / `claude-skills` / `devin-skills` are Git projects.
- The **Codex estate** is the installed copy Codex loads: `~/.codex/`.
- The Claude estate is `~/.claude/`; the Devin estate is `~/.config/devin/`.

The project is the source of truth; the estate is an install artifact.

## Layout

- `docs/agents/global-rules.md` and `docs/agents/proof-invariants.md` —
  assembled into `~/.codex/AGENTS.md`. The proof fragment is also used by the
  advisor.
- `decisions.md` — tracked project decisions; not installed globally.
- `skills/` — custom skills, one directory per skill. Codex-only extras that
  do not exist upstream: `codex-advisor` (the codex-side advisor name),
  `frontend-design`, `setup-pre-commit`, `.system/` is excluded.
- `hooks/` — the workflow state lib and the read-only compaction re-arm hook.
- `hooks.json` — managed hook entries; install merges them into the live
  `~/.codex/hooks.json` without dropping entries it does not own (the
  GitNexus hook stays live-managed).
- `scripts/` — `estate_xform.py` + `sync-from-upstream.sh` /
  `sync-to-upstream.sh`.
- `docs/ideas/` — design proposals.
- Tests exist in the repo for CI; `install.sh` excludes them from the estate.

## Developing this estate

Work in an isolated Git worktree. Seed N and N+1 from one global estate snapshot,
preserving extra skills and dependencies. Keep N fixed; give each estate separate
sessions, caches and workflow state. Use Bubblewrap (`bwrap`) to bind each copy at
`~/.codex`, keep the global estate read-only, and retain normal tool access;
`CODEX_HOME` alone misses home-relative entrypoints.

Proof comparisons require bubblewrap (`bwrap`) 0.11 or later for overlays.
Each child sees the recorded source at the repository's
original path, including imports through editable installations. On Ubuntu hosts
with AppArmor's unprivileged user-namespace restriction, the binary's own path
needs a profile allowing user namespaces.
An error such as `bwrap: setting up uid map: Permission denied` means that host
prerequisite is missing; the comparison is incomplete, not a failing probe.

Use a task-local refresh script to install worktree changes into N+1, preserving
unrelated files and merging managed hooks. Exclude tests and `decisions.md`.
Refresh during development; restart cached consumers within the private bindings
and verify loaded skills, hooks, CLI and native state. Apply
[Production Code's comparison rules](skills/production-code/SKILL.md#lowest-cost-implementation-decision).
Private testing does not authorize shared installation.

## Test history

The port has independent Git history. Fetch the captured Claude corpus when
reproducing historical calibration:

```bash
git fetch --no-tags https://github.com/future3OOO/claude-skills.git 08074c7e727d26ce62b0a3f80899de76e34818ef:refs/calibration/claude-skills
```

This adds the historical objects without changing the checked-out source.

## Install (project → estate)

For a full project installation:

```bash
./install.sh
```

Backs up touched paths to `~/.codex-backups/<ts>/`, rsyncs `agents/` (the
code reviewer role), `hooks/` and `skills/` (excluding tests), copies the
global rules, merges `hooks.json` entries,
and appends `[mcp_servers.gitnexus]` and `[mcp_servers.workflow]` (the
workflow's blocking tool) to `config.toml` when absent. Codex
requires hook trust: approve the hooks once via `/hooks` in an interactive
session, or run automation with `--dangerously-bypass-hook-trust`.

The quality gate's size counter needs lizard 1.26.1 with Pygments installed:
`python3 -m pip install --user --break-system-packages --no-deps lizard==1.26.1 pygments==2.17.2`.
Without either, the gate estimates every file's size and lists them as estimated.

### Scoped updates

For authorized shared-estate installation, merge first and use clean, updated `main`. Select only
the reviewed files mapped into the estate; exclude tests and `decisions.md`.
Inspect destination differences first; back up and merge unrelated local edits
and managed config entries instead of overwriting them. For direct file copies,
run from the checkout root (replace the example file list):

```bash
paths=(hooks/lib/workflow_state.py skills/repo-production-workflow/SKILL.md)
estate="${CODEX_HOME:-$HOME/.codex}"
backup="$HOME/.codex-backups/$(date +%Y%m%d-%H%M%S)"
rsync -acR --backup --backup-dir="$backup" -- "${paths[@]}" "$estate/" &&
  for path in "${paths[@]}"; do cmp -- "$path" "$estate/$path" || exit 1; done
```

The global rules install under a different name, so never list them in `paths`:

```bash
mkdir -p "$backup" &&
  { [[ ! -e "$estate/AGENTS.md" && ! -L "$estate/AGENTS.md" ]] || cp -- "$estate/AGENTS.md" "$backup/AGENTS.md"; } &&
  cat docs/agents/global-rules.md docs/agents/proof-invariants.md > "$estate/AGENTS.md" &&
  cmp -- <(cat docs/agents/global-rules.md docs/agents/proof-invariants.md) "$estate/AGENTS.md"
```

Back up and remove only explicitly owned obsolete files. Record the source SHA,
selected paths and backup location; run the relevant existing probe against the
installed entrypoint. Leave other estate paths unchanged.

Update `hooks/` and `skills/` together. A change of the ledger format refuses a
ledger an earlier estate wrote: no pass crosses such an install.
`install.sh` retires the per-tool hooks earlier estates registered.

### Advisor estate

The advisor wrapper automatically launches a persistent home at
`$CODEX_HOME/advisor/codex` or `$CODEX_HOME/advisor/claude` with full filesystem
access. Its rules, `advisor-role.md` first, then the selected rule files, replace
Codex's built-in prompt as `instructions.md` or form Claude's `CLAUDE.md`. Native authentication
and session storage remain available; there is no terminal or history transfer.

Edit `$CODEX_HOME/docs/agents/advisor-launch.json` to select rule files, installed
skill names and configured MCP server names. Rule paths are relative to that
JSON file, or absolute. Changes take effect on the next consultation; installation
preserves the JSON. The defaults select `proof-invariants.md` and the
`code-quality` rubric as rules, `codebase-design` and `gitnexus`. Other automatic skill sources and estate workflow hooks are
excluded. Repository instructions and unrelated user hooks remain active.

Claude uses its native settings, credentials and session paths separately,
honoring `CLAUDE_CONFIG_DIR`. Installation writes only into the Codex estate.

### Fast path models

The selector, Writer and Reviewer do not follow the lead's model. Variables in the
environment Codex is started in set them: `CODEX_FAST_MODEL` for all three
(`gpt-6.3-astra`), `CODEX_FAST_SELECTOR_MODEL` and `CODEX_FAST_REVIEW_MODEL` for one of
them, `CODEX_FAST_SELECTOR_EFFORT` (`high`), `CODEX_FAST_WRITER_EFFORT` (`high`) and
`CODEX_FAST_REVIEW_EFFORT` (`xhigh`).

`PROFILE:MODEL`, for example `codexc:claude-opus-5-6`, runs a role on the provider of
`$CODEX_HOME/PROFILE.config.toml`. Nothing else is taken from the profile.

When a task touches a page (`.html`, `.css`, `.scss`, `.less`, `.tsx`, `.jsx`, `.vue`, `.svelte`), the Writer's model also
writes, at low effort, a program that opens it, and the Reviewer sees what looks different at three widths. This needs
`google-chrome` or `chromium` on the path. Without one, pages are not looked at.

### External tool updates

`./install.sh` does not upgrade GitNexus, Repo Context Forge or SoulForge, and
preserves existing MCP configuration. Update each tool at its own source:

| Tool | Source checkout | Runtime |
| --- | --- | --- |
| GitNexus | `~/projects/GitNexus-dev` | `~/.local/share/gitnexus/current` |
| Repo Context Forge | `~/projects/repo-context-forge` | `~/.local/share/repo-context-forge/current` |
| SoulForge | `~/soulforge` | resolved `~/.local/bin/soulforge` |

Fetch `origin/main`, require a clean local `main`, then fast-forward with
`git merge --ff-only origin/main`. Build/install that exact SHA using the tool's
existing procedure; preserve local changes instead of resetting them. Verify the
installed executable/build matches the fetched SHA, not merely its version label.
Keep GitNexus CLI and Codex/Claude MCP on the same `current` build, and RCF's
plugin/workflow adapters on its `current` producer. Reconnect affected MCP clients
at a safe boundary and verify a real tool call. Preserve active work; an old
connection awaiting reload remains pending, not an updated runtime.

## Syncing with upstream (claude-skills)

Upstream remote: `https://github.com/future3OOO/claude-skills` (`claude`).
The remote is named `claude`, not `upstream`, on purpose: Repo Context Forge's
base detection tries `upstream/main` first, and this repo shares no history
with claude-skills, so an `upstream` remote would resolve a ref that yields
no merge base.
Last synced upstream commit is recorded in `.upstream-sync`.

```bash
./scripts/sync-from-upstream.sh   # upstream -> staged transform
./scripts/sync-to-upstream.sh <paths...>   # selected files -> upstream PR branch
```

`sync-from-upstream.sh` fetches `claude/main`, diffs it against
`.upstream-sync`, runs each changed file through `scripts/estate_xform.py
to-codex`, stages the results, and reports **diverged files** for manual
merge. Any residual `claude`/`devin` hits the transform could not handle are
printed to stderr.

Diverged files (manual merge — sync will not overwrite):

- `docs/agents/global-rules.md` — codex rules file (own conventions: `$skill` invocation,
  `spawn_agent`/`agent_type` subagent policy, RCF path)
- `config.toml` / `hooks.json` — TOML config and live-managed hook entries
- `README.md`, `install.sh`, `decisions.md`, `mcp_config.json`
- `hooks/lib/hook_input.py` — codex payload dialect (`cwd`, `working_directory`)
- `skills/codex-advisor/` — codex's own advisor skill (upstream's
  `codex-advisor` is the same role under the other harness's name)
- `skills/code-review/SKILL.md` — codex delegate frontmatter

## Session relocation

`~/.codex/skills/repo-production-workflow/scripts/codex-relocate <worktree>`
moves the running session's root into a task worktree. Run it as the turn's
last action; the mechanism depends on session type:

- Remote-hosted sessions (served by a Codex app-server) are repointed via
  `turn/start` on the session's socket. The continuation turn still runs on
  the old root; the turn after lands in the worktree — a one-turn lag.
- Self-hosted sessions arm the launching shell's resume loop and kill the
  TUI, resuming the same thread at the worktree in the same pane. Requires
  the `codex`/`codexs` wrapper from `codex-reloc-loop.bashrc` (same scripts
  directory); without it the script prints the manual `resume -C` command.

## Hook event map (Codex)

Codex fires the full Claude event set with the same payload contract
(`tool_name`, `tool_input`, `cwd`, `session_id`, `hook_event_name`,
`tool_use_id`, `source`) and the same output envelope
(`hookSpecificOutput.additionalContext`). Differences that matter:

- `SessionStart` matchers filter `source` directly: `startup|resume|compact|clear`.
- No workflow hook observes edits: readiness is decided when the workflow reads
  its state. A shell call is handed back to the model after at most 30 s; an MCP
  tool call returns when the tool does, so workflow commands run through the
  `workflow` server's one tool
  (`skills/repo-production-workflow/scripts/workflow_tool.py`), which
  `install.sh` registers as a direct tool.
- Hooks require trust approval (`/hooks`, or `--dangerously-bypass-hook-trust`
  for automation).

## Upstream Context

Several skills are derived from or influenced by Matt Pocock's public skills
repo: https://github.com/future3OOO/skills
