#!/usr/bin/env bash
set -euo pipefail

if ! python3 -B -c 'import yaml' 2>/dev/null; then
  target=$(mktemp -d "$RUNNER_TEMP/bom-python.XXXXXX")
  python3 -B -m pip install --no-compile --no-deps --only-binary=:all: --target "$target" PyYAML==6.0.2
  echo "PYTHONPATH=$target" >> "$GITHUB_ENV"
fi
