# M3c: Import inbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Haversack unpacks archives, groups the Downloads model files (and anything in the Import drop folder) into candidate models with variants and explained suggestions, and gives the owner a review inbox that measures how often suggestions were accepted as-is or had to be fixed.

**Architecture:**
- **Archives:** an `unpack` worker job extracts archives into `/data/cache/archives/<archive-hash>/` and records members as Locations (`archive_location_id` + `member_path`).
- **Grouping:** a `group` job runs the pure-function pipeline of spec §8.3, steps 1–4, 6 and 7: normalize, classify, variant tokens, model boundary. It writes candidate Models, Variants, VariantFiles and Suggestions. Every decision records the rule ids that fired.
- **Inbox:** owner-only API endpoints and a React Inbox page. Accept, edit, merge, split, ignore and undo each write a Correction. Two kinds of correction learn rules: marking a segment as noise or bucket, and setting a creator, which adds a creator alias. New rules re-run suggestions on pending candidates only.
- **Security first:** the LAN owner port gains Host and Origin checks before any owner write action ships. This was the parked M3b finding.

**Tech Stack:**
- Python 3.12, SQLAlchemy 2 and Alembic, FastAPI
- stdlib `zipfile` for zip; the `7zz` binary (7-Zip) for 7z and rar, including multi-part
- React, TypeScript, TanStack Query and Table

**Spec:** docs/superpowers/specs/2026-11-27-haversack-design.md (§6 intake, §7 data model, §8.2–§8.5, §9 access control, §9a Rules, §12 milestone 3)

**Scope decisions (owner, 2026-11-29):**
- **Split:** M3c covers grouping, suggestions, inbox and accept/fix rates. M3d covers the support detectors, both sibling pairing and geometry.
- **Support state in M3c:** comes from name markers only. Anything else stays `unknown`.
- **Inbox:** core actions plus simple learning (noise/bucket token rules and creator aliases). Path rules, rule-impact previews beyond a count, and the full Rules page wait for M5.
- **Archives:** all formats now (zip, 7z, rar, multi-part).
- **Category suggestions** (spec §8.4) wait for M4, which seeds the category tree. The Category table is created now but stays empty.

## Global Constraints

- **Read-only sources.** "Source files are read-only. Every source mount is `:ro` in Docker." Extraction writes only under `<data_dir>/cache/archives/`. Every module that writes files must be on the write allowlist in `tests/test_readonly.py`.
- **Archive cache.** Extract into `/data/cache/archives/<archive-hash>/`, never next to the source. An archive with the same hash is extracted once. "Nested archives get one level of recursion."
- **Explanations.** "Each step records the rule ids that fired, so the UI can show why a file is where it is." "Each suggestion stores confidence, rule id and a one-line explanation."
- **No scale guessing.** Scale is never guessed. Unstated scale stays null ("scale not stated").
- **Support in M3c.** Support comes from name markers only. With no marker, support is `unknown`.
- **Dedup.** Same-hash files always resolve to one File. Variants reference Files, not Locations. Leftover-area files never seed a new candidate if a copy exists elsewhere.
- **Re-runs.** New rules re-run suggestions on pending candidates only. "Accepted models and pinned fields are never touched."
- **Owner only.** The inbox, its API and every write action are owner-only: a 403 for viewers on the tunnel, owner on the LAN port.
- **Access gate.** The tunnel port keeps the M3b gate unchanged: a valid Cloudflare Access JWT, RS256-pinned, with tests.
- **LAN port.** It accepts only requests whose `Host` is an IP literal, `localhost`, a `*.local` name or an entry in `lan_allowed_hosts`.
- **Cross-site writes.** On both ports, any non-GET/HEAD/OPTIONS request that is cross-site gets a 403. Cross-site means `Sec-Fetch-Site: cross-site`, or an `Origin` whose host differs from `Host`.
- **Public repo.** No personal paths, emails, hostnames, share names or Downloads file names in committed code, tests, fixtures or docs. Test fixtures are synthetic names that mimic the observed patterns.
- **Protected locations.** Never write to, move or delete anything under X:\, S:\, M:\, OneDrive or Downloads. On the NAS, never write to `/volume1/STL Library` or `/volume1/Haversack/*` from Haversack.
- **Memory.** Worker memory stays under about 1.5 GB. Extraction streams to disk and never loads a whole archive member into memory.

## Review Focus

1. **Hostile archive entries.** This covers zip-slip `../`, absolute paths, drive letters and symlink members. Every entry must land inside its cache directory. Otherwise the member is skipped and recorded as an error, and nothing is written outside. Tested in Task 3.
2. **Archive bombs and huge archives.** Extraction stops when it would exceed `max_unpack_bytes` (default 20 GB per archive), or would leave less than 10 GB free on the data volume. The archive is marked failed with a clear error, and partial output is removed. Tested in Task 3.
3. **Re-running `group` after a rescan.**
   - It is idempotent: no duplicate candidates for unchanged files.
   - Accepted models are never edited.
   - New files that group into an accepted model become a pending "add N files to accepted model X" suggestion, never a silent attach.

   Tested in Task 5.
