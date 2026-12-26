# Haversack — Design

*Whatever you're looking for is always on top.*

Status: draft for approval · 2026-11-27

## 1. Intent

Haversack is a self-hosted library for 3D-print models (mostly resin D&D minis) that replaces Manyfold. Manyfold treats one folder as one model and organizes by folder layout. That breaks on Patreon and Kickstarter releases, which arrive as nested zips full of variants, and every attempted cleanup turned into moving folders that the next download broke again.

Haversack **organizes records, never files**. Files are indexed where they sit, identified by content hash, and grouped into database records: models, variants, creators, releases, collections and print plates. All organizing is views over those records.

The questions it must answer quickly, for a DM running a live campaign:

- "What do I have that works as a hobgoblin / an elder brain / a Behir?"
- "Is there a presupported version? In 32mm?"
- "What did I put on the Chapter 7 plates?"
- "Who made this, which release was it, and did I pay for it?"

Users: the owner (full control) and a couple of friends (read-only browsing), reached through the owner's existing Cloudflare tunnel.

## 2. Goals, non-goals, anti-goals

**Goals**
- Index every model file on the NAS read-only, including files inside zip/7z/rar archives.
- Find exact duplicates (confirmed by full hash) and near-duplicate candidates, and report them. Never act on them automatically.
- Turn messy release folders into models and variants using explainable rules, with an inbox where the owner accepts, fixes, merges and splits suggestions in bulk.
- Collapse creator spellings into one creator through an alias table that grows from corrections.
- Search and filter by creature type/category, creator, release, tag, print type and variant (for example "presupported AND 32mm").
- Thumbnails, an in-browser 3D viewer, and zip download of a model or variant.
- Print plates (sliced files) linked to models and to a campaign and chapter, with a print log.

**Non-goals (for now)**
- Physical cleanup of duplicates. This is milestone 8: a separate, dry-run-first tool, approved item by item.
- Sending jobs to printers or controlling them.
- Required AI. AI assist (section 9b) is optional and off by default. Nothing may depend on it.
- Multi-user accounts, sharing or permissions beyond owner/viewer.
- Mobile apps. A responsive web UI is enough.

**Anti-goals (failure even if it "works")**
- Haversack writes, moves, renames or deletes any source file. This includes "filing" files from the import folder into a library tree, which is the Manyfold trap.
- A rescan or rule change silently overwrites something the owner accepted or edited.
- The same wrong suggestion keeps coming back after the owner corrected it.
- Grouping decisions nobody can explain ("why is this file in this model?").
- It drags the NAS down: high constant CPU, multi-GB RAM, or thrashing disks during normal use.
- Personal paths, emails or secrets end up in the git repo.

## 3. Constraints

- **Source files are read-only.** Every source mount is `:ro` in Docker. The code that touches sources opens files only in read mode, and a test asserts that a scan leaves a fixture tree byte-for-byte and mtime-for-mtime unchanged. The app writes only under its data volume.
- **App data (DB, caches, thumbnails) lives on a local NAS volume**, never on SMB/NFS. SQLite over network filesystems is unreliable.
- **The NAS is a Ugreen DH4300 Plus: Rockchip RK3588C, ARM64 (4× Cortex-A76 + 4× A55), 8 GB RAM shared with UGOS and other containers, 2.5 GbE.**
  - The image must be **linux/arm64**. Also build amd64 so the image stays publishable and testable elsewhere.
  - Every native dependency must have an aarch64 build: numpy, trimesh and Pillow have aarch64 wheels, and `7zz` has an arm64 release.
  - No x86-only binaries.
