#!/usr/bin/env bash
# Repository-authorized Release upload only, after the original Actions workflow.
# GHCR publication uses that workflow's GITHUB_TOKEN, never local packages scope.
set -euo pipefail
: "${MOONCAKE_REF:?Set the reviewed public full Mooncake SHA}"
: "${SDK_SHA:?Set the SDK commit used by the successful Actions run}"
: "${MOONCAKE_PR:?Set the real upstream Mooncake PR number}"
: "${IMAGE_NAME:?Set the published architecture-qualified amd64 image}"
: "${IMAGE_DIGEST:?Set its published immutable sha256 digest}"
: "${ACTIONS_RUN_ID:?Set the successful trusted mooncake-images Actions run ID}"
[[ "$MOONCAKE_REF" =~ ^[0-9a-f]{40}$ && "$SDK_SHA" =~ ^[0-9a-f]{40}$ ]] || exit 2
[[ "$MOONCAKE_PR" =~ ^[1-9][0-9]*$ && "$ACTIONS_RUN_ID" =~ ^[1-9][0-9]*$ ]] || exit 2
[[ "$IMAGE_DIGEST" =~ ^sha256:[0-9a-f]{64}$ ]] || exit 2
[[ "$IMAGE_NAME" =~ ^ghcr\.io/aliyun/kvcs/mooncake:([0-9][a-zA-Z0-9_.-]*)-pr([1-9][0-9]*)-([0-9a-f]{12})-kvcs0\.6\.0-amd64$ ]] || exit 2
[ "${BASH_REMATCH[2]}" = "$MOONCAKE_PR" ] && [ "${BASH_REMATCH[3]}" = "${MOONCAKE_REF:0:12}" ] || exit 2
tag="${IMAGE_NAME##*:}"
tag="${tag%-amd64}"
[ "${#tag}" -le 122 ] || exit 2
if [ -n "${RELEASE_TAG:-}" ] && [ "$RELEASE_TAG" != "$tag" ]; then
  printf 'ERROR: release tag must be %s\n' "$tag" >&2
  exit 2
fi
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
work=$(mktemp -d)
container=''
cleanup() {
  if [ -n "$container" ]; then
    docker --config "$work/anonymous-docker" rm -f "$container" >/dev/null || true
  fi
  rm -rf "$work"
}
trap cleanup EXIT
mkdir -p "$work/anonymous-docker" "$work/release" "$work/download"
# All gh calls are repository APIs. Authentication/network errors stop the upload.
gh api repos/aliyun/kvcachestore-sdk > "$work/repo.json"
gh api "repos/aliyun/kvcachestore-sdk/actions/runs/$ACTIONS_RUN_ID" > "$work/run.json"
gh api "repos/kvcache-ai/Mooncake/pulls/$MOONCAKE_PR" > "$work/pr.json"
python3 - "$work" "$SDK_SHA" "$MOONCAKE_REF" <<'PY'
import json, pathlib, sys
root = pathlib.Path(sys.argv[1])
repo, run, pr = [json.loads((root / (name + '.json')).read_text()) for name in ('repo', 'run', 'pr')]
if repo.get('permissions', {}).get('push') is not True:
    raise SystemExit('Requires repository Release-write authorization, not packages scope')
if (run.get('conclusion') != 'success' or run.get('status') != 'completed'
        or run.get('event') != 'workflow_dispatch' or run.get('head_sha') != sys.argv[2]
        or run.get('path') != '.github/workflows/mooncake-images.yml'
        or run.get('repository', {}).get('full_name') != 'aliyun/kvcachestore-sdk'):
    raise SystemExit('Requires the successful SDK-owned original image dispatch')
if pr.get('head', {}).get('sha') != sys.argv[3]:
    raise SystemExit('Mooncake full SHA must be the actual upstream PR head')
PY
check_collisions() {
  gh api "repos/aliyun/kvcachestore-sdk/releases?per_page=100" --paginate --slurp > "$work/releases.json"
  gh api "repos/aliyun/kvcachestore-sdk/git/matching-refs/tags/$tag" > "$work/tags.json"
  python3 - "$work" "$tag" <<'PY'
import json, pathlib, sys
root, tag = pathlib.Path(sys.argv[1]), sys.argv[2]
if any(r['tag_name'] == tag for page in json.loads((root / 'releases.json').read_text()) for r in page):
    raise SystemExit('Release already exists; refusing to overwrite it')
if any(r['ref'] == 'refs/tags/' + tag for r in json.loads((root / 'tags.json').read_text())):
    raise SystemExit('Tag already exists; refusing to overwrite it')
PY
}
check_collisions
# Empty Docker config and no GitHub tokens: public reads only, no login/push/build.
actual_digest=$(env -u GH_TOKEN -u GITHUB_TOKEN docker --config "$work/anonymous-docker" \
  buildx imagetools inspect "$IMAGE_NAME" --format '{{json .Manifest}}' | \
  python3 -c 'import json,sys; print(json.load(sys.stdin)["digest"])')
[ "$actual_digest" = "$IMAGE_DIGEST" ] || {
  printf 'ERROR: published image tag does not match supplied digest\n' >&2
  exit 2
}
immutable="${IMAGE_NAME%:*}@$IMAGE_DIGEST"
env -u GH_TOKEN -u GITHUB_TOKEN docker --config "$work/anonymous-docker" pull "$immutable"
[ "$(docker --config "$work/anonymous-docker" image inspect "$immutable" --format '{{.Os}}/{{.Architecture}}')" = linux/amd64 ] || exit 2
container=$(docker --config "$work/anonymous-docker" create "$immutable")
docker --config "$work/anonymous-docker" cp "$container:/opt/release/." "$work/release/"
docker --config "$work/anonymous-docker" rm "$container" >/dev/null
container=''
# Local reviewed helper verifies existing build manifest, all hashes, evidence and
# source markers before generating the separate digest-bound release manifest.
computed_tag=$(python3 "$root/docker/mooncake/release_manifest.py" "$work/release" \
  --stage release --mooncake-sha "$MOONCAKE_REF" --sdk-sha "$SDK_SHA" \
  --mooncake-pr "$MOONCAKE_PR" --image "$IMAGE_NAME" \
  --digest "$IMAGE_DIGEST" --anonymous-image-pull)
[ "$computed_tag" = "$tag" ] || exit 2
(cd "$work/release" && sha256sum --check SHA256SUMS)
check_collisions
gh release create "$tag" "$work/release"/* --repo aliyun/kvcachestore-sdk \
  --target "$SDK_SHA" --prerelease --title "Mooncake KVCS $tag" \
  --notes "Mooncake $MOONCAKE_REF (PR $MOONCAKE_PR); SDK $SDK_SHA; libkvcs component 0.6.0, APT 0.6.0-1. Artifacts copied anonymously from $immutable after trusted Actions run $ACTIONS_RUN_ID. Native build/import/service versions are recorded in build-manifest.json. Three wheels; first client bundle is amd64/CPython 3.12. The original workflow requires native amd64 and arm64 image build/smoke and a multiarch index; this upload does not substitute for ARM64 acceptance. Real KVCS/GPU, framework engine and Master restart recovery remain not_run. Qoder assisted release wiring."
PYTHONPATH="$root/docker/mooncake" python3 -c \
  'import sys; from release_manifest import download_release_anonymously; download_release_anonymously(*sys.argv[1:])' \
  "$tag" "$work/release" "$work/download"
(cd "$work/download" && sha256sum --check SHA256SUMS)
printf 'image=%s\nrelease_tag=%s\n' "$immutable" "$tag"