4. **Undo after merge or split** restores candidates, variants, file membership and suggestion statuses exactly. Tested in Task 6.
5. **A learned rule changes only what it should.** A noise token or creator alias re-runs suggestions on pending candidates only. Accepted models and pinned fields keep their values. Tested in Task 6.

---

### Task 1: LAN-port Host check and cross-site write protection

**Files:**
- Create: `src/haversack/api/guards.py`
- Modify: `src/haversack/api/app.py`, `src/haversack/config.py`, `haversack.example.toml`, `deploy/haversack.docker.toml`
- Test: `tests/test_guards.py`

**Interfaces:**
- Produces:
  - `Config.lan_allowed_hosts: tuple[str, ...] = ()`. Entries are lowercase host names without ports. The env override `HAVERSACK_LAN_ALLOWED_HOSTS` is comma-separated.
  - `host_allowed(host_header: str, extra: tuple[str, ...]) -> bool`. It strips the port and handles bracketed IPv6. It returns True for IPv4 and IPv6 literals, `localhost`, names ending `.local`, and `extra` entries.
  - `is_cross_site_write(method: str, headers) -> bool`. Methods other than GET, HEAD and OPTIONS count as writes. A write is cross-site when `Sec-Fetch-Site == "cross-site"`, or when an `Origin` header is present and its host:port differs from `Host`.
  - A middleware added by `create_app`:
    - In lan mode, a disallowed Host gets 403 `{"detail": "Host not allowed"}`.
    - In both modes, a cross-site write gets 403 `{"detail": "Cross-site request blocked"}`.
    - Health checks are not exempt from the Host check in lan mode. The container healthcheck uses 127.0.0.1, which is allowed.

- [ ] **Step 1: Write the failing tests** in `tests/test_guards.py`:
  - `test_host_allowed` (parametrized):
    - True: `192.168.1.5:8081`, `[::1]:8081`, `localhost`, `nas.local`, and `media.example.com` when that is in `extra`.
    - False: `evil.example.com`, `192.168.1.5.evil.com`, and an empty value.
  - `test_lan_rejects_rebound_host`: a lan app answers `GET /api/roots` with `Host: evil.example.com` → 403, and with `Host: 127.0.0.1:8081` → 200.
  - `test_cross_site_post_blocked`:
    - lan app, `POST /api/roots/x/scan` with `Origin: https://evil.example.com` and `Host: 127.0.0.1` → 403;
    - same-origin `Origin: http://127.0.0.1` → not 403;
    - `Sec-Fetch-Site: cross-site` → 403.
  - `test_tunnel_cross_site_post_blocked`: a tunnel app with a valid owner JWT (reuse the `tests/test_auth.py` fixtures) and `Origin: https://evil.example.com` → 403.
  - `test_get_not_blocked_by_origin`: a cross-site GET with an owner JWT → 200 on tunnel. Reads are still protected by the Access check.
  - `test_lan_allowed_hosts_env`: `HAVERSACK_LAN_ALLOWED_HOSTS="a.example.com, B.example.com"` → `("a.example.com", "b.example.com")`.
- [ ] **Step 2:** Run `uv run pytest tests/test_guards.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement `guards.py`, the config field and the middleware. Document `lan_allowed_hosts` in both TOML files, with a comment saying when you'd need it: opening the LAN port by a DNS name that isn't `.local`.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(api): LAN Host allowlist and cross-site write protection`.

### Task 2: Inbox data model and built-in rules

**Files:**
- Modify: `src/haversack/db/models.py`
- Create: `src/haversack/db/migrations/versions/0004_inbox.py`, `src/haversack/intake/__init__.py`, `src/haversack/intake/builtin_rules.toml`, `src/haversack/intake/rules.py`
- Test: `tests/test_inbox_models.py`, `tests/test_rules.py`

