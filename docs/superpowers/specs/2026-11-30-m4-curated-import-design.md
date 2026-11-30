# M4: curated folder import — design

Date: 2026-11-30. Parent spec: `docs/superpowers/specs/2026-11-27-haversack-design.md` (curated folder in section 7, data model in section 8.1, suggestions in section 8.4, milestone 4).

## Intent

The owner's curated D&D folder (inside the consolidated root, at `S-3D Printing/D&D`) is ground truth: its folder names were chosen by hand. M4 does two things with it:
- seeds the reference data every later import leans on: a category tree, a creator alias table, and purchased flags;
- brings the curated models themselves into the library through the inbox, with those fields already filled in.

After M4 the curated folder is an ordinary read-only source (parent spec: "curation happens only in Haversack").

**Why now:**
- **M5 needs the seed data.** M5 imports the whole NAS library, which has 1,700+ top-level folder groups. Without a category tree and a real alias table, every M5 candidate needs those fields by hand.
- **Real data tests the seeding.** Reviewing the curated models now checks the seeding before M5 relies on it.
- **Value right away.** The owner gets the D&D monsters into the library now.

## What the owner decided

1. **Curated models go through the inbox in M4,** not just seed data.
2. **The seed lists are reviewed before they are used.**
   - Haversack proposes a category tree and a creator list.
   - The owner checks them on one Seed screen, renaming, merging or dropping entries.
   - Only confirmed entries are used.

## Goals

1. **A Seed screen** with two proposed lists the owner edits and applies:
   - **Categories:** a tree built from the curated folder, telling creature folders from group folders.
   - **Creators:** candidates mined from folder and file names across the NAS and consolidated roots.
2. **Applying the lists:**
   - Confirmed categories become `Category` rows (source `seed`; a new column, see Data below).
   - Confirmed creators become `Creator` rows plus `CreatorAlias` and `creator_alias` Rule rows, origin `seed`, so grouping and suggestions use them at once.
3. **A hashing pass** so curated files can be matched to their NAS copies by contents.
4. **Curated candidates in the inbox:** the curated folder becomes an inbox scope. Its candidates get these suggestions, each with its own rule id:
   - **category:** from the confirmed tree;
   - **purchased = true:** everything curated is purchased;
   - **creator:** from a NAS copy whose path matches a confirmed creator alias.
5. **Categories in the inbox:** shown and editable on any candidate, and accepted like other fields.
6. **A milestone doc** covering:
   - the category tree;
   - the alias counts;
   - how many curated files have a NAS copy;
   - the curated inbox's accept and fix rates.

## Non-goals

- **No category browsing or search pages.** Those come in M6; M4 only stores and edits categories.
- **No SRD monster links.** That is optional, later.
- **No re-seeding from folder changes.** Seeding runs once, though it can be re-run. A re-run proposes only what isn't already confirmed or dropped, and changes nothing confirmed.
- **No AI assistance** (M5b).

## Anti-goals

- **Never write to sources** (as always).
- **Never use an unconfirmed proposal.** A category or creator Haversack merely proposed must not appear in any suggestion.
- **No personal names in committed files.** Folder names, creator names and file names stay out of the repo. Tests use synthetic trees; the milestone doc uses counts and generic labels. The curated folder path goes in the container config, not in code.

## Constraints

- **Existing patterns:** every suggestion carries a rule id, and every inbox action is undoable (an `InboxBatch` snapshot).
- **NAS:** worker limit 1,536 MiB. Hashing the unhashed library (about 31,000 mesh files plus the curated folder) reads a few hundred GB over local disk, so it is a long background job: hours, not minutes. It runs through the existing hash command, and the owner can keep using the app meanwhile.
- **Owner-only:** the Seed screen and all seed endpoints follow the inbox's existing owner-only access rules.

## Approaches considered

1. **Review the seed lists first, then the inbox (chosen).** It costs one extra review screen, and every later import inherits a clean tree and a real alias table.
2. **Straight into the inbox, with categories taken directly from folder names and creators only from inbox edits.** It is faster to build, but group folders and duplicate spellings spread into every candidate, and the alias table stays near empty for M5.

## Design

