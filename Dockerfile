# syntax=docker/dockerfile:1

# Stage 1: build the frontend. It is plain static files, so it always runs on the
# build machine's platform and is never emulated for arm64.
FROM --platform=$BUILDPLATFORM node:24-slim AS frontend
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

# Stage 2: Python runtime.
FROM python:3.12-slim AS runtime

# 7-Zip unpacks 7z and rar archives (and multi-part sets). The build fails unless a 7-Zip binary has the
# Rar5 decompression codec: the Codecs section of `<bin> i` is checked, not the Formats section, which
# lists Rar even when the codec is missing. Debian's `7zip` leaves out the unRAR-licensed codec when built
# without it; the non-free `7zip-rar` then supplies it as a plugin, which only the plugin-capable `7z`
# loads (the standalone `7zz` may not). HAVERSACK_7Z_BIN points at whichever binary passes; the full
# `<bin> i` output is printed in the build log.
RUN set -eu; \
    has_rar5() { "$1" i | awk '/^Codecs:/{c=1} c&&/Rar5/{f=1} END{exit !f}'; }; \
    apt-get update; \
    apt-get install -y --no-install-recommends 7zip; \
    echo "---- 7zz i"; 7zz i || true; \
    if has_rar5 7zz; then \
        bin=7zz; \
    else \
        sed -i 's/^Components: main$/Components: main non-free/' /etc/apt/sources.list.d/debian.sources; \
        apt-get update; \
        apt-get install -y --no-install-recommends 7zip-rar; \
        echo "---- 7z i"; 7z i || true; \
        if has_rar5 7z; then bin=7z; else echo "neither 7zz nor 7z has the Rar5 codec" >&2; exit 1; fi; \
    fi; \
    ln -s "$(command -v "$bin")" /usr/local/bin/haversack-7z; \
    echo "HAVERSACK_7Z_BIN -> $bin"; \
    echo "---- haversack-7z i"; /usr/local/bin/haversack-7z i || true; \
    if ! has_rar5 /usr/local/bin/haversack-7z; then \
        echo "the Rar5 codec is lost when $bin runs through the symlink" >&2; exit 1; \
    fi; \
    rm -rf /var/lib/apt/lists/*
ENV HAVERSACK_7Z_BIN=/usr/local/bin/haversack-7z

COPY --from=ghcr.io/astral-sh/uv:0.11.15 /uv /uvx /bin/

ENV UV_LINK_MODE=copy \
    UV_COMPILE_BYTECODE=1 \
    UV_NO_CACHE=1 \
    PYTHONUNBUFFERED=1 \
    LANG=C.UTF-8 \
    PATH="/app/.venv/bin:$PATH" \
    HAVERSACK_CONFIG=/data/haversack.toml \
    HAVERSACK_FRONTEND_DIST=/app/frontend/dist

WORKDIR /app

# The package carries its alembic migrations inside src/haversack/db/migrations and init_db
# locates them relative to the package, so the repo-root alembic.ini (developer CLI only)
# is not needed in the image.
COPY pyproject.toml uv.lock README.md LICENSE ./
COPY src ./src
RUN uv sync --frozen --no-dev --no-editable

COPY deploy ./deploy
RUN chmod 0755 /app/deploy/entrypoint.sh
COPY --from=frontend /build/dist ./frontend/dist

# Non-root user. /data exists and is owned by 1000:1000 so a new named volume inherits that.
RUN groupadd --gid 1000 haversack \
    && useradd --uid 1000 --gid 1000 --no-create-home --shell /usr/sbin/nologin haversack \
    && mkdir /data \
    && chown 1000:1000 /data
USER haversack

VOLUME /data
EXPOSE 8080 8081

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
    CMD python /app/deploy/healthcheck.py

ENTRYPOINT ["/app/deploy/entrypoint.sh"]
CMD ["haversack", "serve", "--host", "0.0.0.0", "--port", "8080"]
