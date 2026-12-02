#!/bin/bash
# kvcs-efc container entrypoint — prepare the environment, then start the EFC server
set -e

BACKEND="${KVCS_BACKEND:-disk}"
if [ -n "${KVCS_DATA_DIR:-}" ]; then
    DATA_DIR="$KVCS_DATA_DIR"
elif [ "$BACKEND" = "tmpfs" ]; then
    DATA_DIR="/dev/shm/kvcs-data"
else
    DATA_DIR="/apsarapangu/"
fi
LOOPS=()
EFC_DISKS=()
TMPFS_MOUNTED=false
FS_DIRS="${KVCS_FS_DIRS:-}"
ILOGTAIL_DIR="/usr/local/bin/kvcs-ilogtail"
ILOGTAIL_SOURCE_DIR="/usr/share/kvcs/ilogtail"
ILOGTAIL_BIN="$ILOGTAIL_DIR/kvcs-ilogtail"
ILOGTAIL_ENABLED="${KVCS_ILOGTAIL_ENABLED:-false}"
if [ -n "${KVCS_DISKS:-}" ]; then
    IFS=',' read -ra EFC_DISKS <<< "$KVCS_DISKS"
fi

validate_hostname() {
    local hostname="$1" label
    [ -n "$hostname" ] && [ "${#hostname}" -le 253 ] || return 1
    [[ "$hostname" =~ ^[A-Za-z0-9.-]+$ ]] || return 1
    case "$hostname" in
        .*|*.|*..*) return 1 ;;
    esac
    IFS='.' read -ra labels <<< "$hostname"
    for label in "${labels[@]}"; do
        [ "${#label}" -le 63 ] || return 1
        [[ "$label" =~ ^[A-Za-z0-9]([A-Za-z0-9-]*[A-Za-z0-9])?$ ]] || return 1
    done
}

validate_http_address() {
    local address="$1" hostname
    case "$address" in
        http://*) hostname="${address#http://}" ;;
        https://*) hostname="${address#https://}" ;;
        *) return 1 ;;
    esac
    validate_hostname "$hostname"
}

configure_ilogtail() {
    case "$ILOGTAIL_ENABLED" in
        true) ;;
        false)
            echo "ilogtail disabled by KVCS_ILOGTAIL_ENABLED=false"
            return
            ;;
        *)
            echo "ERROR: KVCS_ILOGTAIL_ENABLED must be true or false" >&2
            exit 1
            ;;
    esac

    local region="${KVCS_ILOGTAIL_REGION:-}"
    local config_server_address="${KVCS_ILOGTAIL_CONFIG_SERVER_ADDRESS:-}"
    local endpoint="${KVCS_ILOGTAIL_ENDPOINT:-}"
    local aliuid="${KVCS_ILOGTAIL_ALIUID:-}"
    local user_defined_id="${KVCS_ILOGTAIL_USER_DEFINED_ID:-}"

    [[ "$region" =~ ^[a-z0-9]+(-[a-z0-9]+)*$ ]] && [ "${#region}" -le 63 ] || {
        echo "ERROR: KVCS_ILOGTAIL_REGION is required and must be a lowercase region name" >&2
        exit 1
    }
    validate_http_address "$config_server_address" || {
        echo "ERROR: KVCS_ILOGTAIL_CONFIG_SERVER_ADDRESS is required and must be an HTTP(S) hostname without port or path" >&2
        exit 1
    }
    validate_hostname "$endpoint" || {
        echo "ERROR: KVCS_ILOGTAIL_ENDPOINT is required and must be a hostname without scheme, port, or path" >&2
        exit 1
    }
    [[ "$aliuid" =~ ^[0-9]{16}$ ]] || {
        echo "ERROR: KVCS_ILOGTAIL_ALIUID is required and must contain exactly 16 digits" >&2
        exit 1
    }
    [[ "$user_defined_id" =~ ^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$ ]] || {
        echo "ERROR: KVCS_ILOGTAIL_USER_DEFINED_ID is required and must contain 1-128 safe characters" >&2
        exit 1
    }
    [ "${KVCS_LOG_OUTPUT:-file}" = file ] || {
        echo "ERROR: KVCS_LOG_OUTPUT must be file while ilogtail is enabled" >&2
        exit 1
    }
    [ "${KVCS_LOG_DIR:-/var/log/kvcs/server}" = /var/log/kvcs/server ] || {
        echo "ERROR: KVCS_LOG_DIR must be /var/log/kvcs/server while ilogtail is enabled" >&2
        exit 1
    }

    mkdir -p "$ILOGTAIL_DIR/user_config.d" "$ILOGTAIL_DIR/user_yaml_config.d"
    cp "$ILOGTAIL_SOURCE_DIR/config.json" "$ILOGTAIL_DIR/config.json.tmp"
    jq --arg config_server_address "$config_server_address" \
        --arg region "$region" --arg endpoint "$endpoint" \
        '.config_server_address = $config_server_address
         | .data_server_list[0].cluster = $region
         | .data_server_list[0].endpoint = $endpoint' \
        "$ILOGTAIL_DIR/config.json.tmp" > "$ILOGTAIL_DIR/config.json.new"
    mv "$ILOGTAIL_DIR/config.json.new" "$ILOGTAIL_DIR/config.json"
    rm -f "$ILOGTAIL_DIR/config.json.tmp"
    printf '%s\n' "$user_defined_id" > "$ILOGTAIL_DIR/user_defined_id"
    rm -rf "$ILOGTAIL_DIR/users"
    mkdir -m 0755 "$ILOGTAIL_DIR/users"
    touch "$ILOGTAIL_DIR/users/$aliuid"
    chmod 0644 "$ILOGTAIL_DIR/config.json" "$ILOGTAIL_DIR/user_defined_id" \
        "$ILOGTAIL_DIR/users/$aliuid"
}

