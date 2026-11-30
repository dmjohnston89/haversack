# M3d Support Detectors Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Infer support state for files whose names don't say. Twin matching goes live in grouping. A geometry detector is built and measured, with a NAS measurement command that reports precision, recall and coverage for both methods.

**Architecture:**
- **Twin matching** is a pure function in `intake/twins.py`. Grouping calls it when it places new files, records the deciding rule and twin on each `VariantFile`, and the inbox detail shows it.
- **Geometry** lives in `support/geometry.py`: a bounded-memory STL reader, signals computed once per mesh, and a pure threshold decision.
- **Measurement** lives in `support/measure.py`. It builds ground truth from name-labelled library files, measures twins on all of them, and samples meshes for geometry. Thresholds are tuned on one half and scored on the other. `support/report.py` writes the reports under `data_dir`.

**Tech Stack:** Python 3.12, SQLAlchemy 2 + Alembic, Typer, numpy (new), React + TS (vitest).

**Spec:** `docs/superpowers/specs/2026-11-30-m3d-support-detectors-design.md` (parent: `docs/superpowers/specs/2026-11-27-haversack-design.md` §8.3 step 3).

## Global Constraints

- A confident wrong label is worse than `unknown`. When in doubt, leave `unknown` (twins) or answer "unsure" (geometry).
- Never override a name. A file whose own path states support keeps it. Twin matching beats geometry. Geometry never overrides either.
- Never write to sources. Read meshes only through `haversack.sources.readonly.open_ro`. `tests/test_readonly.py` keeps passing; the only change allowed there is adding `support/report.py` to `WRITER_ALLOWLIST`.
- Existing inbox files are never re-sorted. Only newly placed files change.
- FDM models skip support inference.
- Every suggestion or recorded inference carries a rule id. The new builtin rules go in `src/haversack/intake/builtin_rules.toml` as `kind = "normalize"`:
  - name `support-twin`, op `support_twin`;
  - name `support-twin-mirror`, op `support_twin_mirror`.
- The only new runtime dependency is `numpy`. No trimesh, open3d or scipy.
- NAS worker memory limit is 1,536 MiB. Geometry holds at most `max_triangles` (default 2,000,000) triangles per mesh as float32.
- Personal paths and file names never go in committed files (tests use generic names).
- Ship bar for geometry:
  - It is the precision of geometry's **presupported** calls on the test half.
  - It must be ≥ 0.90 both raw and reweighted to the library's labelled presupported:unsupported mix.
  - "Unsure" counts against coverage, not precision.

## Review Focus

1. **Same file twice.** A file present twice in one model (same `file_id`, two locations) is never its own twin. That case leaves it `unknown`. Test in Task 1.
2. **Owner labels count; twin labels don't chain.** An existing file whose support the owner set counts as labelled. A file labelled by a twin rule never serves as a twin source. Test in Task 2.
3. **Bad STLs:**
   - ASCII STL;
   - a binary STL whose header count disagrees with its size;
   - zero triangles;
   - a flat mesh (zero Z range).

   Each returns `unsure` or a parsed result, never an exception. Test in Task 4.
4. **Unreadable sample files.** A sampled mesh that can't be read (missing file, archive member not in the cache, over the size cap) is skipped and counted. The run never aborts. Test in Task 5.
5. **Re-running grouping** changes nothing: no moved files, no duplicate VariantFiles, the same recorded rules. Test in Task 2.

---

### Task 1: Twin matching core

**Files:**
- Create: `src/haversack/intake/twins.py`
- Modify: `src/haversack/intake/builtin_rules.toml` (add the two rules above, next to `thumbnail-3mf`)
- Test: `tests/test_twins.py`

