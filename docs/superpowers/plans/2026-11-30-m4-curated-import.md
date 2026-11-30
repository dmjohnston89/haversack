# M4 Curated Import Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Seed a reviewed category tree and creator alias table from the curated folder and NAS paths, then bring curated models into the inbox with category, purchased and creator suggestions.

**Architecture:**
- **Proposers.** A new `haversack/seed/` package holds pure proposers: categories from curated paths, creators from all paths.
- **Store.** A store persists proposals and their review state in a `seed_proposal` table and applies confirmed ones to `Category`, `Creator`, `CreatorAlias` and `creator_alias` Rule rows.
- **Interfaces.** An owner-only `/api/seed` router and a `/seed` page drive review.
- **Inbox.** Suggestions gain `category`, `purchased` for scopes flagged `purchased`, and `creator-hash-match`. Categories live in a `model_category` link table covered by inbox undo.

**Tech Stack:** Python 3.12, SQLAlchemy 2 + Alembic, FastAPI, Typer, React + TS (TanStack Query, vitest).

**Spec:** `docs/superpowers/specs/2026-11-30-m4-curated-import-design.md`

## Global Constraints

- Never write to sources. `tests/test_readonly.py` stays unchanged.
- An unconfirmed proposal (status `proposed`, `dropped` or `merged`) never appears in any suggestion and is never written to `Category`/`Creator`/aliases.
- No personal names in committed files. Tests use synthetic trees with generic names (`Monsters/Behir`, `Creator A - 2021-03 - March`). The curated path is configured, never hard-coded.
- Every suggestion carries a rule id. Every inbox action stays undoable, including category changes.
- Seed endpoints are owner-only with the same guards as `/api/inbox`, mounted in `create_app` next to `inbox_router`.
- Builtin rules (add to `src/haversack/intake/builtin_rules.toml`, `kind = "normalize"`):
  - `category-curated` (op `category_curated`);
  - `purchased-curated` (op `purchased_curated`);
  - `creator-hash-match` (op `creator_hash_match`);
  - `creator-patreon-dash` (op `creator_pattern`, pattern `'^patreon\s*-\s*(?P<name>.+)$'`).
- Category display path uses ` › ` between levels (for example `Monsters › Aberrations › Nothic`).

## Review Focus

1. A re-scan after the owner's edits keeps confirmed, renamed, dropped and merged entries as they are, and only adds new proposals (Task 3).
2. Applying twice creates no duplicate `Category`, `Creator`, `CreatorAlias` or Rule rows. Renaming a confirmed category and re-applying renames the `Category` row (Task 3).
3. Unconfirmed proposals never feed suggestions, and a dropped creature falls back to its nearest confirmed ancestor (Task 5).
4. Two curated folders whose cleaned names match (`blue-slaad`, `Blue Slaad`) become one category proposal holding both folders (Task 2).
5. A creator candidate whose name matches an existing creator case-insensitively links to that creator and never duplicates it (Task 3).

---

### Task 1: Data model and config

**Files:**
- Create: `src/haversack/db/migrations/versions/0006_curated.py` (revision `0006`, down `0005`)
- Modify:
  - `src/haversack/db/models.py`;
  - `src/haversack/config.py`;
  - `src/haversack/intake/builtin_rules.toml` (the four rules above);
  - `haversack.toml.example`, if present, and the deploy template under `deploy/` (generic placeholder values only).
- Test: `tests/test_curated_config.py`

**Interfaces:**
- Produces:
  - **Category:** `Category.source: str`, default `"manual"`, values `seed`/`manual`.
  - **ModelCategory:** `ModelCategory(model_id FK model.id ON DELETE CASCADE, category_id FK category.id ON DELETE CASCADE)`, composite primary key, plus an index on `category_id`.
  - **SeedProposal**, table `seed_proposal`, with columns:
    - `id`;
    - `kind: str` (`category`|`creator`);
    - `key: str` (normalized; unique together with `kind`);
    - `name: str` (editable display name);
    - `role: str | None` (`set`|`group`|`creature` for categories);
    - `parent_id: int | None` (FK `seed_proposal.id`);
    - `status: str` (`proposed`|`confirmed`|`dropped`|`merged`), default `proposed`;
    - `merged_into_id: int | None` (FK `seed_proposal.id`);
    - `applied_id: int | None` (the written `category.id` or `creator.id`);
    - `data: dict` (JSON: `folders: list[str]`, `files: int`, `spellings: list[str]`, `examples: list[str]`, `source: str`);
    - `edited: bool` (default False).
  - **Config:**
    - `InboxScope.purchased: bool = False`, parsed from an inbox scope's `purchased = true`;
    - `Config.curated: CuratedConfig | None`, where `@dataclass(frozen=True) class CuratedConfig: root: str; prefix: str`, from a top-level `[curated]` table. The root must exist in `[[roots]]`, and the prefix is cleaned like inbox prefixes.

