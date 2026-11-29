#!/bin/sh
set -eu

if ! touch /data/.write-test 2>/dev/null; then
    echo "/data is not writable by uid $(id -u); use 1000:1000 or chown the volume" >&2
    exit 1
fi
rm -f /data/.write-test

# Seed a default config on first start; never overwrite one that exists.
if [ ! -e /data/haversack.toml ]; then
    cp /app/deploy/haversack.docker.toml /data/haversack.toml
fi

exec "$@"
