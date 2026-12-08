#!/bin/bash
# Resolve the newest libkvcs deb version published in the official apt repo.
# Used by build.sh and the mooncake-images workflow; kept as a script because
# YAML block scalars cannot embed column-0 Python (and indented Python -c
# is a syntax error).
set -euo pipefail

KVCS_REPO_URL="${KVCS_REPO_URL:-https://kvcachestore.oss-cn-hangzhou.aliyuncs.com}"

curl -fsSL --retry 5 --retry-delay 3   "${KVCS_REPO_URL}/repo/manifest.json" | python3 -c '
import json, re, sys
pkgs = json.load(sys.stdin)["packages"]
vs = {p["version"] for p in pkgs
      if p["name"] == "libkvcs" and p["format"] == "deb"
      and re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", p["version"])}
print(max(vs, key=lambda s: tuple(map(int, s.split(".")))))
'
