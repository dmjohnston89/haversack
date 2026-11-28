# Milestone 2 verification: scanner, index and duplicate report

Run date: 2026-11-28. Machine: Windows 11 PC. The NAS share (`X:`) was read over SMB; the FDM folder (`S:`), Downloads and OneDrive are local disks.

All numbers below come from the real library, not test data.

## Roots scanned

| Root | Path | Priority | Files indexed | Scan time | Errors |
|---|---|---|---|---|---|
| nas | `X:/` | 50 | 65,130 | 167 s | 0 |
| fdm | `S:/3D Printing` (D&D override → 100) | 60 | 9,331 | 4.1 s | 0 |
| downloads | Downloads (mesh/slicer/archive allowlist, `Telegram Desktop/**` excluded) | 30 | 319 | 0.7 s | 0 |
| onedrive | OneDrive `3D Prints` | 30 | 174 | 0.3 s | 0 |
| **Total** | | | **74,954** | **172 s** | **0** |

The first scan is all "new"; nothing was marked missing.

## Hashing

`haversack hash` (candidates mode), one run, no interruptions:

| Measure | Value |
|---|---|
| Wall time | 8,093 s (2 h 15 min) |
| Quick fingerprints computed | 74,948 |
| Full hashes computed (duplicate candidates) | 13,855 |
| Unique content records created | 6,176 |
| Bytes read | 218.1 GB (≈ 27 MB/s average, dominated by SMB reads from the NAS) |
| Errors | 0 |

The 6 files without a fingerprint are all 0 bytes long (3 on nas, 3 on fdm). Empty files are never fingerprinted, by design.

This run used the code as it stood before the final-review fixes (commits `9f41df6..ea2bc40`). Those fixes changed transaction batching and report filtering, not how hashes are computed, so the hashes stay valid. The report numbers below come from the fixed code.

## Duplicate summary

Duplicate groups count only files of 4,096 bytes or more (`min_dup_size`). Below that floor there are another 204 groups of tiny files, worth 0.4 MB in total, which the report leaves out on purpose.

| Measure | Value |
|---|---|
| Duplicate groups | 5,962 |
| Files in those groups | 13,171 |
| Extra copies (beyond one per group) | 7,209 |
| Wasted space | 54.49 GB (50.7 GiB, which the UI shows as "50.7 GB") |
| Extra copies in leftover areas (`_cleanup`, `[extracted]` etc.) | 824 (11.4 %) |
| Unhashed candidates remaining | 0 |

By root combination:

| Roots in group | Groups | Wasted |
|---|---|---|
| nas only | 2,900 | 36.96 GB |
| fdm + nas | 2,435 | 13.09 GB |
| fdm only | 583 | 3.97 GB |
| downloads only | 40 | 0.40 GB |
| downloads + nas | 1 | 0.03 GB |
| fdm + onedrive | 1 | 0.03 GB |
| nas + onedrive | 1 | 0.01 GB |
| downloads + onedrive | 1 | 0.01 GB |

**Cross-check:** I recounted groups, files, extra copies and wasted bytes straight from the SQLite file with a separate script that doesn't use Haversack's report code. With the same 4 KB floor, every number matched exactly. The UI tiles show the same values as the API.

## Comparison with the November scan

`haversack reference compare --samples 5`, run against the November `inventory.csv` and `dups.json`.

### Files per root

| Root | Reference (comparable) | Filtered out by today's rules | Indexed | Matched | Only in reference | Only indexed |
|---|---|---|---|---|---|---|
| nas | 65,130 | 14,096 | 65,130 | 65,130 | 0 | 0 |
| fdm | 9,331 | 4,812 | 9,331 | 9,331 | 0 | 0 |
| onedrive | 174 | 30 | 174 | 174 | 0 | 0 |
| downloads | 323 | 1,273 | 319 | 319 | 4 | 0 |

Every file the November scan saw that today's rules (junk patterns, extension allowlist, excludes) still cover was found again, with the same path and size. The 4 Downloads files missing today are archives deleted since November; I confirmed they no longer exist.

### November's duplicate groups

| Reference groups | Confirmed | Split | Unhashed | Unmatched |
|---|---|---|---|---|
| 3,739 | 3,678 | 5 | 50 | 6 |

- **Confirmed (3,678):** Haversack found the same duplicate, byte for byte.
- **Split (5):** the November scan was wrong. These are same-size pairs, such as Solid vs Hollow supports and Pro vs User-Friendly supports, that even share their first and last MiB but differ in the middle. Haversack's full hash separates them. I checked one pair independently with SHA-256: the hashes differ.
- **Unhashed (50):** also false positives in the November scan. They are same-size pairs (Pro-Supported vs User-Friendly-Supported, Supported vs Beefed) whose quick fingerprints already differ, so they never needed a full hash. These pairs are exactly what the variant engine should pick up later.
- **Unmatched (6):** every one is a `__MACOSX/._*` AppleDouble file, which Haversack skips as junk.

**New groups not in November's list:** 1,539 groups, worth 2.99 GB. 949 of them (19.3 MB) are files under 50 KB, mostly images and textures. The rest are pairs the earlier scan's sampling missed.

## Spot checks

Five groups were checked by computing SHA-256 with Windows `Get-FileHash`, which is independent of Haversack's BLAKE2b code. Every group had a single distinct hash across all its copies.

| # | Kind of pair | Example (folder level) | Copies | Result |
|---|---|---|---|---|
| 1 | `_cleanup` vs original | Crippled God Foundry *Pool of Darkness* stairs vs `_cleanup/rescued_from_extraction_dupes` | 2 | identical |
| 2 | NAS ↔ S: | Modi Boxi Medium arm, `X:` web download vs `S:` D&D folder | 2 | identical |
| 3 | NAS ↔ OneDrive | Dune Ornithopter, NAS plus two OneDrive copies (one with `+` in the name) | 3 | identical |
| 4 | Same name, different folders | Lost Dungeons *Dungeon Door* in Corner Left / Corner Right / Offset Left | 3 | identical |
| 5 | Archive left beside its extraction | Ceithlenn body (190 MB, the top group) in `…Presupported` vs `…Presupported [extracted]` | 2 | identical |

Nothing was opened for writing.

## Sources untouched

For `S:\3D Printing\D&D\Monsters\Behir` I recorded the recursive file count, the total bytes and the newest `LastWriteTime` before the scan. I measured again after hashing and after the spot checks:

| | Before scan | After hash and spot checks |
|---|---|---|
| Files | 23 | 23 |
| Total bytes | 598,205,130 | 598,205,130 |
| Newest write (UTC) | 2026-05-01T04:22:46 | 2026-05-01T04:22:46 |

## Known gaps

- Scan and hash were run from the CLI on the PC. The worker queue and the NAS deployment (Docker) come in M3.
- Hashing over SMB averages about 27 MB/s. A full `--all` hash of the library would take many hours on the PC; on the NAS itself it should be much faster.
- Same-size support variants (Pro vs User-Friendly, Supported vs Beefed) are correctly not duplicates. Grouping them as variants is M3 work.
- Files under 4 KB are hashed but left out of duplicate reports.
