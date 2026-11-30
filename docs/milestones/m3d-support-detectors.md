# Milestone 3d: support detectors

Date: 2026-11-30. Design: `docs/superpowers/specs/2026-11-30-m3d-support-detectors-design.md`. Plan: `docs/superpowers/plans/2026-11-30-m3d-support-detectors.md`. Delivered in PR #13 (build) and PR #14 (measurement coverage fix after the first NAS run).

Haversack can now work out support state for files whose names don't say:
- **Twin matching** is live in grouping. An unmarked mesh beside a labelled twin in the same model takes the opposite label, and the reason is recorded and shown in the inbox.
- **A geometry detector** reads an STL mesh and looks for a raft and support struts at the bottom. It is built and measured, and not yet used live.
- **`haversack support measure`** measures both methods against library files whose support is known from their names.

## Build

- **Tests:** 712 backend (10 skipped: Windows-only tests on Linux CI) and 51 frontend. CI is green on both PRs.
- **New dependency:** numpy. No other mesh libraries.
- **Schema:** migration 0005 adds `variant_file.support_rule_id` and `support_twin_id`. Existing rows stay empty, with no backfill.
- **Process:** built task by task, with a review per task and a final whole-branch review. The final review found three issues, and all were fixed before merge:
  - **Arrival order:** a twin-labelled file could stop a later unmarked twin from being treated as ambiguous, so the outcome depended on which file arrived first.
  - **Ship bar:** the bar had no minimum number of calls.
  - **Report status:** the sample report showed a failed signal computation as "ok".

## Twin matching

**The rules:**
- An unmarked mesh whose twin is marked presupported becomes **unsupported** (rule `support-twin`).
- An unmarked mesh whose twin is marked unsupported becomes **presupported** (rule `support-twin-mirror`).
- **Twin:** the same file stem after removing support, version and tool-prefix words, and the same part, scale and edition, in the same model.
- **Left unknown:** twins that disagree, two or more unmarked twins, the same file twice, and FDM models.
- **Never re-sorted:** existing files. Twin-derived labels never feed another twin.

**Measurement** (NAS, all 40,483 live mesh files outside leftover areas):
- 12,252 files are labelled by name and 28,231 are not.
- **Leave-one-out on labelled files:** each labelled file's label is hidden and predicted from its twins.

| Rule | Predicted | Correct | Precision |
|---|---|---|---|
| support-twin | 1,239 | 417 | 33.7% |
| support-twin-mirror | 427 | 417 | 97.7% |

**Reading these numbers correctly:**
- **The low support-twin figure is a measurement artefact.** Of the 1,666 leave-one-out predictions:
  - 834 are true supported/unsupported pairs, and all were predicted correctly;
  - 832 are **same-label copies**: two copies of one part that both carry the same name label, such as a loose file and its copy inside an archive, or two spellings of one file name. Hiding one copy's label and predicting the opposite from the other can only be wrong.
- **Same-label copies never reach the live rule while both stay labelled.** The live rule only touches files with no label of their own.
- **Live behaviour, checked by hand:**
  - The live rules would label **1,699** currently unlabelled files: 1,685 by support-twin and 14 by mirror.
  - In a random sample, every support-twin case was a plain original sitting beside its `_Supported` or `pre-supported` twin, for example `<Model>/Bases/Round_32mm.stl` beside `<Model>/PreSupported Models/Bases/Round_32mm.stl`.
- **Independent cross-check with geometry:** the geometry detector was run on 300 random STL files that support-twin would label unsupported.
  - It agreed on 217, disagreed on 1 and was unsure on 82.
  - For the 14 mirror cases it agreed on 7 and was unsure on 7.
  - So the live twin rules are about **99.5% consistent** with geometry where geometry answers.

**Coverage:** 13.6% of labelled files have a usable twin. The payoff for unlabelled files is the 1,699 above (6% of them). It only matters when the library comes through the inbox (M5).

