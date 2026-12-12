ARG BASE_IMAGE=docker.io/vllm/vllm-openai:v0.33.0@sha256:d825baf9ce4b1b6bfc5ecc7b79880c7e6748c65a72d697ce3d47607aafa84c6e
FROM ${BASE_IMAGE}

ARG IMAGE_SOURCE
ARG VLLM_SHA
LABEL org.opencontainers.image.source=$IMAGE_SOURCE \
      org.opencontainers.image.revision=$VLLM_SHA

RUN --mount=type=bind,target=/overlay python3 - <<'PY'
from importlib.metadata import distribution
from pathlib import Path
from shutil import copyfile

overlay = Path('/overlay')
package = Path(distribution('vllm').locate_file('vllm'))
for name in (overlay / 'deleted.txt').read_text().splitlines():
    (package / name).unlink(missing_ok=True)
for source in (overlay / 'files').rglob('*.py'):
    relative = source.relative_to(overlay / 'files')
    compile(source.read_bytes(), str(relative), 'exec')
    target = package / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    copyfile(source, target)
PY
