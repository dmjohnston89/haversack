# M4 follow-up: a built-in category tree — design

Date: 2026-11-30. Amends `docs/superpowers/specs/2026-11-30-m4-curated-import-design.md` (section "Category proposal"). Parent spec: `docs/superpowers/specs/2026-11-27-haversack-design.md` (Rule kind `category_keyword`, section 8.1).

## Intent

The M4 seed scan turned the curated folder's layout into the category tree. On review, the owner found the curated folder too loosely organized to be the template. It had:
- sets that are single models;
- groups that are single creatures;
- habitat folders (Marshland, Forge, Cavern) next to creature families;
- no room for non-D&D things.

The owner asked for a suggested structure instead. A read-only spike on the NAS tested a draft tree with keyword lists:
- **Coverage:** folder names alone placed 92% of curated mesh files and 65% of NAS library mesh files in a single category.
- **Precision:** a hand check of 60 random NAS matches found about 82% correct. Most misses came from matching a release name (an ancestor folder) instead of the model, or from run-together names ("Plaguedaemon").

The owner approved folding the tree into M4: it replaces the folder-derived proposals on the Seed page, and the curated folders are mapped onto it. The owner noted that miniatures rarely carry exact Monster Manual names. The spike agrees: most correct creature matches came from common words ("demon", "zombie", "golem"), so the creature branches are broad families, not strict 5e types.

## Goals

1. **A built-in tree** ships with Haversack, in a data file in the repo. It covers fantasy miniatures and the non-D&D things in the library:

   ```
   Miniatures
     Creatures: Dragons · Undead · Fiends · Aberrations · Monstrosities · Giants & Ogres ·
                Goblinoids & Orcs · Beasts & Animals · Elementals & Constructs ·
                Plants, Fungi & Oozes · Fey & Celestials
     Characters: Heroes · NPCs & townsfolk · Villains & foes
     Sci-fi & modern · Busts
   Terrain & scenery: Modular tiles & walls · Buildings & structures · Scatter & props · Nature · Bases
   Gaming accessories: Storage & organizers · Dice · Trackers & tokens · Game table & display · Board game upgrades
   Statues & collectibles · Toys & gadgets · Cosplay & props · Home & functional · Hobby & workshop
   ```

   Each node carries generic keywords, such as "skeleton, zombie, ghoul, lich" for Undead.
2. **Local keywords:** an optional, git-ignored keywords file adds words per node, named in the container config. Product names, franchises and characters mined from the owner's library go there.
3. **Scan:**
   - proposes the tree's nodes as category proposals;
   - maps every curated model folder onto a node;
   - proposes curated creature folders (under `Monsters/`) as named creature categories under their family.
   - A folder that matches nothing goes to an **Unsorted** list on the Seed page, where the owner maps it.
4. **Keyword suggestions for any candidate:** applying the seed writes one `category_keyword` rule per confirmed category. A new suggestion (rule `category-keyword`) then proposes a category for any inbox candidate whose own name matches, in any scope. That covers Downloads now and the NAS library in M5.
5. **Keyword editing:** the owner can add or remove keywords on a category on the Seed page.

## Non-goals

- **Habitat, adventure or collection groupings** (Marshland, "Lost Mines of Phandelver") are not categories. They may become tags or collections later. Their folders are mapped by their contents.
- **No AI classification** (M5b).
- **No folder-structure heuristics:** the group-versus-creature guess is retired.
- **The creator half of the Seed page is unchanged.**

## Anti-goals

- **Never use an unconfirmed proposal.** A node or creature category the owner has not confirmed never appears in a suggestion. A folder mapped to an unconfirmed node falls back to its nearest confirmed ancestor; if there is none, there is no suggestion.
- **No personal names in committed files.** The committed tree holds only generic words (creature families, terrain and object words). Product, franchise and character names live only in the local keywords file. Tests use synthetic names.
- **Never write to sources.**

## Approaches

1. **Built-in tree, folders mapped onto it, with keyword rules (chosen).** It gives one clean structure for curated, Downloads and NAS alike, and the keyword rules carry straight into M5.
2. **Keep the folder-derived tree and let the owner restructure it on the Seed page.** It is already built, but it means hand-moving 157 entries, and it gives nothing for M5.
3. **A tree with no keywords (owner assigns everything).** It is simplest, but it gives up the 65% of the NAS library the keywords place.

## Design

### The tree file