**Interfaces:**
- Consumes: `haversack.intake.tokens.model_stem(filename, rules, ext)`, `haversack.intake.analyze.PathInfo` (`.filename`, `.tokens.part/.scale_mm/.edition/.support`).
- Produces:
  - `TwinKey = tuple[str, str | None, int | None, str]`: (model_stem, part, scale_mm, edition).
  - `twin_key(info: PathInfo, ext: str, rules: RuleSet) -> TwinKey`.
  - `@dataclass(frozen=True) class TwinFile: ref: int; file_id: int; key: TwinKey; label: str | None; source: bool`.
    - `ref` is any caller id (a location id).
    - `label` is "presupported"/"unsupported" or None.
    - `source` is False for a file whose label must not feed others (a twin-derived label).
  - `@dataclass(frozen=True) class TwinResult: support: str; rule: str; twin_ref: int`.
    - `rule` is `"support_twin"` or `"support_twin_mirror"`, the op names.
  - `infer_twin_support(files: list[TwinFile]) -> dict[int, TwinResult]`, keyed by `ref` of unlabelled files that get a label.

Algorithm (fixed by the spec): group by `key`. Within a group, the sources are files with `label` set and `source=True`, excluding any with the same `file_id` as the target. For each unlabelled target:
- If every source says presupported, the target becomes unsupported (rule `support_twin`).
- If every source says unsupported, the target becomes presupported (rule `support_twin_mirror`).
- If the sources disagree, or there are none, the target is left out.
- If the group holds two or more unlabelled files with distinct `file_id`s, every target in it is left out.

`twin_ref` is the lowest `ref` among the agreeing sources.

- [ ] **Step 1: Write the failing tests** (`tests/test_twins.py`, built from `TwinFile` values; `twin_key` tested through `Analyzer` on real paths with `active_rules` of a fresh DB, like `tests/test_intake_tokens.py`)
  - `test_twin_key_ignores_support_folder_prefix_and_version`: `Supported/STL_Behir_Body_v02_Supported.stl` and `Unsupported/Behir_Body_v02.stl` give equal keys. `Behir_Head.stl` gives a different key.
  - `test_twin_key_keeps_scale_and_edition`: `Behir_32mm.stl` vs `Behir_75mm.stl` gives different keys.
  - `test_supported_twin_makes_unsupported`: target None plus a presupported source gives `{target: TwinResult("unsupported", "support_twin", src)}`.
  - `test_mirror_case`: an unsupported source gives presupported with `support_twin_mirror`.
  - `test_disagreeing_twins_leave_unknown`: one presupported and one unsupported source gives `{}`.
  - `test_two_unlabelled_twins_leave_unknown`: two unlabelled files with distinct file_ids plus one source gives `{}`.
  - `test_same_file_is_not_its_own_twin`: a labelled and an unlabelled entry sharing one `file_id` gives `{}`.
  - `test_non_source_labels_do_not_chain`: a source with `source=False` gives `{}`.
  - `test_different_keys_never_match`.
- [ ] **Step 2: Run** `uv run pytest tests/test_twins.py -q`. Expected: FAIL (module missing).
- [ ] **Step 3: Implement** `twins.py` with the interfaces above, and add the two builtin rules.
- [ ] **Step 4: Run** `uv run pytest tests/test_twins.py tests/test_intake_tokens.py tests/test_intake_group.py -q`. Expected: PASS. If a test asserts the builtin rule count, update its number by 2.
- [ ] **Step 5: Commit** with message `feat: twin matching for support state (pure)`.

### Task 2: Record twin support in grouping

**Files:**
- Create: `src/haversack/db/migrations/versions/0005_support_source.py` (revision `0005`, down `0004`)
- Modify:
  - `src/haversack/db/models.py` (`VariantFile`);
  - `src/haversack/intake/suggest.py` (extract the print-type ranking);
  - `src/haversack/intake/group.py` (`_attach`, `_add_files_value`, `_suggest_add_files`, the final add_files loop);
  - `src/haversack/intake/actions.py` (`accept_add_files`, `set_support`, `set_file_support`).
- Test: `tests/test_group_twins.py`; extend `tests/test_inbox_actions.py`.

