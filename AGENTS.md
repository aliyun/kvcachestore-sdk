# Repository Guidelines

## Workflow Design

All testing lives in `ci.yml`; `images.yml` is a pure artifact pipeline.

- `ci.yml` (PR + push main): lint; per-component image builds exported as
  artifacts (`docker save | gzip`); one test job per compose scenario in
  `docker/compose/`. A scenario may pair `<scenario>.yaml` with
  `<scenario>-run.sh`, which starts the long-running stack and runs the
  assertion containers in order (CI invokes the runner with the scenario
  path); otherwise the compose file is self-contained
  and `up --exit-code-from client` decides. Scenarios are discovered from
  `docker/compose/*.yaml` — adding a file there adds a test job. Image
  transfer uses artifacts, never registry tags: PRs do not write to GHCR and
  fork PRs work without extra permissions.
- `images.yml` (dispatch + schedule): the release dispatch (version input
  optional — falls back to `VERSION`; `tag` input for test builds; `push-latest`
  adds `:latest`); the daily `mainline` rebuild discovered from the repo
  manifest; pipeline `build x8` (native runners, per-arch process smoke) ->
  `manifest` merge.
- The publish path carries no compose scenarios; the released combination is
  validated by ci.yml on the `VERSION` bump PR (see Versioning).
- Planned: when the Helm chart lands in `helm/`, extend ci.yml with a
  kind-based job and add a `chart-release` job to images.yml.
- `docs-preview.yml` (PR): builds docs with Hugo Extended + Dart Sass, lints
  internal links with htmltest, and publishes per-PR previews to
  `gh-pages/pr-preview/pr-<n>/`.
- `docs-publish.yml` (push main): same build, publishes to the `gh-pages` root;
  Pages serves `https://aliyun.github.io/kvcachestore-sdk/`.

## Documentation Layout

- User-facing documentation lives in `docs/`.
- Design and architecture specs live in `specs/`.
- Keep documentation and specs colocated with this repository unless a separate site or repo is explicitly required.

## Versioning

- `VERSION` is the single source of the base package version: PR CI builds from it,
  and a release dispatch reads it when the `version` input is left empty.
- Moving to a new release: confirm the packages exist in the signed repo, bump
  `VERSION` in a PR, then run the release dispatch.
- The daily `mainline` build discovers the newest release from the repo manifest
  and does not wait for `VERSION` bumps.

## BOM Maintenance

- Maintain one aligned set of KVCS, Mooncake, vLLM and SGLang versions per
  `bom/YYYY.MM/` directory on `main`. The first release has one BOM,
  `2026.12`, with vLLM 0.34.0. Update fixes in place. Create a new dated
  directory only when another combination needs ongoing support in parallel.
- For upstream PR builds, record the optional PR number in `pr` beside the
  full commit SHA in `ref`. Build from `ref`. Keep `pr` out of the lock file
  and recipe hash so metadata corrections do not require a rebuild.
- Edit `bom.yaml` for pinned inputs and each component's `build.sh` and
  Dockerfile for version-specific steps. Keep tagging, publishing and
  multi-architecture manifest handling in the shared scripts and `build.yml`.
- Use `build.yml` to refresh `bom.lock.yaml` for the changed component or
  `all` for a new BOM or multiple changes. Review the generated image
  digests and run `python3 -B scripts/bom.py check 2026.12` for this line.
- Test the locked images with `integration-test.yml`. Keep `verification`
  pending until end-to-end tests cover the full combination by digest,
  then record the report URL. See [BOM builds](bom/README.md).

## Commit & Pull Request Guidelines

- Write code, comments, and user-facing messages in English.
- Use short, lowercase, one-line messages with a scope prefix: `docker: ...`, `docs: ...`. No trailers or sign-off footers.
- PRs must state what changed, the verification performed (image build + smoke output).