- **Location:** `src/haversack/seed/taxonomy.toml`. Each node is a `[[node]]` with:
  - `path`, for example `"Miniatures/Creatures/Undead"`;
  - `keywords`, a list of phrases.
- **Roles:**
  - a node with children is `set` (top level) or `group`;
  - a leaf is `group`;
  - curated named creatures are `creature`.

### Local keywords

- **Config:** `[curated] keywords = "/data/taxonomy-local.toml"`, which is optional.
- **Format:** the file maps a node path to extra phrases.
- **Unknown paths** are logged and skipped.

### Matching

This is a pure classifier in `seed/taxonomy.py`.
- **Normalizing:**
  - split camelCase;
  - lowercase;
  - punctuation and digits become spaces;
  - a trailing plural "s" is dropped from words longer than three letters.
- **A phrase matches** as whole words. A single-word phrase of five or more letters also matches at the end of a longer word ("plaguedaemon" → "daemon").
- **The longest matching phrase wins.** A tie between different nodes means no match.
- **Only the given name is classified, never its ancestors.** This was the spike's main source of errors.

### Scan

**Category proposals:**
- the tree's nodes become proposals with `source: "taxonomy"`, keyed by their path;
- curated creature folders become proposals with `source: "curated"`, parented under the family the classifier picks, or under `Miniatures/Creatures` when none matches.
- The creature-name cleaning from M4 stays.

**Folder rows:** curated model folders become `seed_proposal` rows of a new kind, `folder`, keyed by their path relative to the curated prefix.
- `data` holds the file count and the classifier's pick.
- `parent_id` is the category the folder maps to; null means Unsorted.
- A folder the owner re-mapped keeps its mapping on re-scan.

**Which folders become rows:**
- Each top-level curated set is classified by its own name. If the name matches, the whole set maps there as one folder row.
- Otherwise each child folder gets its own row, classified by its own name, going one level deeper the same way when a child doesn't match.
- Under `Monsters/`:
  - a creature folder maps to its own creature category;
  - a folder whose name matches a family maps to that family, and its children become creatures under it;
  - a non-matching folder that holds creature folders (a habitat folder) is not mapped itself; its children are handled as creature folders.

**Retiring the old proposals:** proposals from the old scheme (`source: "curated"`, role `set` or `group`) are deleted on scan when untouched, meaning still `proposed` and not edited. Reviewed ones stay as they are. On the NAS all 157 are untouched.

### Applying

- **Categories:** confirmed categories are written as before.
- **Keyword rules:** for each confirmed category with keywords, apply writes or updates one `category_keyword` Rule, with origin `seed` and payload `{name: "seed-category-<proposal key>", category_id, keywords}`.
  - The keywords combine the built-in, local and owner-added ones; the owner can also remove keywords.
  - Rules of categories no longer confirmed are disabled.
- **Curated creatures** get their cleaned name as their one keyword.

### Suggestions

- **Curated path (rule `category-curated`, unchanged):**
  - `category_for_path` now resolves through folder rows: the deepest folder row holding the path, then its category;
  - an unconfirmed category falls back to its nearest confirmed ancestor;
  - folders the owner hasn't touched still use their classifier mapping.
- **Keyword (new builtin rule `category-keyword`, confidence 0.4):**
  - It classifies the candidate's name, and failing that its own folder's name (never ancestors), against enabled `category_keyword` rules.
  - It is skipped when the curated rule already gave a category.
  - The explanation names the matched phrase: `Category "Undead" from the word "zombie"`.

### Seed page

**Categories panel:**
- It shows the tree.
- Each category lists its mapped folders, with file counts, and its keywords.
- A category has these actions:
  - the existing ones: rename, confirm, drop, merge, move;
  - new: **Keywords…**, to add or remove.

**Unsorted section:** it lists unmapped folders, each with **Map to…**, which uses the category picker. A mapped folder can also be re-mapped with **Map to…**.

### Report and stats

- `seed report` gains:
  - folders mapped versus unsorted;
  - keyword counts per category.
- The milestone doc reports:
  - the curated inbox's category accept and fix rates per rule;
  - the keyword rule's coverage on NAS model folders, measured the way the spike measured it.

## Left to the builder

- **The full keyword lists** start from the spike, minus anything personal. Known spike misses are fixed: "gnome" leaves Goblinoids, and release words such as "enemies" or "hero" are not used alone where they caused errors.
- **API shapes** for folder rows and keyword edits.
- **Layout details** of the Unsorted section.
