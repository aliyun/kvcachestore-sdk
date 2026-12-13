#!/usr/bin/env bash
set -euo pipefail

tag_pattern='^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$'
if [[ ! "$BASE_TAG" =~ $tag_pattern || ! "$OUTPUT_TAG" =~ $tag_pattern ]]; then
  echo '::error::base-tag and output-tag must be valid Docker tags.'
  exit 1
fi
if [[ ! "$VLLM_SHA" =~ ^[a-fA-F0-9]{40}$ ]]; then
  echo '::error::vllm-sha must be a full commit SHA.'
  exit 1
fi

base="$VLLM_BASE_REPOSITORY:$BASE_TAG"
inspect_ref="$base${BASE_DIGEST:+@$BASE_DIGEST}"
metadata="$(docker buildx imagetools inspect "$inspect_ref" \
  --format '{"manifest":{{json .Manifest}},"images":{{json .Image}}}' | jq -er '
    def source_commit($arch):
      if ([.manifest.manifests[]? | select(.platform.os == "linux" and .platform.architecture == $arch)] | length) != 1
      then error("Expected one linux/\($arch) image")
      else .images[] | select(.os == "linux" and .architecture == $arch) | .config
      end
      | [.Labels["org.opencontainers.image.revision"],
         (.Env[]? | select(startswith("VLLM_BUILD_COMMIT=")) | ltrimstr("VLLM_BUILD_COMMIT="))]
      | map(strings | ascii_downcase | select(test("^[a-f0-9]{40}$"))) | unique
      | if length == 1 then .[0] else error("Missing or inconsistent source commit for linux/\($arch)") end;
    [source_commit("amd64")] as $amd
    | [source_commit("arm64")] as $arm
    | if ($amd | length) == 1 and $amd == $arm
      then [.manifest.digest, $amd[0]] | @tsv
      else error("AMD64 and ARM64 must use the same vLLM source commit") end
  ')"
read -r digest base_commit <<< "$metadata"

commit="${VLLM_SHA,,}"
merge_base="$(curl --fail --silent --show-error --retry 3 --max-time 30 \
  -H "Authorization: Bearer $GH_TOKEN" \
  "https://api.github.com/repos/$VLLM_REPOSITORY/compare/$base_commit...$commit?per_page=1" |
  jq -er '.merge_base_commit.sha')"
if [[ "$merge_base" != "$base_commit" ]]; then
  echo "::error::The selected revision must descend from the base image's source commit ($base_commit)."
  exit 1
fi

scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
git -C "$scratch" init --bare --quiet
git -C "$scratch" fetch --depth=1 --no-tags \
  "https://github.com/$VLLM_REPOSITORY.git" "$base_commit" "$commit"
git -C "$scratch" diff --raw --no-abbrev --no-renames -z \
  "$base_commit" "$commit" > "$scratch/changes"

files=()
touch "$scratch/deleted.txt"
while IFS= read -r -d '' change && IFS= read -r -d '' path; do
  [[ "$path" == docs/* || "$path" == tests/* || "$path" == .buildkite/test_areas/* ]] && continue
  if [[ ! "$path" =~ ^vllm/([A-Za-z0-9_-]+/)*[A-Za-z0-9_-]+\.py$ ]]; then
    echo "::error::The image only supports Python runtime changes. Unsupported path: $path"
    exit 1
  fi
  read -r _ mode _ _ _ <<< "$change"
  case "$mode" in
    000000) printf '%s\n' "${path#vllm/}" >> "$scratch/deleted.txt" ;;
    100644|100755) files+=("$path") ;;
    *) echo "::error::The overlay requires regular Python files: $path"; exit 1 ;;
  esac
done < "$scratch/changes"

overlay="$(mktemp -d "$RUNNER_TEMP/vllm-overlay.XXXXXX")"
if (( ${#files[@]} )); then
  git -C "$scratch" archive --format=tar --add-file="$scratch/deleted.txt" \
    "$commit" -- "${files[@]}" > "$overlay/changes.tar"
elif [[ -s "$scratch/deleted.txt" ]]; then
  tar -cf "$overlay/changes.tar" -C "$scratch" deleted.txt
else
  echo '::error::The selected revision contains no vLLM Python changes.'
  exit 1
fi

printf 'base-image=%s@%s\noverlay-dir=%s\n' "$base" "$digest" "$overlay" >> "$GITHUB_OUTPUT"