**Interfaces:**
- Consumes: Task 1's `twin_key`, `TwinFile`, `infer_twin_support`, rule ops `support_twin`/`support_twin_mirror`; `suggest.source_ids(session, rules)`.
- Produces:
  - **Columns:** `VariantFile.support_rule_id: int | None` (FK `rule.id`, nullable) and `VariantFile.support_twin_id: int | None` (the twin's `file_id`, nullable, no FK). Both NULL on existing rows: no backfill.
  - **Print type:** `suggest.infer_print_type(files: list[tuple[str | None, str, str]], rules: RuleSet, ids: dict[str, int]) -> Draft`. Each tuple is (format, support, path text). This is the resin→fdm→either ranking now inline in `compute`. `compute` calls it, and its explanations and outputs stay identical.
  - **Grouping:** `group._support_inference(session, model: Model | None, members, analyzer, rules, ids) -> dict[int, tuple[str, int, int]]`, mapping a location id to (support, rule_id, twin_file_id) for members whose support is inferred.
    - Returns `{}` when the model's pinned `print_type` is `fdm`.
    - Also returns `{}` when no print type is pinned and `infer_print_type` over the model's existing files plus `members` gives `fdm`.
    - A pinned non-fdm print type always runs inference.
  - **add_files payload:** each file entry gains `"support_rule_id"` and `"support_twin_id"` (None when not inferred). The entry's variant `support` is the inferred one.

Labelling rules for `_support_inference`:
- **New member:**
  - `label` = `tokens.support` if not "unknown", else None;
  - `source=True`;
  - `ref` = location id.
- **Existing file in the model:**
  - `label` = its variant's support if not "unknown";
  - `source` = False when its `support_rule_id` is a twin rule, else True (legacy NULL rows count as sources);
  - its twin key comes from `analyzer.analyze(loc, skip)` of its Location.
- **Recording:** the name-token rule `tokens.support_rule` is recorded as `support_rule_id` (with `support_twin_id` None) for members labelled by name. Inferred members record the twin rule id and the twin's file id.

- [ ] **Step 1: Write the failing tests** (`tests/test_group_twins.py`, using `Env` from `tests/test_intake_group.py`)
  - `test_unmarked_twin_lands_in_unsupported_variant`:
    - Files: `Behir/Supported/Behir_Body_Supported.stl` + `Behir/Behir_Body.stl`.
    - Variants are {presupported, unsupported}.
    - The unmarked file's VariantFile has the `support-twin` rule id and `support_twin_id` = the supported file's file id.
    - The supported file's VariantFile has its name-token rule id.
  - `test_mirror_twin_lands_in_presupported_variant`, with an `Unsupported/` folder.
  - `test_fdm_model_skips_inference`: a `.3mf` in the model, or the model's pinned `print_type="fdm"` before a regroup, means the unmarked file stays `unknown`.
  - `test_existing_files_never_move_and_owner_label_counts`:
    - Group `Behir/Behir_Body.stl` alone; it stays unknown.
    - The owner runs `set_support` to presupported on that variant.
    - A new `Behir/Copy/Behir_Body.stl` (different bytes) is added and grouped.
    - The new file goes to unsupported, citing the owner-labelled file as twin.
    - The old file is still presupported.
  - `test_twin_labels_do_not_chain`: an existing file whose `support_rule_id` is the `support-twin` rule is not a source for a later new file.
  - `test_accepted_model_add_files_carries_inference`:
    - The model is accepted, then a new unmarked twin arrives.
    - The pending `add_files` value lists it under `support == "unsupported"` with `support_rule_id`/`support_twin_id` set.
    - After `actions.accept_add_files`, the VariantFile has both columns.
  - `test_regroup_is_idempotent`: group twice. VariantFile rows (id, variant_id, support_rule_id, support_twin_id) are identical.
  - In `tests/test_inbox_actions.py`, `test_owner_support_edit_clears_recorded_source`: after `set_file_support` (and separately `set_support`), the moved VariantFiles have `support_rule_id is None and support_twin_id is None`.
  - `test_print_type_inference_unchanged`: the existing suggest tests pass unchanged (run them; no new assertions).
- [ ] **Step 2: Run** `uv run pytest tests/test_group_twins.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the migration and columns, `infer_print_type`, `_support_inference`, and its use in `_attach` (new and candidate paths) and `_add_files_value` (accepted path; pass the model). Copy the fields in `accept_add_files`. Clear both fields in `set_support` and `set_file_support` for the files they move.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: the whole suite passes, including `tests/test_readonly.py` and `tests/test_db*.py` (migration head check).
- [ ] **Step 5: Commit** with message `feat: grouping infers support from twins and records why`.

### Task 3: Show why a file has its support

**Files:**
- Modify: `src/haversack/api/schemas.py` (`InboxFileOut`), `src/haversack/api/inbox.py` (detail), `frontend/src/api/schema.d.ts` (regenerate), `frontend/src/components/CandidateDetail.tsx` (+ `.module.css`).
- Test: `tests/test_inbox_api.py`, `frontend/src/pages/Inbox.test.tsx`.

**Interfaces:**
- Consumes: Task 2's columns; `suggest.rule_labels(session, ids) -> dict[int, str]`.
- Produces: `InboxFileOut.support_rule: str | None` (the rule label, e.g. `"normalize/support-twin"`) and `InboxFileOut.support_twin: str | None` (the twin's base file name, or None).

- [ ] **Step 1: Write the failing tests.**
  - API `test_detail_explains_twin_support`: with the Task 2 layout, the unmarked file's entry has `support_rule` ending in `support-twin` and `support_twin == "Behir_Body_Supported.stl"`. The supported file's entry has a `support_rule` and `support_twin is None`.
  - Frontend: a detail fixture file with `support_rule: 'normalize/support-twin', support_twin: 'X_Supported.stl'` renders the text `twin of X_Supported.stl (rule normalize/support-twin)` in that file's row. A file with both fields null renders no such text.
- [ ] **Step 2: Run** them. Expected: FAIL.
- [ ] **Step 3: Implement.** Regenerate types as the repo does: dump `create_app(load_config('haversack.toml'),'lan').openapi()` to a temp file, then run `npx openapi-typescript <file> -o src/api/schema.d.ts`. Render the note as a muted line under the path in the file row. A rule with no twin shows `(rule <label>)` only.
- [ ] **Step 4: Run** `uv run pytest tests/test_inbox_api.py -q` and `cd frontend && npx tsc -b && npx vitest run`. Expected: PASS.
- [ ] **Step 5: Commit** with message `feat: inbox shows the rule and twin behind a file's support`.

### Task 4: Geometry detector

**Files:**
- Create: `src/haversack/support/__init__.py`, `src/haversack/support/geometry.py`
- Modify: `pyproject.toml` + `uv.lock` (`uv add numpy`)
- Test: `tests/test_geometry.py`

**Interfaces:**
- Produces:
  - `read_stl(fh: BinaryIO, max_triangles: int = 2_000_000, seed: int = 0) -> tuple[np.ndarray, int]` returns (an (n,3,3) float32 array, the true triangle count).
    - Binary STL: if the count exceeds `max_triangles`, sample uniformly by seeking to sorted random record indices (records are 50 bytes), reading in chunks.
    - ASCII STL: stream lines, using reservoir sampling past the cap.
    - Binary with a header count that disagrees with the size: use `(size-84)//50` records.
    - Raises `ValueError` only for unparseable input.
  - `@dataclass(frozen=True) class Signals`, all floats, computed in the mesh's own frame with Z up:
    - `raft_area_ratio`: projected area of near-horizontal triangles (|n_z| ≥ 0.95) whose centroids lie in the bottom 2% of height, ÷ the XY bounding-box area;
    - `low_tri_share`: share of triangles with centroid in the bottom 20% of height;
    - `strut_count`: median number of separate cross-section blobs in horizontal slices at 5%, 10% and 15% of height, found by connected components on a 128×128 occupancy grid of the bounding box (pure Python/numpy union-find; no scipy);
    - `strut_fill`: median occupied fraction of those slices;
    - `height_mm`.
  - `compute_signals(tris: np.ndarray) -> Signals | None` returns None for empty or zero-height meshes.
  - `@dataclass(frozen=True) class Thresholds: min_raft_area: float; min_struts: float; max_strut_fill: float; min_low_share: float` with defaults the builder picks from the synthetic tests.
  - `decide(s: Signals | None, t: Thresholds) -> str`:
    - "presupported" when there's a raft **and** many thin struts (`raft_area_ratio ≥ min_raft_area and strut_count ≥ min_struts and strut_fill ≤ max_strut_fill and low_tri_share ≥ min_low_share`);
    - "unsupported" when there's no raft and few struts (`raft_area_ratio < min_raft_area/4 and strut_count ≤ 2`);
    - otherwise, or when `s` is None, "unsure".
  - `classify_stl(fh: BinaryIO, t: Thresholds = Thresholds(), max_triangles: int = 2_000_000) -> tuple[str, Signals | None, int]`.
  - Also `GEOMETRY_EXTS = ("stl",)`.

Synthetic test meshes are built in the test as numpy triangle arrays, written as binary STL bytes via a helper in the test file:
- **supported:** a box body raised 10 units above a 1-unit-thick raft plate wider than the body, joined by 30 thin vertical prisms;
- **bare:** the body alone;
- **flat-bottomed:** a body resting on its own flat base, with no raft and no struts.

- [ ] **Step 1: Write the failing tests.**
  - `test_supported_mesh_is_presupported`: `classify_stl(...)[0] == "presupported"`.
  - `test_bare_mesh_is_unsupported`.
  - `test_flat_bottomed_body_is_not_presupported`: the result is in {"unsupported", "unsure"}.
  - `test_large_mesh_is_sampled`: a 50,000-triangle mesh with `max_triangles=5_000` gives an array of 5,000 rows, and the returned true count is 50,000.
  - `test_ascii_stl_parses`: an ASCII copy of the bare mesh gives the same label.
  - `test_bad_inputs_never_raise_from_classify`: zero triangles, a count/size mismatch and a flat (zero-height) mesh each return a label, and zero-height gives "unsure". `read_stl` on garbage bytes raises `ValueError`, and `classify_stl` turns that into "unsure".
- [ ] **Step 2: Run** `uv run pytest tests/test_geometry.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `geometry.py`. Run `uv add numpy`.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: PASS (`test_readonly` included: geometry never opens files itself).
- [ ] **Step 5: Commit** with message `feat: geometry support detector for STL meshes`.

### Task 5: Measurement command

**Files:**
- Create: `src/haversack/support/measure.py`, `src/haversack/support/report.py`
- Modify:
  - `src/haversack/cli.py`: `support_app = typer.Typer(help="Support detection commands.", no_args_is_help=True)`, added as `support`, with command `measure`;
  - `src/haversack/config.py`: `geometry_support_detection: bool = False`, parsed from the top-level key `geometry_support_detection`;
  - `tests/test_readonly.py`: add `"support/report.py",  # measurement reports under data_dir/support-measure` to `WRITER_ALLOWLIST`.
- Test: `tests/test_support_measure.py`

**Interfaces:**
- Consumes:
  - Task 1's `twin_key`, `TwinFile`, `infer_twin_support`;
  - Task 4's `classify_stl`, `compute_signals`, `read_stl`, `decide`, `Thresholds`, `Signals`;
  - `haversack.sources.locate.file_paths(session, config, f)` and `open_ro`;
  - `Analyzer`, `active_rules`, `scope_root_part`.
- Produces:
  - `@dataclass class Labelled: location_id: int; file_id: int; model_key: str; key: TwinKey; label: str | None; ext: str; size: int`.
  - `ground_truth(session, config) -> list[Labelled]`: every live mesh Location in roots whose kind is not `import`, leftover excluded, archive members included. `model_key` is `analyze(loc).scope_key(root_name)`. `label` comes from the path tokens.
  - `@dataclass class TwinReport`:
    - `labelled: int`, `unlabelled: int`;
    - `per_rule: dict[str, dict]`, keyed by op, each holding `predicted`, `correct`, `precision`;
    - `coverage: float` (predicted ÷ labelled);
    - `would_label: int` (unlabelled files the live rule would label).
  - `measure_twins(items: list[Labelled]) -> TwinReport`: for each labelled file, re-run `infer_twin_support` on its `model_key` group with that file's label hidden, and compare.
  - `sample_geometry(items, n: int, seed: int, max_bytes: int) -> list[Labelled]`: STL only, size ≤ `max_bytes` (default 300 MB). Stratified half presupported, half unsupported (fewer if a class runs short; the report says so).
  - `@dataclass class GeometryReport`:
    - `sampled: int`, `skipped: dict[str, int]` (reasons: `missing`, `too_large`, `unreadable`, `not_cached`);
    - `thresholds: Thresholds`;
    - `test: dict` holding `precision_pre`, `precision_pre_weighted`, `recall_pre`, `precision_unsup`, `coverage`, and a `confusion` matrix keyed by (truth, predicted);
    - `seconds_median: float`, `seconds_p95: float`, `peak_rss_mb: float`;
    - `ships: bool`.
  - `measure_geometry(session, config, samples, seed: int, prevalence_pre: float) -> GeometryReport`:
    - Compute signals once per sample.
    - Split train and test by a seeded shuffle, 50/50.
    - Grid-search `Thresholds` on train to maximise train coverage subject to train presupported precision ≥ 0.90.
    - Score on test.
    - Weighted precision reweights the sample's class shares to `prevalence_pre` (the labelled library's presupported share, from `ground_truth`).
    - `ships = precision_pre ≥ 0.90 and precision_pre_weighted ≥ 0.90`.
    - Peak RSS comes from `psutil`.
  - `write_reports(config, twin: TwinReport, geo: GeometryReport | None, samples: list) -> Path`, in `report.py`. It writes `report.json` and `samples.csv` under `data_dir/support-measure/<UTC timestamp>/` and returns the folder.
  - CLI `haversack support measure [--sample N=2000] [--seed S=1] [--max-mb 300] [--no-geometry] [--config PATH]`. It prints the twin table, the geometry table and the ship verdict, then `Report: <folder>`.

