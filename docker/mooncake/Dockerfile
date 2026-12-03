# mooncake — Mooncake Store with KVCS (KVCacheStore) low-level adapter.
#
# Builds Mooncake from upstream source with the KVCS SDK linked in, producing
# a runtime image with mooncake_master, mooncake_client, and Python bindings.
#
# CPU-only build (no CUDA/EP/conductor). For GPU transfer engine, use Mooncake's
# upstream Dockerfile and add the SDK via PKG_CONFIG_PATH.
#
# Build: docker buildx build -t ghcr.io/aliyun/kvcs/mooncake:0.8.0 \
#           --build-arg KVCS_VERSION=0.8.0 \
#           --build-arg MOONCAKE_REF=main \
#           docker/mooncake
#
# Run master:  docker run ... mooncake_master --enable_http_metadata_server=true
# Run client:  docker run ... mooncake_client --master_server_address=<addr>:50051

# --- Stage: builder ---
FROM ubuntu:24.04 AS builder

ARG MOONCAKE_REF=main
ARG MOONCAKE_REPO=https://github.com/kvcache-ai/Mooncake.git
ARG KVCS_VERSION=0.8.0
ARG KVCS_REPO_URL=https://kvcachestore.oss-accelerate.aliyuncs.com
ARG BUILD_JOBS=8

ENV DEBIAN_FRONTEND=noninteractive

# Build dependencies (subset of Mooncake's dependencies.sh for CPU-only store)
RUN sed -i 's|archive.ubuntu.com|mirrors.aliyun.com|g; s|security.ubuntu.com|mirrors.aliyun.com|g' \
        /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null || true; \
    apt-get update && apt-get install -y --no-install-recommends \
        build-essential cmake ninja-build git wget ca-certificates pkg-config \
        libgoogle-glog-dev libgflags-dev libjsoncpp-dev libunwind-dev libnuma-dev \
        libpython3-dev python3-pip libssl-dev libyaml-cpp-dev libcurl4-openssl-dev \
        libhiredis-dev liburing-dev libjemalloc-dev libmsgpack-dev libzmq3-dev \
        libzstd-dev libasio-dev libxxhash-dev \
        libgrpc-dev libgrpc++-dev libprotobuf-dev protobuf-compiler-grpc \
        libibverbs-dev \
    && rm -rf /var/lib/apt/lists/*

# KVCS SDK
RUN set -e; \
    arch="$(uname -m)"; \
    case "$arch" in x86_64) tag=x86_64;; aarch64) tag=aarch64;; *) echo "unsupported arch: $arch"; exit 1;; esac; \
    wget -q "${KVCS_REPO_URL}/sdk/kvcs-sdk-${KVCS_VERSION}-${tag}.tar.gz" -O /tmp/kvcs-sdk.tar.gz; \
    mkdir -p /opt/kvcs-sdk; \
    tar xzf /tmp/kvcs-sdk.tar.gz -C /opt/kvcs-sdk; \
    mv "/opt/kvcs-sdk/kvcs-sdk-${KVCS_VERSION}" "/opt/kvcs-sdk/${KVCS_VERSION}"; \
    ln -sfnT "/opt/kvcs-sdk/${KVCS_VERSION}" /opt/kvcs-sdk/latest; \
    rm -f /tmp/kvcs-sdk.tar.gz

ENV PKG_CONFIG_PATH=/opt/kvcs-sdk/latest/C \
    LD_LIBRARY_PATH=/opt/kvcs-sdk/latest/lib

# Clone and build Mooncake
WORKDIR /workspace
RUN set -e; \
    git clone --depth 1 --branch "${MOONCAKE_REF}" "${MOONCAKE_REPO}" mooncake; \
    cd mooncake; \
    git submodule update --init; \
    mkdir -p build && cd build; \
    cmake -G Ninja .. \
        -DBUILD_UNIT_TESTS=OFF \
        -DUSE_HTTP=ON \
        -DUSE_ETCD=OFF \
        -DUSE_CUDA=OFF \
        -DWITH_EP=OFF \
        -DWITH_CONDUCTOR=OFF \
        -DSTORE_USE_ETCD=OFF \
        -DPython3_EXECUTABLE=python3 \
        -DCMAKE_BUILD_TYPE=Release \
        2>&1 | tee /tmp/cmake.log; \
    grep -q "KVCS SDK.*found" /tmp/cmake.log \
        || { echo "FATAL: KVCS SDK not detected by cmake"; exit 1; }; \
    cmake --build . --parallel "${BUILD_JOBS}"

# Collect artifacts
RUN set -e; \
    mkdir -p /artifacts/bin /artifacts/python; \
    find build -type f \( -name mooncake_master -o -name mooncake_client \) \
        -exec cp {} /artifacts/bin/ \; && \
    so=$(find build -name "_store*.so" | head -1) && \
    pkgdir=$(dirname "$so") && \
    cp -a "$pkgdir" /artifacts/python/mooncake && \
    ls -la /artifacts/bin/ /artifacts/python/mooncake/

# --- Stage: runtime ---
FROM ubuntu:24.04

ARG KVCS_VERSION=0.8.0

ENV DEBIAN_FRONTEND=noninteractive

RUN sed -i 's|archive.ubuntu.com|mirrors.aliyun.com|g; s|security.ubuntu.com|mirrors.aliyun.com|g' \
        /etc/apt/sources.list.d/ubuntu.sources 2>/dev/null || true; \
    apt-get update && apt-get install -y --no-install-recommends \
        python3 ca-certificates libgoogle-glog0v6 libgflags2.2 libjsoncpp26 \
        libyaml-cpp0.7 libcurl4t64 libhiredis1.1.0 libjemalloc2 \
        libzmq5 libzstd1 libibverbs1 libnuma1 \
    && rm -rf /var/lib/apt/lists/*

# KVCS SDK runtime (libkvcs.so)
COPY --from=builder /opt/kvcs-sdk/${KVCS_VERSION}/lib/libkvcs.so* /usr/local/lib/
RUN ldconfig

# Mooncake binaries
COPY --from=builder /artifacts/bin/mooncake_master /usr/local/bin/
COPY --from=builder /artifacts/bin/mooncake_client /usr/local/bin/

# Python bindings
COPY --from=builder /artifacts/python/mooncake /usr/lib/python3/dist-packages/mooncake

# Verify
RUN set -e; \
    mooncake_master --help 2>&1 | head -1; \
    python3 -c "from mooncake.store import MooncakeDistributedStore; print('python-bindings-ok')" && \
    grep -a -c kvcs_ll /usr/local/bin/mooncake_client >/dev/null \
        || { echo "FATAL: kvcs_ll not found in mooncake_client"; exit 1; }