**Interfaces:**
- Produces these tables, with columns per spec §7 as indicative. Names are binding; extra columns are the builder's call.
  - `Creator(id, name, url, notes)`
  - `CreatorAlias(id, creator_id, pattern, pattern_type, source)`
  - `Release(id, creator_id, title, date_hint, purchased)`
  - `Category(id, parent_id, name)` (empty until M4)
  - `Model(id, name, creator_id, release_id, print_type, purchased, notes, thumbnail_file_id, status, pinned_fields JSON, confidence, scope_key, created_at, updated_at)`
    - `status` is one of `candidate`, `accepted`, `ignored`.
    - `scope_key` is a stable grouping key, `"<root>|<normalized release/creator prefix>|<normalized model name>"`. It lets a re-group find the same candidate again.
  - `Variant(id, model_id, support, scale_mm, edition)`. Support is one of `presupported`, `unsupported`, `unknown`.
  - `VariantFile(id, variant_id, file_id, part, format, location_id)`, unique on (variant_id, file_id).
  - `Suggestion(id, model_id, field, value JSON, confidence, rule_id, explanation, status)`. Status is one of `pending`, `accepted`, `rejected`, `superseded`. A suggestion with `field = "add_files"` carries `{"file_ids": [...], "variant": {...}}` for an accepted model.
  - `Rule(id, kind, payload JSON, origin, enabled, created_at)`. The kinds are those of spec §7. Origin is one of `builtin`, `seed`, `correction`.
  - `Correction(id, model_id, action, field, before JSON, after JSON, suggestion_id, rule_id, batch_id, created_at)`
  - `InboxBatch(id, action, created_at, undone_at, snapshot JSON)`, for undo of the last bulk action.
  - Constants: `MODEL_STATUSES`, `SUPPORT_STATES`, `SUGGESTION_STATUSES`, `RULE_KINDS`.
- Also produces `rules.py`:
  - `load_builtin_rules() -> list[dict]` reads `builtin_rules.toml`.
  - `sync_builtin_rules(session) -> int` inserts missing builtin rules by `(kind, payload["name"])`. It never edits or deletes correction or seed rules. It returns the number added.
  - `active_rules(session) -> RuleSet`. `RuleSet` is a frozen dataclass holding the token lists by kind, compiled regexes, and alias patterns. Each entry carries the rule id that produced it.
