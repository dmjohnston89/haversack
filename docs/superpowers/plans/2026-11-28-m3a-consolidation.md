# M3a: One-time Consolidation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `haversack consolidate plan | approve | copy | verify | status`. Together they copy the model files from the PC sources (`S:\3D Printing`, OneDrive `3D Prints`, Downloads) to a new NAS share, prove every copy byte-for-byte, and write a "verified, safe to remove from PC" report. Haversack never deletes anything.

**Architecture:**
- **Plan:** the planner walks each configured source with the existing read-only `iter_entries`, filters by kind, and stores the plan as rows in the main SQLite DB.
- **Approve:** the owner approves the plan explicitly; `copy` refuses unapproved plans.
- **Copy:** one module, `consolidate/writer.py`, is the only code allowed to write outside `data_dir`. It streams each source file through BLAKE2b while writing a temp file at the destination, then renames it into place. The source is read once, and a crash never leaves a partial file under a final name.
- **Verify:** `verify` re-reads each destination file, compares it with the source hash, and writes the report and manifest under `data_dir`.

**Tech Stack:** Python 3.12, SQLAlchemy 2 + Alembic, Typer, stdlib `zipfile`/`hashlib`/`shutil`, pytest. No new dependencies.

**Spec:** `docs/superpowers/specs/2026-11-27-haversack-design.md`, section 6 ("One-time consolidation", "Proposed NAS layout"), section 3 (constraints), section 11 (the verify manifest is the deletion-safety record).

**M3 is split into three plans**, each verified on real data before the next is written:
- **M3a** (this plan): consolidation.
- **M3b:** NAS deployment. Dockerfile (multi-arch), compose for Portainer, GitHub Actions to ghcr, Cloudflare Access JWT owner/viewer and the LAN port, the worker under `nice`, `db backup`, Settings → Sources/Worker, and the first full NAS scan and hash on local disk.
- **M3c:** the import inbox. Archive extraction, normalization and grouping, suggestions, rules, inbox UI, the sibling-pairing and geometry support detectors with precision/recall measurement, near-duplicate candidates, and the Downloads inbox run.

## Global Constraints

- **Haversack never deletes, moves or renames a source file.** Sources are opened only through `haversack.sources.readonly.open_ro`.
- **Writes go only to `data_dir` and to the consolidation target.** The only module that writes to the target is `haversack/consolidate/writer.py`. A test enforces this.
- **The target must already exist, and it must not be (or alias) any configured root.** That includes a mapped drive letter and its UNC path naming the same share. Haversack never creates the target folder itself.
- **Never overwrite an existing file at a destination.** Same content counts as already copied; different content is a `conflict`.
- **Nothing is copied before the owner runs `haversack consolidate approve <id>`.** Agents never run `approve`; the owner does.
- **Plan CSVs, reports and manifests live under `data_dir/consolidate/`, which is git-ignored.** They contain personal file names (Downloads especially), so they never enter git. Committed docs carry numbers only.
- **Hash:** BLAKE2b-256 hex, identical to `haversack.scan.hashing.full_hash`.
- **Destination layout:** `<target>/<source dest name>/<source rel_path>`, keeping the folder tree. Default dest names: `S-3D Printing`, `OneDrive 3D Prints`, `Downloads`.
- **Python ≥3.12, no new runtime dependencies.** Personal paths only in the git-ignored `haversack.toml`.

## Review Focus

1. **Copy interrupted mid-file** (Ctrl+C, network drop, PC sleep). Expect no file under its final name, only a `*.haversack-partial` temp that the next run deletes and redoes. A rerun completes the plan.
2. **Source changed or deleted between `plan` and `copy`** (Downloads is live). Expect that item to be skipped with status `source_changed` / `source_missing` rather than copying different bytes than the owner approved. The report lists it.
3. **A file already exists at the destination** (a rerun, an earlier manual copy). Expect it never to be overwritten. Equal hash → marked `copied`; different hash → `conflict`, listed in the report.
4. **Target misconfigured:**
   - pointing inside a root (`X:/Consolidated`, `S:/…`), or at a UNC path for the same share as a mapped root;
   - not existing or not mounted.

   Expect a refusal before any write, naming the problem.
