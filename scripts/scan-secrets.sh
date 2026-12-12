#!/usr/bin/env bash
set -euo pipefail

case "${1:-}" in
  fs) args=(fs --skip-dirs .git) ;;
  image|image-builtin) args=(image --image-src docker --image-config-scanners secret) ;;
  *) echo "Usage: $0 {fs|image|image-builtin} TARGET" >&2; exit 2 ;;
esac
if [[ $# != 2 || -z "$2" || "$2" == -* ]]; then
  echo "A source directory or local image is required." >&2
  exit 2
fi

version=0.77.0
case "$(uname -m)" in
  x86_64)
    arch=64bit
    sha=c9504e6ff8184b91e8e7266c84ad8538f76347f1e5488e07cb083855883cd9a6
    ;;
  aarch64|arm64)
    arch=ARM64
    sha=fd74c0251b136a68532f1cdbe38c3a52c2da1b4f11b0b81f643babfbc36ca595
    ;;
  *) echo "Unsupported architecture: $(uname -m)" >&2; exit 2 ;;
esac
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
secret_config="$repo_root/.trivy-secret.yaml"
if [[ "$1" == image-builtin ]]; then
  secret_config="$work/trivy-secret.yaml"
  printf 'rules: []\n' > "$secret_config"
fi
asset="trivy_${version}_Linux-${arch}.tar.gz"
curl --fail --silent --show-error --location --retry 3 \
  --output "$work/$asset" \
  "https://github.com/aquasecurity/trivy/releases/download/v${version}/${asset}"
printf '%s  %s\n' "$sha" "$work/$asset" | sha256sum --check --status
tar -xzf "$work/$asset" -C "$work" trivy

# Never print matched data or upload a secret scan report.
"$work/trivy" "${args[@]}" --scanners secret --exit-code 1 --disable-telemetry \
  --cache-dir "$work/cache" --secret-config "$secret_config" \
  --format template --template '{{range .}}{{range .Secrets}}{{println .RuleID}}{{end}}{{end}}' \
  "$2"