- `builtin_rules.toml` has one table per rule, each with a unique `name`. It holds:
  - noise tokens: Supported, Unsupported, Presupported, Pre-supported, STL, STLs, LYS, Lychee, Chitubox, Files, Models, Product Thumbnails*, Renders, Images, Print Files, `\d+mm`;
  - bucket tokens: Heroes, New, Misc, Misc Models, Others, Extras, Bonus;
  - support tokens: presupported/pre-supported/supported vs unsupported/no supports/nosupports;
  - the scale regex `\b(28|30|32|35|54|75|90|100)\s?mm\b`;
  - edition tokens: bust, base, alt, pose;
  - part tokens: Body, Torso, Base, Head, Arm_L, Arm_R, Left Arm, Right Arm, Weapon, Shield, Cape, Legs, Tail, Wings;
  - normalize rules for the copy suffixes, site ids, archive suffixes, transfer prefixes and date hints listed in spec §8.3 step 1.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_inbox_models.py`:
    - `test_migration_creates_tables` (all 11 tables);
    - `test_variant_file_unique`;
    - `test_model_scope_key_index` (an index exists on `scope_key`);
    - `test_pinned_fields_default_empty`.
  - `tests/test_rules.py`:
    - `test_builtin_rules_parse` (every rule has a known kind and a unique name);
    - `test_sync_builtin_idempotent` (the second sync adds 0);
    - `test_sync_keeps_correction_rules` (a correction rule survives a sync);
    - `test_active_rules_carry_ids` (each noise token maps back to its rule id).
- [ ] **Step 2:** Run `uv run pytest tests/test_inbox_models.py tests/test_rules.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement the models, migration 0004, `rules.py` and `builtin_rules.toml`. `init_db` calls `sync_builtin_rules` after migrating.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(db): inbox data model and built-in rule set`.

### Task 3: Archive unpacking

**Files:**
- Create: `src/haversack/archives/__init__.py`, `src/haversack/archives/extract.py`, `src/haversack/archives/unpack.py`
- Modify: `src/haversack/jobs/worker.py` (job kind `unpack`), `src/haversack/scan/scanner.py` (enqueue `unpack` after a scan that found new archives), `src/haversack/config.py` (`max_unpack_bytes`, default `20 * 1024**3`; `min_free_bytes`, default `10 * 1024**3`), `Dockerfile` (install 7-Zip so `7zz` is on PATH, with rar support), `.github/workflows/ci.yml` (install 7-Zip in the test job), `deploy/smoke.sh` (assert `7zz i` lists the Rar codec), `tests/test_readonly.py` (allowlist `archives/extract.py`)
- Test: `tests/test_archives.py`

**Interfaces:**
- Consumes: the `Location` columns `archive_location_id` and `member_path`; `File.hash`; `fs_path` and `open_ro` from `sources/readonly.py`.
- Produces:
  - `extract_archive(src: Path, dest: Path, *, max_bytes: int, min_free: int) -> ExtractResult`.
    - It extracts into a temp folder `dest.with_suffix(".partial")`, then renames that to `dest` on success. On failure it removes the temp folder.
    - Zip uses `zipfile`, streaming each member.
    - 7z and rar run `7zz x -y -o<tmp> -- <src>` with a list-first safety pass: `7zz l -slt`, rejecting unsafe paths and symlinks before extracting.
    - Multi-part rar and 7z sets are opened from the first volume only. The other volumes are recorded as covered and never extracted separately.
    - `ExtractResult(members: list[MemberInfo], skipped: list[tuple[str, str]], bytes_written: int)`, with `MemberInfo(member_path, size, mtime_ns)`.
    - Unsafe entries go to `skipped` with a reason: path traversal, absolute path, drive letter, symlink or link member.
    - It raises `ArchiveTooLarge` when the listed or streamed total exceeds `max_bytes`, or when free space would fall below `min_free`.
    - It raises `ArchiveError` for a corrupt archive, a password-protected archive, or a missing `7zz`.
  - `unpack_pending(session, config, progress=None) -> UnpackStats`.
    - For each live archive Location (kind `archive`, `member_path` NULL, hash known) whose File has no cache folder yet, it extracts to `<data_dir>/cache/archives/<hash>/`.
    - It then upserts member Locations with `root_id` of the archive's root, `rel_path` of the archive's rel_path, `member_path`, and `archive_location_id`.
    - Member Locations are hashed by the existing hasher. `fs_path` resolution for members points at the cache file.
    - Nested archives found among the members are unpacked one level deeper, into their own hash folder, and never further.
    - Same-hash archives at several Locations are extracted once, and every Location gets member rows.
    - `UnpackStats(archives, members, bytes_written, skipped, failed)`.
  - Job kind `"unpack"`, payload `{}`. A scan enqueues it when it saw new or changed archive Locations. It enqueues `"hash"` (candidates mode) afterwards.

- [ ] **Step 1: Write the failing tests** in `tests/test_archives.py`. Fixtures are built in `tmp_path` with `zipfile`; 7z and rar tests are `skipif(shutil.which("7zz") is None)`, and CI installs 7-Zip so they run there. For 7z, build the fixture with `7zz a`. For rar, use `7zz`'s rar reading against a fixture created at test time only if a rar creator is available; otherwise test multi-volume handling with 7z split volumes (`-v1k`). Tests:
  - `test_zip_extracts_members_streaming`: 3 members including a nested folder. Members are listed with sizes, and the content matches.
  - `test_zip_slip_skipped`: members `../evil.stl`, `/abs.stl`, `C:/x.stl` and a symlink entry are all skipped with reasons. Nothing is created outside `dest`.
  - `test_too_large_raises_and_cleans`: `max_bytes=10` raises `ArchiveTooLarge`, and neither `dest` nor `.partial` exists.
  - `test_corrupt_zip_raises`.
  - `test_7z_extracts` (skipif).
  - `test_7z_multivolume_opens_first_only` (skipif).
  - `test_unpack_pending_creates_member_locations`:
    - a scanned tmp root holding one zip with 2 STLs gives 2 member Locations with `archive_location_id` set;
    - the cache folder is named by the archive hash;
    - a second run extracts nothing.
  - `test_same_hash_archive_extracted_once`: two copies of one zip in different folders give one cache folder and member rows under both.
  - `test_nested_archive_one_level`: a zip inside a zip inside a zip. The inner zip is unpacked; the innermost is recorded as a member but not unpacked.
  - `test_sources_untouched`: the root tree is byte- and mtime-identical before and after `unpack_pending`. Reuse the existing read-only fixture helper.
- [ ] **Step 2:** Run `uv run pytest tests/test_archives.py -q`. Expected: FAIL.
- [ ] **Step 3:** Implement. Dockerfile: install 7-Zip in the runtime stage so that `7zz` is on PATH and can read RAR. Prefer the distribution's `7zip` package. If it lacks RAR, use `7zip-rar` or the official 7-Zip Linux build for `$TARGETARCH`, verified by a pinned SHA-256 in the Dockerfile. Report which was used. Add the smoke assertion that `7zz i` lists `Rar`.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass, with 7z tests skipped locally and running in CI.
- [ ] **Step 5:** Commit `feat(archives): unpack zip/7z/rar into the archive cache`.

### Task 4: Normalize, classify and variant tokens (pure functions)

**Files:**
- Create: `src/haversack/intake/normalize.py`, `src/haversack/intake/classify.py`, `src/haversack/intake/tokens.py`
- Test: `tests/test_intake_normalize.py`, `tests/test_intake_classify.py`, `tests/test_intake_tokens.py`, `tests/fixtures/intake_paths.txt` (synthetic paths only)

**Interfaces:**
- Consumes: `RuleSet` (Task 2).
- Produces:
  - `normalize_segment(seg: str, rules: RuleSet) -> NormSeg`, where `NormSeg(display, key, date_hint: str | None, fired: tuple[int, ...])`.
    - `display` keeps the original case with copy, site-id and archive suffixes stripped.
    - `key` is a lowercase, separator-collapsed form for matching.
    - `fired` holds the rule ids that fired.
  - `classify_segment(norm: NormSeg, rules: RuleSet) -> SegClass`, where `SegClass(kind, fired)` and `kind` is one of `noise`, `creator`, `release`, `bucket`, `name`.
    - Order: creator alias, then release (has a `date_hint`), then noise, then bucket, then name.
  - `detect_tokens(text: str, ext: str, rules: RuleSet) -> Tokens`, where `Tokens(support, scale_mm, edition, format, part, version, fired)`.
    - `support` is one of `presupported`, `unsupported` or None.
    - `scale_mm` is an int or None.
    - `format` comes from the extension.
    - `version` matches `v\d+`.
    - Support is None when there is no marker. Callers map None to `unknown`.
  - `model_stem(filename: str, rules: RuleSet) -> str`. It is the stem with support, format, part, version, scale and `STL_`/`LYS_`-style prefixes removed, normalized.

- [ ] **Step 1: Write the failing tests** with synthetic names that mimic the observed patterns:
  - `test_normalize_strips_copies_and_ids` (parametrized):
    - `Behir (2)` → display `Behir`;
    - `Dragon_(0)` → `Dragon`;
    - `Tower - Copy` → `Tower`;
    - `Sandworm - 6544268` → `Sandworm`;
    - `Pack.zip` (folder) → `Pack`;
    - `Pack_7z` → `Pack`;
    - `Ogre%20Chief+v2` → `Ogre Chief v2`.
  - `test_normalize_date_hints`:
    - `2021-03 - Tortles` → date `2021-03`, display `Tortles`;
    - `22.05 - Goblins` → `2022-05`;
    - `Month36_June2020_Knights` → `2020-06`.
  - `test_classify` (parametrized): `Supported` → noise; `Heroes` → bucket; `2021-03 - Tortles` → release; a segment matching an alias in a RuleSet built in the test → creator; `Behir` → name.
  - `test_detect_tokens` (parametrized):
    - `STL_Behir_Body_v02_Supported.stl` → support `presupported`, part `Body`, version `v02`, format `stl`;
    - `Ogre 32mm unsupported.3mf` → `unsupported`, 32;
    - `Ogre bust.stl` → edition `bust`;
    - `Ogre.stl` → support None, scale None.
  - `test_model_stem`: `STL_Behir_Body_v02_Supported.stl` and `Behir_Body_v02.stl` both → `behir`.
  - `test_fired_rule_ids_reported`: every non-name classification and every detected token carries at least one rule id.
- [ ] **Step 2:** Run the three test files. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(intake): segment normalization, classification and variant tokens`.