5. **Long or unusual names.** The destination path is longer than the source path by the target prefix, so a 250-character `S:` path becomes over 260 at the destination. Unicode and `+`/`#` characters in names. Expect the extended-length prefix on destination paths too, and names copied byte-identical.

---

### Task 1: Consolidation config

**Files:**
- Modify: `src/haversack/config.py`
- Modify: `haversack.example.toml`
- Test: `tests/test_config.py`

**Interfaces:**
- Consumes: `Config`, `RootConfig`, `_norm`, `_inside`, `load_config` (existing).
- Produces:
  - `ConsolidateSource(root: str, dest: str, kinds: frozenset[str], check_archives: bool = False)` (frozen dataclass).
  - `ConsolidateConfig(target: Path, sources: list[ConsolidateSource])` (dataclass).
  - `Config.consolidate: ConsolidateConfig | None = None`.

TOML shape (example file, placeholder paths):

```toml
[consolidate]
target = "H:/Consolidated"          # an existing folder on the NEW share; never inside a root

[[consolidate.sources]]
root = "fdm"                        # name of a [[roots]] entry; its path, excludes and junk rules apply
dest = "S-3D Printing"
kinds = ["mesh", "slicer_project", "sliced", "archive", "image", "doc"]

[[consolidate.sources]]
root = "onedrive"
dest = "OneDrive 3D Prints"
kinds = ["mesh", "slicer_project", "sliced", "archive"]

[[consolidate.sources]]
root = "downloads"
dest = "Downloads"
kinds = ["mesh", "slicer_project", "sliced", "archive"]
check_archives = true               # zips must contain a model file; 7z/rar are flagged for review
```

- [ ] **Step 1: Write the failing tests** in `tests/test_config.py`:
  - `test_consolidate_parsed`: the TOML above (with roots `fdm`, `onedrive` and `downloads` defined, target in `tmp_path`) yields 3 sources. `kinds` are frozensets, the downloads source has `check_archives is True`, and `target` is resolved relative to the config file like `data_dir`.
  - `test_consolidate_absent_is_none`: a config without `[consolidate]` gives `cfg.consolidate is None`.
  - `test_consolidate_unknown_root_rejected`: `root = "nope"` raises `ValueError` mentioning `nope`.
  - `test_consolidate_unknown_kind_rejected`: `kinds = ["mesh", "video"]` raises `ValueError` mentioning `video`.
  - `test_consolidate_target_inside_root_rejected`: target `<root fdm path>/Consolidated` raises `ValueError` mentioning `fdm`.
  - `test_consolidate_duplicate_dest_rejected`: two sources with `dest = "A"` raise `ValueError`.
  - `test_consolidate_dest_must_be_single_segment`: `dest = "../x"`, `dest = "a/b"` and `dest = ""` each raise `ValueError`.
  - `test_example_config_loads` (existing) still passes with the example's new `[consolidate]` block.