- **Light on the NAS.** Memory budget: web under about 300 MB RSS. The worker stays under about 1.5 GB, with a memory guard that skips or decimates a mesh before loading it if its size suggests it would go over. Background work runs one heavy job at a time at low priority, and thumbnails need no GPU.
- **Deployment:** Docker, managed as a Portainer stack, exposed through the existing Cloudflare tunnel. Cloudflare free plan request bodies are capped at 100 MB, which matters for uploads.
- **Publishable later.** Personal paths, emails and tokens live in a git-ignored config file. The repo ships `haversack.example.toml`.
- **Names:** `haversack` for the repo, Python package, CLI and image. PyPI `haversack` is free. No Docker Hub repo is named exactly `haversack`. Publish the image to `ghcr.io/<owner>/haversack`.
- **The owner maintains it.** They're technical but not a professional engineer, so favor boring, well-documented libraries and readable code over cleverness.
- **Never write to `X:\`, `S:\`, OneDrive or Downloads** during development either. The one-time consolidation (section 6) writes only to new NAS locations outside `X:\`, and only after the owner approves its plan.

## 4. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Python (FastAPI) + SQLite + server-rendered pages with htmx | One language, smallest footprint, easiest to maintain. Rich drag-and-drop interactions take more effort. |
| **B (chosen)** | **Python (FastAPI) + SQLite backend, React + TypeScript frontend** | **A richer, app-like inbox and viewer. Costs two toolchains, a Node build step and roughly twice the code.** |
| C | Fork MeshVault (C#/Blazor) | Working variant splitting and a viewer on day one. But it's C#, built on "a folder is a model", has a young single-maintainer upstream, and every key feature would be new code in a foreign design. |

**The owner picked B.** Prior art was reviewed and ideas are borrowed, not code. None of the three projects handles creator aliases, 7z/rar indexing, or sliced plates linked to models and campaigns:

- **From MeshVault:** the sculpt/variant split driven by an editable token vocabulary, pinned manual corrections that survive rescans, a "regroup without moving" operation, and rescans that reconcile instead of rebuilding.
- **From FindAModel:** cascading path rules, where a rule on a folder applies to everything below it. In Haversack these are stored in the DB, keyed by path prefix, because source folders are read-only and can't hold rules files.
- **From Model Hub:** exact-hash plus "same shape, different bytes" duplicate classes, and parsing metadata out of sliced files.

Model Hub moves files on import, so it was ruled out as a base. FindAModel is in Rust, so it was too.

## 5. Architecture

**One Docker image, two processes** (an entrypoint runs both, or the compose file runs the same image twice):

- **web:** FastAPI. Serves the JSON API and the built React app as static files.
- **worker:** a Python process that pulls jobs from a `job` table in the same SQLite DB. Jobs cover scanning, hashing, archive unpacking, grouping and suggestions, thumbnails and previews, and near-duplicate fingerprints. It runs heavy jobs one at a time, under `nice`/`ionice`, and resumes after a restart.

**Database:** SQLite in WAL mode with FTS5 for search, using SQLAlchemy 2 + Alembic for migrations. The worker does most writes. The web process writes owner edits. WAL plus short transactions keeps this safe.

**Frontend (my calls):** React + TypeScript + Vite, with TanStack Query (server state), TanStack Table (inbox and duplicate grids, bulk selection) and react-three-fiber / three.js (viewer). A TypeScript API client is generated from FastAPI's OpenAPI schema. A multi-stage Docker build compiles the frontend, so the runtime image has no Node.

**Python:** 3.12 in the image, managed with `uv` (my call). Key libraries: `trimesh` (mesh loading, stats, decimation), `numpy`, `Pillow`. `py7zr` or a bundled `7zz` binary handles 7z and rar; the builder picks, but rar must work.

**CLI:** `haversack` (Typer). It is used for admin tasks inside the container (`scan`, `rules export/import`, `db backup`) and on the PC for the one-time consolidation (section 6).

**Volumes:**
```
/data                      local NAS volume (rw): haversack.db, cache/archives, cache/thumbs, cache/previews, config
/sources/nas               the NAS "STL Library" share            (ro)
/sources/consolidated      new NAS share, see section 6           (ro)
/sources/import            drop folder                            (ro)
/sources/plates            sliced plates folder                   (ro)
/sources/uploads           app-owned upload area (later)          (rw, the only rw source)
```
The real share names and paths live in the git-ignored config and the compose file's environment, not in code.

## 6. Sources and intake

The **NAS becomes the only source.** There is no PC agent.

**One-time consolidation (runs on the PC, before or alongside milestone 3):**
1. `haversack consolidate plan` scans `S:\3D Printing`, OneDrive `3D Prints` and Downloads read-only. It applies a per-source type allowlist and writes a plan listing every file to copy, its destination and its size. It copies:
   - all of `S:\3D Printing`, keeping its folder tree (the curated `D&D` folder is copied whole because its folder names are ground truth), filtered to meshes, slicer projects, sliced files, archives and images/PDFs that sit in model folders;
   - from OneDrive `3D Prints`, model, archive and sliced files only;
   - from Downloads, **only** mesh, archive and sliced file types, with `Telegram Desktop\` and other configured folders excluded. Downloads holds a lot of unrelated personal media, and none of it may be indexed.
2. The owner reviews and approves the plan.
3. `haversack consolidate copy` copies to the new NAS location. It is resumable and skips files already copied and verified.
4. `haversack consolidate verify` full-hashes both sides and writes a "verified, safe to remove from PC" report. **The owner deletes from the PC themselves.** Haversack never deletes.

Estimated size is about 127 GB plus about 11 GB; `X:` shows 625 GB free. Duplicates already on the NAS are copied anyway (an estimated 50–75 GB), because keeping the curated tree intact is worth more. Duplicates are handled as records.

**Proposed NAS layout (outside `X:\`, a new share, so "never write under X:" holds):**
```
\\<nas>\Haversack\
  Consolidated\S-3D Printing\...      (curated D&D lives in here)
  Consolidated\OneDrive 3D Prints\...
  Consolidated\Downloads\...
  Import\                              drop folder, the owner writes here
  Plates\                              Chitubox saves .ctb here
