#!/usr/bin/env python3
"""PreToolUse: once verification passed on the current candidate and code review is next, block premature mutations/reruns until delegation while allowing the reviewer checkpoint and identified read-only tools."""
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from hooks.lib.hook_input import emit, read_hook_payload, working_directory  # noqa: E402
from hooks.lib._workflow_db import LedgerError, read_active  # noqa: E402
from hooks.lib.repo_identity import RepoIdentityError, try_resolve_repo_identity  # noqa: E402
from hooks.lib.state_store import active_candidate_tree, atomic_write_json, read_json, state_root  # noqa: E402

READ_ONLY_WORKFLOW = frozenset({"set-phase", "status", "summary", "evidence", "checkpoint", "history", "paths"})
READ_ONLY_TOOLS = frozenset({"read_file", "view_image", "list_mcp_resources", "list_mcp_resource_templates", "read_mcp_resource"})
WORKFLOW_TOOLS = frozenset({"mcp__workflow__run", "workflow.run"})
# Only the reviewer's documented checkpoint needs a shell transport. The read verbs use the workflow tool.
_CHECKPOINT = re.compile(r'python3 "[$]HOME/\.codex/skills/repo-production-workflow/scripts/workflow\.py" checkpoint --repo "[$]PWD" --phase code-review --channel-dir (?:"[$]\(mktemp -d\)"|/tmp/[\w.-]+)')
READ_ONLY_TOOLS |= {"mcp__fff__find_files", "mcp__fff__grep", "mcp__fff__multi_grep",
                    *("mcp__gitnexus__" + name for name in ("api_impact", "context", "detect_changes", "group_contracts", "group_list",
                      "group_query", "group_status", "impact", "list_repos", "query", "route_map", "shape_check", "tool_map"))}

payload = read_hook_payload()
tool, call = str(payload.get("tool_name")), payload.get("tool_input")
if tool in READ_ONLY_TOOLS:
    sys.exit()
if isinstance(call, dict):
    if tool in WORKFLOW_TOOLS and (call.get("args") or [None])[0] in READ_ONLY_WORKFLOW:
        sys.exit()
    if tool in {"Bash", "exec_command", "functions.exec_command"} and _CHECKPOINT.fullmatch(str(call.get("cmd") or call.get("command") or "")):
        sys.exit()
try:
    identity = try_resolve_repo_identity(working_directory(payload))
    state = read_active(identity) if identity else None
    if not state or state.get("nextAction") != "code-review" or state.get("verification") != "passed":
        sys.exit()
    delegated = {"workflowId": state["workflowId"], "candidate": active_candidate_tree(identity)}
    record = state_root() / "_handoff" / f"{identity.key}.json"
    if state.get("activeCandidateTree") != delegated["candidate"] or read_json(record) == delegated:
        sys.exit()  # an edited candidate is verified again first; a reviewer already tasked with this one is at work
    if tool.endswith(("spawn_agent", "followup_task")):
        atomic_write_json(record, delegated)
    if tool.startswith("collaboration"):
        sys.exit()
except (RepoIdentityError, LedgerError, OSError, ValueError):
    sys.exit()
emit("PreToolUse", permissionDecision="deny", permissionDecisionReason="Not run: verification passed on this candidate and code review is next. Delegate to "
     "the pass's reviewer now (spawn_agent with agent_type=reviewer, or followup_task to the reviewer you kept); it reads the recorded evidence itself.")
