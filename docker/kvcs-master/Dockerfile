# kvcs-master control-plane server image (open-source distribution).
#
# Binary and config come from the public signed KVCacheStore APT repo
# (deb kvcs-master); no source checkout is needed. The deb ships /usr/bin/kvcs-master
#
# and /etc/kvcs/master.yaml.
#
# Build: docker buildx build -t kvcs-master:0.8.0 \
#           --build-arg KVCS_VERSION=0.8.0 docker/kvcs-master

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
    apt-get install -y --no-install-recommends "kvcs-master=${KVCS_VERSION}"; \
    rm -rf /var/lib/apt/lists/*

# Layout: logs /var/log/kvcs/master, workdir /var/lib/kvcs
RUN mkdir -p /etc/kvcs /var/lib/kvcs /var/log/kvcs/master /var/run/kvcs

WORKDIR /var/lib/kvcs
# No CMD: with an explicit -config a missing file is fatal and would block env-var startup.
# -config defaults to /etc/kvcs/master.yaml — mounted means read, absent means KVCS_* + code defaults only.
ENTRYPOINT ["/usr/bin/kvcs-master"]