## Geometry detector

**Method:**
- **Reading:** STL files are read with at most 2,000,000 triangles. Larger meshes are sampled evenly.
- **Signals:**
  - the area of flat triangles in the bottom 2% of the height;
  - the share of triangles in the bottom 20%;
  - the number and fill of separate cross-sections in horizontal slices at 5%, 10% and 15% of the height.
- **Answers:** presupported, unsupported or unsure.

**Sampling and tuning:**
- **Sample:** 2,000 STL files labelled by name, 1,000 presupported and 1,000 unsupported. 15 files over 300 MB were skipped.
- **Split by model:** all parts of one model go into the same half.
- **Tuning:** thresholds were tuned on one half (1,003 meshes) and scored on the other (997).
- **Tuning bar:** both presupported and unsupported calls had to be ≥ 90% precise on the training half.

**Results on the test half:**

| Measure | Value |
|---|---|
| **Presupported precision** | **95.4%** (347 calls) |
| Lower 95% bound (Wilson) | 92.6% |
| Presupported precision reweighted to the library mix (85% presupported among labelled STL) | 99.1% |
| Presupported recall | 64.3% |
| Unsupported precision | 91.9% |
| Coverage (not "unsure") | 73.0% |

| Truth \ predicted | presupported | unsupported | unsure |
|---|---|---|---|
| presupported | 331 | 31 | 153 |
| unsupported | 16 | 350 | 116 |

**Chosen thresholds:** `min_raft_area=0.5`, `min_struts=2`, `max_strut_fill=0.7`, `min_low_share=0.05`.

**Cost:** median 0.28 s per mesh, p95 1.19 s, on the NAS's ARM CPU. Peak memory was 425 MB in the worker container (limit 1,536 MiB).

### Ship call: **geometry ships**, enabled in M6

The bar was presupported precision ≥ 90%, raw and reweighted, over at least 50 calls. Both pass with margin: 95.4% raw and 99.1% reweighted over 347 calls, and even the lower 95% bound (92.6%) clears 90%.

**M6 wiring:**
- It runs on the same pass as thumbnail rendering, only for meshes still `unknown` after names and twins.
- It produces suggestions with rule `support-geometry` and never overrides a name or twin result.
- It uses the thresholds above, stored with the rules.

**What geometry gets wrong:**
- 31 presupported meshes were called unsupported (6% of presupported). These are probably presupported models without a raft, or exported away from the build plate.
- 16 unsupported meshes were called presupported (3%). These are probably models with flat bases and thin legs or spikes at the bottom.
- Flat-based unsupported miniatures often come out "unsure". That costs coverage, not precision.

## First run, and the fix it led to

The first NAS run measured only hashed files: 922 labelled and 8,091 unlabelled. That came to about 22% of the library, because most library files are fingerprinted, not fully hashed. The geometry sample reached only 519 of 2,000.

PR #14 made the measurement include unhashed files, read by their location, and split twin predictions into true pairs and same-label copies. The numbers above come from the second run.

## Sources untouched

Every mesh was opened read-only through `open_ro`; the write-guard test passes unchanged except for the one allowed reports module. Reports are written only under the app's data folder: `/data/support-measure/<timestamp>/` (report.json, samples.csv).

## Known limitations

- **Twin rules can't be switched off.** A disabled twin rule still fires, as every other suggestion source does, until the Rules screen exists.
- **Same-label copies:** if one copy of a presupported part loses its marker, support-twin will label it unsupported. The hand check and the geometry cross-check found this to be rare in the library.
- **Extreme coordinates:** a few meshes have coordinates large enough to overflow float32 in the normal calculation. The run printed numpy overflow warnings, and those meshes come out "unsure". M6 should compute normals in float64.
- **Unhashed copies** of one file count as different files in the twin measurement. That only makes the measurement more conservative.
- **Ignoring** still can't be reversed except by Undo last, and learned rules can't be listed. Both are carried from M3c.
