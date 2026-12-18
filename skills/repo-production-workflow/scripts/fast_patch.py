#!/usr/bin/env python3
"""Zero-round-trip structured patch and unified-diff repair CLI."""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from hooks.lib.structured_patch import (  # noqa: E402
    PatchError,
    apply_structured_patch,
    compute_worktree_sha,
    repair_unified_diff,
    verify_and_apply,
)


def _read_input(path: str | None) -> str:
    if path and path != "-":
        return Path(path).read_text(encoding="utf-8")
    return sys.stdin.read()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="fast_patch.py",
        description="Validate, repair, and atomically apply tool-less model patches.",
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        "--apply-structured",
        action="store_true",
        help="Parse and atomically apply <<<FILE/<<<SEARCH/<<<REPLACE/<<<END blocks.",
    )
    mode.add_argument(
        "--repair-diff",
        action="store_true",
        help="Deterministically repair unified diff hunk headers and blank context lines.",
    )
    mode.add_argument(
        "--verify-apply",
        metavar="REPO",
        help="Auto-detect structured or unified diff, repair if needed, validate and apply to REPO.",
    )
    parser.add_argument(
        "--repo",
        default=".",
        help="Target repository directory for --apply-structured (default: current directory).",
    )
    parser.add_argument(
        "--input",
        "-i",
        default=None,
        help="Patch file path (default: stdin).",
    )
    parser.add_argument(
        "--output",
        "-o",
        default=None,
        help="Output file path for --repair-diff (default: stdout).",
    )
    parser.add_argument(
        "--check",
        "--dry-run",
        dest="dry_run",
        action="store_true",
        help="Validate only without modifying repository files.",
    )
    args = parser.parse_args(argv)
    t0 = time.perf_counter()
    raw = _read_input(args.input)

    if args.repair_diff:
        repaired = repair_unified_diff(raw)
        if args.output:
            Path(args.output).write_text(repaired, encoding="utf-8")
        else:
            sys.stdout.write(repaired)
        return 0

    if args.apply_structured:
        try:
            res = apply_structured_patch(args.repo, raw, dry_run=args.dry_run)
        except PatchError as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            print(json.dumps({"ok": False, "mode": "structured", "elapsed_ms": elapsed_ms, "error": str(exc)}))
            return 1
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        payload = {
            "ok": True,
            "mode": "structured",
            "applied_blocks": res.applied_blocks,
            "files_modified": list(res.files_modified),
            "files_created": list(res.files_created),
            "files_deleted": list(res.files_deleted),
            "tree_sha": None if args.dry_run else compute_worktree_sha(args.repo),
            "elapsed_ms": elapsed_ms,
        }
        print(json.dumps(payload))
        return 0

    res = verify_and_apply(args.verify_apply, raw, apply=not args.dry_run)
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    payload = {
        "ok": res.ok,
        "mode": res.mode,
        "repaired": res.repaired,
        "files": list(res.files),
        "tree_sha": res.tree_sha,
        "elapsed_ms": elapsed_ms,
        "error": res.error,
    }
    print(json.dumps(payload))
    return 0 if res.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
