# Milestone 3c: import inbox results

Date: 2026-11-29 to 2026-11-30. Delivered in PR #2 (main build) and PR #3 (tuning after the first real run), then PRs #4–#11 (fixes and additions the owner's review asked for, listed below). Plan: `docs/superpowers/plans/2026-11-29-m3c-import-inbox.md`.

Haversack now does five things:
- unpacks archives into its own cache;
- groups the Downloads set and the Import drop folder into candidate models with variants;
- explains every suggestion;
- gives the owner a review inbox with accept, edit, merge, split, ignore, dismiss, undo and simple rule learning;
- measures how often suggestions are accepted as-is.

## Build and image

- **Tests:** 620 backend (10 skipped: Windows-only tests on Linux CI) and 37 frontend at PR #3; 652 backend and 50 frontend after PR #11.
- **CI on the PRs:** green after three fixes found by the first Linux runs:
  - Ubuntu's 7-Zip package ships `7z`, not `7zz`, so CI now finds whichever binary is present;
  - two tests and the unpack order assumed name-sorted folder walks, which ext4 doesn't give;
  - the unpack order is now path-based on every platform.
- **Image:**
  - The ARM build is 96.0 MB compressed (M3b: 92.5 MB).
  - Debian's own `7zz` has no RAR codec. The build therefore installs the non-free `7zip-rar` and uses `7z`, linked to `/usr/local/bin/haversack-7z`.
  - The build fails unless the Rar5 codec is listed through that link.
- **Smoke test:** 18 checks per architecture, all passing, including:
  - Rar5 present through `HAVERSACK_7Z_BIN`;
  - `/sources/import` mounted `ro`.

## Deployment

- **Compose:** the NAS compose project gained the read-only Import mount.
- **Config:** the container config (`/data/haversack.toml`) was still the unedited M3b template. It was replaced with the new template (backup kept), which adds the `import` root and the `consolidated/Downloads` inbox scope.
- **Mounts:** `/proc/mounts` shows `/sources/nas`, `/sources/consolidated` and `/sources/import` all `ro`.
- **LAN-port guards, live:**
  - `Host: evil.example.com` gets 403;
  - the plain LAN IP gets 200;
  - a cross-site `POST` gets 403.
- **Cloudflare Access:** the cookie's SameSite attribute is set to Lax.

## Unpacking

Every root's archives are unpacked, per spec §8.2:

| Root | Archives | Unpacked | Failed (permanent) | Members | Member GB |
|---|---|---|---|---|---|
| consolidated | 36 | 36 | 0 | 637 | 7.09 |
| library | 11 | 6 | 5 | 143 | 2.82 |

- **Failures:** two archives that 7-Zip itself reports as damaged, and three that are not valid zips. All five are recorded on the archive with the reason. None is in the inbox scope.
- **Cache:** 8.7 GB across 41 folders. The NAS volume went from 483 GB to 472 GB free.
- **Timing:** the first full pass (unpack, scoped full hashing, then grouping) took 409 s.
- **Peak memory:** web 101 MiB, worker 1,207 MiB (limit 1,536 MiB).

## First run, and the tuning it triggered

The first grouping produced 114 candidates. Reading them showed two problems.

- **Junk inside archives.** `__MACOSX/` and `._*` entries were indexed. Junk was filtered only when walking folders, not archive contents.
- **Built-in token gaps.**
  - "No Support" and "Presupport" were not support markers.
  - Bare "LEFT", "RIGHT", "LEG" and "JOINTS" folders were not parts.
  - "LycheeSlicer" and "3MF File - …" were not noise.

  These folders became model names.

Nothing had been reviewed, so the fix shipped as PR #3 and the inbox was rebuilt with a new guarded command, `haversack inbox reset`. That command deletes unreviewed candidates only. It refuses if anything has been reviewed or a group/unpack job is active, backs up the database first, and re-checks under the write lock.

## Inbox after tuning (Downloads scope)

**Candidates:** 102 candidate models, 288 files grouped, 71 of them archive members. No junk files.

**Variants:**

| Support | Variants |
|---|---|
| unknown | 94 |
| unsupported | 8 |
| presupported | 6 |

- Scale is stated on 2 variants.
- 97 models have one variant, 4 have two, 1 has three.
- Files per model range from 1 to 23, average 2.82.
- Support stays `unknown` for 87% of variants. The Downloads files rarely say, and inferring support (sibling pairing, geometry) is M3d.

**Confidence:**

| Model confidence | Models |
|---|---|
| 0.4–0.6 | 66 |
| 0.6–0.8 | 36 |

**Suggestions:**
- Names come from a folder (32), the file name (66) or the archive name (4).
- Print type is `either` for 95 models and `resin` for 7.
- Thumbnails are suggested for 6 models.
- There are no creator or release suggestions yet. The alias table is empty until M4 seeds it, and Downloads has few date-led release folders.

## Example groupings (generic labels)

1. **A creature release unpacked from its zip.** One model named from the creature folder, with three variants (presupported, unsupported, unknown) and a Base part.
   - "Print type resin: Lychee/Chitubox project files present".
   - Thumbnail from the release's product image inside the archive.
2. **An organic creature with a presupported variant.** One model from the folder, with a presupported and an unknown variant and a Leg part. Its print type is resin "presupported files present".
3. **A multi-part kit.** Seventeen files split into Left, Right, Joints and Body part folders form one model. Before tuning, each part folder was its own candidate.
4. **A small terrain piece.** A single file named from its folder, print type `either`.
5. **Loose files at the top of Downloads.** Each becomes a stem-named candidate at confidence 0.5. These are the ones most likely to need a rename or merge in review.