- [ ] **Step 1: Write the failing tests:**
  - `test_curated_section_parses`: `[curated] root="lib" prefix="Sets/D&D"` gives `Config.curated == CuratedConfig("lib","Sets/D&D")`.
  - An unknown root raises `ValueError`.
  - Omitting the section gives `None`.
  - `test_inbox_scope_purchased_flag`: `purchased = true` on a scope gives `InboxScope(..., purchased=True)`. The default is False.
  - `test_migration_creates_tables`: a fresh `init_db` has `category.source`, `model_category` and `seed_proposal` columns as listed. `alembic` head is `0006`.
  - `test_builtin_rules_present`: `active_rules` contains the four new rule names.
- [ ] **Step 2: Run** `uv run pytest tests/test_curated_config.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the migration (no table rebuild for `category.source`: add a column with server default `'manual'`), the models, the config parsing and the rules.
  - `InboxScope` stays hashable: it is used in `dict.fromkeys`.
  - `all_inbox_scopes()` keeps a configured scope's `purchased` flag.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** with message `feat: data model and config for curated import`.

### Task 2: Category and creator proposers (pure)

**Files:**
- Create: `src/haversack/seed/__init__.py`, `src/haversack/seed/propose.py`
- Test: `tests/test_seed_propose.py`

**Interfaces:**
- Consumes: `haversack.intake.normalize.normalize_segment`, `make_key`; `Analyzer` name cleaning (reuse `Analyzer.seg(raw, None, "")` for `key`/`display`/`role`); `RuleSet` (normalize entries with `value == "creator_pattern"`); `haversack.intake.analyze.humanize`.
- Produces:
  - `@dataclass(frozen=True) class CategoryCandidate: key: str; name: str; role: str; parent_key: str | None; folders: tuple[str, ...]; files: int`.
    - `key` is the normalized path of keys joined by `/`, for example `monsters/aberrations/nothic`.
  - `propose_categories(paths: list[str], rules: RuleSet) -> list[CategoryCandidate]`.
    - `paths` are file paths relative to the curated prefix (archive members as `archive.zip/member`). Only files of kind mesh, project or sliced are passed in.
    - Rules (from the spec):
      - The first segment proposes a `set`.
      - Under the set whose key is `monsters`, each child folder is a `group` if it holds ≥2 child folders that each contain mesh files, and holds no mesh files itself outside those child folders. Otherwise it is a `creature`.
      - A group's child folders are creatures under the group.
      - Other sets propose only the set.
      - A creature's name is the cleaned model name of its folder: `Analyzer.seg(...).display`, falling back to `humanize(key)`. Its key is the parent key plus `/` plus `make_key(name)`.
      - Candidates with equal keys merge, with folders combined and files summed.
    - Sorted by key.
  - `@dataclass(frozen=True) class CreatorCandidate: key: str; name: str; spellings: tuple[str, ...]; folders: int; examples: tuple[str, ...]; source: str`.
  - `propose_creators(paths: list[str], rules: RuleSet, min_folders: int = 2) -> list[CreatorCandidate]`.
    - `paths` are root-relative paths across roots.
    - Sources, with the `source` value each records:
      - `pattern`: every folder segment matched by a `creator_pattern` regex gives the `name` group;
      - `thumbnail`: a file whose name matches `(?i)^product[ _]thumbnails?_([^_]+)_` gives that group;
      - `release-parent`: a folder whose child folders are mostly (≥50%, ≥2) date-led (`normalize_segment(...).date_hint` is set) proposes itself.
    - Candidates are merged by `make_key(name)`, keeping every raw spelling. `folders` counts distinct folders (or thumbnail files) per candidate. Candidates under `min_folders` are dropped. Up to 3 examples are kept.
    - The display name is the most common spelling.

- [ ] **Step 1: Write the failing tests** (synthetic paths only):
  - `test_sets_and_creatures`: `Monsters/Behir/Behir/Supported/Behir_Body.stl`, `Monsters/blue-slaad/blue_slaad.stl`, `Minis/Knight/knight.stl` give keys `minis`, `monsters`, `monsters/behir`, `monsters/blue slaad`, with roles set, set, creature, creature. Names: "Behir", "Blue Slaad".
  - `test_group_folder`: `Monsters/Aberrations/Nothic/n.stl` + `Monsters/Aberrations/Gauth/g.stl` give a group `monsters/aberrations` and creatures `monsters/aberrations/nothic`, `monsters/aberrations/gauth` with parent keys set.
  - `test_creature_with_one_child_folder_is_not_a_group`: `Monsters/Behir/Behir/b.stl` gives a creature `monsters/behir`.
  - `test_duplicate_spellings_merge` (Review Focus 4): `Monsters/blue-slaad/a.stl` + `Monsters/Blue Slaad/b.stl` give one candidate with both folders and files == 2.
  - `test_noise_cleaned_name`: `Monsters/CultistSorcerer_32mm_Supported/c.stl` gives a name without "32mm"/"Supported". `Monsters/DD-yochlol-files/y.stl` gives the name "Yochlol". If the existing normalizer can't produce these, record the actual cleaned names in the test and report it.
  - `test_other_sets_have_no_children`: `Minis/Knight/knight.stl` proposes only `minis`.
  - `test_creator_from_patterns`:
    - `Creator A - March 2021/x/y.stl`, `Creator A - April 2021/z.stl` and `Patreon - Creator A/w.stl` give one candidate, key `creator a`, folders 3, spellings including both forms, source `pattern`;
    - a single-folder `Creator B - May 2021/q.stl` is dropped at `min_folders=2`.
  - `test_creator_from_thumbnails`: two files `Product Thumbnails_Line C_May 2026_X.jpg` in different folders give `Line C`, source `thumbnail`.
  - `test_creator_from_release_parent`: `Studio D/2021-03 Set/a.stl`, `Studio D/2021-04 Set/b.stl` give `Studio D`, source `release-parent`.
- [ ] **Step 2: Run** `uv run pytest tests/test_seed_propose.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `propose.py`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass.
- [ ] **Step 5: Commit** with message `feat: seed proposers for categories and creators`.