- [ ] **Step 2:** Run `uv run pytest tests/test_config.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Implement the parsing and validation in `config.py`. Valid kinds are the keys of `haversack.kinds.KIND_EXTENSIONS`. The target-inside-root check reuses `_norm`/`_inside` (pure path arithmetic). Share aliasing is checked at copy time (Task 4), because it needs the network. Add the `[consolidate]` block to `haversack.example.toml` with placeholder paths.
- [ ] **Step 4:** Run `uv run pytest tests/test_config.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(config): consolidation target and sources`.

### Task 2: Plan and item tables

**Files:**
- Create: `src/haversack/db/migrations/versions/0003_consolidation.py`
- Modify: `src/haversack/db/models.py`
- Test: `tests/test_db.py`

**Interfaces:**
- Produces:
  - **`ConsolidationPlan`:** `id`, `created_at` (UTCDateTime), `status` (`draft` | `approved` | `superseded`), `approved_at` (nullable UTCDateTime), `target` (str, as configured), `summary` (JSON text).
  - **`ConsolidationItem`:** `id`, `plan_id` (FK), `root` (str, root name), `rel_path` (str, `/`-separated), `size` (int), `mtime_ns` (int), `kind` (str), `dest_rel` (str, `<dest>/<rel_path>`), `status` (str, below), `src_hash` (nullable), `dst_hash` (nullable), `error` (nullable text), `copied_at` / `verified_at` (nullable UTCDateTime).
  - Unique on (`plan_id`, `root`, `rel_path`); index on (`plan_id`, `status`).
  - Item statuses: `planned`, `excluded` (archive check said no models), `review` (7z/rar in a `check_archives` source), `copied`, `verified`, `source_changed`, `source_missing`, `conflict`, `failed`, `verify_failed`.

- [ ] **Step 1: Write the failing tests** in `tests/test_db.py`:
  - `test_migration_0003_creates_consolidation_tables`: after `init_db`, both tables exist with the columns above.
  - `test_consolidation_item_unique`: inserting the same (plan, root, rel_path) twice raises `IntegrityError`.
  - `test_plan_timestamps_round_trip_utc`: `created_at` comes back timezone-aware UTC.
- [ ] **Step 2:** Run `uv run pytest tests/test_db.py -v`. Expected: the new tests FAIL.
- [ ] **Step 3:** Add the models and migration `0003` (down-revision `0002`).
- [ ] **Step 4:** Run `uv run pytest tests/test_db.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(db): consolidation plan and item tables`.

### Task 3: Planner

**Files:**
- Create: `src/haversack/consolidate/__init__.py`, `src/haversack/consolidate/planner.py`
- Test: `tests/test_consolidate_plan.py`

**Interfaces:**
- Consumes: `iter_entries(root, on_error)`, `Entry`, `open_ro`, `kind_for_ext`, `ConsolidateConfig` (Task 1), the models (Task 2).
- Produces:
  - `build_plan(session, config) -> int`: creates a `draft` plan, marks earlier `draft` plans `superseded`, and returns the plan id.
  - `PlanSummary` dataclass, stored as JSON in `plan.summary` and returned by `summarize(session, plan_id)`. Per source: files and bytes by kind, `excluded` and `review` counts, skipped-by-kind counts, walk errors, and `dest_exists` (the destination already has a file at that path). Overall: total bytes and `target_free_bytes` (`shutil.disk_usage(target).free`, or `None` if the target is unreachable).
  - `write_plan_files(session, config, plan_id) -> tuple[Path, Path]`: writes `data_dir/consolidate/plan-<id>.csv` (columns `status,root,rel_path,size,kind,dest_rel`) and `plan-<id>-summary.md`, then returns both paths.

Rules:
- Only entries whose `kind_for_ext(ext)` is in the source's `kinds` become items. Other kinds are counted in the summary as skipped, never listed.
- With `check_archives`:
  - a `.zip` is opened via `open_ro` + `zipfile.ZipFile` and listed (never extracted). It is `planned` if any member's extension has kind `mesh`, `slicer_project` or `sliced`, and `excluded` otherwise.
  - a corrupt zip is `review`.
  - `.7z`/`.rar` are `review`.
- `review` and `excluded` items are never copied. The summary tells the owner how many there are, and the CSV lists them so they can be copied by hand if wanted.
- `dest_exists` is checked with `os.path.exists` only (no reads at the target during planning).

- [ ] **Step 1: Write the failing tests** in `tests/test_consolidate_plan.py`. They use a synthetic tree under `tmp_path` with roots `fdm` and `downloads` and a target folder:
  - `test_plan_filters_by_kind`: in `fdm`, `a.stl`, `b.lys`, `c.jpg` and `d.mp4` with kinds `mesh, slicer_project, image` give 3 `planned` items. `d.mp4` is counted as skipped `other`.
  - `test_plan_respects_root_excludes_and_junk`: `downloads/Telegram Desktop/x.stl` (excluded by the root) and `__MACOSX/._y.stl` produce no items.
  - `test_plan_dest_rel_layout`: `fdm` file `D&D/Monsters/Behir/body.stl` gets `dest_rel == "S-3D Printing/D&D/Monsters/Behir/body.stl"`.
  - `test_zip_with_mesh_planned_without_mesh_excluded`: `models.zip` (contains `x.stl`) is `planned`; `photos.zip` (contains `a.jpg`) is `excluded`. Neither zip is modified (same bytes and mtime).
  - `test_7z_in_checked_source_is_review`: `pack.7z` (any bytes) is `review`.
  - `test_corrupt_zip_is_review`: `bad.zip` with random bytes is `review`, and the plan still completes.
  - `test_dest_exists_counted`: a pre-created `<target>/S-3D Printing/a.stl` gives `dest_exists == 1` for `fdm`.
  - `test_new_plan_supersedes_draft`: building twice leaves the first plan `superseded` and the second `draft`.
  - `test_plan_files_written_under_data_dir`: both paths returned by `write_plan_files` are inside `config.data_dir`. The CSV row count equals the item count.
  - `test_plan_leaves_sources_untouched`: snapshot (bytes and mtime_ns) of the whole source tree before and after `build_plan` + `write_plan_files` are equal.
- [ ] **Step 2:** Run `uv run pytest tests/test_consolidate_plan.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `planner.py`. Insert items in batches (as the scanner does) inside one transaction per source.
- [ ] **Step 4:** Run `uv run pytest tests/test_consolidate_plan.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(consolidate): build and summarize a copy plan`.

