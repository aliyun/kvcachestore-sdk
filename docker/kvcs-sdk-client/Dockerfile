# kvcs-sdk-client — mock client container image (open-source distribution).
#
# Purpose: simulate a KVCacheStore business container. Inside the container you can
# drive the data/control plane with kvcs_cli or import kvcs directly, talking to the
#
# EFC sidecar in the same Pod or the node-local data plane.
#
# Contents:
#   - kvcs_cli: kvcs-efc deb from the APT repo (the SDK tarball ships no CLI;
#     the deb is its only release channel)
#
#   - Python SDK sources + libkvcs.so: SDK tarball (sdk/kvcs-sdk-<V>-<arch>.tar.gz)
#
# Build: docker buildx build -t kvcs-sdk-client:0.8.0 \
#           --build-arg KVCS_VERSION=0.8.0 docker/kvcs-sdk-client
# build context = docker/kvcs-sdk-client/

ARG BASE_IMAGE=ubuntu:24.04
FROM ${BASE_IMAGE}

ARG TARGETARCH
ARG KVCS_VERSION=0.8.0
ARG KVCS_REPO_URL=https://kvcachestore.oss-cn-hangzhou.aliyuncs.com
ARG KVCS_GPG_KEY_URL=${KVCS_REPO_URL}/gpg/kvcachestore-release.asc

# python3 is the Python SDK runtime; the rest is a minimal debugging set (sockets, processes, connectivity).
RUN set -e; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        python3 ca-certificates curl procps iproute2 net-tools less; \
    rm -rf /var/lib/apt/lists/*

# kvcs_cli (data/control-plane CLI) comes from the signed APT repo
RUN set -e; \
    export DEBIAN_FRONTEND=noninteractive; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL --retry 3 "$KVCS_GPG_KEY_URL" \
        -o /etc/apt/keyrings/kvcachestore-release.asc; \
    echo "deb [signed-by=/etc/apt/keyrings/kvcachestore-release.asc] ${KVCS_REPO_URL} stable main" \
        > /etc/apt/sources.list.d/kvcs.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends "kvcs-efc=${KVCS_VERSION}"; \
    rm -rf /var/lib/apt/lists/*

# Python SDK (sources on PYTHONPATH, no wheel install) and libkvcs.so come from the SDK tarball.
# Extract only the members the image needs: python/ and lib/.
RUN set -e; \
    case "$TARGETARCH" in \
        amd64) tar_arch=x86_64 ;; \
        arm64) tar_arch=aarch64 ;; \
        *) echo "ERROR: unsupported TARGETARCH: ${TARGETARCH:-<unset>}" >&2; exit 1 ;; \
    esac; \
    mkdir -p /opt/kvcs-sdk; \
    curl -fsSL --retry 3 \
        "$KVCS_REPO_URL/sdk/kvcs-sdk-${KVCS_VERSION}-${tar_arch}.tar.gz" \
        | tar xz -C /opt/kvcs-sdk --strip-components=1 \
            "kvcs-sdk-${KVCS_VERSION}/python" "kvcs-sdk-${KVCS_VERSION}/lib"; \
    cp -L /opt/kvcs-sdk/lib/libkvcs.so /usr/local/lib/; \
    rm -rf /opt/kvcs-sdk/lib; \
    # python/kvcs/libkvcs.so is a wheel-packaging leftover; standardize on /usr/local/lib
    rm -f /opt/kvcs-sdk/python/kvcs/libkvcs.so; \
    ldconfig

COPY client-smoke.sh /usr/local/bin/kvcs-client-smoke
RUN chmod +x /usr/local/bin/kvcs-client-smoke

# Socket path matches the EFC default; KVCS_SKIP_SHM_CHECK is mandatory in containers
# (/dev/shm is a lazily-allocated tmpfs; the SDK capacity precheck misreads it). No flags needed in business code.
ENV KVCS_GRPC_SOCKET=/var/run/kvcs/efc-grpc.sock \
    KVCS_SKIP_SHM_CHECK=1 \
    KVCS_LIB_PATH=/usr/local/lib/libkvcs.so \
    PYTHONPATH=/opt/kvcs-sdk/python

WORKDIR /opt/kvcs-sdk
# Business-container shape: stay resident for kubectl exec / docker exec to run CLI and SDK;
# or docker run <image> kvcs-client-smoke for a direct self-check.
CMD ["sleep", "infinity"]