Every suggestion names its rule, for example `(rule normalize/name-segment)` or `(rule variant_token/support-presupport)`.

## Sources untouched

All figures were read-only, before unpacking and after unpack, hash, group, reset and backup.

| Item | Before | After |
|---|---|---|
| A Downloads zip | size 478,295, mtime 1791779823, SHA-256 4d7cee35… | identical |
| consolidated `S-3D Printing/D&D/Monsters/Behir` | 10 files, 598,196,102 bytes, newest 2026-04-26T01:36:12Z | identical |
| a library folder | 24 files, 752,301,029 bytes, newest 2026-07-20T01:42:36Z | identical |

## Backup

- Reset first backed up the database to `haversack-20261129-095857.db`.
- A post-run backup is `haversack-20261129-100027.db`.
- The `/data` volume is 8.9 GB, of which 8.7 GB is the archive cache.

## Owner review

The owner reviewed the Downloads inbox on the NAS until two candidates were left. Both are single `.stl` files with no picture and nothing in the name to go on, so they wait for rendering (M6).

`haversack inbox stats` at the end:

| Measure | Value |
|---|---|
| Candidates | 102 |
| Accepted as-is | 8 |
| Accepted with fixes | 52 |
| Merged into another model | 35 |
| Split | 0 (4 split actions were recorded) |
| Ignored | 5 |
| Pending | 2 |
| Files in accepted models | 280 |
| **Accept rate (as-is)** | **13.3%** |
| **Fix rate** | **86.7%** |

**Fixes by field (models):** name 42, print type 17, creator 12, merge 10, support 7.

**Accepted models:**
- Print type: fdm 48, resin 7, either 5.
- 12 have a creator.
- 45 of 60 have a thumbnail, 36 of them from a 3MF preview (below).
- Variant support: unknown 45, unsupported 14, presupported 7.

**Rules learned in review:** one noise word (the inbox's own top folder), which replaced an alias the owner had set on the same folder by mistake (see PR #7).

### What the rules got wrong

Input for M3d (support), M4 (creators and tags) and M5 (search and naming):

- **Names from loose files.** 30 of the 42 name fixes were names taken from a file name, mostly FDM downloads lying loose at the top of the folder. The stems carry:
  - marketing and slicer words: "Cosplay Prop Kit", "No AMS", "No Glue", "Print in Place", "Support Free", "ReadyToSlice", a trailing "3mf";
  - a creator's name in front of the model name;
  - hyphenated slugs, like `device-model-2019-wall-mount`.

  The other 12 came from folder names with the same kind of extra words, for example a `DD-<name>-A-files` folder.
- **Grouping loose files.** 35 candidates were merged into another. They were loose parts and alternate versions of one print that grouping kept apart, because nothing in the path tied them together.
- **Print type.** Before PR #5 almost everything was `either`. The FDM rule (`.3mf`, `.gcode`, words like "No AMS") fixed most of it, but the owner still corrected 17 models by hand.
- **Support.** Support stayed `unknown` on 45 of 66 accepted variants, and almost all of the 7 support fixes were `unknown` to `unsupported`. Downloads rarely says, and for FDM files support does not apply. Working it out without names is M3d.
- **Creator.** Only 12 accepted models have one, all set by hand. There were no creator suggestions to accept, because the alias table stays empty until M4 seeds it.
- **Pictures.** Most loose downloads have no image beside them. 3MF previews (PR #10) fixed that for FDM projects; `.stl` files need rendering (M6).

### Added during the review

| PR | What |
|---|---|
| #4 | Full file paths in the detail panel |
| #5 | Per-variant support picker; full-screen detail panel on phones; layout fixes; FDM print-type rule (`.3mf`, `.gcode`, FDM words); support hidden for FDM except presupported; `haversack inbox resuggest`; print type on list rows |
| #6 | "Mark ticked files as" to set support on individual files |
| #7 | The newest correction for a folder replaces an older conflicting one (noise, bucket or alias) |
| #8 | Creator box suggests existing creators and flags near-miss spellings; `GET /api/inbox/creators` |
| #9 | "Merge into accepted…" on a candidate, with a name search over accepted models |
| #10 | The preview inside a 3MF is suggested as the thumbnail when there is no image; a failed thumbnail shows the placeholder |
| #11 | `haversack inbox fill-thumbnails` for accepted models without a thumbnail (filled 36 on the NAS) |

## Known limitations (parked, with rulings)

- **Learning a noise or bucket word** re-suggests and re-keys pending candidates. It does not split or merge them, so splitting stays manual.
- **Replacing a corrupt later volume** of a split archive doesn't clear the first volume's failure until the first volume changes.
- **The strict 7-Zip listing parser** rejects a whole archive on unusual listing lines, such as multi-line entry comments or tabs in names. This fails closed.
- **Archive cache eviction** is not implemented (spec open question).
- **Tags** are stored as an accepted suggestion until M4 adds a tag table.
- **Ignoring can't be reversed except by "Undo last"**, which only works while the ignore is the most recent action. An ignored candidate can be viewed but not edited or accepted. A "Restore to inbox" action (ignored back to candidate, undoable) is deferred to a later milestone and should be added wherever the inbox is next reworked.
- **Learned rules can't be listed or deleted in the UI.** The newest correction for a folder now replaces older conflicting ones (PR #7), but a rules screen is still to come.