### Task 4: Writer and copy

**Files:**
- Create: `src/haversack/consolidate/writer.py`, `src/haversack/consolidate/copier.py`
- Modify: `src/haversack/sources/readonly.py` (rename `_fs` → public `fs_path`; keep `_fs` as an alias for existing imports)
- Modify: `tests/test_readonly.py` (the write-allowlist guard)
- Test: `tests/test_consolidate_copy.py`

**Interfaces:**
- Consumes: `open_ro`, `fs_path`, the models, `ConsolidateConfig`.
- Produces:
  - **`writer.py`:**
    - `class TargetError(Exception)`.
    - `check_target(config) -> Path`: resolves and validates the target, raising `TargetError` if:
      - it doesn't exist or isn't a directory;
      - it is inside a root (path arithmetic);
      - after resolving mapped drive letters to UNC on Windows (`resolve_unc(path) -> str`, via `ctypes.windll.mpr.WNetGetConnectionW`; it returns the input unchanged off Windows or for unmapped drives), the target and a root's path are on the same share and the target is inside it.
    - `copy_file(src: Path, target: Path, dest_rel: str) -> tuple[str, bool]`: returns `(blake2b_hex, created)`. `created` is False when an identical file already existed.
      - It raises `ConflictError` if a different file exists and `ValueError` if `dest_rel` escapes `target` (absolute, `..`, drive letter).
      - The source is streamed via `open_ro` in 1 MiB chunks, hashed and written to `<dest>.haversack-partial`, then fsync'd. The temp file gets `shutil.copystat`-equivalent times (mtime preserved), and `os.replace` moves it to `<dest>`.
      - Parent folders are created under `target` only.
      - On any exception the temp file is removed.
      - All destination paths go through `fs_path` (extended-length prefix).
  - **`copier.py`:**
    - `copy_plan(session, config, plan_id, *, limit: int | None = None, on_progress=None) -> CopyStats`. It raises `PermissionError` if the plan isn't `approved`, and calls `check_target` first.
    - `CopyStats`: `copied`, `already_present`, `source_changed`, `source_missing`, `conflict`, `failed`, `bytes`.