```

**Ongoing intake:**
- **Drop folder (main path):** the owner (or the browser's save location) puts files in `Import\`. **Files stay where they land permanently.** The scanner picks them up, and the inbox turns them into records.
- **Plates:** Chitubox saves sliced files to `Plates\`.
- **UI upload (later, after milestone 6):** uploads go into the app-owned `/sources/uploads` in chunks, to get past the tunnel's 100 MB limit. Until then, big files go through the drop folder.

**What the curated folder looks like** (observed read-only, 2026-11-27): `S:\3D Printing\D&D\` has top-level sets: `Monsters` (121 subfolders), `Minis`, `PCs`, `Beast Shapes`, `Lost Mines of Phandelver`, `OpenForge`, `Modi Boxi`, `Initiative Tracker II`, props, bases and tokens. Under `Monsters\`, folder names are mostly **creature names in mixed styles** (`Behir`, `Bugbear Leader`, `blue-slaad`, `chain-devil-01`, `DD-yochlol-files`, `CultistSorcerer_32mm_Supported`), and some are **groups** (`Aberrations`, `Bandits`, `Derros`, `Doppelgangers`). Inside each is usually the release's own tree (`Behir\Behir\Supported|Unsupported\…`, a `__MACOSX` copy, a `Product Thumbnails_Dungeon Classics_May 2026_Behir.jpg`). There is **no creator level and no purchased marker**. Seeding rules:
- the top set + normalized `Monsters\<name>` gives the category, and creature-name folders become categories under `Monsters`, possibly under a group folder;
- **everything in the curated folder is purchased** (the owner's statement);
- **creator** comes from, in order: (1) hash matches to NAS copies whose paths contain a known creator, (2) product-thumbnail filenames and release-folder names, (3) the inbox. The curated folder seeds categories mainly, and seeds aliases only through those matches.

**After consolidation, curation happens only in Haversack.** The curated folder seeds categories, the alias table and purchased flags once (milestone 4). After that it's an ordinary read-only source. Rule learning comes from inbox corrections, not folder changes.

**Source priority** (which copy is primary when a file exists in several places), highest first: curated (`Consolidated\S-3D Printing\D&D`) > other consolidated S: > NAS library > Import > Downloads/OneDrive consolidated > NAS "leftover" areas. Within a root, paths under `_cleanup`, `_review`, `Uploaded`, `#recycle` and `.manyfold` are **leftover areas**. They are indexed for the duplicate report but never used as a primary copy, and never generate new candidate models when a copy exists elsewhere. Priorities and leftover patterns are config.

## 7. Data model

The user's starting model, refined. Field lists are indicative; the builder finalizes columns.

- **SourceRoot:** id, name, container path, priority, kind (`library`, `consolidated`, `import`, `plates`, `uploads`), include/exclude glob patterns, extension allowlist, leftover patterns.
- **File:** content identity. id, `hash` (BLAKE2b-256 of the full content, nullable until computed), `quick_fp` (size + hash of first and last 1 MiB), size, ext, kind (`mesh`, `slicer_project`, `sliced`, `archive`, `image`, `doc`, `other`), mesh stats (triangles, bounding box, volume, when computed).
- **Location:** where a File appears. id, file_id, root_id, rel_path, mtime, size, `archive_location_id` + `member_path` (if inside an archive), first_seen, last_seen, `missing` flag (set when a rescan no longer finds it; never auto-purged). Unique on (root, rel_path, archive member).
- **Creator:** id, canonical name, url, notes.
- **CreatorAlias:** id, creator_id, pattern, pattern_type (`literal`, `glob`, `regex`), source (`seed`, `correction`, `manual`). Matching is case- and punctuation-insensitive after name normalization.
- **Release:** id, creator_id, title, date (year-month precision allowed), source path prefixes, purchased flag.
- **Category:** hierarchical (parent_id), for example `Monsters › Aberrations › Nothic`. Seeded from the curated folder. Optional `srd_monster` link later.
- **Model:** id, name, creator_id, release_id, category_ids (many), tags (many), print_type (`resin`, `fdm`, `either`), purchased flag (inherited from release unless set), notes (owner only), thumbnail (file or generated), status (`candidate`, `accepted`, `ignored`), `pinned_fields` (fields the owner set by hand, which rules never overwrite).
- **Variant:** a model's set of files sharing **support state × scale × edition**:
  - support: `presupported`, `unsupported`, `unknown`
  - scale: mm value, or null
  - edition: `full`, `bust`, `base-only`, `alt-pose:<label>`, …

  *Refinement of the original "support × scale × format × part" key.* Making format and part into variants would turn the Behir (3 parts × STL/LYS) into six variants. Instead, each **VariantFile** row carries `format` (stl/obj/3mf/lys/chitubox/…) and `part` (body, torso, base, weapon-left, …). "Is there a presupported 32mm?" is a variant question. "Do I have the Lychee file?" is a format filter on its files.
