# Repository Guidelines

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
