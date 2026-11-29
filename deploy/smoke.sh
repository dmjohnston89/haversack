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
mkdir -p "$TMP/nas" "$TMP/consolidated" "$TMP/import"
chmod 755 "$TMP" "$TMP/nas" "$TMP/consolidated" "$TMP/import"
MOUNTS=(-v "$VOLUME:/data" -v "$TMP/nas:/sources/nas:ro" -v "$TMP/consolidated:/sources/consolidated:ro"
    -v "$TMP/import:/sources/import:ro")

docker volume create "$VOLUME" >/dev/null
docker run -d --name "$WEB" \
    -e HAVERSACK_ACCESS_TEAM_DOMAIN=smoke.cloudflareaccess.com \
    -e HAVERSACK_ACCESS_AUDIENCE=smoke \
    -e HAVERSACK_LAN_OWNER_PORT=8081 \
    "${MOUNTS[@]}" \
    -p 127.0.0.1:0:8080 -p 127.0.0.1:0:8081 \
    "$IMAGE" >/dev/null

abort_with_logs() {
    fail "$1"
    docker logs "$WEB" 2>&1 | tail -n 50 || true
    echo "Smoke test FAILED ($FAILS failing check(s))"
    exit 1
}

if [ "$(docker inspect -f '{{.State.Running}}' "$WEB" 2>/dev/null || true)" != "true" ]; then
    abort_with_logs "web container is running after start"
fi
TUNNEL_PORT="$(docker port "$WEB" 8080/tcp 2>/dev/null | head -n1 | sed 's/.*://' || true)"
LAN_PORT="$(docker port "$WEB" 8081/tcp 2>/dev/null | head -n1 | sed 's/.*://' || true)"
if [ -z "$TUNNEL_PORT" ] || [ -z "$LAN_PORT" ]; then
    abort_with_logs "published ports could be looked up"
fi
TUNNEL="http://127.0.0.1:$TUNNEL_PORT"
LAN="http://127.0.0.1:$LAN_PORT"

healthy=0
DEADLINE=$((SECONDS + 60))
while [ "$SECONDS" -lt "$DEADLINE" ]; do
    if [ "$(http_code "$TUNNEL/api/health")" = "200" ]; then healthy=1; break; fi
    if [ "$(docker inspect -f '{{.State.Running}}' "$WEB" 2>/dev/null || true)" != "true" ]; then break; fi
    sleep 1
done
if [ "$healthy" != 1 ]; then
    abort_with_logs "web became healthy within 60s"
fi
pass "web became healthy within 60s"

check_eq "tunnel port /api/health -> 200" 200 "$(http_code "$TUNNEL/api/health")"
check_eq "tunnel port /api/roots without JWT -> 401" 401 "$(http_code "$TUNNEL/api/roots")"
check_eq "tunnel port /api/roots with forged email header -> 401" 401 \
    "$(http_code -H 'Cf-Access-Authenticated-User-Email: owner@example.com' "$TUNNEL/api/roots")"
check_eq "LAN port /api/roots -> 200" 200 "$(http_code "$LAN/api/roots")"
check_eq "LAN port / -> 200" 200 "$(http_code "$LAN/")"
LAN_BODY="$(curl -s --max-time 5 "$LAN/" || true)"
if grep -q '<div id="root">' <<< "$LAN_BODY"; then
    pass "LAN port / serves the frontend"
else
    fail "LAN port / serves the frontend (no <div id=\"root\"> found)"
fi

if docker exec "$WEB" cat /proc/mounts | awk '$2 == "/sources/nas" { n = split($4, o, ","); for (i = 1; i <= n; i++) if (o[i] == "ro") found = 1 } END { exit !found }'; then
    pass "/sources/nas is mounted read-only"
else
    fail "/sources/nas is mounted read-only"
fi

if docker exec "$WEB" cat /proc/mounts | awk '$2 == "/sources/consolidated" { n = split($4, o, ","); for (i = 1; i <= n; i++) if (o[i] == "ro") found = 1 } END { exit !found }'; then
    pass "/sources/consolidated is mounted read-only"
else
    fail "/sources/consolidated is mounted read-only"
fi

if docker exec "$WEB" cat /proc/mounts | awk '$2 == "/sources/import" { n = split($4, o, ","); for (i = 1; i <= n; i++) if (o[i] == "ro") found = 1 } END { exit !found }'; then
    pass "/sources/import is mounted read-only"
else
    fail "/sources/import is mounted read-only"
fi

if docker exec "$WEB" haversack db backup >/dev/null; then
    pass "haversack db backup exits 0"
else
    fail "haversack db backup exits 0"
fi

check_eq "container user is uid 1000" 1000 "$(docker exec "$WEB" id -u)"

# Archive unpacking needs the image's 7-Zip binary ($HAVERSACK_7Z_BIN) to have the Rar5 codec
# (the Codecs section: the Formats section lists Rar even without it).
if docker exec "$WEB" sh -c '"$HAVERSACK_7Z_BIN" i' 2>/dev/null | awk '/^Codecs:/{c=1} c&&/Rar5/{f=1} END{exit !f}'; then
    pass "\$HAVERSACK_7Z_BIN has the Rar5 codec"
else
    fail "\$HAVERSACK_7Z_BIN has the Rar5 codec"
    docker exec "$WEB" sh -c 'echo "HAVERSACK_7Z_BIN=$HAVERSACK_7Z_BIN"; "$HAVERSACK_7Z_BIN" i' 2>&1 || true
fi

# Worker against the same (now initialised) volume.
if timeout 120 docker run --name "$WORKER" "${MOUNTS[@]}" "$IMAGE" haversack worker --once >/dev/null 2>&1; then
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
    echo "--- web container logs ---"
    docker logs "$WEB" 2>&1 | tail -n 100 || true
    echo "Smoke test FAILED ($FAILS failing check(s))"
    exit 1
fi
echo "Smoke test PASSED"
