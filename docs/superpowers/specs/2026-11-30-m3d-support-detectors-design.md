# M3d: support detectors — design

Date: 2026-11-30. Parent spec: `docs/superpowers/specs/2026-11-27-haversack-design.md` (section 8.3 step 3, milestone 3).

## Intent

The owner's main question of the library is "is there a presupported version, at this scale?" Support state comes only from words in paths today, and 56% of the 45,279 mesh and project files in the NAS + S: scan carry no support marker. M3d adds the spec's two inference steps for unmarked files, measures both against files whose support is known from their names, and records whether geometry detection should ship enabled.

The M3c review showed the Downloads inbox is mostly FDM, where support does not apply. The payoff is the resin library, which reaches the inbox in M5. M3d is therefore mainly **build and measure**. Twin matching goes live in grouping now. Geometry detection is built and measured on a sample, and its live use is deferred.

## Goals

1. **Twin matching** (spec: "sibling pairing rule") runs in grouping for unmarked files. Its result is explained with its own rule id, like every other suggestion.
2. **A geometry detector** classifies one STL mesh as presupported, unsupported or unsure, within the NAS memory limit.
3. **A measurement command** runs on the NAS against library files whose support is known from names. It reports precision, recall and coverage for both methods, plus time and memory for geometry.
4. **A milestone doc** with the real numbers, examples and the ship/no-ship call for geometry (target precision ≥ 90%).

## Non-goals

- No full geometry pass over the library. The owner chose to sample now and later run geometry on the same pass as M6's thumbnail rendering, which loads every mesh anyway.
- No geometry suggestions in the inbox yet. That wiring comes with M6, and only if the measurement passes.
- No guessing scale from geometry (spec rule).
- No support detection for FDM-only models (spec rule). A model whose print type is `fdm` (pinned, or the pending suggestion) is skipped by both methods.
- Existing inbox models are not re-sorted. Grouping only places new files, so the owner's edits and accepted models stay as they are.

## Anti-goals

- **A confident wrong label is worse than `unknown`.** A file wrongly marked presupported can waste a print. So twin matching only fires on an exact twin, and geometry answers "unsure" whenever its signals are weak. Coverage is traded for precision.
- **Never override a name.** A file whose own path states support keeps that state. Twin matching beats geometry. Geometry never overrides either.
- **Never write to sources.** Meshes are read with `open_ro`, and the existing write-guard test must keep passing unchanged.

## Constraints

- NAS: ARM CPU, worker memory limit 1,536 MiB, web 512 MiB. Meshes can be hundreds of MB. Geometry must cap memory per mesh: stream or subsample triangles and never hold a whole huge mesh at full precision.
- Image size matters (ARM image 96 MB compressed). One new runtime dependency is acceptable: `numpy`. No heavy mesh libraries (trimesh, open3d).
- Every suggestion carries a rule id (existing invariant). New builtin rules: `support-twin` and `support-twin-mirror` (and later `support-geometry`).
- Personal paths and file names never go in committed files, including the milestone doc. Examples use generic labels.

## Approaches considered

1. **Build both, measure geometry on a ~2,000-mesh sample (chosen).** This answers the 90% question cheaply. If geometry passes, it later rides along with M6's mesh pass.
2. **Twin matching only, geometry entirely in M6.** Faster now, but nothing is known about geometry until M6.
3. **A full geometry run over the library now.** Hours of NAS time spent before accuracy is known.

## Design

### Twin matching (live in grouping)

- **Twin key:** a file's normalized stem after removing support tokens, format and version tokens, and tool prefixes (`STL_`, `LYS_`), the same normalization grouping already uses for model stems.
- **Twins:** two mesh files in the **same model** with the same twin key, part, scale and edition. Scale and edition must match so a 32mm file is never labelled from a 75mm one (my call, from the anti-goal). Twins in different folders count (`Supported/X_Body_Supported.stl` and `Unsupported/X_Body.stl`).
- **Rules:**
  - An unmarked file whose twin is marked presupported becomes unsupported (high confidence, rule `support-twin`).
  - An unmarked file whose twin is marked unsupported becomes presupported (medium confidence, rule `support-twin-mirror`).
  - If twins disagree (one presupported and one unsupported twin) or there are several unmarked twins, nothing changes.
- **Where it applies:** when grouping places new files, in every path:
  - **New or candidate model:** the file goes into the variant for the inferred support.
  - **Accepted model:** new files already become one `add_files` suggestion grouped by variant. The inferred support decides each file's variant there, each file entry carries its `support_rule_id`, and `accept_add_files` writes it.
  - Twins are looked for among the new files **and** the files already in the model. Only new files ever change.