configure_ilogtail

# ── disk backend only: loop devices + raw block device preparation ──
if [ "$BACKEND" = "disk" ]; then

# ── Skip local loop creation when raw block devices are passed through (e.g. K8s hostPath) ──
if [ ${#EFC_DISKS[@]} -gt 0 ]; then
    echo "Using configured external block devices:"
    for d in "${EFC_DISKS[@]}"; do
        [ -b "$d" ] || { echo "ERROR: configured disk is not a block device: $d"; exit 1; }
        ls -l "$d"
    done
else

# ── Make sure enough loop device nodes exist ──
for n in $(seq 0 15); do
    [ -e "/dev/loop$n" ] || mknod -m 0660 "/dev/loop$n" b 7 "$n" 2>/dev/null || true
done
echo "loop devices: $(ls /dev/loop* 2>/dev/null | wc -w) nodes"
losetup -a 2>/dev/null || true

# /dev is a tmpfs inside the container without udev: minor numbers allocated by
# loop-control (common when host loops are taken by other containers) may lack a node
# here and losetup fails with ENOENT. mknod on demand, retry to tolerate races.
attach_loop() {
    _img="$1"
    for _ in 1 2 3 4 5; do
        _dev=$(losetup -f 2>/dev/null) || _dev=""
        [ -n "$_dev" ] || return 1
        [ -e "$_dev" ] || mknod -m 0660 "$_dev" b 7 "${_dev#/dev/loop}" 2>/dev/null || true
        if losetup --direct-io "$_dev" "$_img" 2>/dev/null \
            || losetup "$_dev" "$_img" 2>/dev/null; then
            echo "$_dev"
            return 0
        fi
    done
    return 1
}

# ── Clean up leftovers from a previous run of this container ──
CONTAINER_ID=$(hostname)
DISK_DIR="/var/lib/kvcs-efc/disks/${CONTAINER_ID}"
for f in "${DISK_DIR}"/*.img; do
    [ -f "$f" ] && losetup -d "$f" 2>/dev/null || true
done
rm -rf "$DISK_DIR"

# ── Create 2 raw block devices (size via KVCS_DISK_SIZE, default 20G) ──
DISK_SIZE="${KVCS_DISK_SIZE:-20G}"
mkdir -p "$DISK_DIR"
SPDK_FS_TOOL="/usr/bin/spdk_fs_tool"
for i in 1 2; do
    SPARSE="${DISK_DIR}/kvcs-disk${i}.img"
    truncate -s "$DISK_SIZE" "$SPARSE"
    LOOP=$(attach_loop "$SPARSE") || {
        echo "failed to attach loop device for $SPARSE" >&2
        exit 1
    }
    LOOPS+=("$LOOP")
    LOOP_NAME=$(basename "$LOOP")
    (echo 1 > "/sys/block/${LOOP_NAME}/loop/dio") 2>/dev/null || true
    MAJ_MIN=$(stat -c '%t:%T' "$LOOP")
    MAJ=$(printf '%d' "0x${MAJ_MIN%%:*}")
    MIN=$(printf '%d' "0x${MAJ_MIN##*:}")
    mknod -m 0660 "/dev/kvcs-disk${i}" b "$MAJ" "$MIN"
    EFC_DISKS+=("/dev/kvcs-disk${i}")
    echo "Created /dev/kvcs-disk${i} (block $MAJ:$MIN, $DISK_SIZE)"
    (
        cd /var/lib/kvcs
        "$SPDK_FS_TOOL" --format --addr="/dev/kvcs-disk${i}" --access_mode=2 \
            --alloc_block_size=256 --partition=0 --force --enable_lvm_start 2>&1
    ) || true
    echo "Formatted ephemeral /dev/kvcs-disk${i}"
done

fi  # EXTERNAL_DISKS

# ── If KVCS_BAD_DISK is set, replace that disk with a dm-error device ──
if [ -n "${KVCS_BAD_DISK:-}" ]; then
    echo ""
    echo "=== Injecting bad disk: /dev/kvcs-${KVCS_BAD_DISK} -> dm-error ==="
    dmsetup remove "${KVCS_BAD_DISK}-bad" 2>/dev/null || true
    SECTORS=$(blockdev --getsz "/dev/kvcs-${KVCS_BAD_DISK}")
    dmsetup create "${KVCS_BAD_DISK}-bad" --table "0 $SECTORS error"
    DM_MAJ=$(dmsetup info -c --noheadings -o major "${KVCS_BAD_DISK}-bad")
    DM_MIN=$(dmsetup info -c --noheadings -o minor "${KVCS_BAD_DISK}-bad")
    rm -f "/dev/kvcs-${KVCS_BAD_DISK}"
    mknod -m 0660 "/dev/kvcs-${KVCS_BAD_DISK}" b "$DM_MAJ" "$DM_MIN"
    echo "Replaced /dev/kvcs-${KVCS_BAD_DISK} with dm-error (block $DM_MAJ:$DM_MIN)"
fi

fi  # BACKEND = disk

# ── tmpfs backend only: separate size-limited mount (not the comm /dev/shm) ──
if [ "$BACKEND" = "tmpfs" ]; then
    CAPACITY_BYTES="${KVCS_CAPACITY_BYTES:-}"
    [[ "$CAPACITY_BYTES" =~ ^[1-9][0-9]*$ ]] &&
        [ "${#CAPACITY_BYTES}" -le 18 ] ||
        { echo "ERROR: KVCS_CAPACITY_BYTES must be a positive integer of at most 18 digits"; exit 1; }
    case "$DATA_DIR" in
        /*) ;;
        *)
            echo "ERROR: tmpfs data_dir must be absolute: $DATA_DIR"
            exit 1
            ;;
    esac
    case "$DATA_DIR" in
        /|/dev/shm|/dev/shm/)
            echo "ERROR: tmpfs data_dir must be a dedicated nested mount, got $DATA_DIR"
            exit 1
            ;;
        *"/../"*|*/..|*"/./"*|*/.)
            echo "ERROR: tmpfs data_dir cannot contain . or .. path components: $DATA_DIR"
            exit 1
            ;;
    esac
    [ ! -L "$DATA_DIR" ] ||
        { echo "ERROR: tmpfs data_dir must not be a symlink: $DATA_DIR"; exit 1; }
    mkdir -p "$DATA_DIR"
    DATA_DIR=$(cd -P "$DATA_DIR" && pwd -P)
    case "$DATA_DIR" in
        /|/dev/shm)
            echo "ERROR: tmpfs data_dir resolves to shared parent $DATA_DIR"
            exit 1
            ;;
    esac
    if ! mountpoint -q "$DATA_DIR"; then
        [ -z "$(find "$DATA_DIR" -mindepth 1 -maxdepth 1 -print -quit)" ] ||
            { echo "ERROR: refusing to mount tmpfs over non-empty $DATA_DIR"; exit 1; }
        mount -t tmpfs -o "size=${CAPACITY_BYTES},mode=0750,nodev,nosuid,noexec" \
            kvcs-tmpfs "$DATA_DIR"
        TMPFS_MOUNTED=true
    fi
