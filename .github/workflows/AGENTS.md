# Workflow Design

All testing lives in `ci.yml`; `images.yml` is a pure artifact pipeline.
Keep cross-file design here, not in YAML comments.

## ci.yml (PR + push main)

- `lint`: shell/python syntax, secret scan, actionlint
- `build` (one job per component): builds amd64 with GHA cache and exports
  `docker save | gzip` to a per-component artifact (`image-<component>`)
- `tests` (one job per compose scenario): downloads the image artifacts,
  `docker load`s them, then runs the scenario
- Scenario protocol: if `<scenario-base>-run.sh` exists next to the compose
  file, the runner orchestrates the assertions (CI invokes it with the
  scenario path; it starts the long-running stack with `up -d --wait`, then
  starts short-lived assertion containers in order via `compose run`);
  otherwise the compose file is self-contained and
  `up --exit-code-from client` decides
- Scenarios are discovered from `docker/compose/*.yaml`: adding a file there
  adds a test job automatically
- Image transfer uses artifacts, never registry tags: PRs do not write to
  GHCR and fork PRs work without extra permissions

## images.yml (dispatch + schedule)

- Release: `workflow_dispatch`; the `version` input is optional (empty falls
  back to the `VERSION` file), `push-latest` adds `:latest`, and the `tag`
  input overrides the published tag for test builds (release tags and
  `latest` are never touched when set)
- mainline: daily schedule discovers the newest release from the signed repo
  manifest and rebuilds under the rolling tag `mainline`
- Pipeline: `build x8` (native amd64/arm64 runners push `<tagbase>-<arch>`
  tags; each carries a process-level smoke on the native runner) ->
  `manifest` (imagetools merge into `<version>`/`latest`/`mainline`) ->
  `dockerhub` (skopeo sync, enabled via `vars.DOCKERHUB_ENABLED` plus secrets)
- The publish path carries no compose scenarios: the published image x chart
  combination is validated by ci.yml on the VERSION bump PR

## Release discipline

- Releases go through a `VERSION` bump PR (which validates the combination in
  ci.yml), then a dispatch that reads `VERSION`
- The dispatch `version` override is for test tags only
- `mainline` is a rolling tag: broken builds surface as failed Actions runs

## Planned: Helm

When the Helm chart lands in `helm/`, extend ci.yml with a kind-based job
(download image artifacts -> `docker load` -> `kind load` -> `helm install`
-> rollout status -> in-Pod client smoke) and add a `chart-release` job to
images.yml (package with `version = VERSION`, publish as an OCI chart).