Per item with status `planned` (or `failed`, retried):
1. `stat` the source. Missing → `source_missing`. Size or mtime_ns differs from the plan → `source_changed`.
2. Delete a leftover `<dest>.haversack-partial` if present.
3. If `<dest>` exists, hash the source and the destination: equal → `copied` with `created=False` (counted as `already_present`); different → `conflict`.
4. Otherwise `copy_file` → `copied`, storing `src_hash` and `copied_at`.
5. `OSError` → `failed` with the message. A disk-full error (`errno.ENOSPC`) stops the run after recording the item.

Commit item status every 50 items or 1 GiB, so a crash loses little and source I/O never happens inside a write transaction.

- [ ] **Step 1: Write the failing tests** in `tests/test_consolidate_copy.py` (synthetic source tree, target in `tmp_path`):
  - `test_copy_refuses_unapproved_plan`: `copy_plan` on a `draft` raises `PermissionError`, and the target stays empty.
  - `test_copy_copies_and_hashes`: after approving (set status directly in the test), all `planned` items become `copied`. Destination bytes equal the source bytes, `src_hash == full_hash(src)`, and destination mtime equals source mtime (to the second).
  - `test_copy_leaves_sources_untouched`: source tree snapshot (bytes + mtime_ns) is unchanged after copy.
  - `test_existing_identical_dest_not_rewritten`: a pre-existing identical dest file keeps its inode/mtime and is counted `already_present`.
  - `test_existing_different_dest_is_conflict`: a pre-existing dest with other bytes is unchanged afterwards, and the item is `conflict`.
  - `test_source_changed_after_plan_skipped`: rewriting a source file after planning gives `source_changed`; deleting one gives `source_missing`. Neither is copied.
  - `test_interrupted_copy_leaves_no_final_file`: monkeypatch the write loop to raise after the first chunk of a 3 MiB file. No `<dest>` exists, no `.haversack-partial` remains, and the item is `failed`. A second `copy_plan` run completes it.
  - `test_stale_partial_removed_on_rerun`: a pre-created `<dest>.haversack-partial` is gone after the run, and the file is copied.
  - `test_dest_rel_escape_rejected`: `copy_file(src, target, "../x.stl")` and `"C:/x.stl"` raise `ValueError`.
  - `test_check_target_missing`: a nonexistent target raises `TargetError`.
  - `test_check_target_inside_root`: a target equal to `<root>/sub` (created) raises `TargetError`.
  - `test_check_target_same_share_alias`: monkeypatch `resolve_unc` to map `H:/` → `\\nas\lib` and the root `X:/` → `\\nas\lib`, with target `H:/Consolidated`. Raises `TargetError`.
  - `test_long_destination_path`: on Windows only (`pytest.mark.skipif`), a source path of 230 characters under a 40-character target prefix copies successfully.
  - `test_limit_copies_n_items`: `limit=2` copies exactly 2.
- [ ] **Step 2: Write the guard test** in `tests/test_readonly.py`: `test_only_writer_writes_outside_data_dir`. It parses every module under `src/haversack/` with `ast` and allows these only in the listed modules:
  - `open(...)` with a mode containing `w`, `a`, `x` or `+`;
  - `shutil.copy*` / `shutil.move` / `shutil.copystat`;
  - `os.replace` / `os.rename` / `os.remove` / `os.unlink`;
  - `Path.write_*` / `.unlink` / `.rename` / `.replace`;
  - `os.makedirs` / `.mkdir`.

  Allowlist: `consolidate/writer.py`, `consolidate/planner.py` (plan files under `data_dir`), `consolidate/verifier.py` (Task 5, reports under `data_dir`), `reference/compare.py` (reference copy into `data_dir`), `db/engine.py`. Any other module using one fails with its file:line.
- [ ] **Step 3:** Run `uv run pytest tests/test_consolidate_copy.py tests/test_readonly.py -v`. Expected: FAIL.
- [ ] **Step 4:** Implement `writer.py`, `copier.py` and the `fs_path` rename.
- [ ] **Step 5:** Run `uv run pytest tests/test_consolidate_copy.py tests/test_readonly.py -v`. Expected: PASS. If the guard flags an existing module that legitimately writes under `data_dir`, add it to the allowlist with a comment saying why.
- [ ] **Step 6: Commit** `feat(consolidate): resumable verified-stream copy to the target`.