### Task 3: Seed store, apply, CLI and API

**Files:**
- Create: `src/haversack/seed/store.py`, `src/haversack/api/seed.py`
- Modify:
  - `src/haversack/api/app.py` (`app.include_router(seed_router)` next to the inbox router);
  - `src/haversack/api/schemas.py`;
  - `src/haversack/cli.py`: `seed_app = typer.Typer(help="Seed reference data from the curated folder.", no_args_is_help=True)` added as `seed`, with commands `scan` and `report`.
- Test: `tests/test_seed_store.py`, `tests/test_seed_api.py`

**Interfaces:**
- Consumes:
  - Task 1's models and config;
  - Task 2's `propose_categories`, `propose_creators`;
  - the existing `Creator`, `CreatorAlias`, `Rule`;
  - `actions._alias_rule`-style payload for `creator_alias` rules (`{"name": "seed-alias-<key>", "pattern": <key>, "pattern_type": "exact", "creator": <name>}`, origin `seed`).
- Produces:
  - `scan(session, config) -> dict` returns `{"categories": {"new": n, "kept": n}, "creators": {"new": n, "kept": n}}`.
    - Category inputs: live non-leftover Locations under `config.curated` of kinds mesh/slicer_project/sliced, with paths relative to the prefix.
    - Creator inputs: all live non-leftover Locations in roots of kind `library` or `consolidated`.
    - It upserts by `(kind, key)`:
      - New keys are inserted as `proposed`. Category `parent_id` is resolved from `parent_key`.
      - Existing rows that are `edited`, or not `proposed`, keep `name`/`status`/`role`/`parent_id`/`merged_into_id`. Only `data.folders`/`files`/`examples`/`spellings` are refreshed.
      - Existing rows still `proposed` and not `edited` are refreshed fully.
      - Existing creators (`Creator` rows) matched by `make_key(name)` are stored as `confirmed`, with `applied_id` set and source `existing`.
  - `edit(session, proposal_id: int, *, name: str | None = None, status: str | None = None, role: str | None = None, parent_id: int | None = ..., merged_into_id: int | None = None, add_spelling: str | None = None) -> SeedProposal`.
    - It sets `edited=True`.
    - Renaming a `proposed` entry confirms it.
    - `merged_into_id` sets status `merged` and requires the target to be of the same kind and not itself merged.
    - It validates kinds and roles and raises `ValueError`.
  - `add_category(session, name: str, parent_id: int | None) -> SeedProposal` adds a manual child, `confirmed`, with a unique key.
  - `apply_confirmed(session) -> dict` returns `{"categories": {"created": n, "updated": n}, "creators": {"created": n, "linked": n, "aliases": n}}`.
    - **Categories:**
      - Each confirmed category gets a `Category(source="seed")`, created or updated through `applied_id`. Its parent is the nearest confirmed ancestor's Category.
      - Merged rows' folders go to the target (that is used by Task 5, not written to `Category`).
    - **Creators:**
      - Each confirmed creator gets or creates a `Creator`, matched case-insensitively by name (Review Focus 5).
      - For each spelling key of it and of rows merged into it, it ensures a `CreatorAlias(pattern=key, pattern_type="exact", source="seed")` and a seed `creator_alias` Rule.
      - Existing ones are reused (Review Focus 2).
  - `category_tree(session) -> list[dict]` gives the confirmed tree with `id`, `name`, `path` (` › `-joined) and `files`, for the report and Task 5.
  - `report(session, config) -> dict` holds:
    - `categories`: `confirmed`, `proposed` and `by_set`;
    - `creators`: `confirmed`, `aliases`;
    - `curated_files`: `total` mesh files, `with_nas_copy`, `by_set`, `nas_copy_under_creator`.
    - A NAS copy is another live, non-leftover Location of the same `file_id` in a root of kind `library`.
  - **API** (owner only):
    - `GET /api/seed/proposals?kind=category|creator` returns a list of `SeedProposalOut` (`id`, `kind`, `key`, `name`, `role`, `parent_id`, `status`, `merged_into_id`, `applied_id`, `folders`, `files`, `spellings`, `examples`, `source`);
    - `POST /api/seed/scan`;
    - `PATCH /api/seed/proposals/{id}` (body: the `edit` keyword args);
    - `POST /api/seed/categories` (`{name, parent_id}`);
    - `POST /api/seed/apply`;
    - `GET /api/seed/report`.

    `ValueError` gives 422 and an unknown id gives 404.
  - **CLI:**
    - `haversack seed scan [--config]` backs up the DB, runs `scan` and prints the counts;
    - `haversack seed report [--config]` prints the report as tables: the category tree with file counts, creators and aliases, and curated files with NAS copies overall and per set.