- **Explanation:** new nullable column `variant_file.support_rule_id` (an Alembic migration). It references `rule.id`: the name-token support rule `analyze.py` already reports, or a twin rule. New rows always fill it when a rule decided support. Existing rows stay NULL, meaning "not recorded", with no backfill. The two twin rules are seeded in `builtin_rules.toml` like every other builtin. The detail panel shows it, for example "unsupported (twin of `<twin file name>`, rule support-twin)".
- **FDM skip:** grouping attaches files before it writes suggestions, so the skip can't wait for the print-type suggestion. A shared helper computes the model's print type from the files being placed plus the files already in the model, using the same rules as the suggestion. A pinned print type wins. If the result is `fdm`, twin matching is skipped. (My call.)

### Geometry detector (built and measured, not live)

- **Input:** an STL file (binary or ASCII). Other formats return "unsure".
- **Reading:** stream triangles. If a mesh has more than a set cap (builder's call, e.g. 2M triangles), sample uniformly to the cap. Memory per mesh stays bounded well under the worker limit.
- **Signals (from the spec):**
  - a large, thin, flat-bottomed raft at minimum Z;
  - many small, thin, near-vertical struts below the main body;
  - a high share of the triangle count in that lower region.
- **Output:** presupported, unsupported or unsure, plus the signal values for the report.
- **Orientation caveat:** presupported files are usually exported in print orientation, so a raft sits at minimum Z. Unsupported files can be in any orientation. Detection only looks at minimum Z. The report should show how often unsupported files trip it.

### Measurement command

`haversack support measure [--sample N] [--seed S]` runs in the container on the NAS, reading only.

- **Ground truth:** library and consolidated mesh files whose own path states support (existing token rules). Leftover areas are excluded.
  - Twin measurement includes archive members, since it only reads paths.
  - The geometry sample includes an archive member only if it is already in the unpack cache, where it reads as a plain file. Anything else is excluded, and the report counts it.
- **Twin matching:**
  - For every labelled file that has a labelled twin, hide the file's label and predict it from the twin's.
  - Report precision and coverage per rule. Coverage is how many labelled files had a usable twin.
  - Also report how many **unlabelled** files would get a twin label, which is the real-world payoff.
  - Grouping into models for this uses the same analyzer and model-boundary key as grouping, without writing Model rows.
- **Geometry:**
  - Draw a stratified sample of `N` STL files (default 2,000), half presupported and half unsupported by label. Skip files over a size cap and report how many were skipped.
  - Split the sample in two. Tune thresholds on one half and report precision, recall and coverage on the other, so the numbers aren't fit to the data.
  - Also report time per mesh (median and p95), peak memory, and the confusion matrix.
  - **The ship bar (my call, from the anti-goal):**
    - It is the precision of geometry's **presupported** calls on the test half, because that's the label that can waste a print.
    - The balanced sample flatters precision, so the number is also reweighted to the library's real mix of labelled files (about 9 supported to 1 unsupported, from the scan).
    - Geometry ships only if both the raw and the reweighted presupported precision are ≥ 90%.
    - "Unsure" counts against coverage, not precision.
    - Unsupported-call precision is reported too, but doesn't gate.
- **Output:** a printed summary and a CSV/JSON report under `data_dir/support-measure/`. Reports are git-ignored data and may hold real paths.
- **Load:** runs at worker pace and stays within memory limits. It can be run while the app is up.

### Settings

- `geometry_support_detection` in config (default `false`).
- M3d only reads it in the measurement command (always on there). Wiring it to the worker comes with M6.

## Done when

- Twin matching is live, with tests covering:
  - supported/unsupported twins;
  - the mirror case;
  - disagreement;
  - FDM skip;
  - no re-sorting of existing files;
  - the explanation shown.
- The geometry detector has unit tests on small synthetic meshes: a raft with struts, a bare model, a flat-bottomed model without supports (should be unsure or unsupported), and an oversized mesh that gets sampled.
- `haversack support measure` has been run on the NAS. Its numbers and generic examples are in `docs/milestones/m3d-support-detectors.md`, with the call on geometry against the ship bar above: ship enabled in M6, or keep it off and note what failed.
- Deployed. Tagged `m3d`. Claude runs the deploy and the NAS measurement, as in M3c (the owner pre-authorized deploys unless high risk).

## Left to the builder

- Exact geometry thresholds, triangle cap, size cap and sampling method.
- Measurement report format.
- How the detail panel words the support explanation.
- Whether twin key normalization needs any extra tokens beyond grouping's (decide from real data, and keep it shared with grouping).
