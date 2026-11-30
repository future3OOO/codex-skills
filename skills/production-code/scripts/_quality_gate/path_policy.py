from __future__ import annotations

import os
import re
from collections import namedtuple
from pathlib import Path


EXCLUDE_DIRS = {
    ".cache", ".git", ".hg", ".mypy_cache", ".next", ".pytest_cache", ".ruff_cache", ".svn", ".tox", ".venv",
    "build", "coverage", "dist", "node_modules", "target", "vendor", "venv",
}

VENDORED_DIRS = {"node_modules", "vendor"}

ROLE_PRODUCTION = "production"
ROLE_TEST = "test"
ROLE_TEST_SUPPORT = "test-support"
ROLE_GENERATED = "generated"
ROLE_DOCS = "docs"
ROLE_VENDORED = "vendored"
ROLE_UNKNOWN = "unknown"

DOC_EXTENSIONS = {".adoc", ".md", ".markdown", ".rst", ".txt"}

# Dependency pins are configuration, not prose, under every spelling the
# convention uses: requirements.txt, requirements-dev.txt, dev-requirements.txt,
# requirements.dev.txt, and the directory-split requirements/dev.txt.
MANIFEST_STEMS = ("requirements", "constraints")

# Machine-written source is not human-authored, so it is excluded from the
# human-authored totals rather than folded into the test-support bucket.
GENERATED_MARKERS = ("/generated/",)

# Material that supports tests without being test code itself.
SUPPORT_MARKERS = ("/__fixtures__/", "/__mocks__/", "/__snapshots__/", "/fixture/", "/fixtures/", "/snapshots/")


# Standalone workflow loading does not register this module for dataclass annotation resolution.
PathClass = namedtuple("PathClass", "role language human_authored source exclusion_reason binary temp_artifact")


def normalize_path(value: str) -> str:
    return value.strip().replace(os.sep, "/")


def is_test_like_path(path: str) -> bool:
    """Paths excluded as both definitions and references by the unreferenced-code check."""
    lowered, name = "/" + normalize_path(path).lower(), Path(path).name.lower()
    return (any(marker in lowered for marker in SUPPORT_MARKERS + GENERATED_MARKERS + ("/__tests__/", "/test/", "/tests/"))
            or bool(re.fullmatch(r"(?:test_.+|.+_test|conftest)\.py", name) or re.search(r"\.(?:test|spec)\.", name))
            or name.endswith(".schema.json"))


def is_test_path(path: str) -> bool:
    return _is_test(normalize_path(path))


def _is_test(normalized: str) -> bool:
    entry = Path(normalized)
    name = entry.name.casefold()
    words = {word.casefold() for word in re.split(
        r"[^A-Za-z0-9]+|(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])",
        str(entry.parent) if entry.suffix.casefold() in DOC_EXTENSIONS else normalized)}
    return (name == "conftest.py" or bool(words & {"test", "tests"})
            or bool({part.casefold() for part in entry.parts[:-1]} & {"spec", "specs"})
            or ".spec." in name or ".test." in name
            or any(marker in "/" + normalized.casefold() for marker in SUPPORT_MARKERS))


def classify_path(path: str) -> PathClass:
    """The single classification stored on the quality-gate snapshot, from the
    path's literal and normalized forms, each derived once."""
    normalized, literal = normalize_path(path), Path(path)
    lowered, suffix = f"/{normalized.lower()}", literal.suffix.lower()
    binary = literal.name.lower() in {"pnpm-lock.yaml", "package-lock.json", "go.sum", "bun.lockb"} or suffix in {
        ".avif", ".bin", ".bmp", ".gif", ".ico", ".jpeg", ".jpg", ".lock",
        ".map", ".pdf", ".png", ".snap", ".svg", ".webp", ".zip",
    }
    doc = suffix in DOC_EXTENSIONS
    parts = lowered.split("/")
    excluded = "/logs/" in lowered or not EXCLUDE_DIRS.isdisjoint(parts)
    if path and not excluded and not binary and (not doc or is_dependency_manifest(path)):
        # The stored language enum reserves real parser names for source
        # entries; every non-source classification is "other".
        language = language_for_path(suffix)
        if any(marker in lowered for marker in GENERATED_MARKERS):
            fields = ROLE_GENERATED, language, False, True, "generated path"
        elif not _is_test(normalized):
            fields = ROLE_PRODUCTION, language, True, True, None
        else:
            support = any(marker in lowered for marker in SUPPORT_MARKERS)
            fields = ROLE_TEST_SUPPORT if support else ROLE_TEST, language, True, True, None
    elif not path:
        fields = ROLE_UNKNOWN, "other", False, False, "empty path"
    elif excluded:
        role = ROLE_UNKNOWN if VENDORED_DIRS.isdisjoint(parts) else ROLE_VENDORED
        fields = role, "other", False, False, "excluded directory"
    elif binary:
        fields = ROLE_UNKNOWN, "other", False, False, "binary extension"
    else:
        fields = ROLE_DOCS if doc else ROLE_UNKNOWN, "other", False, False, "non-source extension"
    temp = not {".tmp", "tmp", "temp"}.isdisjoint(parts) or lowered.endswith((".bak", ".orig", ".rej", ".tmp"))
    return PathClass(*fields, binary, temp)


def is_dependency_manifest(path: str) -> bool:
    """Whether the path pins dependencies, under any spelling of the convention.

    The literal name decides, not the name stripping would produce: Git keeps a
    pathname's whitespace, so `requirements.txt ` is a different file.
    """
    literal = Path(path)
    stem = literal.name.lower().removesuffix(".txt")
    if stem == literal.name.lower():
        return False
    return literal.parent.name.lower() in MANIFEST_STEMS or any(
        part in MANIFEST_STEMS for part in re.split(r"[-.]", stem)
    )


def language_for_path(suffix: str) -> str:
    """The language of a lowercase file suffix."""
    if suffix == ".py":
        return "python"
    if suffix in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}:
        return "javascript"
    return {
        ".go": "go",
        ".rs": "rust",
        ".sh": "shell",
        ".php": "php",
        ".rb": "ruby",
    }.get(suffix, suffix.lstrip(".") or "source")