- [ ] **Step 1: Write the failing tests** (`Env` from `tests/test_intake_group.py`, with a synthetic curated tree under a `curated` root plus a `library` root):
  - `test_scan_creates_proposals`.
  - `test_rescan_keeps_review_state` (Review Focus 1):
    - confirm one, rename one, drop one, merge one, then add a new folder and re-scan;
    - the four keep their state and names, and the new folder is `proposed`.
  - `test_apply_writes_only_confirmed`: proposed and dropped entries create no rows. Confirmed ones create `Category(source="seed")` with the right parents.
  - `test_apply_twice_is_idempotent_and_renames` (Review Focus 2): row counts are unchanged on a second apply, and a rename shows in `Category.name`.
  - `test_creator_apply_links_existing_and_adds_aliases` (Review Focus 5): an existing `Creator("creator a")` plus a confirmed candidate `Creator A` with two spellings give one Creator, two aliases and two seed rules. A merged-in candidate's spelling is added too.
  - `test_merge_validation`: merging a category into a creator raises `ValueError`.
  - `test_report_counts_nas_copies`: a curated file with the same bytes in the library root is counted in `with_nas_copy`.
  - API: `test_seed_routes_owner_only` (a viewer gets 403 on every seed route), plus a round trip `test_seed_api_scan_edit_apply`.
  - `test_cli_seed_scan_and_report`.
