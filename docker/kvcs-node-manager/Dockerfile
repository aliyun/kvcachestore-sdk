# kvcs-node-manager server image (open-source distribution).
#
# Binary and config come from the public signed KVCacheStore APT repo
# (deb kvcs-node-manager); no source checkout is needed. The deb ships
#
# /usr/bin/kvcs-node-manager and /etc/kvcs/efc.yaml.
#
# Build: docker buildx build -t kvcs-node-manager:0.8.0 \
#           --build-arg KVCS_VERSION=0.8.0 docker/kvcs-node-manager

ARG BASE_IMAGE=ubuntu:24.04
FROM ${BASE_IMAGE}

ARG KVCS_VERSION=0.8.0
ARG KVCS_REPO_URL=https://kvcachestore.oss-cn-hangzhou.aliyuncs.com
ARG KVCS_GPG_KEY_URL=${KVCS_REPO_URL}/gpg/kvcachestore-release.asc

RUN set -e; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates curl; \
    rm -rf /var/lib/apt/lists/*; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL --retry 3 "$KVCS_GPG_KEY_URL" \
        -o /etc/apt/keyrings/kvcachestore-release.asc; \
    echo "deb [signed-by=/etc/apt/keyrings/kvcachestore-release.asc] ${KVCS_REPO_URL} stable main" \
        > /etc/apt/sources.list.d/kvcs.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends "kvcs-node-manager=${KVCS_VERSION}"; \
    rm -rf /var/lib/apt/lists/*

RUN mkdir -p /etc/kvcs /var/lib/kvcs /var/log/kvcs /var/run/kvcs

WORKDIR /var/lib/kvcs
ENTRYPOINT ["/usr/bin/kvcs-node-manager"]