### Task 5: Grouping into candidates and suggestions

**Files:**
- Create: `src/haversack/intake/group.py`, `src/haversack/intake/suggest.py`
- Modify: `src/haversack/jobs/worker.py` (job kind `group`), `src/haversack/config.py` (`[inbox] scopes`), `deploy/haversack.docker.toml` (scope `consolidated` with prefix `Downloads`; new root `import`, kind `import`, at `/sources/import`), `deploy/compose.yaml` and `docs/deploy.md` (`CHANGE_ME_HAVERSACK_SHARE_HOST_PATH/Import:/sources/import:ro` on both services), `deploy/smoke.sh` (also mount an empty `/sources/import` `:ro` and assert it is `ro`)
- Test: `tests/test_intake_group.py`, `tests/test_intake_suggest.py`

**Interfaces:**
- Consumes: Tasks 2 and 4. Also the Location and File rows for mesh, slicer_project, sliced and image kinds, including archive members, that are live (not missing) and inside a scope.
- Produces:
  - `InboxScope(root: str, prefix: str = "")` in config, as `[[inbox.scopes]]` with `root` and `prefix`. Every root of kind `import` is always in scope.
  - `group_scope(session, config, scope: InboxScope) -> GroupStats`, where `GroupStats(candidates_new, candidates_updated, files_grouped, add_file_suggestions, skipped_leftover)`.
    - **Algorithm**, per spec §8.3 steps 1–4, 6 and 7:
      1. Normalize and classify each segment of the path, plus the member path for archive members.
      2. The model name is the nearest ancestor `name` segment. Otherwise it is `model_stem(filename)`.
      3. The prefix is the creator and release segments above it.
      4. `scope_key = f"{root}|{prefix_key}|{name_key}"`.
      5. Files with the same `scope_key` join one Model.
      6. Within a Model, files split into Variants by `(support or "unknown", scale_mm, edition or "full")`.
    - Images in a model folder never become VariantFiles. They feed the thumbnail suggestion.
    - Leftover-area Locations whose File has a non-leftover Location are skipped.
    - Same-hash files share one VariantFile, keyed by `file_id`.
    - **Idempotent:**
      - An existing `candidate` Model with the same `scope_key` is updated in place: new files are added, and vanished files' VariantFiles are kept with the Location marked missing.
      - An `accepted` Model is never edited. New files for it create one pending `add_files` Suggestion per run, replacing a previous pending one.
      - An `ignored` Model is left alone.
  - `suggest_for(session, model, rules) -> list[Suggestion]`. It supersedes the model's previous pending suggestions for unpinned fields only.
    - **name:** confidence 0.8 from a name segment, 0.5 from a filename stem.
    - **creator:** an alias match gives 0.9. A Patreon-style pattern (`<Name> - <Month> <Year>`, `<Name> Patreon`) gives 0.6.
    - **release:** a date-led segment under a creator gives 0.7, with title and date.
    - **print_type:** `resin` (0.8) if any file is lys, chitubox, presupported or a resin sliced format. Otherwise `either` (0.5).
    - **purchased:** true only via a release marked purchased. Otherwise there is no suggestion.
    - **thumbnail:** the largest image file in the model's folder subtree, 0.6.
    - Each suggestion has `rule_id` and a one-line `explanation`, e.g. `Name from folder "Behir" (rule normalize/name-segment)`.
  - `Model.confidence` = the minimum of the name confidence and the creator confidence. If there is no creator suggestion, it is the name confidence × 0.9.
  - Job kind `"group"`, payload `{}`. It runs every scope. The worker enqueues it after `hash` when the hash job's scope roots changed. The Inbox page also has a "Re-group" action.

