# Milestone 3b: NAS deployment results

Date: 2026-11-29. Delivered in PR #1 (merged), with plan `docs/superpowers/plans/2026-11-28-m3b-nas-deploy.md`.

Haversack now runs on the NAS, an ARM64 Ugreen DH4300 Plus, as a two-container compose project: web and worker. The source shares are mounted read-only.

- **Tunnel port 8080:** reached through the existing Cloudflare tunnel. Every request needs a valid Cloudflare Access JWT.
- **LAN owner port 8081:** bound to the NAS's LAN address only.

## Build and image

- **Tests:** 305 Python tests and 10 frontend tests.
- **CI on PR:** green after one fix. Two older copier tests assumed folder listings come back sorted by name, which NTFS does and ext4 does not, so the copier now works in path order. A PR run takes about 1 m 40 s.
- **Publish run on main:**

  | Job | Time |
  |---|---|
  | test | 42 s |
  | image arm64 (native runner) | 72 s |
  | image amd64 (native runner) | 102 s |
  | merge | 26 s |

- **Image:** `ghcr.io/<owner>/haversack:latest`, a multi-arch index (arm64 + amd64). The arm64 image is 92.5 MB compressed, in 13 layers, and anyone can pull it without a login.
- **Container smoke test:** runs against both architectures on every PR. All 16 checks pass on each:
  - health;
  - 401 without a JWT, and 401 with a forged email header;
  - LAN port serves the API and the frontend;
  - both source mounts are `ro`;
  - uid 1000;
  - `db backup` and `worker --once` work;
  - SIGTERM gives exit 0 in under 10 s, and both ports close.

## Deployment

The UGOS Docker app's Project feature takes the same compose file, but the stack was deployed over SSH with `docker compose`. Placeholders were filled on the NAS only.

It went up in two stages:
1. **LAN only:** Access was left blank, so the tunnel port was not served. This let the first scan start straight away.
2. **Access added:** the web container was recreated with the Access settings. The worker kept scanning.

Cloudflare side:
- a self-hosted Access application, using the owner's existing allow policy;
- a published-application route on the NAS tunnel, pointing to `http://<nas-lan-ip>:8080`.

## Access checks

| Check | Result |
|---|---|
| Public hostname, no session: `/`, `/api/roots`, `/api/health` | 302 to the Cloudflare Access login, every path |
| LAN, port 8080, `/api/roots` with no JWT | 401 |
| LAN, port 8080, forged `Cf-Access-Authenticated-User-Email` | 401 |
| LAN, port 8080, fake `Cf-Access-Jwt-Assertion` | 401 |
| LAN, port 8080, `/api/health` | 200 |
| Owner login through the tunnel | UI shows the owner badge; `/api/me` gives role `owner`; `/api/roots` 200 |
| `/openapi.json` on the tunnel port | the SPA's `index.html`; no schema |
| LAN, port 8081 | 200 (owner, by design) |

The viewer role was not exercised live. The allow policy currently lists only owner addresses, and adding one would change a policy that other apps share. The viewer role is covered by the unit tests (every `/api` route except health and me returns 403 to a viewer) and by the CI smoke test.

## Read-only sources

- `/proc/mounts` in both containers shows `/sources/nas` and `/sources/consolidated` with `ro`. No write was attempted.
- Both containers run as uid 1000.

## First scan and hash

| Root | Files | Scan time | Errors |
|---|---|---|---|
| library (`nas`) | 65,130 | 56 s | 0 |
| consolidated | 9,748 | 3 s | 0 |

**Hashing duplicate candidates:**
- **Time:** 3,530 s wall time (04:43:47 to 05:42:37 UTC), including the deliberate restart below.
- **Data read:** at least 217 GB in total: 63.0 GB before the restart, then 154.5 GB after it.
- **Files:** 38,672 fingerprinted, 13,181 fully hashed, 0 errors.
- **Comparison with M2:** the same work ran from the PC over SMB and took 8,093 s for 218.1 GB.

**Duplicates:**

| Scope | Groups | Wasted |
|---|---|---|
| All | 5,962 groups, 7,209 extra copies | 54.49 GB |
| library only | 2,900 | 36.96 GB |
| consolidated + library | 2,437 | 13.13 GB |
| consolidated only | 625 | 4.40 GB |

- Extra copies in leftover areas: 824.
- Unhashed candidates: 0.
- The totals match M2's report exactly (5,962 groups, 7,209 extra copies, 54.49 GB, 824 in leftover areas). The PC roots of M2 are now the consolidated share, so the same files give the same result.
- The spec estimated 50–75 GB of duplicates between the consolidated set and the library. The measured cross-share waste is 13.1 GB.

## Resources

The resource sampler ran every 60 s for 62 samples, across scan and hash.

| Container | Peak memory | Limit | Average CPU | Max CPU |
|---|---|---|---|---|
| web | 115 MiB | 384 MiB | 1.1 % | 26 % |
| worker | 306 MiB | 1.5 GiB | 32.5 % | 83 % |

Both are well inside the spec's budget: web under about 300 MB and worker under about 1.5 GB. The worker runs under `nice 10` and `ionice -c3`.

## Restart and resume

- **Restart:** `docker compose restart` ran at 05:08:42 UTC, mid-hash.
- **Recovery:** both containers were back in about 5 s, so the worker exits promptly under `init: true`.
- **Resume:** the worker logged `re-queued 1 stale running job(s)` and the hash job carried on (attempts 2). It finished with 0 errors.

## Backup

- `haversack db backup` in the web container wrote `/data/backups/haversack-20261129-054434.db` (46.3 MB).
- The `/data` volume is 94 MB in total.

## Sources untouched

All figures were read-only from the PC, before the first scan and after scan, hash, restart and backup.

| Folder | Before | After |
|---|---|---|
| consolidated `S-3D Printing/D&D/Monsters/Behir` | 10 files, 598,196,102 bytes, newest 2026-04-26T01:36:12Z | identical |
| a library folder (`Dracolich Climb`) | 24 files, 752,301,029 bytes, newest 2026-07-20T01:42:36Z | identical |

The Behir source on the PC has 23 files. 13 of them are OS junk that consolidation deliberately does not copy, so the consolidated copy has 10.

## Spec deviations

- **UGOS Docker app instead of Portainer** (owner's call). The repo went public, so the image is public and no ghcr pull token is needed.
- **Deployed with `docker compose` over SSH**, from the same file the UGOS Project feature takes. The project may not show in the UGOS app's Project list.

## Open items

- **LAN owner port has no Host or Origin check** (DNS rebinding / cross-site requests from a LAN browser). Today it exposes only reads and "scan now". This must be fixed before any owner write or settings action ships (spec §9a).
- **The NAS volume is 96 % used (483 GB free).** That's fine for the database, but watch it once thumbnails and previews land.
