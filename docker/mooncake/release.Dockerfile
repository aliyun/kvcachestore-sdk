# syntax=docker/dockerfile:1.7
FROM ubuntu:22.04 AS base
ARG TARGETARCH
ARG KVCS_VERSION=0.6.0
# The signed APT index omits the Debian archive revision.
ARG KVCS_APT_VERSION=0.6.0-1
ENV DEBIAN_FRONTEND=noninteractive PIP_NO_CACHE_DIR=1
RUN test "$KVCS_VERSION" = 0.6.0 && test "$KVCS_APT_VERSION" = 0.6.0-1 && \
    test "$(dpkg --print-architecture)" = "$TARGETARCH" && \
    apt-get update && apt-get install -y --no-install-recommends ca-certificates curl software-properties-common gpg-agent && \
    add-apt-repository -y ppa:deadsnakes/ppa && \
    install -d /etc/apt/keyrings && \
    curl -fsSL https://kvcachestore.oss-cn-hangzhou.aliyuncs.com/gpg/kvcachestore-release.asc -o /etc/apt/keyrings/kvcachestore-release.asc && \
    printf '%s\n' "deb [arch=${TARGETARCH} signed-by=/etc/apt/keyrings/kvcachestore-release.asc] https://kvcachestore.oss-cn-hangzhou.aliyuncs.com stable main" > /etc/apt/sources.list.d/kvcachestore.list && \
    apt-get update && apt-get install -y --no-install-recommends python3.12 python3.12-venv libkvcs=${KVCS_VERSION} libnuma1 libibverbs1 librdmacm1 libcurl4 libjsoncpp25 libgoogle-glog0v5 libgflags2.2 libssl3 liburing2 libzstd1 libxxhash0 libyaml-cpp0.7 && \
    test "$(dpkg-query -W -f '${Version}' libkvcs)" = "$KVCS_APT_VERSION" && \
    python3.12 -m venv /opt/python && rm -rf /var/lib/apt/lists/*
ENV PATH=/usr/local/lib/python3.12/dist-packages/bin:/usr/local/bin:/opt/python/bin:$PATH
ENV PYTHONPATH=/usr/local/lib/python3.12/dist-packages

FROM base AS builder
ARG TARGETARCH
ARG KVCS_VERSION=0.6.0
ARG KVCS_APT_VERSION=0.6.0-1
ARG BUILD_JOBS=8
ARG MOONCAKE_SHA
ARG SDK_SHA
RUN apt-get update && apt-get install -y --no-install-recommends build-essential git pkg-config libkvcs-dev=${KVCS_VERSION} python3.12-dev libibverbs-dev librdmacm-dev libnuma-dev libcurl4-openssl-dev libjsoncpp-dev libgoogle-glog-dev libgflags-dev libssl-dev liburing-dev libzstd-dev libxxhash-dev libyaml-cpp-dev && rm -rf /var/lib/apt/lists/*
RUN python -m pip install 'cmake>=3.28,<5' ninja 'scikit-build-core>=1.0' 'pybind11>=2.13' 'nanobind>=2.13' 'numpy>=2' 'setuptools>=77' wheel build auditwheel patchelf
WORKDIR /source
COPY . .
RUN test "$(git rev-parse HEAD)" = "$MOONCAKE_SHA" && \
    test "$(dpkg-query -W -f '${Version}' libkvcs-dev)" = "$KVCS_APT_VERSION" && \
    test "$(pkg-config --modversion kvcs)" = "$KVCS_VERSION" && \
    python -m build --wheel --no-isolation --outdir /opt/unrepaired \
      -Ccmake.define.USE_CUDA=OFF -Ccmake.define.USE_TENT=OFF \
      -Ccmake.define.USE_HTTP=ON -Ccmake.define.USE_ETCD=OFF \
      -Ccmake.define.STORE_USE_ETCD=OFF -Ccmake.define.WITH_CONDUCTOR=OFF \
      -Ccmake.define.WITH_EP=OFF -Ccmake.define.WITH_PG=OFF \
      -Ccmake.define.WITH_STORE_RUST=OFF -Ccmake.define.BUILD_UNIT_TESTS=OFF \
      -Cbuild.tool-args=-j${BUILD_JOBS} && \
    case "$TARGETARCH" in amd64) wheel_arch=x86_64 ;; arm64) wheel_arch=aarch64 ;; *) exit 2 ;; esac && \
    auditwheel repair --plat "manylinux_2_35_${wheel_arch}" --wheel-dir /opt/release /opt/unrepaired/*.whl && \
    python -m build --wheel --outdir /opt/release .kvcs-delivery/connector && \
    python -m build --wheel --outdir /opt/release .kvcs-delivery/sglang-backend && \
    cp .kvcs-delivery/install.sh .kvcs-delivery/launch.sh .kvcs-delivery/launch-sglang.sh .kvcs-delivery/kv-transfer-config.json .kvcs-delivery/release_manifest.py /opt/release/ && \
    printf '%s\n' "$MOONCAKE_SHA" > /opt/release/MOONCAKE_SHA && \
    printf '%s\n' "$SDK_SHA" > /opt/release/SDK_SHA && \
    dpkg-query -W -f '${Version}\n' libkvcs-dev > /opt/release/KVCS_APT_VERSION && \
    pkg-config --modversion kvcs > /opt/release/KVCS_PC_VERSION && \
    python -c 'import json; from pathlib import Path; p=Path("/opt/release"); (p/"native-build-evidence.json").write_text(json.dumps({"checks":{"wheel_build":"passed"},"observed":{"libkvcs_dev_apt":(p/"KVCS_APT_VERSION").read_text().strip(),"libkvcs_pkg_config":(p/"KVCS_PC_VERSION").read_text().strip()}}))'

FROM base AS runtime
ARG TARGETARCH
ARG MOONCAKE_SHA
ARG SDK_SHA
ARG MOONCAKE_PR
ARG IMAGE_NAME
ARG KVCS_VERSION=0.6.0
ARG KVCS_APT_VERSION=0.6.0-1
LABEL org.opencontainers.image.source="https://github.com/aliyun/kvcachestore-sdk" \
      org.opencontainers.image.revision="$SDK_SHA" \
      io.mooncake.source.revision="$MOONCAKE_SHA"
COPY --from=builder /opt/release /opt/release
# Install real files at the unchanged workflow's smoke-glob location. Client
# plugin wheels are carried only; no framework or Torch dependencies are installed.
RUN python -m pip install --target /usr/local/lib/python3.12/dist-packages /opt/release/mooncake_transfer_engine-*.whl
RUN MOONCAKE_SHA="$MOONCAKE_SHA" SDK_SHA="$SDK_SHA" TARGETARCH="$TARGETARCH" python - <<'PY'
import importlib.metadata
import json
import os
import subprocess
import sys
from pathlib import Path
from mooncake.store import MooncakeDistributedStore

assert sys.version_info[:2] == (3, 12)
store = MooncakeDistributedStore()
assert type(store.safe_close_supported) is bool
assert callable(store.register_key_prefixes)
root = Path('/opt/release')
evidence = json.loads((root / 'native-build-evidence.json').read_text())
observed = evidence['observed']
observed['native_distribution_version'] = importlib.metadata.version('mooncake-transfer-engine')
observed['libkvcs_runtime_apt'] = subprocess.check_output(
    ['dpkg-query', '-W', '-f', '${Version}', 'libkvcs'], text=True).strip()
assert observed['libkvcs_runtime_apt'] == '0.6.0-1'
for name, executable in [('master_version', 'mooncake_master'), ('client_version', 'mooncake_client')]:
    observed[name] = subprocess.check_output([executable, '--version'], stderr=subprocess.STDOUT, text=True, timeout=30).strip()
    assert observed[name]
    evidence['checks'][name] = 'passed'
shared_objects = list(Path('/usr/local/lib/python3.12/dist-packages/mooncake').glob('_store*.so'))
assert shared_objects
for shared_object in shared_objects:
    linkage = subprocess.check_output(['ldd', str(shared_object)], text=True)
    assert 'libkvcs' in linkage and 'not found' not in linkage
assert not any((d.metadata.get('Name') or '').lower().replace('_', '-').split('-')[0]
               in {'torch', 'vllm', 'sglang'} for d in importlib.metadata.distributions())
evidence['checks'].update(native_import='passed', libkvcs_link='passed')
evidence.update(schema_version=1, mooncake_sha=os.environ['MOONCAKE_SHA'],
                sdk_sha=os.environ['SDK_SHA'], platform='linux/' + os.environ['TARGETARCH'], python='3.12')
(root / 'native-build-evidence.json').write_text(json.dumps(evidence, indent=2) + '\n')
PY
RUN python /opt/release/release_manifest.py /opt/release --stage build \
      --mooncake-sha "$MOONCAKE_SHA" --sdk-sha "$SDK_SHA" \
      --mooncake-pr "$MOONCAKE_PR" --image "$IMAGE_NAME" && \
    cd /opt/release && sha256sum --check SHA256SUMS
ENTRYPOINT ["mooncake_master"]
