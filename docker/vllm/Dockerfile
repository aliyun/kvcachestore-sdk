ARG BASE_IMAGE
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
