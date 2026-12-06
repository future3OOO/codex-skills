from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from hooks.lib.repo_identity import RepoIdentityError, resolve_repo_identity

from .runner import check, format_text


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description="Run the global production code quality gate.")
    sub = parser.add_subparsers(dest="command", required=True)
    check_parser = sub.add_parser("check")
    check_parser.add_argument("--repo", default=os.getcwd())
    check_parser.add_argument("--base-ref", default="")
    check_parser.add_argument("--json", action="store_true")
    check_parser.add_argument(
        "--staged-only",
        action="store_true",
        help="evaluate the exact Git index tree against --base-ref; ignore worktree-only content",
    )
    args = parser.parse_args(argv)

    repo = Path(args.repo).resolve()
    try:
        identity = resolve_repo_identity(repo)  # once: a worktree capture reuses it
    except RepoIdentityError:
        print(f"ERROR: not a git repository: {repo}", file=sys.stderr)
        return 1
    root = Path(identity.root)
    if args.staged_only and not args.base_ref:
        parser.error("--staged-only requires --base-ref")
    result = check(root, args.base_ref or None, args.staged_only, identity)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_text(result))
        print("")
        print(json.dumps(result, sort_keys=True))
    return 0 if result["ok"] else 2
