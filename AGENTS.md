# Repository Guidelines

## Workflow Design

All testing lives in `ci.yml`; `images.yml` is a pure artifact pipeline.

- `ci.yml` (PR + push main): lint; per-component image builds exported as
  artifacts (`docker save | gzip`); one test job per compose scenario in
  `docker/compose/`. A scenario may pair `<scenario>.yaml` with
  `<scenario>-run.sh`, which starts the long-running stack and runs the
  assertion containers in order; otherwise the compose file is self-contained
  and `up --exit-code-from client` decides. Scenarios are discovered from
  `docker/compose/*.yaml` — adding a file there adds a test job. Image
  transfer uses artifacts, never registry tags: PRs do not write to GHCR and
  fork PRs work without extra permissions.
- `images.yml` (dispatch + schedule): the release dispatch (version input
  optional — falls back to `VERSION`; `tag` input for test builds; `push-latest`
  adds `:latest`); the daily `mainline` rebuild discovered from the repo
  manifest; pipeline `build x8` (native runners, per-arch process smoke) ->
  `manifest` merge; image mirroring to external registries lives in
  `image-sync.yml`.
- `image-sync.yml` (workflow_run + dispatch): mirrors GHCR (canonical) to
  external registries — Docker Hub `docker.io/aliyun-kvcs/<component>:<tag>`
  today, ACR planned. Add/update only, never delete. Synced tags are the
  public-safe subset (`x.y.z`, `latest`, `mainline`); test tags and per-arch
  suffix tags never sync — only the merged multi-arch index. Runs after a
  successful `docker-images` run on the default branch plus manual dispatch
  (default branch only) for backfill; digest comparison makes reruns
  idempotent, and per-tag failures are isolated so one bad tag does not
  block the rest (`skopeo copy --all`; the job fails at the end). Enabled
  via `vars.DOCKERHUB_ENABLED` plus
  `DOCKERHUB_USERNAME`/`DOCKERHUB_TOKEN` secrets.
- The publish path carries no compose scenarios; the released combination is
  validated by ci.yml on the `VERSION` bump PR (see Versioning).
- Planned: when the Helm chart lands in `helm/`, extend ci.yml with a
  kind-based job and add a `chart-release` job to images.yml.

## Versioning

- `VERSION` is the single source of the base package version: PR CI builds from it,
  and a release dispatch reads it when the `version` input is left empty.
- Moving to a new release: confirm the packages exist in the signed repo, bump
  `VERSION` in a PR, then run the release dispatch.
- The daily `mainline` build discovers the newest release from the repo manifest
  and does not wait for `VERSION` bumps.

## Commit & Pull Request Guidelines

- Write code, comments, and user-facing messages in English.
- Use short, lowercase, one-line messages with a scope prefix: `docker: ...`, `docs: ...`. No trailers or sign-off footers.
- PRs must state what changed, the verification performed (image build + smoke output).
