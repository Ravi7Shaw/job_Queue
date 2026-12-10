"""Fail if any source or test file silences a tool. The brief forbids inline suppressions."""

from __future__ import annotations

import re
import sys
from pathlib import Path

PATTERNS = [
    re.compile(r"#\s*noqa", re.IGNORECASE),
    re.compile(r"#\s*type:\s*ignore", re.IGNORECASE),
    re.compile(r"#\s*pylint:\s*disable", re.IGNORECASE),
    re.compile(r"#\s*nosec", re.IGNORECASE),
    re.compile(r"#\s*pragma:\s*no\s*cover", re.IGNORECASE),
]
ROOTS = ["src", "tests", "migrations"]


def main() -> int:
    root = Path(__file__).resolve().parents[1]
    hits: list[str] = []
    for name in ROOTS:
        for path in (root / name).rglob("*.py"):
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if any(p.search(line) for p in PATTERNS):
                    hits.append(f"{path.relative_to(root)}:{number}: {line.strip()}")
    if hits:
        print("Suppression comments found:")
        print("\n".join(hits))
        return 1
    print("No suppression comments.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