- [ ] **Step 2: Run** `uv run pytest tests/test_seed_store.py tests/test_seed_api.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass, including `tests/test_inbox_api.py`'s owner-only route test. Its count is of inbox routes only, so don't change it.
- [ ] **Step 5: Commit** with message `feat: seed store, apply, API and CLI`.

### Task 4: Seed page

**Files:**
- Create: `frontend/src/pages/Seed.tsx`, `frontend/src/pages/Seed.module.css`, `frontend/src/pages/Seed.test.tsx`
- Modify: `frontend/src/App.tsx` (`<Route path="/seed" element={<Seed />} />`), `frontend/src/pages/Inbox.tsx` (a "Seed" link in the header), `frontend/src/api/client.ts` (type `SeedProposal`), `frontend/src/api/schema.d.ts` (regenerate)

**Interfaces:**
- Consumes: Task 3's API.
- Produces: a page laid out like the design sketch.
  - **Two columns:** categories, as an indented tree by `parent_id`, and creators, as a list.
  - **Each row shows:**
    - a tick to confirm (`PATCH status:"confirmed"`, or `"proposed"` to untick);
    - the name;
    - a role badge (group) or source;
    - the file or folder count;
    - examples (creators).
  - **Row actions:**
    - Rename, an inline input that PATCHes `name`;
    - Drop (`status:"dropped"`);
    - Merge into…, a select of same-kind entries;
    - Categories only: Make group / Make creature (`role`) and Move under… (`parent_id`);
    - Creators only: Add alias (`add_spelling`).
  - **Header:**
    - counts (`N proposed · M confirmed` per column);
    - "Re-scan" (`POST /scan`);
    - "Confirm all shown";
    - "Apply confirmed" (`POST /apply`, which toasts the result counts).
  - **Filters:** dropped and merged rows are hidden behind a "Show dropped" toggle.
  - **Mobile:** the columns stack under 900px.

- [ ] **Step 1: Write the failing tests** (`Seed.test.tsx`, with fetch mocked like `Inbox.test.tsx`):
  - it renders the tree indentation and creator rows;
  - confirming a row PATCHes `{status:"confirmed"}`;
  - renaming PATCHes `{name}`;
  - Merge into PATCHes `{merged_into_id}`;
  - "Apply confirmed" POSTs `/api/seed/apply` and shows the counts;
  - dropped rows are hidden until "Show dropped" is ticked.
- [ ] **Step 2: Run** `cd frontend && npx vitest run src/pages/Seed.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.** Regenerate `schema.d.ts`: dump `create_app(load_config('haversack.toml'),'lan').openapi()` to a temp file outside the repo, then run `npx openapi-typescript <file> -o src/api/schema.d.ts`. Don't run prettier.
- [ ] **Step 4: Run** `npx tsc -b && npx vitest run`. Expected: all pass.
- [ ] **Step 5: Commit** with message `feat: seed review page`.

### Task 5: Category, purchased and creator suggestions, with categories in inbox actions

**Files:**
- Modify:
  - `src/haversack/seed/store.py` (add `category_for_path`);
  - `src/haversack/intake/suggest.py` (`SUGGESTED_FIELDS` gains `"category"`; `compute`);
  - `src/haversack/intake/actions.py` (`SETTABLE_FIELDS` gains `"category"`; `_apply`, `_current` value; accept order; snapshot `_TABLES`/`_ALL_TABLES` gain `model_category`);
  - `src/haversack/intake/stats.py` (no change needed if the fix key is `c.field`; verify);
  - `src/haversack/api/inbox.py` and `schemas.py` (detail `categories: list[CategoryOut]`, list rows `categories: list[str]` of display paths, `GET /api/inbox/categories` returning `CategoryOut{id, name, path}` of every Category, ordered by path).
- Test: `tests/test_curated_suggest.py`, extend `tests/test_inbox_actions.py` and `tests/test_inbox_api.py`

**Interfaces:**
- Consumes:
  - Task 1's `ModelCategory`, `InboxScope.purchased`, `Config.curated`;
  - Task 3's `SeedProposal` rows (confirmed, with `applied_id`) and `category_tree`;
  - `Analyzer.chain`;
  - `source_ids`.
