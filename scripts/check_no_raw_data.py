#!/usr/bin/env python
"""Pre-commit guard against committing dataset, credential or artifact files.

`.gitignore` already blocks these, but a `git add -f`, a rename, or a fresh
clone with a stale ignore file all defeat it. This hook is the second line: it
inspects the paths actually staged and refuses the ones that should never enter
history.

The Olist CSVs are ~120 MB. Once committed they are in the repository forever,
so the cost of a false negative is much higher than the cost of a false positive.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Only these CSVs are legitimate repository content.
ALLOWED_CSV_PREFIXES = ("tests/fixtures/",)

FORBIDDEN_SUFFIXES = {
    ".csv",
    ".parquet",
    ".duckdb",
    ".db",
    ".sqlite3",
    ".joblib",
    ".pkl",
    ".pt",
    ".bin",
    ".safetensors",
    ".zip",
    ".gz",
    ".pem",
    ".key",
}

FORBIDDEN_PREFIXES = (
    "data/raw/",
    "data/interim/",
    "data/processed/",
    "artifacts/",
    "models/",
    "reports/",
    "docker/postgres/pgdata/",
)

FORBIDDEN_NAMES = {".env", "credentials.json"}

# Deliberate exceptions, each with a reason:
#   .gitkeep  - how the empty data/ directory structure is versioned at all.
#   uv.lock   - large (~470 KB) but it IS the reproducibility guarantee; a
#               repository that pins nothing is not reproducible.
ALLOWED_NAMES = {".gitkeep", "uv.lock"}

MAX_BYTES = 256 * 1024


def check(path_str: str) -> str | None:
    """Return a rejection reason for a staged path, or ``None`` if it is fine."""
    path = Path(path_str)
    posix = path.as_posix()

    if path.name in ALLOWED_NAMES:
        return None

    if path.name in FORBIDDEN_NAMES:
        return f"{posix}: secrets and local environment files must never be committed"

    for prefix in FORBIDDEN_PREFIXES:
        if posix.startswith(prefix):
            return f"{posix}: '{prefix}' holds generated or downloaded data, not source"

    if path.suffix.lower() in FORBIDDEN_SUFFIXES:
        if path.suffix.lower() == ".csv" and posix.startswith(ALLOWED_CSV_PREFIXES):
            pass  # hand-authored test fixtures are the one exception
        else:
            return f"{posix}: '{path.suffix}' files are data or model artifacts, not source"

    if path.is_file() and path.stat().st_size > MAX_BYTES:
        size_kb = path.stat().st_size // 1024
        return f"{posix}: {size_kb} KB exceeds the {MAX_BYTES // 1024} KB limit for source files"

    return None


def main(argv: list[str]) -> int:
    problems = [reason for arg in argv if (reason := check(arg)) is not None]
    if not problems:
        return 0
    print("Refusing to commit the following paths:\n", file=sys.stderr)
    for problem in problems:
        print(f"  - {problem}", file=sys.stderr)
    print(
        "\nIf one of these really belongs in the repository, update .gitignore and "
        "scripts/check_no_raw_data.py together, and say why in the commit message.",
        file=sys.stderr,
    )
    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
