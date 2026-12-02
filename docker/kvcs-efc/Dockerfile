# kvcs-efc data-plane server image.
#
# Installed from the public signed package repository
# (deb https://kvcachestore.oss-cn-hangzhou.aliyuncs.com stable main). The
# kvcs-efc deb ships all binaries plus /etc/kvcs/efc.yaml and efc-build-info;
# postinstall is non-systemd-safe, so container installs work.
#
# Build: docker buildx build -t kvcs-efc:0.8.0 \
#           --build-arg KVCS_VERSION=0.8.0 docker/kvcs-efc

ARG BASE_IMAGE=ubuntu:24.04
FROM ${BASE_IMAGE}

ARG KVCS_VERSION=0.8.0
ARG KVCS_ILOGTAIL_VERSION=0.4.5
ARG KVCS_REPO_URL=https://kvcachestore.oss-cn-hangzhou.aliyuncs.com
ARG KVCS_GPG_KEY_URL=${KVCS_REPO_URL}/gpg/kvcachestore-release.asc
# ── Base layer: download + ops tooling ──
RUN set -e; \
    export DEBIAN_FRONTEND=noninteractive; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        ca-certificates curl jq less vim net-tools iproute2 procps strace \
        python3 python3-pip dmsetup; \
    rm -rf /var/lib/apt/lists/*

# ── KVCacheStore APT repo + signed release packages ──
RUN set -e; \
    export DEBIAN_FRONTEND=noninteractive; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL --retry 3 "$KVCS_GPG_KEY_URL" \
        -o /etc/apt/keyrings/kvcachestore-release.asc; \
    echo "deb [signed-by=/etc/apt/keyrings/kvcachestore-release.asc] ${KVCS_REPO_URL} stable main" \
        > /etc/apt/sources.list.d/kvcs.list; \
    apt-get update; \
    apt-get install -y --no-install-recommends \
        "kvcs-efc=${KVCS_VERSION}" \
        "kvcs-ilogtail=${KVCS_ILOGTAIL_VERSION}"; \
    rm -rf /var/lib/apt/lists/*; \
    mkdir -p /usr/share/kvcs/ilogtail; \
    cp /usr/local/bin/kvcs-ilogtail/config.json /usr/share/kvcs/ilogtail/config.json



# ── Image assets (not in the deb: entrypoint / disk-init / smoke test) ──
# No baked config: everything defaults to KVCS_* env vars; the EFC_CONFIG escape
# hatch accepts a yaml you mount yourself (see docker-entrypoint.sh).
RUN mkdir -p /etc/kvcs /usr/share/kvcs/tests \
    /var/lib/kvcs /var/lib/kvcs-efc /var/log/kvcs /var/run/kvcs
# kvcs-disk-init: prefer the packaged version when the deb ships one;
# the repo copy is only a fallback until then.
COPY disk-init.py /tmp/kvcs-disk-init.repo
RUN if [ -f /usr/bin/kvcs-disk-init ]; then \
        echo "kvcs-disk-init provided by the package; repo copy ignored"; \
    else \
        install -m 0755 /tmp/kvcs-disk-init.repo /usr/bin/kvcs-disk-init; \
    fi && rm -f /tmp/kvcs-disk-init.repo
COPY smoketest.py       /usr/share/kvcs/tests/
COPY docker-entrypoint.sh /usr/local/bin/
RUN chmod +x /usr/local/bin/docker-entrypoint.sh \
    /usr/share/kvcs/tests/smoketest.py


WORKDIR /var/lib/kvcs
ENTRYPOINT ["/usr/local/bin/docker-entrypoint.sh"]
