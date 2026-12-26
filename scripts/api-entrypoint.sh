#!/bin/sh
set -eu

# Generated programs need a delegated cgroup v2 subtree. When the host mounts this
# container's own cgroup writable (Docker `writable-cgroups=true`, private cgroupns),
# move this process to a leaf, enable cpu/memory/pids below the container root and
# create COSCIENTIST_CGROUP_ROOT. Otherwise leave it absent: command tools stay withheld.
delegate_cgroup() {
    cg=/sys/fs/cgroup
    root="${COSCIENTIST_CGROUP_ROOT:-}"
    case "$root" in "$cg"/*/*|"$cg"/) return 0 ;; "$cg"/*) ;; *) return 0 ;; esac
    [ -d "$root" ] && return 0
    [ -w "$cg/cgroup.subtree_control" ] || return 1
    mkdir -p "$cg/app" &&
        echo $$ > "$cg/app/cgroup.procs" &&
        echo "+cpu +memory +pids" > "$cg/cgroup.subtree_control" &&
        mkdir "$root" &&
        echo "+cpu +memory +pids" > "$root/cgroup.subtree_control"
}
delegate_cgroup || echo "api-entrypoint: no writable cgroup to delegate; generated programs stay withheld" >&2

if [ "${1:-}" = "--serve" ]; then
    exec python -m uvicorn co_scientist.serving:create_app --factory --no-proxy-headers --host 0.0.0.0 \
        --port "${PORT:-8008}" --timeout-graceful-shutdown 20 --timeout-keep-alive 15
fi
if [ "$#" -gt 0 ]; then
    exec "$@"
fi

unset COSCIENTIST_LITESTREAM_ACTIVE
if [ -z "${LITESTREAM_R2_BUCKET:-}" ] || [ -z "${LITESTREAM_R2_ENDPOINT:-}" ] || \
   [ -z "${LITESTREAM_R2_ACCESS_KEY_ID:-}" ] || [ -z "${LITESTREAM_R2_SECRET_ACCESS_KEY:-}" ]; then
    exec "$0" --serve
fi

export COSCIENTIST_LITESTREAM_ACTIVE=1
export LITESTREAM_R2_PATH="${LITESTREAM_R2_PATH:-api/coscientist}"
export COSCIENTIST_DB_PATH="${COSCIENTIST_DB_PATH:-/app/data/coscientist.db}"
config="${LITESTREAM_CONFIG:-/etc/litestream.yml}"

# Missing replicas are a fresh install; network or corrupt-backup errors must fail closed.
litestream restore -config "$config" -if-db-not-exists -if-replica-exists "$COSCIENTIST_DB_PATH"
exec python -m co_scientist.platform.db.backup_service --config "$config" -- "$0" --serve
