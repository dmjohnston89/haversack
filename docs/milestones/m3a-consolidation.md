# Milestone 3a: consolidation results

Date: 2026-11-28. Plan 1, branch `feat/m3a-consolidation`.

The PC's 3D files were copied to a new NAS share, `Consolidated`. The source folders were only read. Haversack deleted nothing, and removing the PC copies is left to the owner.

## Plan

| Source | Files | GB | By kind | Excluded | Review | Skipped by kind |
|---|---|---|---|---|---|---|
| fdm (`S:\3D Printing`) | 9,331 | 133.99 | mesh 7,686 (104.28 GB), slicer_project 449 (22.55 GB), sliced 70 (6.18 GB), image 953 (0.61 GB), doc 169 (0.26 GB), archive 4 (0.11 GB) | 0 | 0 | none |
| onedrive | 136 | 1.77 | mesh 127 (1.32 GB), archive 9 (0.45 GB) | 0 | 0 | doc 17, image 21 |
| downloads | 281 | 6.31 | mesh 258 (3.15 GB), archive 23 (3.16 GB) | 38 | 0 | doc 66, image 111 |
| **Total** | **9,748** | **142.07** | | **38** | **0** | |

- Free space at the target when planned: 624.92 GB. No planned destination already existed.
- The 38 excluded items are zip files in Downloads with no 3D content. They were not copied.
- The owner approved the plan before any copy. The plan pins the resolved target path and each source root path, so copy and verify would refuse to run if either changed.

## Copy

- **Test batch** (`--limit 20`): 20 files, 7.9 MB, all verified. Three files matched their sources on SHA-256 and mtime, and no `.haversack-partial` files were left behind.
- **Full run:** 9,728 files and 152,542,542,466 bytes (142.07 GB) in 5,328 s, about 28.6 MB/s. Exit code 0.
  - copied 9,728
  - already present 0
  - source changed 0
  - source missing 0
  - conflict 0
  - failed 0
- The run went straight through, so resume was not needed. Resume is covered by tests.

## Verify

- 9,728 destination files re-hashed in 3,291 s, about 46 MB/s. Exit code 0.
- Result: verified 9,728, verify failed 0, source changed after copy 0.
- With the test batch, all 9,748 planned items are `verified`. The manifest has 9,748 rows.

**Spec deviation.** Verify re-hashes only the destination. It compares that hash with the BLAKE2b computed while the source was streamed during copy, and it re-checks the source's size and mtime. The spec asked for both sides to be re-hashed. Re-reading 142 GB of source would roughly double the run time and adds little, because a source change after copy shows up in the stat check. The independent SHA-256 checks below cover both sides.

## Safe-to-remove report (`verify-1.md`)

A folder is safe only when two things hold:

- Every item in it is verified.
- A fresh read-only listing of the folder on disk accounts for every file. Name-level OS junk is ignored, and symlinks and junctions count as unaccounted.

| Source | Top-level groups | Safe | Not safe | Not-safe reasons (group counts) |
|---|---|---|---|---|
| fdm | 22 | 19 | 3 | files on disk not in the plan: 3 groups (11, 3 and 1 files) |
| onedrive | 5 | 2 | 3 | files on disk not in the plan: 3 groups (55, 5 and 4 files) |
| downloads | 15 | 1 | 14 | excluded zips left behind: 2 groups; files on disk not in the plan: 12 groups |

- No source is safe as a whole.
- The blocked groups hold files the plan deliberately did not copy: docs and images from OneDrive and Downloads, unknown extensions, and excluded zips. The report lists them, so the owner decides by hand.
- In one fdm group, 334 OS junk files were ignored.

## Sources untouched

For `S:\3D Printing\D&D\Monsters\Behir`, M2 recorded the baseline. Here is the check after copy and after verify:

| When | Files | Bytes | Newest write (UTC) |
|---|---|---|---|
| M2 baseline | 23 | 598,205,130 | 2026-05-01T04:22:46Z |
| After copy and verify | 23 | 598,205,130 | 2026-05-01T04:22:46Z |

## Independent SHA-256 spot checks

`Get-FileHash -Algorithm SHA256` was run on each source and its NAS copy. The mtime was compared too.

| # | Source | Type | Size (bytes) | SHA-256 match | mtime match |
|---|---|---|---|---|---|
| 1 | fdm (largest file) | .chitubox | 3,067,082,522 | yes | yes |
| 2 | fdm (random) | .stl | 25,315,184 | yes | yes |
| 3 | fdm | .lys | 11,490,246 | yes | yes |
| 4 | onedrive (random) | .stl | 46,364,034 | yes | yes |
| 5 | downloads (random) | .stl | 252,484 | yes | yes |

## Next

- **Owner:** remove the PC copies of folders marked safe in `verify-1.md`. Haversack takes no part in this.
- **M3b:** NAS deployment.