- [ ] **Step 1: Write the failing tests** using synthetic trees built in tmp roots, then scanned and hashed with the existing functions:
  - `test_behir_two_variants`:
    - files `Behir/Supported/STL_Behir_Body_v02_Supported.stl` and `Behir/Unsupported/Behir_Body_v02_Unsupported.stl`;
    - expect one Model `Behir`, and two Variants with `presupported` and `unsupported`.
  - `test_unmarked_file_support_unknown`: `Ogre/Ogre.stl` → one Variant with support `unknown` and scale None.
  - `test_filename_stem_model_when_no_name_segment`: `new/Goblin_Archer_32mm.stl` under bucket `new` → Model `Goblin Archer`, scale 32, name confidence 0.5.
  - `test_creator_alias_and_release`: a correction alias `Bestiarum*` and the path `Bestiarum 2021-10 - Skragoths/Skragoth Warrior/Warrior.stl` → creator suggestion 0.9, release suggestion with date `2021-10`.
  - `test_archive_members_grouped`: a zip containing `Lich/Lich_Body.stl` and `Lich/Lich_Base.stl`, unpacked → one Model `Lich` with parts Body and Base.
  - `test_same_hash_one_variant_file`: the same STL in two folders of one model → one VariantFile.
  - `test_leftover_copy_skipped`: a copy under `_cleanup/` with an original elsewhere → `skipped_leftover == 1`.
  - `test_regroup_idempotent`: two runs → `candidates_new` 0 on the second, and identical row counts.
  - `test_accepted_model_untouched_and_add_files_suggested`:
    - accept a model, add a new file to its folder, rescan and regroup;
    - the Model's VariantFiles are unchanged, and one pending `add_files` suggestion lists the new file.
  - `test_suggestion_explanations_have_rule_ids`: every suggestion has a non-empty explanation and a non-null rule_id.
  - `test_images_feed_thumbnail_only`.
