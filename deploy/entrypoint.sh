#!/bin/sh
set -eu

if [ ! -w /data ]; then
    echo "/data is not writable by uid $(id -u); use 1000:1000 or chown the volume" >&2
    exit 1
fi

# Seed a default config on first start; never overwrite one that exists.
if [ ! -e /data/haversack.toml ]; then
    cp /app/deploy/haversack.docker.toml /data/haversack.toml
fi

exec "$@"
