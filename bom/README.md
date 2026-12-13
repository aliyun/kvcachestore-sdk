# Building a BOM

Each directory owns its build inputs (`bom.yaml`), component recipes and
resolved multi-architecture images (`bom.lock.yaml`). Create a new dated
directory only for a combination that needs parallel support. Pin full Git
commits and base image digests in the inputs. The KVCS service version and
Mooncake's libkvcs version are independent.

| Line | vLLM base | Mooncake wheel in vLLM | SGLang base | Mooncake ref | libkvcs | KVCS |
|---|---|---|---|---|---|---|
| 2026.12 | v0.34.0 | inherited | v1.0.0 | f86c33cc | 0.6.0 | 0.8.0 |

The initial lock imports existing GHCR images. Each record identifies the SDK
workflow commit and Actions run that produced those images. The recipe hash
covers the assigned component inputs and files in its BOM directory. Shared
helpers and upstream build dependencies can change. Use the locked image
digests for deployment.

## Local builds

Run from the repository root with Bash, Python 3, PyYAML and jq. A real build
needs a native Linux Docker host, Buildx, Git and curl. For vLLM, provide
`GH_TOKEN` for the GitHub compare API. Local builds use `kvcs-local/` tags.

```bash
bash scripts/build-image.sh 2026.12 all amd64 --dry-run
bash scripts/build-image.sh 2026.12 vllm amd64
python3 -B scripts/bom.py check 2026.12
python3 -B scripts/bom.py env 2026.12 kvcs
```

The entry point supplies each recipe with `INPUTS` (JSON), `ARCH`, `IMAGE`,
`IMAGE_NAME`, `IMAGE_SOURCE`, `RECIPE_DIR` and `WORK_DIR`. For an overlay it
also supplies a local `BASE_IMAGE` alias. Recipes load and smoke-test the
requested image. The common entry point handles publishing.

## Actions

```bash
gh workflow run build.yml -f bom=2026.12 -f component=all
gh workflow run build.yml --ref my-working-branch -f bom=2026.12 -f component=vllm -f write-back=true
gh workflow run integration-test.yml --ref my-working-branch -f bom=2026.12
```

Choose `kvcs` (all four service/client images), `mooncake`, `sglang`, `vllm`
or `all`. The two native jobs per component push run-specific tags. The
manifest job checks both platform digests and uploads the complete `bom-lock`
artifact. A single-component build preserves all other records and requires
them to be current. Use `all` to initialize a lock or update multiple recipes.

By default the repository is unchanged. Opt into `write-back` to commit only
the lock to the selected working branch. Wait for that commit before dispatching
the tests. The default branch and tags are excluded from write-back. Builds
are manual and PR checks run offline for the BOM.

The integration workflow runs the KVCS compose scenario and checks imports
and Mooncake linkage on native runners. GPU inference, offload and recovery
need separate end-to-end validation. Every rebuild resets `verification` to
`pending`. Replace it with an HTTPS report URL after verifying the complete
combination by digest.