### Task 5: Verify and report

**Files:**
- Create: `src/haversack/consolidate/verifier.py`
- Test: `tests/test_consolidate_verify.py`

**Interfaces:**
- Consumes: `full_hash` (for destination reads, through `open_ro`), `check_target`, the models.
- Produces:
  - `verify_plan(session, config, plan_id, *, on_progress=None) -> VerifyStats`. For every `copied` item it hashes the destination: equal to `src_hash` → `verified` (sets `dst_hash`, `verified_at`); different or unreadable → `verify_failed`. It also re-stats the source: if size or mtime changed since copy, the item stays `verified` (the copy matches what was approved) and is flagged in the report as "source changed after copy, review before deleting".
  - `VerifyStats`: `verified`, `verify_failed`, `source_changed_after_copy`.
  - `write_report(session, config, plan_id) -> tuple[Path, Path]`: writes `data_dir/consolidate/verify-<id>.md` and `manifest-<id>.csv` (`root,rel_path,size,blake2b,dest_rel,status`).

The report says, per source and per top-level folder (first path segment), whether every item there is `verified`. A folder is "**safe to remove from PC**" only when all of its planned items are `verified`, it has no `failed`, `conflict`, `source_*` or `verify_failed` items, and no file in it changed after copy. The report also lists:
- `review`/`excluded` counts per folder: those files were not copied, so removing that folder would lose them;
- every non-verified item, with its status.

The report opens with: "Haversack never deletes. Remove PC copies yourself, using only folders marked safe."

- [ ] **Step 1: Write the failing tests** in `tests/test_consolidate_verify.py`:
  - `test_verify_marks_verified`: after copy, every item is `verified` and `dst_hash == src_hash`.
  - `test_tampered_destination_fails`: flipping one byte in a destination file after copy gives `verify_failed`, and that folder is not marked safe.
  - `test_folder_with_excluded_zip_not_safe`: a Downloads folder holding a copied `.stl` and an `excluded` zip is not marked safe, and the report names the excluded count.
  - `test_source_changed_after_copy_flagged`: touching a source after copy keeps the item `verified`, flags it, and stops its folder being marked safe.
  - `test_manifest_rows_match_verified`: manifest rows equal the number of verified items, and the hashes match.
  - `test_report_files_under_data_dir`: both paths are inside `data_dir`.
  - `test_verify_leaves_sources_and_target_untouched`: snapshots of both the source tree and the target tree are unchanged by `verify_plan` + `write_report`.