- [ ] **Step 2:** Run the two test files. Expected: FAIL.
- [ ] **Step 3:** Implement. Update compose and docs for the Import mount, and keep the placeholder tests in `tests/test_deploy_files.py` passing.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(intake): group files into candidate models with explained suggestions`.

### Task 6: Inbox API, actions, undo, learning and stats

**Files:**
- Create: `src/haversack/intake/actions.py`, `src/haversack/intake/stats.py`, `src/haversack/api/inbox.py`
- Modify: `src/haversack/api/app.py` (include the inbox router; owner-only), `src/haversack/api/schemas.py`, `src/haversack/cli.py` (`haversack inbox stats`), `tests/test_auth.py` (the inbox routes join the every-route-protected check)
- Test: `tests/test_inbox_actions.py`, `tests/test_inbox_api.py`

**Interfaces:**
- Consumes: Tasks 2 and 5.
- Produces, in `actions.py`. Every function takes `session` and model ids, writes Corrections with one `batch_id` and an `InboxBatch` snapshot, and returns the batch id.
  - `accept(ids)`: marks the pending suggestions of unpinned fields accepted, applies their values and sets status `accepted`.
  - `set_field(ids, field, value)`:
    - fields: name, creator, release, print_type, purchased, tags;
    - it pins the field and supersedes that field's pending suggestion;
    - a creator given by name is created if new.
  - `merge(ids, into_id)`: moves the variants and files into the target and marks the sources `ignored` with a merge note.
  - `split(model_id, variant_ids_or_file_ids) -> new_model_id`.
  - `ignore(ids)`.
  - `undo_last() -> batch_id | None`: restores the last not-undone batch's snapshot exactly, and marks it undone.
  - `learn_segment(segment_key, kind)`, where `kind` is `noise` or `bucket`: adds a correction Rule and re-groups and re-suggests the affected pending candidates.
  - `learn_alias(segment_key, creator_name)`: adds a CreatorAlias with source `correction` and re-suggests pending candidates.
  - `preview_rule(kind, payload) -> int`: counts the pending candidates a rule would change, without saving.
  - `accept_add_files(suggestion_id)`: attaches the files to the accepted model as the suggestion placed them.
- Produces, in `stats.py`:
  - `inbox_stats(session, scope=None) -> InboxStats`, where `InboxStats(candidates, accepted_as_is, accepted_fixed, fixed_by_field: dict, merged, split, ignored, pending, files_in_accepted, accept_rate, fix_rate)`.
  - `accepted_as_is` = accepted with no `set_field`, `merge` or `split` Correction before acceptance.
  - `accept_rate` = `accepted_as_is / (accepted_as_is + accepted_fixed)`.
- Produces, in `api/inbox.py`. All routes are owner-only through `require_owner`.
  - `GET /api/inbox?status&min_conf&max_conf&root&prefix&creator&q&sort&page&page_size` → paged rows: id, name, creator, files, variants, confidence, root, prefix, thumbnail_file_id.
  - `GET /api/inbox/{id}` → the model with variants, files (path, part, format, size), suggestions with explanations, and segments with classification and rule ids.
  - `POST /api/inbox/actions` with body `{action, ids, field?, value?, into_id?, variant_ids?, file_ids?}` → `{batch_id}`.
  - `POST /api/inbox/undo`.
  - `POST /api/inbox/learn` with `{type: "segment"|"alias", segment_key, kind?, creator?}` → `{rule_id, affected}`.
  - `GET /api/inbox/learn/preview?...` → `{affected}`.
  - `POST /api/inbox/regroup` → enqueues a `group` job.
  - `GET /api/inbox/stats`.
  - `GET /api/files/{file_id}/content`:
    - streams the primary Location's bytes read-only (archive members from the cache);
    - images only (`image` kind), with the right content type;
    - owner-only, used for thumbnails.
- CLI `haversack inbox stats [--config]` prints the stats as a table.

- [ ] **Step 1: Write the failing tests:**
  - `tests/test_inbox_actions.py`:
    - `test_accept_applies_suggestions`;
    - `test_set_field_pins_and_supersedes`;
    - `test_merge_moves_files`;
    - `test_split_creates_model`;
    - `test_ignore`;
    - `test_undo_merge_restores_exactly` (compare full row dumps of model, variant, variant_file and suggestion before and after);
    - `test_undo_split_restores_exactly`;
    - `test_learn_noise_regroups_pending_only` (an accepted model and a pinned field are unchanged);
    - `test_learn_alias_resuggests_pending_only`;
    - `test_preview_counts_without_saving`;
    - `test_accept_add_files`;
    - `test_stats_accept_and_fix_rates`, with a scripted session: 3 accepted as-is, 1 renamed and accepted, 1 merged, 1 ignored → `accept_rate == 0.75`, `fixed_by_field["name"] == 1`.
  - `tests/test_inbox_api.py`:
    - owner list, detail and actions round-trip;
    - a viewer gets 403 on every inbox route;
    - a cross-site POST is blocked (Task 1);
    - `/api/files/{id}/content` returns image bytes, and returns 404 for a non-image file.
- [ ] **Step 2:** Run the two test files. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5:** Commit `feat(inbox): review actions, undo, rule learning and accept/fix stats`.

### Task 7: Inbox UI

**Files:**
- Create: `frontend/src/pages/Inbox.tsx`, `frontend/src/pages/Inbox.module.css`, `frontend/src/components/CandidateDetail.tsx`, `frontend/src/components/CandidateDetail.module.css`, `frontend/src/pages/Inbox.test.tsx`
- Modify: `frontend/src/App.tsx` (nav item "Inbox", owner only), `frontend/src/api/schema.d.ts` (regenerate from the LAN port)

**Interfaces:**
- Consumes: Task 6 endpoints.
- Produces an owner-only page at `/inbox`:
  - **Table:** TanStack Table with columns thumbnail, name, creator, variants (chips like `presupported`, `unsupported 32mm`, `unknown`), files, confidence (bar), root/prefix.
  - **Filters:** status (default `candidate`), a confidence range, root, prefix, creator and text.
  - **Selection:** checkboxes, shift-click range select and select-all-filtered.
  - **Bulk bar:** Accept, Set creator…, Set print type…, Merge…, Ignore, Undo last, and "Accept all ≥ X% confidence" with a confirm showing the count.
  - **Detail panel** for the focused row:
    - the thumbnail via `/api/files/{id}/content`;
    - editable fields with their suggestion and explanation underneath ("why");
    - a file tree grouped by variant, with part and format;
    - path segments as chips coloured by class; each chip has a menu "Treat as noise" / "Treat as bucket", which shows the preview count, then confirms and calls learn;
    - "Set creator" offers "also add alias `<segment>` (affects N pending)";
    - Split: select files or variants, then "Split into new model".
    - Pending `add_files` suggestions on accepted models appear as a banner, "Add N files to accepted model X", with an Accept button.
  - **Keyboard:** j/k move, a accepts the focused row, x toggles selection.

- [ ] **Step 1: Write the failing tests** in `frontend/src/pages/Inbox.test.tsx`, mocking the API:
  - the table renders rows with variant chips;
  - selecting 2 rows and clicking Accept POSTs `{action: "accept", ids: [..]}`;
  - "Accept all ≥ 80%" shows the count and posts only those ids;
  - the detail shows the explanation text for the name suggestion;
  - "Treat as noise" calls preview, shows "affects N", and posts learn on confirm;
  - Undo posts `/api/inbox/undo`;
  - a viewer (`/api/me` role viewer) has no Inbox nav item.
- [ ] **Step 2:** Run `npm --prefix frontend test -- --run`. Expected: FAIL.
- [ ] **Step 3:** Implement following the existing page patterns (Duplicates, Sources). Regenerate `schema.d.ts` from a LAN-only dev server on 8081. The inbox gets the most visual care (spec §13): clear confidence, explanations visible without extra clicks, fast bulk work.
- [ ] **Step 4:** Run `npm --prefix frontend test -- --run`, `npm --prefix frontend run build` and `uv run pytest -q`. Expected: all pass. Also open the dev UI on 8081 against a tmp config with a synthetic tree, and click through accept, merge, split, undo and learn.
- [ ] **Step 5:** Commit `feat(ui): review inbox`.

### Task 8: Deploy, owner review and measurement

- [ ] **Step 1:** Open the PR with the user's OK, let CI pass, and merge with the user's OK. CI publishes `latest`. Record the CI times and the image size change caused by 7-Zip.
- [ ] **Step 2 (controller, with the user's OK; SSH):**
  1. Add the Import mount to the NAS compose copy, in both services.
  2. Pull, then `docker compose up -d`.
  3. Confirm `/proc/mounts` shows `/sources/import` as `ro`.
  4. Confirm the Host check: `curl -H "Host: evil.example.com" http://<nas>:8081/api/roots` → 403, and plain → 200.