- Produces:
  - `seed.store.category_for_path(session, curated_rel_path: str) -> int | None` returns the `Category.id` of the deepest proposal whose `data.folders` contains a folder that is a prefix of the path.
    - If that proposal is merged, follow `merged_into_id`.
    - If it is dropped or proposed, walk `parent_id` up to the nearest confirmed proposal with `applied_id`.
    - If nothing qualifies, return None.
  - **Suggestions in `compute`:**
    - **`category`** (value `[category_id]`, confidence 0.8, rule `category_curated`), for models whose files lie under `config.curated`. The curated path of the model folder decides.

      `compute` needs the config: pass it through `suggest_for(session, model, rules, config=None)`. When the config is None, there are no curated or purchased-scope suggestions. Callers that have a config (`group`, actions' re-suggest, `inbox resuggest`) pass it.
    - **`purchased`** (value True, confidence 0.8, rule `purchased_curated`), when the model's scope root part matches a configured `InboxScope` with `purchased=True`.
    - **`creator`** (confidence 0.7, rule `creator_hash_match`), only when no alias-derived creator draft exists.
      - For the model's mesh files with a `file_id`, look at other live, non-leftover Locations of the same File in `library` roots. Analyse their paths with `Analyzer.chain`.
      - A segment classified `creator` gives that alias's creator.
      - One creator must hold a strict majority of the files that have any creator copy; otherwise there is no draft.
      - The explanation is `Creator from NAS copies under "<folder>" (<k> of <n> files)`.
  - **Actions:**
    - `set_field(session, ids, "category", value: list[int])` replaces the model's `ModelCategory` rows. Unknown ids raise `Invalid`.
    - Accepting a pending `category` suggestion links those ids.
    - `_current(model, "category")` returns the sorted category id list, for Corrections.
    - Undo restores `model_category` rows. Snapshots written before this task have no `model_category` key, and restore then leaves categories alone.

- [ ] **Step 1: Write the failing tests** (`Env` with a curated root, a seeded and applied tree from Task 3's API, and a library root):
  - `test_curated_candidate_gets_category_and_purchased`: the rule ids are set, and the category value is the confirmed creature's Category id.
  - `test_unconfirmed_proposals_never_suggest` (Review Focus 3): before apply, or with the creature `proposed`, the model gets its confirmed group or set category, or none when nothing is confirmed.
  - `test_dropped_creature_falls_back_to_group`.
  - `test_merged_duplicate_maps_to_target`.
  - `test_creator_from_nas_copies_majority`: the curated files' library copies under `Creator A - 2021-03 - March/...`, with `Creator A` confirmed and applied, give a creator suggestion with rule `creator-hash-match`. A 1-1 tie between two creators gives none. An alias on the model's own path wins.
  - `test_purchased_only_for_flagged_scope`.
  - In `test_inbox_actions.py`, `test_set_category_and_undo`: `set_field` sets two categories, `undo_last` restores none, and accepting a candidate with a category suggestion links it.
  - In `test_inbox_api.py`, `test_categories_endpoint_and_detail`: `GET /api/inbox/categories` returns paths with ` › `; the detail `categories` lists the model's; list rows carry `categories`.
- [ ] **Step 2: Run** `uv run pytest tests/test_curated_suggest.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: all pass. The route-count test grows by the categories route; update its number.
- [ ] **Step 5: Commit** with message `feat: curated category, purchased and creator suggestions`.

### Task 6: Categories in the inbox UI

**Files:**
- Modify: `frontend/src/components/CandidateDetail.tsx` (+ css), `frontend/src/pages/Inbox.tsx`, `frontend/src/api/schema.d.ts` (regenerate), `frontend/src/api/client.ts`
- Create: `frontend/src/components/CategoryPicker.tsx` (+ `.module.css`)
- Test: `frontend/src/pages/Inbox.test.tsx`

**Interfaces:**
- Consumes: Task 5's API (`categories` on detail and rows, `GET /api/inbox/categories`, `set_field` with field `category` and a list of ids).
- Produces:
  - **Detail panel:** a "Category" field row showing the current categories as path chips, or the pending suggestion with its explanation like other fields. Its Edit opens `CategoryPicker`, a search box filtering `GET /api/inbox/categories` by path, tick boxes to choose several, and Save, which posts `{action:'set_field', ids:[id], field:'category', value:[...ids]}`.
  - **Bulk action:** "Set category…" (dialog with the same picker), posting `set_field` for the selection.
  - **List:** a "Category" column showing the first path, plus "+N".

- [ ] **Step 1: Write the failing tests:**
  - the detail shows a suggested category path and explanation;
  - editing, searching "slaad", ticking two and saving posts `value:[ids]`;
  - the bulk Set category posts for the selected ids;
  - the row shows the category column.
- [ ] **Step 2: Run** `cd frontend && npx vitest run src/pages/Inbox.test.tsx`. Expected: FAIL.
- [ ] **Step 3: Implement.** Regenerate types as in Task 4. Don't run prettier.
- [ ] **Step 4: Run** `npx tsc -b && npx vitest run`. Expected: all pass.
- [ ] **Step 5: Commit** with message `feat: categories in the inbox`.

### After Task 6 (controller)

Final review → PR → CI → merge → deploy with a DB backup first. Then:
- **Config:** add `[curated]` and the curated inbox scope with `purchased = true` to the NAS container config (personal path, config only).
- **Seed:** run `haversack seed scan`.
- **Owner review:** the owner reviews and applies on `/seed`.
- **Hashing:** run `hash --all` in the worker, in the background.
- **Inbox:** run grouping.
- **Doc:** run `seed report`, then write `docs/milestones/m4-curated-import.md` after the owner's curated inbox review, then tag `m4`.
