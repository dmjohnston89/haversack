# M3b: NAS deployment Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Haversack runs on the NAS as a UGOS Docker app Project (a compose file), behind the Cloudflare tunnel with Cloudflare Access login. It indexes and hashes the NAS library and the consolidated share read-only, from local disk.

**Architecture:**
- **Access check:** the web process verifies Cloudflare Access JWTs on the tunnel port (8080). Requests that carry a valid JWT get an owner or viewer role.
- **LAN port:** an optional second port (8081) treats every request as owner. It is for the home network only.
- **Image:** one image runs both processes, web and worker, as two compose services.
- **Build:** GitHub Actions runs the tests, builds each architecture on a native runner (`ubuntu-24.04` for amd64, `ubuntu-24.04-arm` for arm64; both are free once the repo is public), smoke-tests both, and pushes one multi-arch image to ghcr.io.
- **Public repo:** the repo goes public in this milestone (the owner's call), so the ghcr image is public and the NAS pulls it with no token.

**Spec deviation (owner's call):** the spec says Portainer stack. The owner uses the UGOS Docker app instead. Its Project feature takes the same compose file, pasted in, with the real values typed into the NAS copy only. The spec's open question about a ghcr pull token goes away because the image is public.
- **Pre-deploy checks:** before any deploy, CI shows that the tunnel port rejects requests without a valid token.

**Tech Stack:**
- Python 3.12, uv, FastAPI and uvicorn
- PyJWT with `[crypto]` (new dependency)
- Docker multi-stage build: a node:24 stage builds the frontend; the runtime is python:3.12-slim
- GitHub Actions: native amd64 and arm64 runners, docker/setup-buildx-action, login-action, build-push-action
- UGOS Docker app (Project = docker compose)

**Spec:** docs/superpowers/specs/2026-11-27-haversack-design.md (§2 constraints, §5 architecture, §9 access control, §9a, §11 deployment, §12 milestone 3)

## Global Constraints

- "Source files are read-only. Every source mount is `:ro` in Docker." The app writes only under `/data`.
- "App data (DB, caches, thumbnails) lives on a local NAS volume, never on SMB/NFS." `/data` is a named Docker volume.
- NAS: Ugreen DH4300 Plus, ARM64 RK3588C, 8 GB RAM shared, 2.5 GbE. Image platforms: `linux/arm64` and `linux/amd64`.
- Memory budget: web under about 300 MB RSS, worker under about 1.5 GB. One heavy job at a time, at low priority (`nice` plus `ionice -c3`).
- Access control:
  - "Cloudflare Access is the gate. The app verifies `Cf-Access-Jwt-Assertion` (team domain and audience in config) and reads the email from it. It never trusts the plain email header."
  - Owner = an email in `owner_emails`. Viewer = any other Access-authenticated email.
- Ports:
  - Tunnel port 8080 "always requires a valid Access JWT, whatever the source IP … A source-IP check is therefore never used for trust."
  - LAN port 8081 is "disabled unless `lan_owner_port` is set", treats requests as owner, and "must never be the tunnel's target".
- Owner emails, the Access team domain and audience, the LAN owner port and the data directory are config-file or environment only. They are never editable in the UI.
- Image name: `ghcr.io/<owner>/haversack`. In CI the owner comes from `${{ github.repository_owner }}`; it is never hard-coded.
- No personal paths, share names, emails, hostnames or team domains in committed files. Real values live in the git-ignored `haversack.toml` and in the copy of the compose file pasted into the UGOS Docker app. The committed compose file holds only placeholders. The repo is public from Task 6 on, so this rule applies to everything committed.
- Never write to, move or delete anything under X:\, S:\, OneDrive or Downloads. Verification on the NAS never attempts a write to a source mount, not even one expected to fail. Read-only status is checked from `/proc/mounts`.
- Failure must lock the app, never open it:
  - a missing or bad Access config means the tunnel port is not served;
  - a failure to fetch Cloudflare's signing keys returns 503, never a pass.

## Review Focus

1. **Forged identity.** A request to 8080 that has `Cf-Access-Authenticated-User-Email: <owner>` but no valid JWT gets a 401 and never an owner response. This is tested in Task 2.
2. **Token from another Access app or team.** A JWT signed by the right keys but with a different `aud`, or with a different `iss`, gets a 401. An expired token, or one without an `email` claim, also gets a 401. This is tested in Task 2.
3. **Tunnel port started without Access config.** For example, a fresh `/data` with an empty config. `serve` must not bind 8080. It serves only the LAN port, or exits with code 1 if no port is configured. This is tested in Task 3.
4. **First start of both containers on an empty volume.** Web and worker would race to run migrations. The worker starts only after web is healthy, and `init_db` is idempotent. Task 5 handles this with `depends_on: service_healthy`, and Task 6's smoke test exercises it.
5. **Viewer reaching owner data.** A viewer JWT gets a 403 on every route except `/api/health` and `/api/me`. The duplicate report shows file paths, so it is owner-only. This is tested in Task 2 with a parametrized test over every route on the router, so a route added later is covered automatically.

---

### Task 1: Access and LAN-port config

**Files:**
- Modify: `src/haversack/config.py`
- Modify: `haversack.example.toml`
- Test: `tests/test_config.py`

**Interfaces:**
- Produces:
  - `AccessConfig(team_domain: str, audience: str)`, a frozen dataclass with these properties:
    - `issuer -> str`, which is `f"https://{team_domain}"`;
    - `certs_url -> str`, which is `f"https://{team_domain}/cdn-cgi/access/certs"`.
  - New `Config` fields:
    - `access: AccessConfig | None = None`
    - `owner_emails: tuple[str, ...] = ()`, stored lowercased and stripped
    - `lan_owner_port: int | None = None`
  - The TOML shape:

    ```toml
    owner_emails = ["owner@example.com"]
    lan_owner_port = 8081
    [access]
    team_domain = "example.cloudflareaccess.com"
    audience = "<aud tag>"
    ```

  - Environment overrides, applied after the file and each replacing the file value when set and non-empty:
    - `HAVERSACK_OWNER_EMAILS` (comma-separated)
    - `HAVERSACK_LAN_OWNER_PORT`
    - `HAVERSACK_ACCESS_TEAM_DOMAIN`
    - `HAVERSACK_ACCESS_AUDIENCE`

    Both access variables must be set together to build an `AccessConfig`.

- [ ] **Step 1: Write the failing tests** in `tests/test_config.py`:
  - `test_access_from_file`: the TOML above gives:
    - `cfg.access.issuer == "https://example.cloudflareaccess.com"`;
    - `cfg.access.certs_url` ending `/cdn-cgi/access/certs`;
    - `cfg.owner_emails == ("owner@example.com",)`;
    - `cfg.lan_owner_port == 8081`.
  - `test_owner_emails_normalized`: `[" Owner@Example.COM "]` → `("owner@example.com",)`.
  - `test_access_env_overrides` (monkeypatch env): the file has no access section, and the env sets all four variables. The result:
    - `cfg.access.audience == "aud-env"`;
    - `cfg.owner_emails == ("a@x.com", "b@x.com")` from `"a@x.com, B@x.com"`;
    - `cfg.lan_owner_port == 9001`.
  - `test_access_requires_both`: a ValueError matching `"team_domain"` in each of two cases:
    - only `team_domain` set, in the file or the env;
    - `team_domain` with a scheme, `"https://x.cloudflareaccess.com"`.
  - `test_lan_port_range`: `lan_owner_port = 0` and `70000` each raise a ValueError matching `"lan_owner_port"`.
  - `test_no_access_by_default`: the existing minimal config gives `cfg.access is None`, `cfg.owner_emails == ()` and `cfg.lan_owner_port is None`.
- [ ] **Step 2:** Run `uv run pytest tests/test_config.py -q`. Expected: the new tests FAIL with AttributeError or TypeError.
- [ ] **Step 3:** Implement the parsing and validation in `config.py`, following the existing `_parse_*` and ValueError patterns there.
- [ ] **Step 4:** Add a commented `owner_emails`, `lan_owner_port` and `[access]` block to `haversack.example.toml`. It explains that the tunnel port is served only when `[access]` is set, and that the LAN port must never be the tunnel's target. Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(config): Cloudflare Access, owner emails and LAN owner port`.

### Task 2: Access JWT verification and roles

**Files:**
- Create: `src/haversack/api/auth.py`
- Modify: `src/haversack/api/routes.py`, `src/haversack/api/schemas.py`, `pyproject.toml` (add `pyjwt[crypto]>=2.8`), `uv.lock`
- Test: `tests/test_auth.py`

**Interfaces:**
- Consumes: `Config.access`, `Config.owner_emails` (Task 1).
- Produces:
  - `Identity(email: str | None, role: Literal["owner", "viewer"])`, a frozen dataclass.
  - `class AccessVerifier`:
    - `__init__(self, access: AccessConfig, jwks_client: jwt.PyJWKClient | None = None)`;
    - `verify(self, token: str) -> str`, which returns the lowercased email or raises `AuthError`.
    - It uses RS256, `audience=access.audience` and `issuer=access.issuer`, requires the claims `exp`, `iat`, `aud`, `iss` and `email`, and allows 30 s of leeway.
    - It gets the signing key through `PyJWKClient(access.certs_url, cache_keys=True, lifespan=3600)`.
    - A fetch failure (`jwt.PyJWKClientError` or `URLError`) raises `AuthUnavailable`.
  - Errors: `AuthError(Exception)` and `AuthUnavailable(Exception)`.
  - `app.state.mode`, which is `"tunnel"` or `"lan"`. Task 3 sets it; tests set it directly.
  - Request dependencies:
    - `current_identity(request) -> Identity`:
      - In `"lan"` mode it returns `Identity(None, "owner")`.
      - In `"tunnel"` mode it reads only the `Cf-Access-Jwt-Assertion` header. A missing token or an `AuthError` gives a 401 with detail `"Cloudflare Access login required"`. `AuthUnavailable` gives a 503. The role is owner if the email is in `owner_emails`, otherwise viewer.
    - `require_owner(identity) -> Identity`, which raises a 403 for a viewer.
  - Applied to `router`:
    - `/api/health` needs no dependency.
    - New `GET /api/me` → `schemas.MeOut(email: str | None, role: str)`, using `current_identity`.
    - Every other route gets `Depends(require_owner)`. Put it on each route, or split the router into a public part and an owner part.

- [ ] **Step 1: Write the failing tests** in `tests/test_auth.py`.
  - **Fixtures:**
    - an RSA key made with `cryptography`;
    - a fake JWKS client whose `get_signing_key_from_jwt` returns that key, injected through `AccessVerifier(access, jwks_client=fake)`;
    - `make_token(**claims)`, which signs RS256 with `kid="k1"` and defaults to `aud="aud-test"`, `iss="https://team.cloudflareaccess.com"`, `email="owner@example.com"`, `iat=now` and `exp=now+600`;
    - an app built with `create_app(cfg)`, with `app.state.mode = "tunnel"` and `app.state.verifier = AccessVerifier(...)`, and `owner_emails=("owner@example.com",)`.
  - **Tests:**
    - `test_owner_token_ok`: `GET /api/roots` with the owner token → 200. `GET /api/me` → `{"email": "owner@example.com", "role": "owner"}`.
    - `test_viewer_me_ok_owner_routes_forbidden`: `email="friend@example.com"`. `/api/me` → role `"viewer"`, and `/api/roots` → 403.
    - `test_missing_token_401`: no header → 401 on `/api/roots` and `/api/me`.
    - `test_plain_email_header_ignored`: only `Cf-Access-Authenticated-User-Email: owner@example.com` → 401.
    - `test_bad_tokens_401`, parametrized:
      - wrong `aud`;
      - wrong `iss`;
      - expired (`exp=now-120`);
      - missing `email`;
      - signed by a different RSA key;
      - `alg="HS256"` with the public key bytes as the secret;
      - garbage string.

      Each → 401.
    - `test_keys_unavailable_503`: the fake client raises `jwt.PyJWKClientError` → 503.
    - `test_health_open`: `/api/health` with no header → 200.
    - `test_every_route_protected`: for every `APIRoute` in `app.routes` whose path starts with `/api/` and is not `/api/health` or `/api/me`, request it with a viewer token → 403, and with no token → 401. Fill path params with `"x"`, and use the route's method.
    - `test_lan_mode_owner`: `app.state.mode = "lan"`, no header → `/api/me` role `"owner"` and `/api/roots` 200.
- [ ] **Step 2:** Run `uv run pytest tests/test_auth.py -q`. Expected: FAIL (ImportError).
- [ ] **Step 3:** Run `uv add "pyjwt[crypto]>=2.8"`. Implement `auth.py` and wire the dependencies into `routes.py`, with `MeOut` in `schemas.py`.
  - Until Task 3 adds the `mode` argument, `create_app` sets `app.state.mode = "lan"`. That keeps today's behaviour: localhost only, owner. Tests switch to tunnel mode by setting `app.state.mode` and `app.state.verifier` directly.
  - Never log tokens.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass. Existing API tests may need `app.state.mode = "lan"` in their fixture; add that in `tests/conftest.py`, not per test.
- [ ] **Step 5:** Commit `feat(api): verify Cloudflare Access JWTs; owner and viewer roles`.

### Task 3: Two-port serving and viewer-aware UI

**Files:**
- Modify: `src/haversack/api/app.py`, `src/haversack/cli.py`
- Modify: `frontend/src/App.tsx`, `frontend/src/api/schema.d.ts` (regenerate)
- Test: `tests/test_serve.py`, `frontend/src/App.test.tsx`

**Interfaces:**
- Consumes: Task 1 config, Task 2 `AccessVerifier`.
- Produces:
  - `create_app(config, mode: Literal["tunnel", "lan"] = "lan") -> FastAPI`. It sets `app.state.mode` and, for `"tunnel"`, `app.state.verifier`. `mode="tunnel"` with `config.access is None` raises `ValueError("tunnel port needs [access] config")`.
  - `plan_servers(config, tunnel_port: int) -> list[tuple[str, int]]`:
    - `("tunnel", tunnel_port)` is included only if `config.access` is set;
    - `("lan", config.lan_owner_port)` is included if that is set;
    - the two ports must differ, otherwise ValueError;
    - an empty result raises `ValueError("nothing to serve: set [access] for the tunnel port or lan_owner_port")`.
  - `haversack serve [--port 8080] [--host 127.0.0.1] [--config]`:
    - it runs one `uvicorn.Server` per planned server, in one process with one event loop (`asyncio.gather`), each with its own `create_app(config, mode)`;
    - it prints one line per server, e.g. `tunnel port 8080 (Access required)` and `LAN owner port 8081 (no login; never point the tunnel here)`;
    - a ValueError exits with code 1 and the message;
    - `--reload` is allowed only when exactly one server is planned; otherwise exit 1 with `"--reload needs a single port"`.
  - Default host stays `127.0.0.1`. The container passes `--host 0.0.0.0`.
  - Frontend: on load, query `/api/me`.
    - Owner: the current UI, plus a small "owner" badge with the email in the header when it isn't null.
    - Viewer: hide the nav and show "Signed in as <email>. Browsing for viewers arrives in a later milestone."
    - 401: show "Login required. Open Haversack through its Cloudflare address."

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_serve.py`:
    - `test_plan_tunnel_and_lan`: access set and `lan_owner_port=8081` → `[("tunnel", 8080), ("lan", 8081)]`.
    - `test_plan_lan_only_without_access`: no access, LAN port set → `[("lan", 8081)]`.
    - `test_plan_nothing_errors`: ValueError matching `"nothing to serve"`.
    - `test_plan_same_port_errors`: `lan_owner_port=8080` with access set → ValueError.
    - `test_create_app_tunnel_needs_access`: ValueError.
    - `test_cli_serve_nothing_exits_1`: through `CliRunner` with a tmp config that has neither → exit code 1 and `"nothing to serve"` in the output.
  - `frontend/src/App.test.tsx`: a mocked `/api/me` viewer response renders the viewer message and no nav links; a mocked 401 renders the login message.
- [ ] **Step 2:** Run `uv run pytest tests/test_serve.py -q` and `npm --prefix frontend test -- --run`. Expected: FAIL.
- [ ] **Step 3:** Implement `plan_servers`, the `create_app` mode and the `serve` changes, then the frontend changes. Regenerate `schema.d.ts`:
  1. `uv run haversack serve --config <tmp lan-only config>` (LAN port 8081);
  2. `npm --prefix frontend run gen:api` with the URL pointed at 8081. Change the script URL to 8081 too.
- [ ] **Step 4:** Run `uv run pytest -q`, `npm --prefix frontend test -- --run` and `npm --prefix frontend run build`. Expected: all pass and the build succeeds. The controller then sets `lan_owner_port = 8081` in the git-ignored local `haversack.toml` and sets `port` to 8081 in `.claude/launch.json`, and checks that the dev UI still loads.
- [ ] **Step 5:** Commit `feat(serve): Access-gated tunnel port plus optional LAN owner port`.

### Task 4: `haversack db backup`

**Files:**
- Create: `src/haversack/db/backup.py`
- Modify: `src/haversack/cli.py`
- Test: `tests/test_backup.py`

**Interfaces:**
- Produces:
  - `backup_db(config) -> Path`:
    - it uses `sqlite3.Connection.backup`, the online backup;
    - the output is `<data_dir>/backups/haversack-YYYYMMDD-HHMMSS.db` (UTC), and the folder is created if missing;
    - it never overwrites: an existing name raises FileExistsError;
    - it keeps the newest 7 backups and deletes older `haversack-*.db` files in `backups/` only.
  - CLI `haversack db backup [--config]` prints the path.

- [ ] **Step 1: Write the failing tests:**
  - `test_backup_copies_rows`: init the DB in `tmp_path`, insert a SourceRoot, back up, then open the backup with `sqlite3` → 1 `source_root` row, and `PRAGMA integrity_check` gives `ok`.
  - `test_backup_keeps_seven`: pre-create 8 dummy `haversack-2020*.db` files plus one `other.db` in `backups/`, then back up → 7 `haversack-*.db` remain, the newest included, and `other.db` remains.
  - `test_backup_inside_data_dir`: the returned path's parent is `data_dir/backups`.
- [ ] **Step 2:** Run `uv run pytest tests/test_backup.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(db): online backup command with 7-copy retention`.

### Task 5: Container image and UGOS compose project

**Files:**
- Create: `Dockerfile`, `.dockerignore`, `deploy/compose.yaml`, `deploy/haversack.docker.toml`, `deploy/entrypoint.sh`, `deploy/healthcheck.py`, `docs/deploy.md`
- Test: `tests/test_deploy_files.py`

**Interfaces:**
- Consumes: `serve --host/--port` (Task 3), `worker`, `db init`.
- Produces:
  - **Image layout:**
    - the app is in `/app`;
    - the venv is in `/app/.venv` and is on PATH;
    - the frontend is in `/app/frontend/dist`, with `HAVERSACK_FRONTEND_DIST` set to it;
    - `HAVERSACK_CONFIG=/data/haversack.toml`;
    - the user is non-root `haversack` (uid and gid 1000);
    - it exposes 8080 and 8081.
  - **`Dockerfile` stages:**
    - `frontend`: `FROM --platform=$BUILDPLATFORM node:24-slim`, then `npm ci` and `npm run build`.
    - `runtime`: `FROM python:3.12-slim`:
      - copy `uv` from `ghcr.io/astral-sh/uv:latest`;
      - `uv sync --frozen --no-dev --no-editable`;
      - copy `dist` from the frontend stage;
      - `ENTRYPOINT ["/app/deploy/entrypoint.sh"]`.
  - **`entrypoint.sh`:**
    - if `/data/haversack.toml` is missing, copy `/app/deploy/haversack.docker.toml` there; never overwrite an existing one;
    - then `exec "$@"`;
    - the default CMD is `["haversack", "serve", "--host", "0.0.0.0", "--port", "8080"]`.
  - **`deploy/haversack.docker.toml`:**
    - `data_dir = "/data"`;
    - roots:
      - `nas` at `/sources/nas`, kind `library`, priority 50;
      - `consolidated` at `/sources/consolidated`, kind `consolidated`, priority 60;
    - the spec's leftover patterns;
    - no `[access]`, which comes from the environment.
  - **`deploy/compose.yaml`** is pasted into the UGOS Docker app as a Project.
    - Use no `${VAR}` interpolation and no `.env` file: it isn't confirmed that UGOS supports them. Every deployment-specific value is an inline placeholder in capitals starting `CHANGE_ME`, with a comment above it saying what goes there.
    - The placeholders are the image owner, the two share host paths, the uid and gid, the team domain, the audience and the owner emails.
    - Placeholders left unchanged must keep the app locked. A `CHANGE_ME` team domain fails key fetch, which gives a 503, never a pass.
    - The image is `ghcr.io/CHANGE_ME_GITHUB_USER/haversack:latest`.
    - **web:**
      - ports `8080:8080` and `8081:8081`;
      - an `environment:` block with `HAVERSACK_ACCESS_TEAM_DOMAIN`, `HAVERSACK_ACCESS_AUDIENCE`, `HAVERSACK_OWNER_EMAILS` and `HAVERSACK_LAN_OWNER_PORT: "8081"`;
      - `mem_limit: 384m`;
      - a healthcheck, `python /app/deploy/healthcheck.py`, which uses urllib against `http://127.0.0.1:8080/api/health` and falls back to 8081 when Access is unset;
      - `restart: unless-stopped`.
    - **worker:**
      - command `["ionice", "-c3", "nice", "-n", "10", "haversack", "worker"]`;
      - `mem_limit: 1536m`;
      - `depends_on: {web: {condition: service_healthy}}`;
      - `restart: unless-stopped`.
    - **Both:**
      - volume `haversack-data:/data`;
      - bind mounts `CHANGE_ME_STL_LIBRARY_HOST_PATH:/sources/nas:ro` and `CHANGE_ME_HAVERSACK_SHARE_HOST_PATH/Consolidated:/sources/consolidated:ro`;
      - `user: "CHANGE_ME_UID:CHANGE_ME_GID"`, with a comment giving 1000:1000 as the usual value.
    - Top level: `volumes: {haversack-data: {}}`.
  - **`docs/deploy.md`** covers the owner steps for the UGOS Docker app, in order:
    1. Create the Cloudflare Access application for the hostname, with an allow policy listing the owner and friend emails, and note the team domain and AUD tag.
    2. Find the NAS host paths of the two shares and a NAS user's uid and gid that can read both. Over SSH, `id <user>` gives the ids and `ls /volume*` gives the paths; the guide says to confirm the paths in the UGOS file manager.
    3. In the UGOS Docker app, go to Project → Create. Paste `deploy/compose.yaml` and replace every `CHANGE_ME` value. Those values stay on the NAS and are never committed.
    4. Point the tunnel's public hostname at `http://<nas-lan-ip>:8080`, **never 8081**, in bold.
    5. Run the first scan via the UI or the container's terminal (`haversack scan`).
    6. Back up with `haversack db backup` in the web container's terminal.
    7. Update: in the Project, pull the latest image and rebuild or restart.

    It ends with a short "If the UGOS app can't do X" section: `docker compose -f … up -d` over SSH runs the same file.

- [ ] **Step 1: Write the failing tests** in `tests/test_deploy_files.py`. Parse the files with `tomllib`, plus `yaml` if it is available; otherwise use plain-text assertions. Do not add a dependency.
  - `test_compose_sources_read_only`: every bind-mount line targeting `/sources/` ends `:ro`.
  - `test_compose_no_personal_values`: `compose.yaml`, `haversack.docker.toml` and `docs/deploy.md` contain no `@` except in `example.com` addresses, and no drive letters matching `[A-Z]:[\\/]`.
  - `test_docker_config_loads`: `load_config(Path("deploy/haversack.docker.toml"))` succeeds with `data_dir == Path("/data")` on POSIX. On Windows, compare `as_posix()` endings. Root names are `{"nas", "consolidated"}`, and `access is None`.
  - `test_tunnel_target_warning`: `docs/deploy.md` contains `never 8081`.
  - `test_compose_placeholders_only`: `compose.yaml` contains no `${`. Every `image:`, every `/sources/` bind-mount host side, and `user:`, `HAVERSACK_ACCESS_TEAM_DOMAIN`, `HAVERSACK_ACCESS_AUDIENCE` and `HAVERSACK_OWNER_EMAILS` contain `CHANGE_ME`.
- [ ] **Step 2:** Run them. Expected: FAIL (missing files).
- [ ] **Step 3:** Write the files. `.dockerignore` excludes:
  - `.git`, `.venv`, `node_modules`, `frontend/dist`;
  - `.haversack-data`, `haversack.toml`;
  - `.superpowers`, `.claude`;
  - `docs`, `tests`.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass. There is no local Docker on the PC; Task 6's CI builds and runs the image.
- [ ] **Step 5:** Commit `feat(deploy): Dockerfile, UGOS compose project and deploy guide`.

### Task 6: CI: tests, multi-arch image, smoke test, ghcr push

**Files:**
- Create: `.github/workflows/ci.yml`, `deploy/smoke.sh`

**Interfaces:**
- Consumes: Task 5 image and compose.
- Produces:
  - **Workflow triggers:** push to `main`, tags `m*` and `v*`, pull requests and `workflow_dispatch`.
  - **Permissions:** `contents: read`, plus `packages: write` on the image job only.
  - **Jobs:**
    1. `test` on ubuntu-latest: `astral-sh/setup-uv`, `uv sync`, `uv run pytest -q`, then Node 24 with `npm ci`, `npm test -- --run` and `npm run build` in `frontend/`.
    2. `image`, which needs `test`. It is a matrix over `{platform: linux/amd64, runner: ubuntu-24.04}` and `{platform: linux/arm64, runner: ubuntu-24.04-arm}`, with no QEMU:
       - setup-buildx;
       - build with `load: true`, tagged `haversack:smoke`;
       - run `deploy/smoke.sh haversack:smoke`, so the ARM image itself is smoke-tested;
       - then, only on push events (not PRs), log in to ghcr with `GITHUB_TOKEN` and push by digest (`outputs: type=image,push-by-digest=true,name-canonical=true,push=true`);
       - upload the digest as an artifact.

       This is the documented docker/build-push-action multi-platform pattern.
    3. `merge`, which needs `image` and runs only on push events. It downloads the digests and runs `docker buildx imagetools create` with tags from `docker/metadata-action`: `latest` on main, the git tag name, and `sha-<short>`.
       - The image name is `ghcr.io/${{ github.repository_owner }}/haversack`, lowercased.
       - Workflows from fork PRs never get `packages: write`; push steps are guarded by `github.event_name == 'push'`.
  - **`deploy/smoke.sh IMAGE`** uses a temp dir and named containers, cleaned up on exit, and exits non-zero on any failed check:
    1. Run the image with `HAVERSACK_ACCESS_TEAM_DOMAIN=smoke.cloudflareaccess.com`, `HAVERSACK_ACCESS_AUDIENCE=smoke`, `HAVERSACK_LAN_OWNER_PORT=8081`, empty `/sources/nas` and `/sources/consolidated` dirs mounted `:ro`, and a fresh volume. Wait up to 60 s for health.
    2. `curl` on `:8080/api/health` → 200.
    3. `:8080/api/roots` with no header → 401.
    4. `:8080/api/roots` with `Cf-Access-Authenticated-User-Email: owner@example.com` → 401.
    5. `:8081/api/roots` → 200.
    6. `:8081/` → 200 and contains `<div id="root">`.
    7. `docker exec … cat /proc/mounts` shows `/sources/nas` with option `ro`.
    8. `docker exec … haversack db backup` → exit 0.
    9. `docker exec … id -u` → `1000`.
    10. Start a second container from the same image with command `haversack worker --once` on the same volume → exit 0.

- [ ] **Step 1:** Write `deploy/smoke.sh` and `ci.yml`.
- [ ] **Step 1b: [owner OK] Make the repo public.**
  - Before flipping, re-run the history scan for personal strings (user-profile paths, the NAS hostname, real email, the user's name) over `git rev-list --all`. Expected: no hits other than the GitHub handle and the noreply address.
  - With the user's explicit OK, run `gh repo edit --visibility public --accept-visibility-change-consequences`, or the user flips it in GitHub settings.
- [ ] **Step 2:** With the user's OK (pushing is outward-facing), push the branch and open a PR to trigger the `test` and `image` jobs (smoke only, no push). Watch the run with `gh run watch`. Expected: both jobs are green.
- [ ] **Step 3:** Fix until green. Record each run's duration.
- [ ] **Step 4:** Commit `ci: tests, multi-arch image build, container smoke test, ghcr publish`. This commit is part of the PR.

### Task 7: Deploy to the NAS and verify (owner steps marked [owner])

- [ ] **Step 1:** Merge the PR to main once the user OKs it. CI pushes `ghcr.io/<owner>/haversack:latest`. Record the image job time per architecture and the arm64 image size.
- [ ] **Step 1b: [owner]** If the new ghcr package shows as private, set it to Public under Package settings → Change visibility. Check by pulling anonymously: `docker manifest inspect` in CI, or `curl` the ghcr token endpoint without credentials.
- [ ] **Step 2: [owner]** Follow `docs/deploy.md` steps 1–4: Access app, share paths and ids, UGOS Project with placeholders replaced, tunnel hostname. The controller helps with the values but never types tokens or secrets.
- [ ] **Step 3: Baseline before scanning.** From the PC, read-only, record the file count, total bytes and newest write for:
  - `M:\Consolidated\S-3D Printing\D&D\Monsters\Behir` (expected 23 files, 598,205,130 bytes);
  - one `X:\` folder chosen by the controller.
- [ ] **Step 4: Access checks.**
  - `curl` the tunnel hostname with no cookie → Cloudflare's login page, not the app.
  - The owner's browser login → the UI shows the owner badge.
  - A second, non-owner email in the Access policy → the viewer message, and `/api/roots` → 403.
  - From the LAN, `curl http://<nas>:8080/api/roots -H "Cf-Access-Authenticated-User-Email: <owner>"` → 401.
  - `http://<nas>:8081` → the full UI.
- [ ] **Step 5: Mount checks.**
  - `docker exec <web> cat /proc/mounts | grep /sources` shows both mounts as `ro`.
  - No write is attempted.
- [ ] **Step 6: First scan.** Scan `nas` and then `consolidated` from the Sources page. Hashing (candidates) is chained. Record:
  - scan and hash wall time per root;
  - files indexed;
  - bytes read;
  - errors;
  - the duplicate summary (groups, extra copies, wasted GB).

  Compare with M2's `nas` figures and the 9,748 consolidated files. Expect consolidated-vs-NAS duplicates of roughly 50–75 GB, per spec §6.
- [ ] **Step 7: Resources.** Sample `docker stats --no-stream` every 60 s during the scan and hash, and record the peak memory and average CPU for web and worker. Expected: web under 300 MB and worker under 1.5 GB. Note anything over.
- [ ] **Step 8: Restart and resume.** Restart the stack mid-hash. The worker log shows `re-queued N stale running job(s)` and the hash finishes. Record N.
- [ ] **Step 9: Backup.** `docker exec <web> haversack db backup` → print the path and size.
- [ ] **Step 10: Untouched check.** Repeat Step 3. Expected: identical.
- [ ] **Step 11: Write the results doc.** Write `docs/milestones/m3b-nas-deploy.md` with:
  - CI times;
  - image size;
  - the Access check results;
  - mount checks;
  - per-root scan and hash numbers;
  - the duplicate summary;
  - peak memory and CPU;
  - the resume check;
  - the backup;
  - the untouched check.

  Leave out hostnames, emails, team domain, share host paths and Downloads file names.
- [ ] **Step 12:** Commit `docs: milestone 3b NAS deployment results`, push with the user's OK, and tag `m3b`.
