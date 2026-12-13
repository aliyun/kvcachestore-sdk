ARG BASE_IMAGE
FROM ${BASE_IMAGE}

ARG IMAGE_SOURCE
ARG VLLM_SHA
LABEL org.opencontainers.image.source=$IMAGE_SOURCE \
      org.opencontainers.image.revision=$VLLM_SHA

ARG MOONCAKE_WHEEL_VERSION
RUN --mount=type=bind,target=/overlay \
    if [ -n "$MOONCAKE_WHEEL_VERSION" ]; then \
        UV_COMPILE_BYTECODE=0 uv pip install --system --no-cache --no-index --no-deps --find-links /overlay/wheels \
            "mooncake-transfer-engine-cuda13==$MOONCAKE_WHEEL_VERSION"; \
    fi

RUN --mount=type=bind,target=/overlay \
    package="$(python3 -c 'from importlib.metadata import distribution; print(distribution("vllm").locate_file("vllm"))')" \
    && tar -xOf /overlay/changes.tar deleted.txt > /tmp/vllm-deleted.txt \
    && while IFS= read -r path; do rm -f "$package/$path"; done < /tmp/vllm-deleted.txt \
    && tar -xf /overlay/changes.tar --strip-components=1 -C "$package" \
    && rm /tmp/vllm-deleted.txt