### Category proposal

**Input:** the folder tree under the curated root. That root is a configured path prefix: a new `[curated]` config section, with `root` and `prefix`.

**Rules (proposals; the owner edits them on the Seed screen):**
- **Top-level set:** each top-level folder (`Monsters`, `Minis`, `PCs`, `OpenForge`, …) proposes a top-level category, using the folder name tidied up: separators become spaces and the words are title-cased.
- **Under `Monsters/`,** each child folder is classified as a creature or a group.
  - **Group:** a folder holding two or more child folders that each contain their own mesh files, where the folder itself holds no meshes directly in its own model tree. For example, `Aberrations/` with several creature folders inside.
  - **Creature:** everything else.
- **Category tree:**
  - groups become categories under `Monsters`;
  - creatures become categories under their group, or under `Monsters`.
- **Creature names** are cleaned with the existing segment normalizer and model-name logic:
  - noise, scale, support and edition words are removed;
  - leading `DD-`/trailing `-files` style noise and version numbers are removed;
  - for example, `blue-slaad` becomes "Blue Slaad" and `CultistSorcerer_32mm_Supported` becomes "Cultist Sorcerer".
- **Duplicates:** two folders whose cleaned names match propose one category, and both folders map to it.
- **Other top-level sets:** sets other than `Monsters` propose only their top-level category, with no children (the owner can add children on the Seed screen). Their sub-folders are models (characters, terrain pieces), not categories. (My call.)

**Each proposal records:**
- the source folders it came from;
- the file count;
- the proposed parent.

### Creator proposal

**Sources** (from all live, non-leftover Locations in the NAS and consolidated roots, read from paths only):
- **Patreon-style folders,** using the existing builtin `creator_pattern` rules (`<Name> - <Month YYYY>`, `<Name> Patreon`) plus a new pattern `Patreon - <Name>`. A scan found about 6,200 files under folders containing "Patreon" and 1,400 under `<Name> - <Month YYYY>` folders.
- **Product-thumbnail file names:** `Product Thumbnails_<Line>_<Month Year>_<Model>` gives `<Line>`. 54 such files exist.
- **Parents of date-led release folders:** a folder whose children are mostly date-led (`2021-03 …`) proposes itself as a creator.