- [ ] **Step 2:** Run `uv run pytest tests/test_consolidate_verify.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `verifier.py`. Verification is resumable: only `copied` items are hashed, so a rerun picks up where it stopped.
- [ ] **Step 4:** Run `uv run pytest tests/test_consolidate_verify.py -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat(consolidate): verify copies and write the safe-to-remove report`.

### Task 6: CLI

**Files:**
- Modify: `src/haversack/cli.py`
- Test: `tests/test_cli_consolidate.py`

**Interfaces:**
- Consumes: `build_plan`, `summarize`, `write_plan_files`, `copy_plan`, `verify_plan`, `write_report`, `check_target`.
- Produces a `consolidate` Typer sub-app; every command takes `--config`:
  - `plan`: prints the summary table (per source: files, GB, by kind, excluded, review, dest_exists; total GB vs target free GB, with a warning if total > free) and both file paths. Exit 1 if `[consolidate]` is missing.
  - `approve PLAN_ID`: shows the summary and asks "Approve plan N for copying? [y/N]". `--yes` skips the prompt. It refuses a `superseded` plan and is idempotent on an `approved` one.
  - `copy PLAN_ID [--limit N]`: prints progress (items, GB, rate) at most every 5 s and the final `CopyStats`. Exit 2 if the plan isn't approved, and exit 3 on `TargetError` (with the message).
  - `verify PLAN_ID`: prints progress, `VerifyStats` and the two report paths.
  - `status [PLAN_ID]`: the latest plan if omitted. Shows plan status and item counts by status.

- [ ] **Step 1: Write the failing tests** in `tests/test_cli_consolidate.py` (Typer `CliRunner`, synthetic tree, `--config` pointing at a tmp TOML):
  - `test_cli_full_flow`: `plan` → `approve 1 --yes` → `copy 1` → `verify 1` all exit 0. `status 1` shows every item `verified`. The source tree is unchanged.
  - `test_cli_copy_unapproved_exit_2`: `copy` before `approve` exits 2, and the target is empty.
  - `test_cli_approve_prompts`: `approve 1` with input `n` leaves the plan `draft`.
  - `test_cli_copy_bad_target_exit_3`: a target removed after planning makes `copy` exit 3 with the target named.
  - `test_cli_plan_without_section_exit_1`: a config without `[consolidate]` exits 1 with a hint pointing at `haversack.example.toml`.
- [ ] **Step 2:** Run `uv run pytest tests/test_cli_consolidate.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the commands.
- [ ] **Step 4:** Run `uv run pytest -q`. Expected: the whole suite PASSES.
- [ ] **Step 5: Commit** `feat(cli): consolidate plan/approve/copy/verify/status`.

### Task 7: Real consolidation run (milestone 3a sign-off)

The owner's steps are marked **[owner]**. Agents stop at each one and wait.

- [ ] **Step 1 [owner]:** In UGOS, create the new shared folder `Haversack` (outside the `X:` share) with subfolders `Consolidated`, `Import` and `Plates`, and map it on the PC (for example as `H:`). Then tell the agent the mapped path.
- [ ] **Step 2:** Add the `[consolidate]` block to the local, git-ignored `haversack.toml`, using the three sources and dest names from Task 1 and the owner's target. Run `uv run haversack consolidate plan`. Record per-source files, GB, by-kind counts, excluded/review counts, dest_exists and the free space.
- [ ] **Step 3 [owner]:** Review the summary and the plan CSV (`data_dir/consolidate/plan-<id>.csv`), including the `excluded`/`review` lists. If it's right, run `uv run haversack consolidate approve <id>` yourself. If not, adjust the config and re-plan.
- [ ] **Step 4:** Run `uv run haversack consolidate copy <id> --limit 20`, then `verify <id>`. Check that 20 items are `verified` and that the destination tree matches the expected layout.
- [ ] **Step 5:** Run `uv run haversack consolidate copy <id>` in the background. Record the wall time, GB and rate. If it's interrupted, rerun the same command and record that it resumed.
- [ ] **Step 6:** Run `uv run haversack consolidate verify <id>` in the background. Record the wall time and `VerifyStats`.
- [ ] **Step 7: Sources untouched.** Repeat the M2 Behir check (`S:\3D Printing\D&D\Monsters\Behir`: count 23, bytes 598,205,130, newest write 2026-05-01T04:22:46Z) after copy and after verify. Expected: identical. Also spot-check 5 verified files with `Get-FileHash -Algorithm SHA256` on source vs destination.
- [ ] **Step 8:** Write `docs/milestones/m3a-consolidation.md` with:
  - per-source counts and GB, by kind;
  - excluded/review counts;
  - copy and verify times and rates;
  - status totals;
  - the number of top-level folders marked safe vs not, and why not (status counts only);
  - the untouched check and the 5 SHA-256 spot checks.

  No Downloads file names. No user-profile paths.
- [ ] **Step 9: Commit** `docs: milestone 3a consolidation results`, tag `m3a`, and push `main` and the tag.
- [ ] **Step 10 [owner]:** Using `verify-<id>.md`, the owner removes PC copies of folders marked safe, whenever they choose. Haversack takes no part in that.