- [ ] **Step 3: Cookie setting [owner OK]:** in the Cloudflare Access app, set the cookie SameSite attribute to Lax (Additional settings → Cookie settings). This is defence in depth for cross-site writes on the tunnel. Record that it's set.
- [ ] **Step 4: Unpack and group.** Trigger a scan of `consolidated`; `unpack`, `hash` and `group` follow. Record:
  - archives unpacked, members, bytes written, skipped entries with reasons (counts only), and failures;
  - candidates, files grouped, variants by support state, and the share of `unknown` support;
  - the wall time of each job, and peak worker memory from a `docker stats` sampler (stopped afterwards).
- [ ] **Step 5: Examples.** Pick 8 example groupings for the results doc, covering a two-variant model, a zip-member model, a stem-named model, an `unknown`-support model and any creator or release hit. Describe each with generic labels, never Downloads file names. Show the explanations.
- [ ] **Step 6: [owner] Review the inbox** on the Downloads set: accept, fix, merge, split and ignore until no candidates are pending. Use the learning actions where they help.
- [ ] **Step 7: Measure** with `haversack inbox stats` in the web container: accept rate, fix rate, fixes by field, merges, splits, ignores, and rules learned (count by kind). Note which patterns the rules got wrong, as input for M4, M5 and 5b.
- [ ] **Step 8: Sources untouched.** Repeat the M3b check on the Behir consolidated copy and the library folder (same figures expected). Also check that a zip in `Consolidated/Downloads` is byte- and mtime-identical before and after unpacking.
- [ ] **Step 9:** Back up with `haversack db backup`.
- [ ] **Step 10: Write the results doc** `docs/milestones/m3c-import-inbox.md`. Include numbers from steps 4–9, the example groupings (generic labels), the accept/fix rates, and the deviations. Leave out hostnames, emails, share host paths and Downloads file names.
- [ ] **Step 11:** Commit `docs: milestone 3c import inbox results`, push with the user's OK, and tag `m3c`.