fi

# ── fs backend only: prepare the configured persistent directories ──
if [ "$BACKEND" = "fs" ]; then
    FS_DIRS="${FS_DIRS:-/mnt/fs0,/mnt/fs1}"
    export KVCS_FS_DIRS="$FS_DIRS"
    IFS=',' read -ra FS_DIR_LIST <<< "$FS_DIRS"
    for m in "${FS_DIR_LIST[@]}"; do
        [ -n "$m" ] || continue
        mkdir -p "$m"
        echo "Created FS storage directory: $m"
    done
fi

# ── On exit: release loop devices + clean up files ──
cleanup() {
    echo ""
    if [ "$TMPFS_MOUNTED" = true ]; then
        umount "$DATA_DIR" 2>/dev/null || true
    fi
    echo "Detaching loop devices..."
    for L in "${LOOPS[@]}"; do
        losetup -d "$L" 2>/dev/null && echo "  detached $L" || true
    done
    [ -z "${DISK_DIR:-}" ] || rm -rf "$DISK_DIR"
    echo "Cleanup done."
}

# Trap SIGINT (Ctrl+C) / SIGTERM (docker stop)
# No exec: keep the shell as PID 1 so it receives signals and runs cleanup
on_signal() {
    pkill -x kvcs_efc_server 2>/dev/null || true
    cleanup
    exit 0
}
trap on_signal SIGINT SIGTERM
trap cleanup EXIT

