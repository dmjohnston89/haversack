# Haversack Milestone 2: Scanner, DB, Duplicate Report — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Index every configured source root read-only into SQLite. Hash duplicate candidates in full. Show a browsable exact-duplicate report in a React UI. Verify the numbers against the November scan.

**Architecture:** A Python package `haversack` (src layout, managed with `uv`). SQLAlchemy 2 + Alembic manage the DB. Scanning and hashing run as jobs in a worker process that reads the same SQLite (WAL) DB. FastAPI serves a JSON API and the built React (Vite + TS) frontend. This milestone runs on the Windows PC against the mapped drives. NAS/Docker deployment, auth and archive extraction belong to milestone 3's plan.

**Tech Stack:** Python ≥3.12, uv, SQLAlchemy 2, Alembic, FastAPI, uvicorn, Typer, pytest; React 19 + TypeScript + Vite, TanStack Query, TanStack Table, openapi-typescript + openapi-fetch, Vitest + Testing Library.

**Spec:** `docs/superpowers/specs/2026-11-27-haversack-design.md` (sections 3, 5, 7, 8.1, 8.6, 11, 12 item 2)

## Global Constraints

- **Source files are read-only.** Code that touches sources opens files only through `haversack.sources.readonly.open_ro` (mode `"rb"`). Nothing under a source root is ever created, modified, renamed or deleted. During development this applies to `X:\`, `S:\`, OneDrive and Downloads.
- The app writes only under `config.data_dir`. During development, `data_dir` lives on `C:` (E: has 5 GB free), set in the git-ignored `haversack.toml`. The code default is `./.haversack-data`.
- No personal paths, emails, share names or tokens in committed code, tests or example config. `haversack.toml`, `.haversack-data/` and `*.db*` are git-ignored (already in `.gitignore`).
- November scan reference files (`inventory.csv`, `dups.json`) never enter git.
- Hash: BLAKE2b with a 32-byte digest (`hashlib.blake2b(digest_size=32)`), hex. Nothing counts as a confirmed duplicate without matching full hashes.
- `quick_fp`: BLAKE2b-256 over `size (8 bytes little-endian) + first 1 MiB + last 1 MiB`. For files of 2 MiB or less, it's the size bytes plus the whole content.
- Paths are stored relative to their root, with `/` separators, original case preserved.
- SQLite opened with `journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout=5000`.
- Always-excluded junk (never indexed): any path segment equal to `__MACOSX`, `#recycle`, `.manyfold`, `@eaDir`; file names `.DS_Store`, `Thumbs.db`, `desktop.ini`; file names starting with `._`. (Spec section 6 also listed `#recycle` as a leftover area. Section 8.1's "exclude always" wins here: recycle-bin contents are not library content.)
- Default leftover patterns (indexed, flagged, never primary): `_cleanup/**`, `_review/**`, `Uploaded/**`, relative to the root.
- File kinds by extension (lowercase, no dot):
  - mesh: `stl obj 3mf ply step stp blend ztl fbx`
  - slicer_project: `lys lyt chitubox`
  - sliced: `ctb cbddlp goo pwmx pwma prz jxs photon pws gcode sl1 pm3`
  - archive: `zip 7z rar`
  - image: `png jpg jpeg gif webp bmp`
  - doc: `pdf txt`
  - everything else: other