- **VariantFile:** variant_id, file_id, part label, format, primary location (computed from priority).
- **Collection:** a named, ordered list of models (manual). **SavedFilter:** a named query (JSON).
- **Campaign:** name, short code (`TSO` = *Phandelver and Below: The Shattered Obelisk*), notes. Chapters are free-text labels on plates.
- **Plate:** a sliced file (`.ctb`, `.cbddlp`, `.goo`, sliced `.3mf`/gcode) plus its slicer project if known. Fields: file_id, name, campaign_id, chapter label, printer, layer/print-time metadata parsed when available, preview image if the format embeds one. **PlateModel:** plate_id, model_id, variant_id (optional), count.
- **PrintLog:** plate_id, date, printer, outcome (`success`, `partial`, `fail`), notes, source (`manual`, `home_assistant` later).
- **Suggestion:** target (candidate model, file or variant), field, proposed value, confidence 0–1, rule_id, explanation text, status (`pending`, `accepted`, `rejected`, `superseded`).
- **Rule:** id, kind (`variant_token`, `noise_token`, `part_token`, `normalize`, `path_rule`, `creator_alias`, `category_keyword`), payload (JSON), origin (`builtin`, `seed`, `correction`), enabled, created_at. Exportable/importable as TOML so a good rule set can ship with the repo minus personal data.
- **Correction:** a log of owner edits in the inbox (before → after, which suggestion or rule it overrode). This drives rule learning and makes it explainable.
- **Job:** kind, payload, status, attempts, progress, error, timestamps.

## 8. Import pipeline

### 8.1 Scan (incremental)
- Walk each root and record Locations. Skip files whose (path, size, mtime) is unchanged since the last scan. Mark vanished ones `missing`.
- Exclude junk always: `__MACOSX`, `._*`, `.DS_Store`, `Thumbs.db`, `desktop.ini`, `#recycle`, `.manyfold` internals, `@eaDir`.
- Compute `quick_fp` for every new or changed file. Full-hash files that share a size with another file right away, since those are duplicate candidates. Full-hash everything else in background idle time. Nothing is "confirmed duplicate" without matching full hashes.
- First full NAS scan: about 1.1 TB on local disk. The builder should estimate time on the real NAS and show progress. The hash stage must be resumable.

### 8.2 Unpack archives
- zip, 7z, rar (including multi-part sets) are extracted into `/data/cache/archives/<archive-hash>/`. That is never next to the source. Members get Location rows with `archive_location_id` + `member_path` and are hashed like any file. Nested archives get one level of recursion, more if cheap.
- Archives with the same hash are extracted once.
- Cache policy: keep extracted members for meshes in use. The builder may add eviction with re-extract on demand, as long as the index survives eviction.
- Folders *named* like archives (`….zip`, `…_7z`) are ordinary folders, normalized in 8.3.

### 8.3 Group into candidate models and variants

Each step records the rule ids that fired, so the UI can show why a file is where it is.

1. **Normalize each path segment** (`normalize` rules):
   - URL-decode and turn `+` into a space;
   - strip copy suffixes `(2)`, `_(0)`, ` - Copy`;
   - strip site IDs `#121`, and `.zip`/`_7z`/`.rar` suffixes on folder names;
   - strip transfer prefixes `myairbridge-…`, `Telegram Downloads`, `Torrents`;
   - pull out dates in the observed formats (`2021-03 - …`, `22.05 - …`, `Month36_June2020_…`) as release-date hints;
   - normalize case and separators for matching only. Display names keep the original case.