- [ ] **Step 1: Write the failing tests** (`Env` with generic paths and synthetic STLs from Task 4's helper; copy the helper or import it from `tests/test_geometry.py`)
  - `test_ground_truth_labels_from_paths`: supported, unsupported and unmarked files get labels presupported, unsupported and None. A leftover-area file is excluded. An import-root file is excluded.
  - `test_measure_twins_counts_correct_and_wrong`, with the files:
    - `A/Supported/A_Body_Supported.stl` and `A/Unsupported/A_Body_Unsupported.stl`, a correct pair;
    - `B/B_Body_Supported.stl` and `B/Pre/B_Body_Presupported.stl`, both presupported, so each hidden label is predicted wrongly as unsupported;
    - `C/C_Body_Supported.stl` and `C/C_Body.stl`, where the second is unlabelled.

    Expected:
    - `per_rule["support_twin"] == {"predicted": 3, "correct": 1, ...}`;
    - `per_rule["support_twin_mirror"] == {"predicted": 1, "correct": 1, ...}`;
    - `would_label == 1`.
  - `test_sample_is_stratified_and_skips_large`: with 6 presupported, 6 unsupported and one over `max_bytes`, `sample_geometry(n=8)` gives 4 + 4, and the large file is never chosen.
  - `test_measure_geometry_scores_and_skips_unreadable`: synthetic supported and bare meshes, plus one sample whose source file was deleted after indexing. `skipped["missing"] == 1`, the run completes, and `test["precision_pre"]` is a float. `ships` is a bool.
  - `test_cli_measure_writes_report`: `CliRunner` exits 0, the output contains `Report:`, and `report.json` exists under `data_dir/support-measure/` with keys `twins` and `geometry`.
  - `test_config_geometry_flag_defaults_false_and_parses`.
- [ ] **Step 2: Run** `uv run pytest tests/test_support_measure.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `measure.py`, `report.py`, the CLI command and the config flag, and update the allowlist line.
- [ ] **Step 4: Run** `uv run pytest -q`. Expected: the whole suite passes.
- [ ] **Step 5: Commit** with message `feat: haversack support measure`.

### After Task 5 (controller, not a subagent)

PR → CI → merge → deploy to the NAS. Then run `docker exec haversack-web-1 haversack support measure --config /data/haversack.toml` (in the background; it may take a while). Write `docs/milestones/m3d-support-detectors.md` with:
- the twin numbers;
- the geometry numbers;
- time and memory;
- the ship verdict;
- generic examples.

PR, merge, tag `m3d`.
