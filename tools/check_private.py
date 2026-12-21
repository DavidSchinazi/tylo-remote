#!/usr/bin/env python3
"""Refuse commits that contain private terms.

Reads one term per line from the gitignored file `.private-denylist` at the repo root (blank lines and
lines starting with `#` are ignored) and checks, case-insensitively, every added line of the staged diff
and every staged file path. Used as a git pre-commit hook: see tools/githooks/pre-commit.
"""

import pathlib
import subprocess
import sys


def main() -> int:
    root = pathlib.Path(
        subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True, check=True).stdout.strip()
    )
    denylist_path = root / ".private-denylist"
    if not denylist_path.exists():
        print("check_private: no .private-denylist found; create one (see docs/privacy.md).", file=sys.stderr)
        return 1
    terms = [t.strip().lower() for t in denylist_path.read_text().splitlines() if t.strip() and not t.strip().startswith("#")]
    names = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "--diff-filter=ACMR"], capture_output=True, text=True, check=True
    ).stdout.splitlines()
    diff = subprocess.run(
        ["git", "diff", "--cached", "-U0", "--no-color", "--diff-filter=ACMR"],
        capture_output=True,
        text=True,
        errors="replace",
        check=True,
    ).stdout
    problems = []
    for name in names:
        for term in terms:
            if term in name.lower():
                problems.append(f"path {name!r} contains a private term")
    current = "?"
    for line in diff.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else line[4:]
        elif line.startswith("+") and not line.startswith("+++"):
            low = line.lower()
            for term in terms:
                if term in low:
                    problems.append(f"{current}: added line contains a private term: {line[:80]!r}")
    if problems:
        print("check_private: commit refused, private terms found:", file=sys.stderr)
        for p in problems:
            print("  " + p, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