2. **Classify each segment** as one of: `noise` (Supported, Unsupported, STL, LYS, Chitubox, Files, 32mm, `Product Thumbnails…`, …), `creator` (alias table match), `release` (date-led or matching a known Release), `bucket` (generic: `Heroes`, `new`, `Misc Models`, `Supported (3)`) or `name`.
3. **Detect variant tokens** in segments and filenames:
   - support: `presupported|pre-supported|supported` vs `unsupported|no supports`;
   - scale: `\b(28|32|35|54|75|90|…)\s?mm\b`;
   - edition: `bust`, `base`, `alt`/pose markers;
   - format: from the extension;
   - part: from filename tokens like `Body`, `Torso`, `Base`, `Head`, `Arm_L`.

   The token lists are Rules, seeded from the scan statistics and extended by corrections.

   **How often markers appear** (November scan, NAS + S:, 45,279 mesh/project files, leftover areas excluded):
   - 26% say supported, 3% say unsupported, and 13% are `.lys`/`.chitubox` projects;
   - **56% carry no support marker**, spread over about 3,900 folders;
   - only 15% name a scale.

   Two more inference steps therefore run for unmarked files, in this order:
   - **Sibling pairing rule** (high confidence). If an unmarked mesh has a twin in the same model, meaning the same normalized stem after removing support, format and version tokens and prefixes like `STL_`/`LYS_`, and that twin is marked supported, the unmarked one is **unsupported**. The mirror case applies too: twin marked unsupported → unmarked is supported, at medium confidence. Example: `Supported\STL_Behir_Body_v02_Supported.stl` + `Unsupported\Behir_Body_v02.stl` (or an unmarked `Behir_Body_v02.stl`).
   - **Geometry support detection** (medium confidence, background, optional per config). This runs only on meshes whose support state is still unknown after names and pairing. It uses heuristics on the loaded (decimated) mesh: a large thin, flat-bottomed raft at minimum Z; many small, thin, near-vertical connected components or struts below the main body; a high share of the triangle count in that lower region. It produces a suggestion with its own rule id. It never overrides a name or pairing result. Accuracy is **unknown**: milestone 3 measures it against files whose support state is known from names, and it ships enabled only if precision is good (target ≥ 90%). Thresholds are the builder's call.
   - Anything still undecided stays **`support: unknown`**, shown as such and filterable. FDM-only models skip support detection.
   - **Scale is never guessed from geometry.** Unstated scale stays null ("scale not stated"), because a 75mm hero and a 32mm ogre can be the same height.
4. **Model boundary:** the model is the nearest ancestor segment classified `name`, after removing noise and variant segments. If there is none, use the filename stem with variant, part and version tokens (`v02`) removed. Files that reduce to the same model name under the same release/creator prefix join one candidate. This is how `Behir\Supported\STL_Behir_Body_v02_Supported.stl` and `Behir\Unsupported\Behir_Body_v02.stl` become one model with two variants.
5. **Path rules** (stored in the DB, keyed by path prefix and cascading to descendants) override the defaults. For example: "under `Bestiarum*/` the creator is Bestiarum Miniatures; depth +1 is the release; depth +2 is the model". "Treat `Heroes/` as a bucket." These are created from inbox actions ("apply to everything under this folder").
6. **Files in leftover areas** attach to the existing model of their hash. They never seed a new candidate if a copy exists in a non-leftover area.
7. **Same-hash files in different places** always resolve to the same File. A model's variant references Files, not Locations, so duplicates never create duplicate models.

### 8.4 Suggest metadata
- **Creator:** alias table match on any segment → high confidence. Patreon-style naming patterns → medium.
- **Release:** a date-led segment under a creator → title + date.
- **Category / creature type:** from the curated category tree (exact or fuzzy name match, plus keyword rules: `slaad` → Slaadi), then from tokens.
- **Print type:** resin if `.lys`/`.chitubox`/presupported/a resin sliced file is present; FDM if the file came from a known FDM area; otherwise `either`.
- **Purchased:** true if the model came from the curated set, or via its release.
- **Thumbnail:** an image file in the model's folder tree (product thumbnails, renders) first, rendered only if none exists.
- Each suggestion stores confidence, rule id and a one-line explanation. AI assist (section 9b) is an optional extra source of suggestions. Nothing requires it.

### 8.5 Review inbox (owner only)
- The unit is a **candidate model**: proposed name, creator, release, category, tags, variants, a file tree, thumbnail, and why each was suggested.
- **Bulk actions on a selection:** accept; set field (creator, release, category, tags, print type); merge into one model, or into an existing accepted model; split (drag files or variants out into a new model); ignore (not a model, for example promo images); "apply to everything under this folder" (creates a path rule).
- Sorting and filtering by confidence, source root, creator and path prefix, so the owner can batch-accept high-confidence groups and work the rest.
- **Feedback into rules:**
  - Setting a creator on something whose segment didn't match adds that segment as a `correction` alias, after a one-click confirm that shows how many other pending candidates it would affect.
  - Marking a segment as noise or bucket adds a token rule.
  - Correcting a split or merge can create a path rule.
  - New rules re-run suggestions on **pending** candidates only. Accepted models and pinned fields are never touched. The UI shows "this rule would change N pending items" before saving.