**Grouping and filtering:**
- Candidates with equal normalized keys (case, punctuation and spacing ignored) merge into one, keeping every spelling seen as an alias.
- Candidates seen in fewer than 2 folders are dropped from the proposal. (The threshold is the builder's call.)
- Each candidate shows its folder count and up to three example folder names.
- Existing creators (the 4 set by hand in M3c) are matched by name and shown as already confirmed.

### The Seed screen

**Placement:** a new owner-only page at `/seed`, linked from the Inbox header.

```
Seed from the curated folder                       [Re-scan]  [Apply confirmed]
Categories (148 proposed · 0 confirmed)  │ Creators (37 proposed · 4 confirmed)
▾ Monsters                    1,203 files │ ☐ Creator A   14 folders   "Creator A - 2021-03 - March", …
   ▾ Aberrations  group          88 files │ ☐ Line B       3 thumbnails
       Nothic                    31 files │ ☑ Creator C   (existing)
     Behir                       42 files │   [Rename] [Merge into…] [Drop] [Add alias]
     [Rename] [Move under…] [Make group] [Merge into…] [Drop]
▸ Minis                         410 files │
```

**What it does:**
- Every proposal starts unconfirmed. Ticking confirms it; there's also "Confirm all shown".
- Editing an entry confirms it.
- "Apply confirmed" writes the confirmed entries. Re-applying is safe: entries already written are updated in place, and nothing is duplicated.
- Dropped entries are remembered, so a re-scan doesn't propose them again.
- Proposals and their review state are stored in the database, so the owner can stop and come back.

### Hashing pass

- **When:** after the seed is applied, Claude starts `haversack hash --all` in the worker container (the owner pre-authorized deploy steps). The existing command's `mode="all"` phase full-hashes every remaining Location in every root, NAS and consolidated alike, so no new hashing code or root filter is needed.
- **Matching:** a curated File has a "NAS copy" if another live, non-leftover Location of the same File is in a root of kind `library` (the NAS root).
- **Report:** a new `haversack seed report` prints:
  - the category tree with counts;
  - the creator and alias counts;
  - how many curated mesh files have a NAS copy, overall and per top-level set;
  - how many of those copies sit under a confirmed creator.

### Curated candidates in the inbox

- **Scope:** the curated folder is added as an inbox scope in the container config. Grouping already handles scopes. Curated files are fully hashed as scoped files.
  - The consolidated root is of kind `consolidated`, not `import`, so it isn't a whole-root scope. Its only existing scope is the separate `Downloads` prefix, so the curated scope (prefix `S-3D Printing/D&D`) doesn't overlap anything.
  - The NAS root (kind `library`) is not an inbox scope until M5.
  - When M5 brings NAS candidates in, grouping already skips any File that is placed in a model (`_placed_files` checks by `file_id`). NAS copies of accepted curated files therefore never become duplicate candidates.
- **Category suggestion** (rule `category-curated`, high confidence): the model's curated path is matched to the confirmed category whose source folders contain it, using the deepest match. Fallbacks (my call):
  - a model under a **dropped** creature folder gets the nearest confirmed ancestor: its group, then its top-level set;
  - a model under a **merged** duplicate gets the merged category;
  - a model in a non-`Monsters` set gets that set's top-level category;
  - if no ancestor is confirmed, there is no suggestion.
- **Purchased suggestion** (rule `purchased-curated`): `true` for every candidate under the curated scope.
  - This is a new scope property `purchased = true` in the inbox scope config, so it isn't hard-wired to one path.
- **Creator suggestion** (rule `creator-hash-match`, medium-high confidence): a candidate gets a creator if most of its files have NAS copies whose paths contain a segment matching a confirmed creator alias.
  - Only confirmed (seed, correction or manual) aliases count.
  - Among the candidate's mesh files that have a NAS copy under any confirmed creator, one creator must hold a strict majority. A tie gives no suggestion. (My call.)
  - The explanation names one example NAS folder.
  - A creator alias matched directly on the candidate's own path still wins.
- **Data:**
  - **Link table:** a new `model_category` table, with `model_id` and `category_id`, both indexed. A model can have several categories.
  - **Category source:** `Category` gains a `source` column (`seed` / `manual`), in the same migration.
  - **Suggestions:** `category` joins `SUGGESTED_FIELDS` and the settable fields.
  - Accepting a category suggestion links the model.
  - The inbox editor sets the list.
  - **Undo:** the batch snapshot covers `model_category` rows of the models in the batch. Batches written before this change have no such rows, and undo leaves categories alone for them.
- **API:** the Seed screen's endpoints go in a separate router (`api/seed.py`) with the same owner-only guard and cross-site checks as the inbox. (My call.)
- **Inbox UI:**
  - a Category field on the candidate detail, showing the suggestion and its explanation like other fields;
  - an editor with a searchable picker over confirmed categories, allowing several;
  - a bulk "Set category…" action;
  - the category column in the list.

### Stats

`inbox stats` gains fixes by field for `category`. Accept and fix rates for the curated scope are reported separately with `--scope`, which already exists.

## Done when

- **Seed screen:** works end to end on a synthetic curated tree in tests, covering:
  - proposals;
  - rename, merge, drop and make-group;
  - apply, including safe re-apply;
  - a re-scan that doesn't re-propose dropped entries.
- **Curated candidates:** carry category, purchased and creator suggestions with rule ids. Unconfirmed proposals never appear in suggestions (tested).
- **Deployed:**
  - the curated scope is configured on the NAS;
  - the owner has reviewed and applied the seed;
  - hashing has finished;
  - `seed report` and the curated inbox numbers are in `docs/milestones/m4-curated-import.md` (counts and generic labels only).
- **Tagged** `m4` after the owner's curated inbox review (as in M3c).

## Left to the builder

- Exact table shapes for the stored proposals and their review state.
- The group-folder heuristic's details, and the creator candidate threshold.
- The Seed screen's layout details, within the sketch above.
- Whether `hash --all` needs a root filter to keep the pass bounded (decide from the existing command).
