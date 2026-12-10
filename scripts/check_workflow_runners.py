#!/usr/bin/env python3
"""Guard mooncake-images.yml against hosted GitHub runners.

The Mooncake publish pipeline runs on the dedicated self-hosted build
runners. A hosted runs-on value, direct or through a matrix label, can
stall the whole pipeline behind the public runner queue.
"""

import re
import sys
from pathlib import Path

DEFAULT_WORKFLOW = (
    Path(__file__).resolve().parents[1] / ".github/workflows/mooncake-images.yml"
)
HOSTED = re.compile(r"\b(?:ubuntu|macos|windows)-[\w.-]+", re.IGNORECASE)
# Runner-selection lines: job runs-on and the matrix labels consumed by
# `${{ matrix.runner }}`.
RUNNER_LINE = re.compile(r"^\s*(runs-on|runner):\s*(.*?)\s*$")


def check(value: str) -> str | None:
    hosted = HOSTED.search(value)
    if hosted:
        return f"hosted runner label {hosted.group(0)!r}"
    if value.startswith("${{ matrix."):
        return None
    if value == "self-hosted":
        return None
    if value.startswith("[") and "self-hosted" in value:
        return None
    return f"runner selection {value!r} must be self-hosted or a matrix expression"


def main() -> int:
    path = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_WORKFLOW
    errors = []
    for number, line in enumerate(path.read_text().splitlines(), 1):
        match = RUNNER_LINE.match(line)
        if not match:
            continue
        key, value = match.groups()
        problem = check(value)
        if problem:
            errors.append(f"{path}:{number}: {key}: {problem}")
    if errors:
        for error in errors:
            print(f"ERROR: {error}", file=sys.stderr)
        return 1
    print(f"OK: {path} selects self-hosted runners only")
    return 0


if __name__ == "__main__":
    sys.exit(main())
