# Mooncake + KVCS

Mooncake Store built from upstream [kvcache-ai/Mooncake](https://github.com/kvcache-ai/Mooncake)
with the KVCS SDK linked in. Scheduled `mainline` and floating tags retain the
upstream CUDA path. Independent reviewed release tags automatically select the
CPU Store recipe in the **unchanged** original `mooncake-images.yml` workflow,
which builds/smokes native amd64 and arm64 images and merges their index. Both
architectures are required; ARM64 release build/smoke has **not yet been tested**.
The first downloadable client bundle targets Linux amd64 and CPython 3.12.
The native wheel, Master and RealClient must come from one public full
40-character Mooncake SHA; libkvcs component 0.6.0 uses APT version `0.6.0-1`.

## How it works

The CPU release uses Ubuntu 22.04, Python 3.12, `release.Dockerfile` and the
source root scikit-build wheel metadata. It builds three wheels:

- `mooncake-transfer-engine`: actual source version (currently `0.3.12.post1`);
- `mooncake-vllm-connector==0.2.0`: client adapter for stock vLLM 0.34.0;
- `mooncake-sglang-backend==0.1.0`: client plugin pinned to `sglang==0.5.20`.

It does not install vLLM, SGLang, Torch or GPU dependencies in the service image;
plugin wheels are carried for client installation with `install.sh vllm|sglang`.
Only the native wheel is installed, as actual files under
`/usr/local/lib/python3.12/dist-packages`, with console entrypoints on PATH.
Native manylinux repair uses `manylinux_2_35_x86_64` or
`manylinux_2_35_aarch64` according to the native runner.

The connector, SGLang backend, delivery scripts, manifest helper and Dockerfile
are archived from the exact SDK HEAD, not copied from its dirty working tree.
Current preserved SDK HEAD `24e7b0912fbef2486f89ca3a7c65e337c7200e30` does not
contain the imported SGLang package or these updated release scripts. A reviewed
SDK branch containing them is required before dispatch; local uncommitted files
cannot truthfully be released under that archived SHA. No source was committed
or published by this wiring change.

Scheduled builds still use upstream's
`docker/mooncake.Dockerfile`, which installs the SDK from the official signed KVCS
apt repository behind its `WITH_KVCS` / `KVCS_VERSION` build args
([kvcache-ai/Mooncake#6077](https://github.com/kvcache-ai/Mooncake/pull/6077),
merged in `2b0b5087`). `build.sh`:

1. clones upstream Mooncake (default `main`),
2. resolves `KVCS_VERSION` from the apt repository manifest when not pinned
   (latest published `libkvcs`),
3. builds with `WITH_KVCS=1`,
4. verifies the image contains that `libkvcs` version and that the Python
   bindings link it.

The base image/Release tag is
`<actual-wheel-version>-pr<positive-real-PR>-<sha12>-kvcs0.6.0` (replace `+` with
`-` in the wheel version). The original workflow appends `-amd64`/`-arm64` to
individual images. CPU routing requires this exact independent image tag, a
full source SHA, SDK component `0.6.0`, matching source pyproject version and
native host architecture. Existing arch/base registry tags are refused;
network/auth failures do not count as absence. CPU releases never use `latest`
or `mainline`. The original workflow owns scanning, pushing and multiarch merge.

Fixed `/opt/release` contains all three wheels, source SHA markers,
`KVCS_APT_VERSION`, `KVCS_PC_VERSION`, installation/launch scripts,
`kv-transfer-config.json`, the manifest helper, `native-build-evidence.json`,
`build-manifest.json`, its identical build-stage `release-manifest.json` copy
(for `install.sh`) and `SHA256SUMS`. Neither build-stage manifest has an image
digest: it cannot refer to its own enclosing image. Successful Docker RUN checks record
native import, `ldd`/libkvcs linkage and actual Master/client `--version` output.
Wheel version `0.3.12.post1` and observed service CLI `0.3.14` are separate
values, not forced to match. Repository-authorized Release upload later verifies
the same bundle and adds `release-manifest.json` binding a published immutable
image digest and the real PR. `install.sh` consumes that release manifest,
including its `sglang_backend_wheel` key.

A passing build is not KVCS/GPU acceptance. No Actions run, image build/publish,
real GPU/framework engine test or Master restart recovery was performed for
this wiring change. Build and release manifests leave framework/engine,
physical KVCS, GPU and restart verification `not_run`. Existing local verifier
code and synthetic engine orchestration tests are not evidence of real GPU
acceptance. A future acceptance run needs actual hardware, an isolated test
RealClient, physical GET/byte metrics and a compatible local model/tokenizer;
missing prerequisites must fail closed. No workflow/permissions/settings or
secret changes are needed or made here.

`verify_community.py --gpu` requires `--model-path`. After the separate native
writer-close-reader check, it uses the delivery launch scripts for two sequential
engine lifetimes with loopback OS-selected ports and one unique shared cache
namespace. Each lifetime submits exactly one deterministic 1024-token prompt,
with two output tokens and temperature zero, validates nonempty HTTP text, then
requires graceful exit code zero. Startup is bounded to 600 seconds, inference
to 120 seconds and shutdown to 60 seconds; failure cleanup signals only the
created engine's process group. SGLang HTTP warmup and generating health checks
are disabled, and its HiCache host pool is capped at 1 GB. Only logs from the
created engines are emitted. The second lifetime's metrics baseline is taken
after readiness and before inference, excluding startup warmup GETs; it must
show additional physical KVCS GETs and bytes during that inference. Earlier
native deltas do not count.

JSON marks `engine_initialization`, `inference`, `engine_shutdown` and
`engine_restart_read` passed only after these actual checks succeed. Without
`--gpu`, they remain `not_run`. `restart_recovery` remains `not_run`: an engine
restart is not Master epoch recovery, and this verifier never restarts external
Master/RealClient services or clears/remaps their stores. Native GPU store tests
remain a separate step in the stock container. Stock SGLang 0.5.20 uses the
unique `extra_backend_tag` for key isolation but does not itself call
`register_key_prefixes`. The supplied external SGLang backend plugin adds
prefix-sharing registration; source-backed unit tests do not establish its
physical KVCS or GPU behavior.

## Build

```bash
# defaults: MOONCAKE_REF=main, KVCS_VERSION=latest libkvcs in the apt repo
bash docker/mooncake/build.sh

# pin a specific ref and SDK version (commit pins need the full 40-char SHA)
MOONCAKE_REF=2b0b5087ce9f5d04487617b4b2d24bd0bdcc3411 KVCS_VERSION=0.6.0 bash docker/mooncake/build.sh

# Reviewed CPU build on a native amd64 host, from a complete archived SDK branch:
MOONCAKE_REF=<public-full-sha> KVCS_VERSION=0.6.0 \
  IMAGE_NAME=ghcr.io/aliyun/kvcs/mooncake:<wheel-version>-pr<real-pr>-<sha12>-kvcs0.6.0-amd64 \
  bash docker/mooncake/build.sh
# MOONCAKE_DRY_RUN=1 resolves/validates and archives inputs without Docker build.
# Local fork override exists, but original dispatch always fetches upstream.
```

## What's in the image

| Artifact | Purpose |
|----------|---------|
| `mooncake_master` | Metadata authority (RPC :50051, HTTP :8080, admin :9003) |
| `mooncake_client` | Real client with KVCS low-level adapter |
| Python bindings | `from mooncake.store import MooncakeDistributedStore` |
| `libkvcs.so` | KVCS SDK runtime library from the official apt package |

## KVCS environment variables (runtime)

| Variable | Default | Purpose |
|----------|---------|---------|
| `MOONCAKE_KVCS_MODE` | unset | `low-level` (node-local EFC) or `standard` (control-plane) |
| `MOONCAKE_KVCS_EFC_SOCKET` | `/var/run/kvcs/efc-grpc.sock` | EFC gRPC socket path |
| `KVCS_SHM_DIR` | unset | Shared memory dir for IOV rings (must match EFC's) |
| `MOONCAKE_KVCS_MAX_VALUE_SIZE` | 4 MiB | Max object size written to KVCS |

## Manual publish

The `mooncake-images` workflow (manual dispatch + daily `mainline` rebuild)
builds and pushes `ghcr.io/<owner>/kvcs/mooncake`. Dispatch inputs:

| Input | Meaning |
|-------|---------|
| `kvcs-sdk-version` | `0.6.0` for reviewed CPU releases |
| `tag` | Exact independent base tag, without the architecture suffix |
| `mooncake-ref` | Reviewed public full 40-character Mooncake SHA |
| `push-latest` | Set `false`; explicit tags already suppress `latest` |

No `mooncake-repository`, `mooncake-pr` or new CPU job/input exists in the original
workflow. The real PR number is encoded in `tag`. A fork SHA must first be
reachable through its upstream `kvcache-ai/Mooncake` PR; fork branch names and
abbreviated SHAs are not accepted for release. Verify that the PR head is the
reviewed full SHA and that upstream fetch resolves it before dispatch. The
native root's dirty working tree is not the archived source commit either.

After human review and committing a complete SDK branch, the authorized
operator can run (not executed as part of this change):

```bash
gh workflow run mooncake-images.yml -R aliyun/kvcachestore-sdk \
  --ref <reviewed-sdk-branch> \
  -f mooncake-ref=<public-full-40-character-sha> \
  -f kvcs-sdk-version=0.6.0 -f push-latest=false \
  -f tag=<actual-wheel-version>-pr<real-positive-pr>-<sha-first12>-kvcs0.6.0
```

The whole original Actions run must succeed, including both native architecture
build/smokes, scans, pushes and index merge. ARM64 build/smoke is still a technical
acceptance prerequisite, not a single-architecture replacement workflow.

Only then upload the first amd64 client artifact set with repository Release
write authorization. No local GHCR packages-write scope, Docker login, build or
push is used by `publish_release.sh`:

```bash
MOONCAKE_REF=<full-source-sha> MOONCAKE_PR=<real-pr> SDK_SHA=<actions-sdk-sha> \
  ACTIONS_RUN_ID=<successful-original-dispatch-id> \
  IMAGE_NAME=ghcr.io/aliyun/kvcs/mooncake:<base-tag>-amd64 \
  IMAGE_DIGEST=sha256:<actual-published-64-hex-digest> \
  bash docker/mooncake/publish_release.sh
```

The uploader verifies SDK-owned successful dispatch/PR identity, refuses
existing Release/tag collisions, pulls/copies the immutable public image with
an empty anonymous Docker config, cleans up only its own container, validates
build manifest/markers/evidence/checksums, and creates a prerelease using `gh`.
It then anonymously downloads the exact asset set through urllib, validating
asset URLs and all checksums. Floating tags and existing releases are never
updated. A Release upload failure after creation requires operator inspection;
the script does not overwrite or delete it on retry.
