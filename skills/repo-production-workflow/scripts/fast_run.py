#!/usr/bin/env python3
"""CLI for the 3-call tool-less fast-path engine."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.lib.fast_path import build_outline, run_fast_path  # noqa: E402


def _load_task(task: str | None, task_file: str | None) -> str:
    if task is not None:
        return task
    if task_file == "-":
        return sys.stdin.read()
    if task_file is not None:
        return Path(task_file).read_text(encoding="utf-8")
    raise SystemExit("fast_run.py: supply --task or --task-file")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fast_run.py",
        description="Run the tool-less fast-path engine (outline -> select -> extract -> write -> adversarial review & repair -> verify).",
    )
    parser.add_argument("--repo", required=True, help="Target repository directory.")
    parser.add_argument("--task", default=None, help="Inline task description text.")
    parser.add_argument("--task-file", default=None, help="Path to task description file (or '-' for stdin).")
    parser.add_argument("--model", default="gpt-6.3-astra", help="Model name (default: gpt-6.3-astra).")
    parser.add_argument("--effort", default="low", help="Reasoning effort (default: low).")
    parser.add_argument("--selector-model", default=None, help="Optional Call 1 selector model override (default: --model).")
    parser.add_argument("--selector-effort", default=None, help="Optional Call 1 selector effort override (default: --effort).")
    parser.add_argument("--no-review", action="store_true", help="Disable Call 3 adversarial review & repair.")
    parser.add_argument("--review-model", default=None, help="Optional Call 3 reviewer model override (default: --model).")
    parser.add_argument("--review-effort", default="medium", help="Call 3 reviewer reasoning effort (default: medium).")
    parser.add_argument("--profile-cmd", default=None, help="Optional profiling shell command run before/after Call 3 to feed hotspot context.")
    parser.add_argument("--profile-timeout", type=int, default=20, help="Timeout seconds for --profile-cmd (default: 20).")
    parser.add_argument("--scope", action="append", default=None, help="Optional relative path prefix to scope the outline (repeatable).")
    parser.add_argument("--max-outline-bytes", type=int, default=48_000, help="Max outline bytes before summarizing large repos (default: 48000).")
    parser.add_argument("--verify-cmd", default=None, help="Optional shell command run in REPO after apply (30s timeout).")
    parser.add_argument("--artifacts-dir", default=None, help="Directory to retain outline, excerpts, replies, rollouts, and result.json.")
    parser.add_argument("--mask-path", action="append", default=[], help="Path to mask via bwrap --ro-bind empty dir (repeatable).")
    parser.add_argument("--max-lines", type=int, default=4000, help="Cap on extracted source lines passed to Call 2 (default: 4000).")
    parser.add_argument("--outline-only", action="store_true", help="Emit mechanical AST outline and exit without calling any model.")
    args = parser.parse_args(argv)

    if args.outline_only:
        task_text = _load_task(args.task, args.task_file) if (args.task is not None or args.task_file is not None) else ""
        sys.stdout.write(build_outline(args.repo, task=task_text, scope_paths=args.scope, max_outline_bytes=args.max_outline_bytes))
        return 0

    task = _load_task(args.task, args.task_file)
    result = run_fast_path(
        args.repo,
        task,
        model=args.model,
        effort=args.effort,
        selector_model=args.selector_model,
        selector_effort=args.selector_effort,
        review=not args.no_review,
        review_model=args.review_model,
        review_effort=args.review_effort,
        profile_cmd=args.profile_cmd,
        profile_timeout_s=args.profile_timeout,
        scope_paths=args.scope,
        max_outline_bytes=args.max_outline_bytes,
        verify_cmd=args.verify_cmd,
        artifacts_dir=args.artifacts_dir,
        mask_paths=args.mask_path,
        max_total_lines=args.max_lines,
    )
    print(json.dumps(result, indent=2))
    ok = not result.get("failure_stage") and result["applied"] and result["syntax_ok"] and result["verify_rc"] in (None, 0)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
