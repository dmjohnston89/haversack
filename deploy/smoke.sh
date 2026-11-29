#!/usr/bin/env bash
# Container smoke test: run the image the way the NAS will and check the access gates,
# read-only mounts, non-root user, backup, worker, and clean shutdown.
# Usage: deploy/smoke.sh IMAGE
set -euo pipefail

IMAGE="${1:?usage: smoke.sh IMAGE}"
SUFFIX="$$-$RANDOM"
WEB="haversack-smoke-web-$SUFFIX"
WORKER="haversack-smoke-worker-$SUFFIX"
VOLUME="haversack-smoke-data-$SUFFIX"
TMP="$(mktemp -d)"
FAILS=0

cleanup() {
    docker rm -f "$WEB" "$WORKER" >/dev/null 2>&1 || true
    docker volume rm -f "$VOLUME" >/dev/null 2>&1 || true
    rm -rf "$TMP"
}
trap cleanup EXIT

pass() { echo "PASS: $1"; }
fail() { echo "FAIL: $1"; FAILS=$((FAILS + 1)); }

# check DESCRIPTION EXPECTED ACTUAL
check_eq() {
    if [ "$2" = "$3" ]; then pass "$1"; else fail "$1 (expected '$2', got '$3')"; fi
}

http_code() { curl -s -o /dev/null -w '%{http_code}' --max-time 5 "$@" || true; }

# Empty source dirs; the container user (uid 1000) must be able to traverse them.
mkdir -p "$TMP/nas" "$TMP/consolidated"
chmod 755 "$TMP" "$TMP/nas" "$TMP/consolidated"
MOUNTS=(-v "$VOLUME:/data" -v "$TMP/nas:/sources/nas:ro" -v "$TMP/consolidated:/sources/consolidated:ro")

docker volume create "$VOLUME" >/dev/null
docker run -d --name "$WEB" \
    -e HAVERSACK_ACCESS_TEAM_DOMAIN=smoke.cloudflareaccess.com \
    -e HAVERSACK_ACCESS_AUDIENCE=smoke \
    -e HAVERSACK_LAN_OWNER_PORT=8081 \
    "${MOUNTS[@]}" \
    -p 127.0.0.1:0:8080 -p 127.0.0.1:0:8081 \
    "$IMAGE" >/dev/null

TUNNEL_PORT="$(docker port "$WEB" 8080/tcp | head -n1 | sed 's/.*://')"
LAN_PORT="$(docker port "$WEB" 8081/tcp | head -n1 | sed 's/.*://')"
TUNNEL="http://127.0.0.1:$TUNNEL_PORT"
LAN="http://127.0.0.1:$LAN_PORT"

healthy=0
for _ in $(seq 1 60); do
    if [ "$(http_code "$TUNNEL/api/health")" = "200" ]; then healthy=1; break; fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$WEB")" != "true" ]; then break; fi
    sleep 1
done
if [ "$healthy" != 1 ]; then
    fail "web became healthy within 60s"
    docker logs "$WEB" 2>&1 | tail -n 50 || true
    echo "Smoke test FAILED ($FAILS failing check(s))"
    exit 1
fi
pass "web became healthy within 60s"

check_eq "tunnel port /api/health -> 200" 200 "$(http_code "$TUNNEL/api/health")"
check_eq "tunnel port /api/roots without JWT -> 401" 401 "$(http_code "$TUNNEL/api/roots")"
check_eq "tunnel port /api/roots with forged email header -> 401" 401 \
    "$(http_code -H 'Cf-Access-Authenticated-User-Email: owner@example.com' "$TUNNEL/api/roots")"
check_eq "LAN port /api/roots -> 200" 200 "$(http_code "$LAN/api/roots")"
check_eq "LAN port / -> 200" 200 "$(http_code "$LAN/")"
if curl -s --max-time 5 "$LAN/" | grep -q '<div id="root">'; then
    pass "LAN port / serves the frontend"
else
    fail "LAN port / serves the frontend (no <div id=\"root\"> found)"
fi

if docker exec "$WEB" cat /proc/mounts | awk '$2 == "/sources/nas" { n = split($4, o, ","); for (i = 1; i <= n; i++) if (o[i] == "ro") found = 1 } END { exit !found }'; then
    pass "/sources/nas is mounted read-only"
else
    fail "/sources/nas is mounted read-only"
fi

if docker exec "$WEB" haversack db backup >/dev/null; then
    pass "haversack db backup exits 0"
else
    fail "haversack db backup exits 0"
fi

check_eq "container user is uid 1000" 1000 "$(docker exec "$WEB" id -u)"

# Worker against the same (now initialised) volume.
if docker run --name "$WORKER" "${MOUNTS[@]}" "$IMAGE" haversack worker --once >/dev/null 2>&1; then
    pass "haversack worker --once exits 0"
else
    fail "haversack worker --once exits 0"
    docker logs "$WORKER" 2>&1 | tail -n 30 || true
fi

# Clean shutdown: SIGTERM must stop the web container well inside the grace period.
START=$SECONDS
docker stop -t 10 "$WEB" >/dev/null
ELAPSED=$((SECONDS - START))
if [ "$ELAPSED" -lt 10 ]; then
    pass "docker stop returned in ${ELAPSED}s (< 10s)"
else
    fail "docker stop took ${ELAPSED}s; the process ignored SIGTERM and was killed"
fi
EXIT_CODE="$(docker inspect -f '{{.State.ExitCode}}' "$WEB")"
if [ "$EXIT_CODE" = 0 ] || [ "$EXIT_CODE" = 143 ]; then
    pass "web exited on its own after SIGTERM (exit code $EXIT_CODE)"
else
    fail "web exited on its own after SIGTERM (exit code $EXIT_CODE; 137 means it was killed)"
fi
check_eq "tunnel port refuses connections after stop" 000 "$(http_code "$TUNNEL/api/health")"
check_eq "LAN port refuses connections after stop" 000 "$(http_code "$LAN/api/health")"

if [ "$FAILS" -ne 0 ]; then
    echo "Smoke test FAILED ($FAILS failing check(s))"
    exit 1
fi
echo "Smoke test PASSED"