- Undo for the last bulk action, at least.
- **New files under an accepted model** (my call). An example is a creator update, or a v03 dropped next to v02. These never attach silently. A rescan that groups new files into an accepted model's name, folder or path rule creates a pending **"add N files to accepted model X"** suggestion. It shows the proposed variant placement, and one click accepts it. Suggestion targets therefore include a membership change on an accepted model. Files that vanish from an accepted model are marked `missing` and shown on the model, never removed.

### 8.6 Duplicate report
- **Exact duplicates:** groups of Locations sharing a full hash, with size, wasted bytes, the primary copy (by priority) and the leftover-area flag. Filter by root, by folder pair (for example "`_cleanup` vs originals"), and by size.
- **Near-duplicate candidates:** same normalized name and similar size (for example within 10%), or matching mesh fingerprint (triangle count, bounding box, volume within tolerance) where trimesh can load the file. The owner confirms or dismisses. A confirmed near-duplicate links Files as "same sculpt" so both show under one variant. Thresholds are the builder's call, tuned on real data.
- **Read-only.** It exports CSV and JSON. Physical removal is milestone 8, separate.

## 9. Other features

- **Thumbnails:** the worker renders a PNG per model or variant. It's CPU-only: trimesh loads the mesh, decimates it if over a triangle budget, and a software rasterizer or a headless offscreen renderer draws it (builder's call; no GPU, bounded RAM). There is a fixed camera and a neutral material. Large files (hundreds of MB STLs) are processed one at a time with a memory guard.
- **3D viewer:** react-three-fiber. It loads a **decimated GLB preview** the worker generates and caches, not the raw STL, so it stays usable over the tunnel. A "load full resolution" button is available on the LAN.
- **Search and filter:** FTS5 over model names, alias-expanded creator names, release titles, categories and tags. Facets for creature type/category, creator, release, tag, print type, support, scale, format, purchased, campaign. Saved filters.
- **Download:** stream a zip of a model or variant on the fly from primary locations (or the archive cache) with no temp files. Format filter, for example "STL only".
- **Access control:** Cloudflare Access is the gate. The app verifies `Cf-Access-Jwt-Assertion` (team domain and audience in config) and reads the email from it. It never trusts the plain email header. Roles:
  - **owner:** emails in config. Everything.
  - **viewer:** any other Access-authenticated email. Browse, search, viewer, download. No inbox, notes, purchased flags or print logs.

  LAN use without Cloudflare (my call): the app listens on **two ports**. The **tunnel port** (8080) always requires a valid Access JWT, whatever the source IP. The `cloudflared` connector may run on the NAS, so tunnelled requests can arrive from LAN or Docker-bridge addresses. A source-IP check is therefore never used for trust. An optional **LAN port** (8081, disabled unless `lan_owner_port` is set) treats requests as owner. It must never be the tunnel's target, and the compose file publishes it to the LAN only. The docs warn about this explicitly.
- **Later:**
  - Home Assistant print-log entries: a token-authenticated endpoint and HA automation docs.
  - Linking categories to D&D 5e SRD monster names: the SRD is CC-BY-4.0, so the list can ship with attribution.
  - Chunked UI upload.

## 9a. Settings UI (owner only)

There is one Settings area in the React app. The config file supplies defaults and bootstrap values. The UI edits everything that is safe to change at runtime, and changes are stored in the DB.

- **Sources:** list the roots, with path (must be a mounted container path, validated), kind, priority, include/exclude globs, extension allowlist, and enabled. Add or disable a root. "Scan now" per root, with last scan time and counts.
- **Rules:** view, enable/disable, edit, export and import the rules (token lists, path rules, creator aliases, normalizers), each showing how many items it affects.
- **Worker:** pause/resume, a quiet-hours window, a thumbnail/preview on/off toggle, geometry support detection on/off, and the job queue with errors and retry.
- **AI assist** (section 9b).
- **Config-file only, never editable in the UI**, so a UI mistake can't lock the owner out or grant access: owner emails, Cloudflare Access team domain and audience, the LAN owner port, and the data directory.

## 9b. AI assist (optional)

AI assist is off by default. Haversack is fully usable without it. It uses the Claude API through the official `anthropic` Python SDK.