- Default per-root extension allowlist = all kinds except other. A root may override it (Downloads: mesh + slicer_project + sliced + archive only).
- The API binds to `127.0.0.1` only in this milestone (there's no auth yet; auth arrives with the NAS deployment in milestone 3).
- Archives are indexed and hashed as files. Extracting their contents is **not** in this milestone (milestone 3, on the NAS).
- Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **A source root is unreachable** (NAS offline, drive not mapped). The scan of that root fails with a clear error and marks **nothing** missing. Test: Task 5 `test_unavailable_root_marks_nothing_missing`.
2. **A file vanishes or is locked mid-scan or mid-hash** (SMB hiccup, `PermissionError`). It's logged and counted in `errors`, and the run continues. Test: Task 5 `test_unreadable_file_counted_and_skipped`, Task 6 `test_file_vanished_before_hash`.
3. **Awkward names:** unicode, `#121`, `+`, `(2)`, and paths over 260 characters on Windows. These are indexed and hashed correctly. Test: Task 3 `test_awkward_names_walk` and `test_long_path_open_ro`.
4. **Zero-byte and tiny files** never form duplicate groups (an empty `.txt` in 400 folders isn't "duplicates"). Test: Task 6 `test_zero_byte_not_candidate`.
5. **An interrupted hash run** resumes without re-hashing finished files. Test: Task 6 `test_resume_skips_hashed`.

---

## File Structure

```
pyproject.toml                    package metadata, deps, [project.scripts] haversack = "haversack.cli:app"
haversack.example.toml            documented example config (placeholder paths)
alembic.ini
src/haversack/
  __init__.py                     __version__
  config.py                       Config/RootConfig dataclasses, load_config()
  kinds.py                        ext → kind, junk + leftover matching
  db/
    engine.py                     make_engine(), session_factory()
    models.py                     SourceRoot, File, Location, ScanRun, Job
    migrations/                   Alembic env + versions
  sources/
    readonly.py                   open_ro(), iter_entries(), Entry
  scan/
    hashing.py                    quick_fp(), full_hash()
    scanner.py                    sync_roots(), scan_root(), ScanStats
    hasher.py                     hash_pending(), HashStats
  jobs/
    queue.py                      enqueue(), claim_next(), complete(), fail(), reset_stale()
    worker.py                     run_worker(), JOB_HANDLERS
  dupes/
    report.py                     summary(), duplicate_groups(), folder_pairs(), export_csv()
  reference/
    compare.py                    import_reference(), compare_reference()
  api/
    app.py                        create_app()
    routes.py                     /api/* endpoints
    schemas.py                    Pydantic response models
  cli.py                          Typer app
tests/
  conftest.py                     make_tree() fixture builder, tmp config, db session
  test_*.py                       one file per module
frontend/
  package.json, vite.config.ts, tsconfig.json, index.html
  src/main.tsx, src/App.tsx, src/api/client.ts, src/api/schema.d.ts (generated)
  src/pages/Duplicates.tsx, src/pages/Sources.tsx, src/pages/Jobs.tsx
  src/pages/Duplicates.test.tsx
docs/milestones/m2-verification.md
```

---

### Task 1: Project scaffold, config and CLI entry point

**Files:**
- Create: `pyproject.toml`, `haversack.example.toml`, `src/haversack/__init__.py`, `src/haversack/config.py`, `src/haversack/cli.py`, `tests/conftest.py`, `tests/test_config.py`, `README.md`

**Interfaces:**
- Produces:
  - `@dataclass RootConfig(name: str, path: Path, kind: Literal["library","consolidated","import","plates","uploads"], priority: int = 50, include: list[str] = [], exclude: list[str] = [], extensions: set[str] | None = None, priority_overrides: list[tuple[str, int]] = [], enabled: bool = True)`
  - `@dataclass Config(data_dir: Path, roots: list[RootConfig], leftover_patterns: list[str], db_path: Path)`. `db_path` defaults to `data_dir / "haversack.db"`.
  - `load_config(path: Path | None) -> Config`. Path resolution: the argument, else env `HAVERSACK_CONFIG`, else `./haversack.toml`, else defaults with no roots.
  - CLI `haversack` (Typer app object `app` in `cli.py`) with `haversack version`.

- [ ] **Step 1:** Create `pyproject.toml`: name `haversack`, `requires-python = ">=3.12"`, src layout (hatchling), the runtime deps from Tech Stack, and dev deps `pytest`, `httpx`. Run `uv sync`. Expected: creates `.venv` and `uv.lock` with no errors.
- [ ] **Step 2: Write failing tests** in `tests/test_config.py`:
  - `test_example_config_loads`: `load_config(Path("haversack.example.toml"))` returns 4 roots named `nas`, `fdm`, `downloads`, `onedrive`. The `downloads` root has `extensions == {"stl","obj","3mf","ply","step","stp","blend","ztl","fbx","lys","lyt","chitubox","ctb","cbddlp","goo","pwmx","pwma","prz","jxs","photon","pws","gcode","sl1","pm3","zip","7z","rar"}` and `"Telegram Desktop/**" in exclude`. `fdm.priority_overrides == [("D&D", 100)]`.
  - `test_defaults_without_file`: in an empty temp dir with `HAVERSACK_CONFIG` unset, `load_config(None)` gives `roots == []`, `data_dir == Path(".haversack-data")`, and `leftover_patterns == ["_cleanup/**","_review/**","Uploaded/**"]`.
  - `test_env_var_path`: `HAVERSACK_CONFIG` pointing at a temp TOML is honoured.
  - `test_unknown_root_kind_rejected`: `kind = "bogus"` raises `ValueError` naming the root.
- [ ] **Step 3:** Run `uv run pytest tests/test_config.py -v`. Expected: FAIL (module missing).
- [ ] **Step 4:** Implement `config.py` (stdlib `tomllib`) and `haversack.example.toml`. The example uses placeholder paths (`"X:/"`, `"S:/3D Printing"`, `"C:/Users/<you>/Downloads"`, …) with comments explaining each field. Implement `cli.py` with `version`. In `README.md`, write the one-paragraph intent, the tagline, and dev setup (`uv sync`, copy the example config to `haversack.toml`, set `data_dir`).
- [ ] **Step 5:** Run `uv run pytest -v` and `uv run haversack version`. Expected: tests PASS, and the version is printed.
- [ ] **Step 6: Commit** `feat: project scaffold, config loader, CLI entry`.

### Task 2: Database models, engine and migrations

**Files:**
- Create: `src/haversack/db/engine.py`, `src/haversack/db/models.py`, `src/haversack/db/migrations/` (Alembic env + first revision), `alembic.ini`, `tests/test_db.py`
- Modify: `src/haversack/cli.py` (add `db init`)

**Interfaces:**
- Consumes: `Config` (Task 1).
- Produces:
  - `make_engine(db_path: Path) -> Engine`. Applies the WAL / foreign_keys / busy_timeout pragmas on every connect, and creates the parent dir.
  - `session_factory(engine) -> sessionmaker[Session]`.
  - `init_db(config: Config) -> Engine`. Runs Alembic `upgrade head` programmatically.
  - Models (columns are indicative; the implementer may add indexes):
    - `SourceRoot(id, name UNIQUE, path, kind, priority, enabled, last_scan_at, last_scan_status)`
    - `File(id, hash UNIQUE NOT NULL, size, ext, kind)`. A File row exists only once a full hash is known. (This refines spec section 7, where `hash` was "nullable until computed". Here the pre-hash state lives on Location instead, which avoids splitting and merging File rows.)
    - `Location(id, root_id FK, rel_path, member_path NULL, archive_location_id FK NULL, size, mtime_ns, ext, kind, quick_fp NULL, file_id FK NULL, is_leftover BOOL, priority INT, first_seen, last_seen, missing BOOL, error TEXT NULL)`, UNIQUE(root_id, rel_path, member_path). `priority` = root priority, or the longest matching `priority_overrides` prefix.
    - `ScanRun(id, root_id, started_at, finished_at, status, seen, new, changed, unchanged, missing, errors)`
    - `Job(id, kind, payload JSON, status["queued","running","done","failed"], attempts, progress JSON, error, created_at, started_at, finished_at)`
  - CLI `haversack db init`.

- [ ] **Step 1: Write failing tests** in `tests/test_db.py`:
  - `test_init_creates_tables_and_wal`: after `init_db`, `PRAGMA journal_mode` returns `wal`, and tables `source_root, file, location, scan_run, job` exist.
  - `test_location_unique`: inserting two Locations with the same (root, rel_path, NULL member_path) raises `IntegrityError`. (SQLite treats NULLs as distinct, so enforce this with a unique index on `(root_id, rel_path, COALESCE(member_path, ''))`.)
  - `test_init_idempotent`: calling `init_db` twice succeeds.
- [ ] **Step 2:** Run `uv run pytest tests/test_db.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement the engine, models, Alembic env (target metadata from `models.Base`), the autogenerated first revision (reviewed by hand, including the COALESCE unique index), and `db init`.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: SQLite schema, engine pragmas, alembic migrations`.

### Task 3: Read-only source access, kinds, junk and leftover matching

**Files:**
- Create: `src/haversack/kinds.py`, `src/haversack/sources/readonly.py`, `tests/test_kinds.py`, `tests/test_readonly.py`
- Modify: `tests/conftest.py` (add `make_tree`)

**Interfaces:**
- Consumes: `RootConfig` (Task 1).
- Produces:
  - `kind_for_ext(ext: str) -> str` (the kinds in Global Constraints).
  - `is_junk(rel_path: str) -> bool`.
  - `matches_any(rel_path: str, patterns: list[str]) -> bool`. Glob semantics with `**`, case-insensitive (use `fnmatch` on the posix path, with `**` meaning any depth).
  - `@dataclass(frozen=True) Entry(rel_path: str, abs_path: Path, size: int, mtime_ns: int, ext: str)`.
  - `iter_entries(root: RootConfig, on_error: Callable[[str, Exception], None]) -> Iterator[Entry]`. Uses `os.scandir` recursion. It skips junk, `root.exclude`, and extensions outside `root.extensions` (or the default allowlist), and honours `root.include` when it's non-empty. It never follows directory symlinks or junctions. Per-entry `OSError`s go to `on_error`, and the walk continues. If the root path itself is missing or unreadable, it raises `RootUnavailable(root.name)`.
  - `open_ro(path: Path) -> BinaryIO`. Opens `"rb"`, adding the `\\?\` prefix on Windows for absolute paths of 260+ characters. It's the **only** file-open used by scan and hash code.
  - conftest `make_tree(base: Path, files: dict[str, bytes | int]) -> Path`. Creates files (an int means that many pseudo-random bytes from a fixed seed) and returns `base`.

- [ ] **Step 1: Write failing tests:**
  - `test_kind_for_ext`: `stl→mesh`, `LYS→slicer_project`, `ctb→sliced`, `7z→archive`, `jpeg→image`, `exe→other`.
  - `test_is_junk`: True for `a/__MACOSX/b.stl`, `a/._b.stl`, `x/.DS_Store`, `#recycle/a.stl`, `.manyfold/x.json`; False for `Behir/Supported/Behir_Body.stl`.
  - `test_matches_any`: `Telegram Desktop/**` matches `Telegram Desktop/x/y.zip`. `_cleanup/**` matches `_cleanup/a/b.stl` but not `Heroes/_cleanup.stl`. Matching is case-insensitive.
  - `test_iter_entries_filters`: a tree with an allowed stl, a `.mp4`, a junk file, and an excluded `Telegram Desktop/a.zip` yields only the stl, with the correct size, mtime_ns and posix `rel_path`.
  - `test_awkward_names_walk`: names `Bone+Pile+-+Skeleton#121/Ø_skull (2).stl` and `Ünïcødé/模型.3mf` are yielded with their exact rel_paths.
  - `test_long_path_open_ro` (Windows only, skip elsewhere): a file whose absolute path is over 300 chars, created via `\\?\`, can be read through `open_ro`.
  - `test_root_unavailable`: a nonexistent root path raises `RootUnavailable`.
  - `test_only_open_ro_used`: scans the source text of `src/haversack/scan/` and `src/haversack/sources/` and asserts no `open(` call appears outside `readonly.py`, and that `readonly.py` contains no write modes (`"w"`, `"a"`, `"+"`, `"x"`).
- [ ] **Step 2:** Run `uv run pytest tests/test_kinds.py tests/test_readonly.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `kinds.py` and `readonly.py`.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: read-only source walker, kinds, junk/leftover matching`.

### Task 4: Hashing

**Files:**
- Create: `src/haversack/scan/hashing.py`, `tests/test_hashing.py`

**Interfaces:**
- Consumes: `open_ro` (Task 3).
- Produces: `quick_fp(path: Path, size: int) -> str` and `full_hash(path: Path) -> str`, both hex BLAKE2b-256 as defined in Global Constraints. `full_hash` streams 1 MiB chunks.

- [ ] **Step 1: Write failing tests:**
  - `test_full_hash_matches_hashlib`: for a 3 MiB file, the result equals `hashlib.blake2b(data, digest_size=32).hexdigest()`.
  - `test_quick_fp_small_file`: for a 1000-byte file, the result equals blake2b of `(1000).to_bytes(8,"little") + data`.
  - `test_quick_fp_large_file`: for a 5 MiB file, the result equals blake2b of `size_bytes + data[:1 MiB] + data[-1 MiB:]`.
  - `test_quick_fp_differs_on_size`: two files whose first and last MiB match but whose sizes differ get different fps.
- [ ] **Step 2:** Run `uv run pytest tests/test_hashing.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run the tests. Expected: PASS.
- [ ] **Step 5: Commit** `feat: blake2b full hash and quick fingerprint`.

### Task 5: Incremental scanner

**Files:**
- Create: `src/haversack/scan/scanner.py`, `tests/test_scanner.py`
- Modify: `src/haversack/cli.py` (add `scan [--root NAME]`)

**Interfaces:**
- Consumes: `Config`, models, `iter_entries`, `RootUnavailable`, `matches_any`.
- Produces:
  - `sync_roots(session: Session, config: Config) -> None`. Upserts SourceRoot rows from config by `name`. Roots removed from config are set `enabled=False`, never deleted.
  - `@dataclass ScanStats(seen: int, new: int, changed: int, unchanged: int, missing: int, errors: int)`.
  - `scan_root(session: Session, config: Config, root_name: str, progress: Callable[[ScanStats], None] | None = None) -> ScanStats`. Behaviour:
    - Records a ScanRun.
    - For each Entry: a new path inserts a Location. A path with the same size and mtime_ns only gets `last_seen` and `missing=False` updated. A changed path updates size and mtime and **clears** `quick_fp` and `file_id`.
    - Sets `is_leftover` from `config.leftover_patterns`, and `priority` from root priority or the longest matching override prefix.
    - Commits every 1,000 entries.
    - At the end, marks Locations of this root not seen in this run as `missing=True`, but **only if the walk completed**.
    - `RootUnavailable` → ScanRun `status="unavailable"`, no missing marking, and the error is re-raised.
    - Per-entry errors increment `errors`, and the message is stored in the ScanRun log.
  - CLI `haversack scan` (all enabled roots, or one with `--root`) runs synchronously and prints the stats per root.

- [ ] **Step 1: Write failing tests** (each uses `make_tree` plus a temp config and DB):
  - `test_first_scan_inserts`: 3 allowed files → `new=3`, and Location rows have posix rel_paths and the correct `priority`. A file under `D&D/` with override `("D&D",100)` gets 100.
  - `test_rescan_unchanged`: a second scan → `unchanged=3`, `new=0`.
  - `test_changed_file_clears_fp`: set `quick_fp="x"` and `file_id` on a Location, then rewrite the file with a different size → `changed=1`, and `quick_fp` and `file_id` are None.
  - `test_deleted_file_marked_missing`: delete one file (in the tmp fixture) and rescan → `missing=1`. The row still exists with `missing=True`.
  - `test_unavailable_root_marks_nothing_missing`: scan, then point the root at a nonexistent path and rescan → raises `RootUnavailable`, all Locations keep `missing=False`, and ScanRun status is `unavailable`.
  - `test_unreadable_file_counted_and_skipped`: monkeypatch `os.stat` (or the entry `stat`) to raise `PermissionError` for one path → `errors=1`, and the other files are indexed.
  - `test_leftover_flag`: `_cleanup/a.stl` → `is_leftover=True`, and `Heroes/a.stl` → False.
  - `test_scan_leaves_sources_untouched`: snapshot `(rel_path, size, mtime_ns, sha256)` for every file in the tree, plus the directory listing, before and after `scan_root` and `hash_pending(mode="all")` (Task 6; mark this test `xfail` until Task 6 lands, then remove the marker in Task 6). Assert they're equal.
- [ ] **Step 2:** Run `uv run pytest tests/test_scanner.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement `scanner.py` and the CLI command.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS (the snapshot test xfails).
- [ ] **Step 5: Commit** `feat: incremental read-only scanner with missing tracking`.

### Task 6: Hash scheduler (quick fingerprints, candidate full hashes, resumable)

**Files:**
- Create: `src/haversack/scan/hasher.py`, `tests/test_hasher.py`
- Modify: `src/haversack/cli.py` (add `hash [--all]`), `tests/test_scanner.py` (remove the xfail)

**Interfaces:**
- Consumes: models, `quick_fp`, `full_hash`, `kind_for_ext`.
- Produces:
  - `@dataclass HashStats(fingerprinted: int, full_hashed: int, files_created: int, bytes_read: int, errors: int)`.
  - `hash_pending(session: Session, config: Config, mode: Literal["candidates","all"] = "candidates", progress: Callable[[HashStats], None] | None = None, should_stop: Callable[[], bool] = lambda: False) -> HashStats`. It runs in three phases:
    - **Phase 1:** computes `quick_fp` for non-missing Locations where it's NULL and `size > 0`.
    - **Phase 2:** full-hashes Locations with `file_id IS NULL`, `size > 0` and `missing = False` that share `(size, quick_fp)` with at least one other non-missing Location. Leftover Locations count.
    - **Phase 3:** with `mode="all"`, full-hashes every remaining Location where `file_id IS NULL` and `size > 0`.

    For each full hash, it gets or creates `File(hash, size, ext, kind)` and sets `Location.file_id`. It commits every 200 files or 1 GiB read, so an interrupted run resumes from that point. A file that's missing or unreadable at hash time sets `Location.error` and increments `errors`.
  - CLI `haversack hash [--all]` prints the stats.

- [ ] **Step 1: Write failing tests:**
  - `test_identical_files_share_file`: 2 identical files plus 1 different file of the **same size** → after `candidates`, there are 2 File rows, and the identical pair points to the same `file_id`.
  - `test_unique_size_not_full_hashed`: a file with a unique size gets `quick_fp` set and `file_id` None after `candidates`, and `file_id` set after `all`.
  - `test_zero_byte_not_candidate`: 5 zero-byte `.txt` files in different folders → no File rows and no errors.
  - `test_resume_skips_hashed`: run with `should_stop` returning True after the first commit batch (use a batch size of 1 via a module constant patch), then run again. Count `full_hash` calls with a spy; the total calls equal the number of candidate files (nothing hashed twice).
  - `test_file_vanished_before_hash`: delete a file after scanning → `errors=1`, `Location.error` is set, and the others are hashed.
  - `test_cross_root_duplicate`: the same content under root A and root B → one File with 2 Locations.
- [ ] **Step 2:** Run `uv run pytest tests/test_hasher.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. Remove the xfail from `test_scan_leaves_sources_untouched`.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS, including the snapshot test.
- [ ] **Step 5: Commit** `feat: resumable quick-fp and candidate full hashing`.

### Task 7: Job queue and worker

**Files:**
- Create: `src/haversack/jobs/queue.py`, `src/haversack/jobs/worker.py`, `tests/test_jobs.py`
- Modify: `src/haversack/cli.py` (add `worker [--once]`)

**Interfaces:**
- Consumes: `scan_root`, `hash_pending`, models.
- Produces:
  - `enqueue(session, kind: str, payload: dict) -> Job`. If an identical (kind, payload) job is already queued or running, it returns that job instead of a duplicate.
  - `claim_next(session) -> Job | None`. Takes the oldest queued job and atomically sets it to running (`UPDATE … WHERE id=? AND status='queued'`, checking rowcount).
  - `complete(session, job, progress: dict) -> None` and `fail(session, job, error: str) -> None`.
  - `reset_stale(session) -> int`. On worker start, sets `running` jobs back to `queued` and returns the count.
  - `JOB_HANDLERS: dict[str, Callable[[Session, Config, dict, Callable[[dict], None]], dict]]` with `"scan"` (payload `{"root": name}`, which enqueues `"hash"` with `{"mode":"candidates"}` when done) and `"hash"` (payload `{"mode": ...}`).
  - `run_worker(config: Config, once: bool = False, poll_seconds: float = 2.0) -> None`. Lowers its own priority at start (`os.nice(10)` on POSIX; on Windows `psutil.Process().nice(psutil.BELOW_NORMAL_PRIORITY_CLASS)`, so add `psutil` to deps). It writes progress to `Job.progress` at most once per second. A handler exception means `fail`, and the loop continues.

- [ ] **Step 1: Write failing tests:**
  - `test_enqueue_dedupes`
  - `test_claim_order_and_atomic`
  - `test_failed_handler_records_error` (register a handler that raises → status `failed` and error text stored, and the next job still runs)
  - `test_reset_stale`
  - `test_scan_job_chains_hash`: running `run_worker(once=True)` twice on a queued scan job → the scan is done, then the hash is done, and Files exist.
- [ ] **Step 2:** Run `uv run pytest tests/test_jobs.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement. `--once` processes jobs until the queue is empty, then exits.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: sqlite job queue and low-priority worker`.

### Task 8: Duplicate report service

**Files:**
- Create: `src/haversack/dupes/report.py`, `tests/test_dupes.py`

**Interfaces:**
- Consumes: models.
- Produces:
  - `@dataclass DupLocation(location_id: int, root: str, rel_path: str, is_leftover: bool, is_primary: bool, priority: int)`
  - `@dataclass DupGroup(file_id: int, hash: str, size: int, ext: str, kind: str, locations: list[DupLocation], wasted_bytes: int)`. `wasted_bytes = size × (len(locations) − 1)`.
  - `@dataclass DupSummary(groups: int, files: int, extra_copies: int, wasted_bytes: int, by_root_combo: dict[str, tuple[int, int]], leftover_only_extra_copies: int, unhashed_candidates: int)`. `by_root_combo` maps "nas+fdm" → (groups, wasted_bytes). `leftover_only_extra_copies` counts extra copies that sit in leftover areas.
  - `summary(session) -> DupSummary`.
  - `duplicate_groups(session, *, root: str | None = None, folder_pair: tuple[str, str] | None = None, min_size: int = 0, kind: str | None = None, sort: Literal["wasted","size","count"] = "wasted", offset: int = 0, limit: int = 100) -> tuple[int, list[DupGroup]]`. Returns the total count and the page. It only considers non-missing Locations, and a group needs ≥2 of them. `folder_pair` uses `"root:top-level-folder"` keys.
  - `folder_pairs(session, limit: int = 50) -> list[tuple[str, str, int, int]]`. Pairs of `root:top-folder` sharing identical files, as (a, b, groups, wasted_bytes), sorted by groups descending.
  - `export_csv(session, out: TextIO) -> int`. Columns `hash,size,ext,root,rel_path,is_primary,is_leftover`; returns the row count.
  - **Primary choice:** non-leftover first, then highest `priority`, then shortest rel_path, then lowest id.

- [ ] **Step 1: Write failing tests** with a hand-built DB (insert rows directly):
  - `test_group_and_waste`: one File with 3 Locations of 10 bytes → one group, `wasted_bytes=20`.
  - `test_missing_excluded`: one of 2 Locations is missing → no group.
  - `test_primary_prefers_non_leftover_then_priority`: Locations `nas:_cleanup/a.stl` (prio 50, leftover), `nas:Lib/a.stl` (50), `fdm:D&D/a.stl` (100) → primary is the fdm one. Without it, `nas:Lib/a.stl` is primary.
  - `test_filters_and_paging`: `root`, `min_size` and `limit/offset` behave as documented, and the total is correct.
  - `test_folder_pairs`: two groups shared between `nas:_cleanup` and `nas:Rot Toad` → that pair with groups=2.
  - `test_summary_combo_and_leftover`: checks `by_root_combo` keys are sorted root names joined with `+`, and checks `leftover_only_extra_copies`.
  - `test_export_csv_roundtrip`: the row count equals the number of Locations in groups.
- [ ] **Step 2:** Run `uv run pytest tests/test_dupes.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement with SQL aggregation (GROUP BY file_id HAVING count ≥ 2), not by loading everything into Python, so the queries hold up with about 100k Locations.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: exact duplicate report queries and CSV export`.

### Task 9: HTTP API

**Files:**
- Create: `src/haversack/api/app.py`, `src/haversack/api/routes.py`, `src/haversack/api/schemas.py`, `tests/test_api.py`
- Modify: `src/haversack/cli.py` (add `serve [--port 8080] [--reload]`)

**Interfaces:**
- Consumes: `Config`, `session_factory`, `enqueue`, the report functions, models.
- Produces: `create_app(config: Config) -> FastAPI`. The app state holds the session factory. If `frontend/dist` exists, it's mounted at `/` with SPA fallback to `index.html`. Endpoints (JSON is Pydantic models in `schemas.py`, mirroring the Task 8 dataclasses):
  - `GET /api/health` → `{"status":"ok","version":...}`
  - `GET /api/roots` → a list of roots with `name, kind, priority, enabled, last_scan_at, last_scan_status, location_count, missing_count, hashed_count`
  - `POST /api/roots/{name}/scan` → 202 with the Job (404 for an unknown root)
  - `GET /api/jobs?status=` → the 50 most recent jobs
  - `GET /api/dupes/summary` → DupSummary
  - `GET /api/dupes/groups?root=&pair_a=&pair_b=&min_size=&kind=&sort=&offset=&limit=` → `{"total": int, "items": [DupGroup]}`. `limit` ≤ 500 (422 otherwise).
  - `GET /api/dupes/folder-pairs?limit=` → a list
  - `GET /api/dupes/export.csv` → `text/csv` attachment
  - `serve` binds to `127.0.0.1` (not configurable in this milestone).

- [ ] **Step 1: Write failing tests** using `fastapi.testclient.TestClient`, against a temp DB seeded via `make_tree` + `scan_root` + `hash_pending`:
  - `test_health`
  - `test_roots_counts`
  - `test_scan_enqueues_job` (202 → a job with kind `scan` appears in `/api/jobs`)
  - `test_scan_unknown_root_404`
  - `test_groups_shape_and_limit` (the `limit=501` → 422 case)
  - `test_export_csv_content_type`
- [ ] **Step 2:** Run `uv run pytest tests/test_api.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: JSON API for roots, jobs, duplicate report`.

### Task 10: React frontend (Duplicates, Sources, Jobs)

**Files:**
- Create: everything under `frontend/` listed in File Structure, plus `frontend/src/pages/Duplicates.test.tsx`
- Modify: `README.md` (frontend dev commands)

**Interfaces:**
- Consumes: the Task 9 API. Types come from `npm run gen:api`, which runs `openapi-typescript http://127.0.0.1:8080/openapi.json -o src/api/schema.d.ts`. The generated file is committed so the build doesn't need a running server.
- Produces: an SPA with three routes (react-router):
  - `/` → Duplicates
    - Summary tiles: groups, extra copies, wasted GB, "extra copies in leftover areas", unhashed candidates.
    - A filter bar: root select, kind select, min size (MB), and folder pair (populated from `/api/dupes/folder-pairs`).
    - A TanStack Table of groups (columns: file name of the primary, ext, size, copies, wasted), sorted server-side and paged at 100. Expanding a row shows all its locations with `root:rel_path` and *Primary* / *Leftover* badges.
    - A "Download CSV" link.
  - `/sources` → a roots table with counts, last scan, and a "Scan now" button (POST, then a toast).
  - `/jobs` → a jobs table polling every 3 s while any job is running.
  - Vite dev server proxies `/api` to `http://127.0.0.1:8080`.
  - Plain CSS modules, no UI framework. Layout: a top nav with the app name and tagline.

- [ ] **Step 1:** Scaffold with `npm create vite@latest frontend -- --template react-ts`. Add deps: `@tanstack/react-query @tanstack/react-table react-router openapi-fetch`; dev deps `openapi-typescript vitest @testing-library/react @testing-library/jest-dom jsdom`. Add the `test` and `gen:api` scripts. Run `npm install`. Expected: no errors.
- [ ] **Step 2: Write a failing test** `Duplicates.test.tsx`. Mock `fetch` to return a summary with `groups: 2, wasted_bytes: 3221225472` and one group with 2 locations, one of them leftover. Render `<Duplicates/>` inside a QueryClientProvider. Assert:
  - the text `3.0 GB` is shown;
  - a row is shown for the primary file name;
  - after clicking the row, both location paths are visible;
  - the `Leftover` badge is present exactly once.
- [ ] **Step 3:** Run `npm test -- --run` in `frontend/`. Expected: FAIL.
- [ ] **Step 4:** Implement `client.ts` (openapi-fetch typed client), the pages, routing and layout. Generate `schema.d.ts` against a locally running `uv run haversack serve`.
- [ ] **Step 5:** Run `npm test -- --run` and `npm run build`. Expected: tests PASS, and `frontend/dist/` is produced. Then run `uv run haversack serve` and open `http://127.0.0.1:8080/`. Expected: the Duplicates page renders (empty state is fine).
- [ ] **Step 6: Commit** `feat: React UI for duplicate report, sources, jobs` (`frontend/dist` is git-ignored; add it to `.gitignore`).

### Task 11: Reference import and comparison against the November scan

**Files:**
- Create: `src/haversack/reference/compare.py`, `tests/test_reference.py`
- Modify: `src/haversack/cli.py` (add `reference import <dir>` and `reference compare`)

**Interfaces:**
- Consumes: models, `kind_for_ext`.
- Produces:
  - `import_reference(src_dir: Path, config: Config) -> list[Path]`. Copies `inventory.csv` and `dups.json` (if present) into `config.data_dir / "reference"`. Reading from `src_dir` uses plain read; writing goes only to data_dir.
  - `@dataclass RootComparison(root: str, reference_files: int, indexed_files: int, matched: int, only_reference: int, only_indexed: int)`. Matching is on (root name, rel_path with `\` converted to `/`, size), restricted to extensions in the root's allowlist on both sides.
  - `@dataclass DupComparison(reference_groups: int, confirmed: int, split: int, unhashed: int, new_groups: int, new_wasted_bytes: int)`:
    - `confirmed`: all of a reference group's paths map to Locations sharing one file_id.
    - `split`: they map to more than one file_id.
    - `unhashed`: some map to Locations with no file_id.
    - `new_groups`: our groups with no reference group overlapping them.
  - `compare_reference(session, config) -> tuple[list[RootComparison], DupComparison]`.
  - CLI `reference compare` prints both as aligned tables. `--samples 5` prints up to 5 example paths for `only_reference`, `only_indexed`, `split` and `new_groups`.

- [ ] **Step 1: Write failing tests** with a tiny synthetic `inventory.csv` and `dups.json` in tmp (same columns: `root,rel,size,mtime,ext`; dups as `[{size, ext, paths:["root|rel\\path"]}]`) and a DB built from a matching `make_tree`:
  - `test_root_comparison_counts` (one extra file each side → `only_reference=1`, `only_indexed=1`)
  - `test_dup_confirmed_and_new`
  - `test_dup_split_when_content_differs` (same size, different bytes → `split=1`)
  - `test_import_copies_into_data_dir`
- [ ] **Step 2:** Run `uv run pytest tests/test_reference.py -v`. Expected: FAIL.
- [ ] **Step 3:** Implement.
- [ ] **Step 4:** Run `uv run pytest -v`. Expected: PASS.
- [ ] **Step 5: Commit** `feat: compare index against November reference scan`.

### Task 12: Real-data verification run (milestone 2 sign-off)

**Files:**
- Create: `docs/milestones/m2-verification.md` (numbers, timings and anonymised examples only: creator/folder names are fine, but no user-profile paths or Downloads file names)
- Local only (git-ignored): `haversack.toml`

- [ ] **Step 1:** Write a local `haversack.toml`:
  - `data_dir` on `C:` (for example under the user profile);
  - roots `nas` = `X:/`, `fdm` = `S:/3D Printing` (with override `D&D` → 100), `onedrive` = the OneDrive `3D Prints` folder, and `downloads` = the Downloads folder with the restricted allowlist and `Telegram Desktop/**` excluded.

  Confirm with `uv run haversack db init`.
- [ ] **Step 2:** Run `uv run haversack reference import "%TEMP%\mlib"`. Expected: two files copied into `data_dir/reference`.
- [ ] **Step 3:** Run `uv run haversack scan` (in the background; record the wall time per root). Expected: completes, prints stats for 4 roots, `errors` small and explained.
- [ ] **Step 4:** Run `uv run haversack hash` (candidates mode, in the background; record the wall time and bytes read). Expected: completes, or resumes cleanly if interrupted.
- [ ] **Step 5:** Run `uv run haversack reference compare --samples 5`. Expected: per-root matched counts close to the reference, with `only_*` differences explained. Real differences are files added or removed since November, the new junk/leftover rules, and the allowlist. Reference dup groups are mostly `confirmed`, and new groups come from files under 50 KB and pairs the earlier scan didn't sample.
- [ ] **Step 6:** Run `uv run haversack serve` and open the UI. Check the summary against the CLI numbers. Spot-check 5 groups (including one `_cleanup` vs original pair and one NAS↔S: pair) by opening both paths in Explorer, without modifying anything.
- [ ] **Step 7: Prove the sources are untouched.** Before Step 3, record `Get-ChildItem -Recurse -File` counts and the newest `LastWriteTime` for `S:\3D Printing\D&D\Monsters\Behir`. Repeat after Step 4. Expected: identical.
- [ ] **Step 8:** Write `docs/milestones/m2-verification.md` with: per-root file counts, scan and hash times, the duplicate summary (groups, extra copies, wasted GB, by root combo, leftover-area share), the reference comparison table, 5 example groups, known gaps, and the source-untouched check.
- [ ] **Step 9: Commit** `docs: milestone 2 verification results`, then tag `m2`.

---

## Later milestones (separate plans, written after the previous milestone is verified)

- **M3:**
  - Dockerfile (multi-arch arm64/amd64, frontend built on the build platform), compose for Portainer, GitHub Actions to ghcr.
  - Cloudflare Access JWT auth with the owner/viewer split, and the LAN owner port.
  - `haversack consolidate plan/copy/verify`.
  - Archive extraction.
  - Near-duplicate candidates (spec 8.6).
  - Grouping and suggestion engine, inbox UI, Settings → Sources/Worker/Rules.
  - Support pairing rule and geometry detection measurement.
  - Downloads inbox run.
- **M4:** curated seeding. **M5:** NAS batches. **M5b:** AI assist. **M6:** browse/search, thumbnails, viewer, download. **M7:** plates and campaigns. **M8:** dedup tool.
