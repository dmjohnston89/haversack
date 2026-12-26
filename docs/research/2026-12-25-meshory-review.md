# Meshory review: what Haversack borrows

Date: 2026-12-25. Reviewed: Meshory Desktop 1.16.0, a commercial desktop library for 3D-print files.

## How it was reviewed

- **Read:** the changelog, the database migrations, and the packages the app ships as readable source (geometry hashing, fingerprinting, tagging, the Lychee reader, the assistant protocol).
- **Not read:** the main engine, which ships as compiled bytecode. It was not decompiled.
- **Rule:** ideas are borrowed, not code, as with the earlier prior art (design section 4). Everything below was written fresh for Haversack. The one external format description used is the MIT-licensed [df-plugin-lys](https://github.com/Open-Resin-Alliance/df-plugin-lys) project, credited in `meshdup/lys.py`.

## Built in this change

| Idea | Where | State |
|---|---|---|
| Variant words inside camelCase names (`DragonBust`, `KnightSupported`) | `intake/tokens.py` | Live. Grouping keys are unchanged: only variant detection splits camelCase. |
| Negated support words (`Not Supported`, `Non-Supported`, `Supportless`) read as unsupported | `intake/builtin_rules.toml` | Live. They used to read as presupported. |
| `Pressupported` misspelling | `intake/builtin_rules.toml` | Live. |
| Well-known studios as lowest-priority creator aliases | `intake/builtin_rules.toml` | Live. A seed or correction alias always wins. |
| Exact geometry hash | `meshdup/signature.py` | Built and tested; reached through `haversack geometry scan` and `report`. |
| Moved-copy hash | `meshdup/signature.py` | Same. |
| Likely-duplicate shape fingerprint | `meshdup/signature.py` | Same. |
| Versioned derived data | `mesh_signature.version` | A signature older than `SIGNATURE_VERSION` is recomputed on the next scan. |
| Lychee scene reader | `meshdup/lys.py`, `meshdup/scenes.py` | Built and tested; wired into `haversack geometry scan`, with `haversack geometry scenes` to report the links (added 2026-12-26). |

## Geometry duplicates

Content hashes only find byte-identical files. Three more tiers find the same shape in different files:

- **Same triangles, different file.** The hash covers the set of triangles, so format (STL or OBJ), triangle order, starting corner and header do not matter. Safe to treat as the same model.
- **Same triangles, moved.** The same hash after centring the bounding box. It only matches when the move did not round any coordinate, so it catches few real cases.
- **Likely the same shape.** Area, volume and two distance histograms, compared with a tolerance. It survives moves, turns, reordering and rounding. It is a prompt for a person, never grounds for dropping a file.

**Commands:**
- `haversack geometry scan` computes signatures for hashed STL and OBJ files. It reads sources only, skips files over `--max-mb`, and resumes where it stopped.
- `haversack geometry report` prints the groups by tier and, with `--csv`, writes them under `data_dir/geometry-report/`. It reads the database only.

**Measured on a sample of the real library** (77 STL files, 2,926 pairs, read only):
- **False matches:** none.
- **Scaled copies:** a 32 mm and a 54 mm copy of one sculpt had identical histograms and were kept apart by the size guard, as intended.
- **Revised files:** a model and its `V2` were close in shape and were kept apart by the area guard.
- **Speed:** about 2.3 seconds per file over the network share; about 9 seconds for a 3-million-triangle mesh in memory.

**Not covered yet:** 3MF, PLY and archive members that are not unpacked; an API and a review screen; "same sculpt" links from confirmed pairs (design section 8.6).

## Lychee scenes (answers the open question in design section 10)

A `.lys` file can be opened, and it holds the model meshes.

- **Container:** a JSON table of named blobs packed against the end of the file.
- **Meshes:** current scenes hold indexed meshes; scenes saved before Lychee 3.1 hold a plain triangle list. Both layouts occur in the library and both are read.
- **Link to the source model:** the embedded mesh is the unsupported model. Five scenes were opened. Two had their unsupported STL nearby, and both matched it on the likely tier with a histogram distance near zero. Neither matched on the exact hash, most likely because Lychee re-centres the model. The other three had no STL nearby to compare.
- **Preview:** the scenes carry a PNG thumbnail, which can serve slicer-project files the way the 3MF preview serves 3MF files.
- **Other blobs:** some scenes hold small extra blobs in a layout the reader does not know. They are reported as skipped.
- **Left alone:** `scene.bin`, which holds placement and supports, is stored in a protected form. Haversack does not decode it. A scene's support state still comes from names and twins.

**Wired in (2026-12-26):**

- `haversack geometry scan` now also signs the model meshes inside each `.lys` file (`--no-scenes` skips them). Results are stored per scene and per mesh, and the scan resumes like the mesh scan.
- `haversack geometry scenes` lists, for each scene, the mesh files its meshes match: same triangles, same triangles moved, or likely the same shape. `--csv` writes every row.
- The scene's embedded preview is served like a 3MF's. It is suggested as a model's thumbnail when the model has no image and no 3MF preview, and `haversack inbox fill-thumbnails` uses it too.
- **Check on real files:** ten scenes from four library folders were scanned with the STL files beside them (about 1 GB, 91 seconds over the share). All four scenes whose unsupported STL was in the folder matched it on the likely tier. The other six sat in a folder holding only pre-supported STLs; they matched nothing, which is correct, because the scene holds the bare model. Five scenes also held a small blob in a layout the reader does not know.
- **Not built:** nothing yet acts on a link. A match is a report line, not a relation between records.

## Worth borrowing later

- **Scale variants from geometry.** Identical histograms with a different size mean the same sculpt at another scale. That can suggest a scale variant where the name does not state one.
- **Trigram search.** An FTS5 index with the trigram tokenizer over names, paths, tags and archive entry paths finds substrings and survives typos. Fits milestone 6.
- **Scan issue ledger.** One row per problem file with the failed stage, a plain message, retry state, and ignore and resolve marks, in place of free-text error columns.
- **Archive listing before extraction.** Record each entry's path, size and checksum from the archive's directory, so contents are searchable without unpacking.
- **Folder-level duplicates.** Report folders whose contents are fully contained in another, and what removing one side would lose.
- **Sticky dismissals.** Remember a dismissed suggestion by a signature of its content, so it does not return after a rescan.
- **Per-file provenance.** Source site, URL, creator and licence terms recorded at import.
- **Assistant interface.** Read-only tools plus proposals that the owner approves in the app, with opaque ids and no paths. A good shape for the optional AI assist in design section 9b.

## Not borrowed

- **FDM tooling:** slicer profiles, filament estimates and model generators. Haversack is for resin minis.
- **Moving, renaming or deleting source files.** Sources stay read-only.
- **Shop and licensing features.**