**What it does** (each one toggled separately):
1. **Creature mapping:** suggests "works as" links from models to D&D 5e monster names, using the SRD list plus the owner's category tree. "Astralkin Warriors" → githyanki warrior, for example.
2. **Inbox second opinion:** for low-confidence candidates, it suggests a clean model name, creator, release, category and tags from the folder and file names. This is shown beside the rule-based suggestion.
3. **Image tagging:** it tags creature, weapon, pose and mounted/on-foot from product images in the release.
4. **Plain-English search:** it turns "presupported 32mm undead on foot" into structured filters, which are shown as editable filter chips before the search runs.

**Settings → AI assist page:**
- **Enable toggle and API key field.** The key is write-only in the UI: after saving, only the last 4 characters show, and the API never returns it. It's stored in `/data/secrets/anthropic.key` (file mode 0600). It is never stored in the DB, so DB backups and exports never contain it, and it never appears in logs. The environment variable `ANTHROPIC_API_KEY` overrides the stored key if set.
- **Test connection** button: a minimal request that reports success or the API error.
- **Model per feature:** a choice of Claude Opus 5.5 (`claude-opus-5-5`, default), Claude Sonnet 5.5 (`claude-sonnet-5-5`) or Claude Haiku 5.5 (`claude-haiku-5-5`). Model IDs live in one place in code so they're easy to update.
- **Spending limits:** a per-run cap and a monthly cap in dollars. Runs stop cleanly when a cap is hit.
- **Usage log:** each run's feature, model, item count, input/output/cached tokens (from `response.usage`), estimated cost, and status.
- **Bulk run** button per feature. It shows a **cost estimate** (item count × measured average tokens from a sample) and needs confirmation. Bulk runs use the **Message Batches API** (50% cost, asynchronous), and the worker polls for and ingests the results.
- **Sample compare:** runs a feature on 20–50 items with two chosen models side by side, so the owner can pick a model on real output before a bulk run.

**Rules:**
- **Suggestions only.** AI output becomes Suggestions with rule id `ai:<feature>:<model>`, a confidence and an explanation, in the same inbox. It is never auto-accepted, and it never touches pinned fields or accepted models (except as an "add/change" suggestion).
- **What is sent:** folder and file names, the owner's category and alias lists, and product images. Mesh files, owner notes and purchase flags are never sent. Content from excluded paths never enters the index, so it can't be sent either.
- **Owner only.** Viewers can't trigger AI features. Plain-English search for viewers is off unless the owner enables it, and it counts against the caps.
- **Builder guidance:**
  - use structured outputs (`output_config.format`) for machine-readable results;
  - put the stable category/alias context first and cache it (prompt caching);
  - use low effort for bulk tagging;
  - on Opus 5.5 / Sonnet 5.5 requests, enable the server-side refusal fallback the SDK docs recommend;
  - handle `refusal` and `max_tokens` stop reasons;
  - treat model output as untrusted data, validated against the schema before it becomes a suggestion.
- **Rough cost** (an estimate; real numbers come from sample runs): one bulk pass over about 10k candidate models and about 5k images costs roughly $45–50 on Opus 5.5 with batch, or about $2 on Haiku 5.5. Incremental imports cost cents.

## 10. Print plates and campaigns

