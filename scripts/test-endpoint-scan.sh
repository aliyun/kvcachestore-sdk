#!/usr/bin/env bash
set -euo pipefail

fixture=$(mktemp -d)
trap 'rm -rf "$fixture"' EXIT
db="$fixture/var/lib/dpkg"
mkdir -p "$db"

# Generate the fixture from a configured marker so the source tree stays clean.
marker=$(python3 -B - <<'PY'
import yaml

with open(".trivy-secret.yaml") as config:
    rules = yaml.safe_load(config)["rules"]
pattern = next(rule["regex"] for rule in rules if rule["id"] == "kvcs-internal-endpoint")
print(pattern.split("|")[-1])
PY
)
for file in status status-old; do
  printf 'Maintainer: test@%s.example\nHomepage: https://%s.example/\nDescription: %s\n' \
    "$marker" "$marker" "$marker" > "$db/$file"
done
printf 'Homepage: https://%s.example/\n' "$marker" > "$db/status.bak"
printf 'Maintainer: test@%s.example\n' "$marker" > "$fixture/status"

rc=0
rules=$(bash scripts/scan-secrets.sh fs "$fixture") || rc=$?
[[ "$rc" == 1 ]]
[[ $(grep -cx kvcs-dpkg-internal-endpoint <<<"$rules") == 2 ]]
[[ $(grep -cx kvcs-internal-endpoint <<<"$rules") == 2 ]]
