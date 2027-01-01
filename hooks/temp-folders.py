#!/usr/bin/env python3
"""PreToolUse: refuse a command or new script that makes a temporary folder and never removes it; deletes nothing."""
import sys

raw = sys.stdin.read()
if "mktemp" not in raw and "mkdtemp" not in raw:
    sys.exit()  # nearly every call ends here, before the slower imports
import json  # noqa: E402
import re  # noqa: E402

MAKES = re.compile(r"\bmkdtemp(?:Sync)?\s*\(|(?:^|[(`;&|])\s*mktemp\s+(?:-\w+\s+)*(?:-\w*d\b|--directory\b)(?!['\"])", re.M)
REMOVES = re.compile(r"\brmtree\b|\btrap\s+\S|\baddCleanup\b|\brmSync\b|\bfs\.rm\b|\brm\s+-\w*[rR]|\brmdir(?:Sync)?\b|\s-delete\b")
REASON = """This makes a temporary folder and never removes it. Remove it in the same command or script, on failure too:
shell: d=$(mktemp -d); trap 'find "$d" -delete' EXIT   (rm -rf is refused here)
Python: signal.signal(signal.SIGTERM, lambda *_: sys.exit(143)), or a timeout leaves it; then with tempfile.TemporaryDirectory() as d:
A folder a later command needs is not temporary: mkdir it in your task's own folder and delete it when the task ends."""


def texts(tool: object, command: str) -> list[str]:
    """The command, or each file a patch adds: an edited file may already clean up outside the patch."""
    if tool != "apply_patch":
        return [command]
    files = re.split(r"^\*\*\* (?=(?:Add|Update|Delete) File: )", command, flags=re.M)
    return [f for f in files if f.startswith("Add File: ") and not f.split("\n", 1)[0].endswith(".md")]


payload = json.loads(raw)
command = (payload.get("tool_input") or {}).get("command")
if isinstance(command, str) and any(
        MAKES.search(re.sub(r"^\+", "", t, flags=re.M)) and not REMOVES.search(t) for t in texts(payload.get("tool_name"), command)):
    print(json.dumps({"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": REASON}}))