- Sliced files in `Plates\`, in consolidated S: folders, and on the NAS become Plates. Name parsing suggests campaign and chapter (`TSO_Ch_7_Behir.ctb` → TSO, Chapter 7, model "Behir") and model links (by name match against accepted models). The owner confirms them in a plate-review view, which reuses the inbox components.
- Parse sliced-file headers for print time, layer count and the embedded preview image where the format is documented (CTB/cbddlp have known headers). *Uncertain:* whether `.chitubox` and `.lys` project files can be opened to find which meshes they contain, so plates can be hash-linked to library files automatically. The builder should investigate in milestone 7 and fall back to name matching plus manual linking. *Answered for `.lys` on 2026-12-25:* the meshes can be read and matched to library files by shape; see `docs/research/2026-12-25-meshory-review.md`. `.chitubox` is still open.
- Plate page: preview, linked models and variants, campaign/chapter, print log entries. Campaign page: chapters → plates → models. This answers "what did I put on the Chapter 7 plates?"

## 11. Deployment

- **Compose file** for a Portainer stack: one image, web + worker, the `/data` named volume (local disk), `:ro` bind mounts for each source share, and port 8080 internal. The Cloudflare tunnel points at it. A healthcheck endpoint is included.
- **Image** built by GitHub Actions as a multi-arch image (`linux/arm64` + `linux/amd64`) and pushed to `ghcr.io/<owner>/haversack`. The frontend build stage runs on the build platform (`--platform=$BUILDPLATFORM`), so Node never gets emulated. Native arm64 runners are preferred over QEMU emulation where available. *Open:* while the repo is private, the NAS needs a ghcr pull token configured in Portainer. Alternatively, Portainer can build from the git repo.
- **Config:** `/data/haversack.toml` (git-ignored; the repo has `haversack.example.toml`) for roots, priorities, owner emails, Access audience, and leftover/exclude patterns.
- **Backups:** `haversack db backup` uses SQLite's online backup to `/data/backups/`. Rules export to TOML.
- **The milestone 2 PC database is disposable** (my call). The first NAS deployment re-indexes and re-hashes from scratch on local disk, which is faster than SMB anyway. Nothing needs portable root identities or a DB migration between PC and NAS. `consolidate verify` writes its hash manifest to the owner's local data folder as the deletion-safety record. The NAS instance doesn't depend on it.
- **Reference data from the November scan** lives at `%TEMP%\mlib\`, which is readable and outside the protected folders:
  - `inventory.csv` has columns `root,rel,size,mtime,ext`, with roots `nas`, `fdm` (= `S:\3D Printing`), `downloads` and `onedrive`; 95,169 rows.
  - `dups.json` is a list of `{size, ext, paths:["root|rel", …]}` groups confirmed by **size + sampled BLAKE2b**, not full hashes. Files under 50 KB were excluded.
  - Temp can be cleaned up, so the first step copies these into the git-ignored `./.haversack-data/reference/`.
  - Milestone 2 compares on root + rel path + size. Full hashes are new information.
  - These files contain personal file names, Downloads especially, so **they never enter git**. Committed test fixtures are **synthetic trees** that reproduce the observed naming patterns (sections 6, 8.3 and the curated layout above). An optional, git-ignored "real paths" fixture mode can build an empty-file tree from `inventory.csv` (NAS and `fdm` roots only) for local testing.
- **Development on the PC (no Docker installed):** run with `uv` against the real shares mounted as Windows drives, read-only by code. The dev DB and caches go in a local git-ignored `./.haversack-data/`. Hashing 1.1 TB over SMB from the PC is slow (hours). Milestone 2 may run partly on the PC, but full-library runs should happen on the NAS from milestone 3.

## 12. Milestones (each ends in something testable, with real numbers)

1. **Spec + plan** (this document, then an implementation plan).
2. **Scanner + DB + duplicate report.** Index the NAS library and, read-only from the PC, `S:\3D Printing`, OneDrive and Downloads. Report file and hash counts, scan and hash time, duplicate groups and wasted GB, and compare against the November scan (`inventory.csv`, `dups.json`). Include a browsable duplicate report in the React UI. Prove the read-only test passes.
3. **Consolidation, then deploy to the NAS, then an import inbox on the Downloads set.** Plan → owner approval → copy → verify report. First NAS deployment via Portainer. Grouping and suggestions on the ~320 Downloads model files. Show example groupings with explanations, and measure accept/fix rates. Also measure the sibling-pairing and geometry support detectors against NAS files with known support state (precision/recall), and decide whether geometry detection ships enabled.
4. **Curated folder import.** Seed categories, creator aliases and purchased flags from the curated tree. Report the category tree, alias counts, and how many curated files map to NAS copies.
5. **Full NAS import in batches** through the inbox. Track how many Bestiarum and Loot Studios folders collapse to one creator, and how many candidates were accepted per batch and with what confidence.
5b. **(Optional) AI assist** (section 9b), including the Settings → AI assist page. Prompts are tuned on samples with a side-by-side model comparison. Show accept rates on AI vs rule suggestions for the items the rules got wrong in milestones 3–5, and the actual cost per run.
6. **Browse/search UI, thumbnails, viewer, download.** The Settings area (section 9a) lands incrementally: Sources and Worker with milestone 2–3, Rules with milestone 3. Demonstrate the real questions (hobgoblin, elder brain, Behir; presupported AND 32mm) and the thumbnail throughput on the NAS.
7. **Print plates and campaign links.** TSO chapters linked to plates and models, plus a manual print log.
8. **(Optional, separate)** physical dedup tool: dry run first, item-by-item approval, nothing deleted without explicit approval.

Commit to git at each milestone. At each milestone, show numbers and examples from real data, not only test results.

## 13. Left to the builder

- Exact table columns, indexes and migrations.
- Thumbnail renderer choice (software rasterizer vs headless offscreen), within the no-GPU and bounded-RAM rules.
- Near-duplicate thresholds, tuned on real data.
- Archive library vs bundled `7zz`; archive cache eviction policy.
- Job scheduling details and worker concurrency (with one heavy job at a time as the default).
- UI layout and visual design within the stated features. The inbox gets the most care.
- Test strategy. It must include the read-only guarantee test and fixtures built from the November scan's paths (structure only, no real file contents needed).