# ── All config goes to EFC via env vars — no efc.yaml is baked into the image.
# EFC_CONFIG remains an escape hatch for a mounted yaml profile. ──
EFC_YAML="${EFC_CONFIG:-}"
if [ -n "$EFC_YAML" ] && [ -f "$EFC_YAML" ]; then
    export EFC_CONFIG="$EFC_YAML"
else
    if [ -n "$EFC_YAML" ]; then
        echo "EFC_CONFIG=$EFC_YAML not found: falling back to environment variables only"
    fi
    EFC_YAML=""
fi
export KVCS_BACKEND="$BACKEND"
export KVCS_DATA_DIR="$DATA_DIR"
# Pass the final disk list (passed-through or locally created loop devices) to EFC; no config-file disk declaration needed.
if [ ${#EFC_DISKS[@]} -gt 0 ]; then
    export KVCS_DISKS="$(IFS=','; echo "${EFC_DISKS[*]}")"
fi
# Only fill values where the container default differs from the EFC code default; the rest falls back to EFC defaults.
: "${KVCS_MOUNT_UUID:=7654321}"
: "${KVCS_WORKER_THREADS:=8}"
: "${KVCS_REMOTE_IO_THREADS:=4}"
export KVCS_MOUNT_UUID KVCS_WORKER_THREADS KVCS_REMOTE_IO_THREADS

# ── Initialize the runtime (disk backend only: verify devices are formatted) ──
if [ "$BACKEND" = "disk" ]; then
    echo ""
    echo "=== Checking EFC disk environment ==="
    # Validate only, never format in the container: reject mounted disks and proceed
    # only when explicitly formatted. Rules are shared with bare metal via disk-ops.
    /usr/bin/kvcs-disk-ops check-startup "${EFC_DISKS[@]}"
else
    echo "backend=$BACKEND: skip disk check"
fi

if [ "$ILOGTAIL_ENABLED" = true ]; then
    echo "=== Starting kvcs-ilogtail ==="
    (
        cd "$ILOGTAIL_DIR"
        ulimit -n 65536
        "$ILOGTAIL_BIN" --flagfile="$ILOGTAIL_DIR/kvcs-ilogtail.conf"
    )
fi

# ── Start the EFC server ──
echo ""
echo "=== Starting kvcs_efc_server ==="

if [ -n "$EFC_YAML" ]; then
    /usr/bin/kvcs_efc_server --config="$EFC_YAML" &
else
    /usr/bin/kvcs_efc_server &
fi
SERVER_PID=$!

# Wait on the server directly instead of polling pgrep: a crash ends the container immediately
# (the old sleep 2 × 30 ≈ 60s check delayed detection) and the real exit code propagates —
# the old fixed exit 0 made K8s record Reason: Completed, hiding crashes from exit-code/Reason=Error monitors.
SERVER_RC=0
wait "$SERVER_PID" || SERVER_RC=$?
exit "$SERVER_RC"
