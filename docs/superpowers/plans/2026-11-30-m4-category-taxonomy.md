# M4 Built-in Category Tree Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the folder-derived category proposals with a built-in category tree that carries keywords. Map the curated folders onto it, and add a keyword-based category suggestion for every inbox candidate.

**Architecture:**
- **Classifier.** A data file (`seed/taxonomy.toml`) and a pure classifier (`seed/taxonomy.py`) provide the tree and keyword matching.
- **Scan.** The seed scan proposes the tree's nodes, the curated named creatures, and one `folder` row per mapped curated folder. `category_for_path` resolves through the folder rows.
- **Apply and suggest.** Apply writes one `category_keyword` Rule per confirmed category. A new builtin rule, `category-keyword`, suggests categories from a candidate's own name.
- **Seed page.** It gains folder lists, an Unsorted section and keyword editing.

**Tech Stack:** Python 3.12, SQLAlchemy 2, FastAPI, Typer, React + TS (TanStack Query, vitest). No schema migration: `seed_proposal.kind` and `rule.kind` are strings, and `category_keyword` is already in `RULE_KINDS`.

**Spec:** `docs/superpowers/specs/2026-11-30-m4-category-taxonomy-design.md` (amends `docs/superpowers/specs/2026-11-30-m4-curated-import-design.md`).

## Global Constraints

- **Read-only sources:** never write to sources. `tests/test_readonly.py` stays unchanged.
- **Unconfirmed is never used:** an unconfirmed category proposal never appears in a suggestion and never gets a Category row or an enabled `category_keyword` rule. A folder mapped to an unconfirmed category falls back to the nearest confirmed ancestor.
- **No personal names in committed files:**
  - The committed tree holds only the generic keywords listed in Task 1.
  - Product, franchise and character names go only in the git-ignored local keywords file.
  - Tests use synthetic names.
- **Rule ids:** every suggestion carries a rule id.
- **New builtin rule** in `src/haversack/intake/builtin_rules.toml`: `kind = "normalize"`, `name = "category-keyword"`, `op = 'category_keyword'`. Confidence constant `CATEGORY_KEYWORD = 0.4`.
- **Seed rule names:** a category's seed rule is named `seed-category-<proposal key>`, with payload `{"name", "category_id", "keywords"}`.
- **Display paths** use ` › ` between levels.
- **The creator half of the seed** (proposals, apply, matcher) is unchanged.

## Review Focus

1. **Never match ancestors:** the keyword suggestion matches only the candidate's own name and own folder name, never ancestor folders, because release names caused most spike errors (Task 3).
2. **Ties give nothing:** a tie between two categories at the same phrase length gives no match (Task 1).
3. **Re-scan keeps edits:** a re-scan keeps an owner's folder re-mapping and keyword edits (Task 2, Task 3).
4. **Old proposals go only when untouched:** they are deleted only when untouched; an edited or reviewed one survives (Task 2).
5. **Dropping withdraws the rule:** dropping a category after apply disables its `category_keyword` rule, so it stops suggesting (Task 3).

---

### Task 1: The tree file and classifier

**Files:**
- Create: `src/haversack/seed/taxonomy.toml`, `src/haversack/seed/taxonomy.py`
- Modify: `src/haversack/config.py` (`CuratedConfig.keywords`, `_parse_curated`)
- Test: `tests/test_seed_taxonomy.py`, `tests/test_curated_config.py`

**Interfaces:**
- Produces:
  - `normalize(text: str) -> str`: a space-padded normalized form.
  - `KeywordMatcher(entries: Iterable[tuple[T, Iterable[str]]])`, with `.match(name: str) -> tuple[T, str] | None`, returning (target, matched phrase).
  - `@dataclass(frozen=True) Node(path: str, name: str, parent: str | None, keywords: tuple[str, ...])`.
  - `Taxonomy(nodes: dict[str, Node])`, with:
    - `.classify(name) -> tuple[str, str] | None`, returning (node path, phrase);
    - `.children(path) -> list[str]`;
    - `.is_leaf(path) -> bool`.
  - `load_taxonomy(extra: Path | None = None) -> Taxonomy`.
  - `CuratedConfig.keywords: Path | None = None`.

- [ ] **Step 1: Write the failing tests** in `tests/test_seed_taxonomy.py`:
  - `test_normalize`: `normalize("CultistSorcerer_32mm") == " cultist sorcerer "`, and `normalize("Skeletons (2)") == " skeleton "`.
  - `test_phrase_whole_words`: with `{"U": ["rat"]}`, `"Pirate Ship"` gives None and `"Giant Rats"` gives `("U", "rat")`.
  - `test_suffix_match_long_words`: with `{"F": ["daemon"]}`, `"Plaguedaemon"` gives `("F", "daemon")`. With `{"X": ["bat"]}`, `"Wombat"` gives None, since suffix matching needs five or more letters.
  - `test_longest_phrase_wins`: with `{"A": ["dragon"], "B": ["dragon turtle"]}`, `"Dragon Turtle"` gives `("B", "dragon turtle")`.
  - `test_tie_gives_none`: with `{"A": ["owl"], "B": ["bear"]}`, `"Owl Bear"` gives None.
  - `test_builtin_tree_loads`: every node's parent exists; `"Miniatures/Creatures/Undead"` is a leaf; `"Miniatures"` is not a leaf; `classify("Zombie Horde")[0] == "Miniatures/Creatures/Undead"`; `classify("Monsters")[0] == "Miniatures/Creatures"`.
  - `test_extra_keywords_file`: a tmp TOML `["Terrain & scenery/Modular tiles & walls"] = ["brickforge"]` makes `"Brickforge Walls"` classify there. An unknown path in the file is skipped with a logged warning.
- [ ] **Step 2: Add `test_curated_keywords_path`** to `tests/test_curated_config.py`. `[curated] keywords = "/data/x.toml"` parses to `Path("/data/x.toml")`; when absent it is None.
- [ ] **Step 3: Run them and see them fail.** Run `uv run pytest tests/test_seed_taxonomy.py tests/test_curated_config.py -q`.
- [ ] **Step 4: Write `taxonomy.toml`.**
  - **Format:** one `[[node]]` per path, with `path = "..."` and `keywords = [...]`. Parents come before children.
  - **Nodes with no keywords:** `Miniatures`, `Miniatures/Characters`, `Terrain & scenery`, `Gaming accessories`.
  - **Nodes and keywords** (copy them verbatim, split on ", "):
    - `Miniatures/Creatures`: monster, creature, bestiary
    - `.../Creatures/Dragons`: dragon, drake, wyrm, wyrmling, wyvern, dracolich, hydra, pseudodragon, guivre
    - `.../Creatures/Undead`: undead, skeleton, zombie, ghoul, ghast, wight, lich, mummy, mummified, vampire, wraith, specter, spectre, ghost, banshee, revenant, death knight, bone naga, flameskull, flaming skull, bodak, dullahan, deathlock
    - `.../Creatures/Fiends`: fiend, demon, devil, daemon, imp, quasit, balor, barlgura, yochlol, hezrou, vrock, glabrezu, marilith, nalfeshnee, pit fiend, erinyes, hellhound, hell hound, succubus, incubus, rakshasa, yugoloth, demogorgon, cambion
    - `.../Creatures/Aberrations`: aberration, beholder, spectator, gazer, mind flayer, illithid, aboleth, gibbering mouther, nothic, grell, chuul, otyugh, intellect devourer, elder brain, neogi, slaad, slaadi, cloaker, flumph, star spawn, eye tyrant, grick, ulitharid, tentacle
    - `.../Creatures/Monstrosities`: monstrosity, owlbear, basilisk, medusa, manticore, chimera, griffin, griffon, hippogriff, harpy, minotaur, mimic, roper, behir, bulette, ankheg, displacer beast, rust monster, gorgon, cockatrice, yuan ti, naga, sphinx, lamia, kraken, drider, ettercap, hook horror, phase spider, purple worm, remorhaz, tarrasque, werewolf, wererat, lycanthrope, centaur, peryton, umber hulk, carrion crawler, darkmantle
    - `.../Creatures/Giants & Ogres`: giant, ogre, troll, ettin, cyclops, fomorian, oni, titan, jotunn
    - `.../Creatures/Goblinoids & Orcs`: goblin, hobgoblin, bugbear, orc, kobold, gnoll, troglodyte, orog, lizardfolk, kenku, grung, derro, duergar, quaggoth, ratfolk, grimlock, kuo toa, tortle
    - `.../Creatures/Beasts & Animals`: beast, animal, bear, wolf, rat, spider, snake, constrictor, octopus, badger, beetle, toad, frog, boar, horse, mastiff, dog, cat, lion, tiger, panther, ape, baboon, orangutan, raven, owl, eagle, hawk, bat, shark, crocodile, scorpion, insect, turtle, goat, elephant, mammoth, dinosaur, dino, allosaurus, tyrannosaurus, raptor, stirge, worg, warg, rabbit
    - `.../Creatures/Elementals & Constructs`: elemental, golem, animated armor, shield guardian, helmed horror, homunculus, modron, construct, xorn, galeb duhr, mephit, invisible stalker, water weird, gargoyle, salamander, djinni, efreeti, genie, automaton, clockwork
    - `.../Creatures/Plants, Fungi & Oozes`: ooze, jelly, pudding, gelatinous cube, fungus, fungi, myconid, shrieker, violet fungus, twig blight, vine blight, needle blight, blight, shambling mound, treant, mold, spore
    - `.../Creatures/Fey & Celestials`: fey, pixie, sprite, satyr, dryad, nymph, hag, unicorn, pegasus, angel, deva, planetar, couatl, ki rin, celestial, eladrin, phoenix, almiraj
    - `Miniatures/Characters/Heroes`: adventurer, paladin, barbarian, rogue, ranger, wizard, sorcerer, warlock, cleric, druid, bard, fighter, monk, artificer, player character, party, knight
    - `Miniatures/Characters/NPCs & townsfolk`: npc, villager, townsfolk, townfolk, commoner, merchant, innkeeper, tavern patron, citizen, noble, priest, blacksmith, peasant, guard
    - `Miniatures/Characters/Villains & foes`: villain, cultist, cult fanatic, bandit, ruffian, thug, brigand, pirate, mercenary, sellsword, assassin, necromancer, warlord, raider, militia
    - `Miniatures/Sci-fi & modern`: sci fi, scifi, trooper, alien, mech, robot, space marine, cyberpunk, wasteland, soldier
    - `Miniatures/Busts`: bust
    - `Terrain & scenery/Modular tiles & walls`: dungeon tile, tile, wall, floor, doorway, door, archway, arrow slit, prison cell
    - `Terrain & scenery/Buildings & structures`: building, house, hut, tavern, inn, church, temple, tower, castle, keep, ruin, cottage, shop, windmill, well, bridge, fort, fortress, dock, pier, ship, wagon, cart, market stall, train, railway
    - `Terrain & scenery/Scatter & props`: scatter, prop, barrel, crate, chest, furniture, table, chair, bookshelf, altar, treasure, campfire, cauldron, lantern, bone pile, pillar, coffin, graveyard, cemetery, gravestone, tombstone, sarcophagus, weapon rack
    - `Terrain & scenery/Nature`: tree, rock, boulder, forest, swamp, cave, cavern, hill, river, log, stump
    - `Terrain & scenery/Bases`: base, basing
    - `Gaming accessories/Storage & organizers`: storage, organizer, organiser, insert, card holder, card drawer, drawer
    - `Gaming accessories/Dice`: dice, dice tower, dice tray, dice jail
    - `Gaming accessories/Trackers & tokens`: initiative tracker, tracker, token, condition ring, counter
    - `Gaming accessories/Game table & display`: play tile, display, game table
    - `Gaming accessories/Board game upgrades`: board game, boardgame, meeple
    - `Statues & collectibles`: statue, figurine, fan art, fanart, collectible
    - `Toys & gadgets`: toy, articulated, flexi, fidget, spinner, rubber band gun, blaster
    - `Cosplay & props`: cosplay, replica, helmet, mask, lightsaber
    - `Home & functional`: cable clip, cable, planter, vase, bottle holder, toothpaste, door stop, doorstop, headphone, ornament, lamp, bonsai, footrest, label, shelf, hook, wall mount
    - `Hobby & workshop`: painting handle, paint rack, brush holder, calibration, test print
- [ ] **Step 5: Implement `taxonomy.py` and the config field.**
  - **Normalizing:**
    - strip a trailing `.stl/.zip/.7z/.rar/.obj/.3mf`;
    - split camelCase;
    - lowercase;
    - turn `_-.+()[]#,&'` into spaces;
    - drop digits;
    - drop a trailing "s" from words longer than three letters that don't end in "ss".
  - **Matching:** keywords are normalized the same way. A multi-word phrase matches as ` phrase ` in the padded text. A single word of five or more letters also matches as a word ending.
  - **Scoring:** a match's length is its word count. A suffix match ranks below a whole-word match of equal length.
  - **Ties:** distinct targets at the best score give None.
  - **Node names:** the last path segment.
  - **Extra file:** a top-level TOML table mapping path → list; unknown paths log `log.warning` and are skipped.
  - **Config:** `keywords` parses as `Path(raw["keywords"])` when present.
- [ ] **Step 6: Run the tests until they pass, then commit:** `feat: built-in category tree and keyword classifier`.

### Task 2: Scan onto the tree, with folder rows

**Files:**
- Modify: `src/haversack/seed/propose.py` (replace `propose_categories` with `map_curated`), `src/haversack/seed/store.py` (`KINDS`, `scan`, `edit`, `category_for_path`, `category_tree`, `report`)
- Test: `tests/test_seed_propose.py`, `tests/test_seed_store.py` (update the existing category expectations to the new scheme)

**Interfaces:**
- Consumes: Task 1's `Taxonomy`, `load_taxonomy` and `CuratedConfig.keywords`.
- Produces:
  - `FolderCandidate(path: str, files: int, target_key: str | None, phrase: str | None)`.
  - `CreatureCandidate(key: str, name: str, parent_key: str, folders: tuple[str, ...], files: int)`.
  - `map_curated(paths: list[str], taxonomy: Taxonomy, rules: RuleSet) -> tuple[list[FolderCandidate], list[CreatureCandidate]]`.
  - Category proposal keys:
    - a tree node's key is `make_key` of each segment joined by `/` (for example `miniatures/creatures/undead`);
    - a creature's key is `<family key>/<make_key(name)>`.
  - `store.KINDS = ("category", "creator", "folder")`.
  - `scan()` output gains `"folders": {"mapped": n, "unsorted": n}`.
  - `edit(...)` on a folder row accepts `parent_id` (which must be a category) and sets `edited`.
  - `keywords(row) -> list[str]`, defined in Task 3, is not used here.

- [ ] **Step 1: Write the failing tests.**
  - **Synthetic curated tree:**
    - `Monsters/Behir/b.stl`
    - `Monsters/Undead/Skeleton A/s.stl`, `Monsters/Undead/Skeleton B/s.stl`
    - `Monsters/Marshland/Toad/t.stl`, `Monsters/Marshland/Lizardfolk/l.stl`
    - `Monsters/Blue Slaad/x.stl`, `Monsters/blue-slaad/y.stl`
    - `Monsters/Quux/q.stl`
    - `Dice Things/tower.stl`
    - `Minis/Paladin Set/p.stl`, `Minis/Odd Thing/o.stl`
  - **`test_map_curated`** in `tests/test_seed_propose.py`:
    - `Behir` → creature `Behir` under Monstrosities.
    - `Undead` is a family container: its folder maps to Undead. `Skeleton A` and `Skeleton B` become one creature, "Skeleton", under Undead.
    - `Marshland` is a habitat with no row: Toad becomes a creature under Beasts & Animals, and Lizardfolk under Goblinoids & Orcs.
    - The two slaad folders become one creature, Blue Slaad, under Aberrations.
    - `Quux` becomes a creature under `Miniatures/Creatures`.
    - `Dice Things` maps to Dice.
    - `Minis/Paladin Set` maps to Heroes.
    - `Minis/Odd Thing` is a folder row with `target_key` None (Unsorted).
    - `Minis` itself classifies to nothing, so it has no row. Each child of an unmatched set is tried.
  - **`tests/test_seed_store.py`:**
    - `test_scan_proposes_tree_and_folders`: every tree node is a category proposal with `source == "taxonomy"`; folder rows exist; and `scan()["folders"] == {"mapped": ..., "unsorted": 1}`.
    - `test_scan_retires_untouched_old_proposals`: seed one `source: "curated"`, role `set` proposal untouched and one edited. After the scan, the untouched one is gone and the edited one stays.
    - `test_rescan_keeps_folder_remap`: re-map `Minis/Odd Thing` to Heroes with `edit(parent_id=...)`, re-scan, and the mapping holds.
    - `test_category_for_path_uses_folders`:
      - Confirm Undead and apply. `category_for_path("Monsters/Undead/Skeleton A")` is the Undead Category id when the Skeleton creature is unconfirmed.
      - With Undead also unconfirmed, it falls back to the nearest confirmed ancestor, or gives None.
    - Update the older category tests (rename, merge, drop-in-use, add_category) to use tree-node proposals. Keep their assertions about behaviour.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement `map_curated`.**
  - **Folders** are directories that hold mesh paths. "Files" counts mesh paths beneath a folder.
  - **The walk** goes from each top-level folder F, depth ≤ 4:

    ```
    visit(F, inherited_node):
      m = taxonomy.classify(name(F))
      node = m.path if m else None
      if node is a creature container (Miniatures/Creatures or a child of it) and F has child folders:
          if node: emit folder row F -> node
          for child C: creature_or_container(C, node or inherited_node or "Miniatures/Creatures")
      elif node and not taxonomy.is_leaf(node) and F has child folders:
          emit row F -> node; for child C whose classify lands under node: visit(C, node)
      elif node: emit row F -> node
      elif F has child folders: for child C: visit(C, inherited_node)
      else: emit row F -> inherited_node (None = Unsorted)

    creature_or_container(C, family):
      m = classify(name(C))
      if C has >= 2 child folders and no meshes directly in C:
          # a container: a family folder ("Undead") or a habitat ("Marshland")
          fam = m.path if m and m.path is a family node (child of Miniatures/Creatures) and name(C) normalizes to the node's name or a keyword else None
          if fam: emit row C -> fam
          for grandchild G: creature_or_container(G, fam or family)
      else:
          fam = m.path if m and m.path is a family node else family
          name = creature_name(C)  # M4 clean_creature_name, then the trailing-token strip below
          emit creature (fam, name) holding C, and row C -> that creature
    ```

  - **Merging creatures:** to merge "Skeleton A" and "Skeleton B", strip a single trailing letter or number token from the cleaned name when the name has more than one word (giving "Skeleton"). Creatures with equal keys under one family merge, holding all their folders.
- [ ] **Step 4: Implement the store changes.**
  - **`scan`:**
    - loads `load_taxonomy(config.curated.keywords)`;
    - upserts tree-node proposals (role `set` for top level, `group` otherwise; `data.keywords` = node keywords; `source: "taxonomy"`) and creature proposals (role `creature`, `data.keywords = [name]`, `source: "curated"`);
    - upserts folder rows (`kind="folder"`, `key` = path, `name` = last segment, `data = {files, pick: target_key, phrase}`);
    - sets `parent_id` from `target_key` only when the row is not edited;
    - deletes untouched `source: "curated"` proposals with role `set` or `group`.
    - The review-state rules from M4 apply: untouched rows are refreshed, and reviewed rows keep name, status and parent.
  - **`category_for_path`:** walk folder rows by deepest prefix match to their `parent_id` category, then follow the M4 confirmed-ancestor fallback.
  - **`category_tree`:** confirmed categories with `folders` (the paths of the folder rows mapped to them) and `files` (the sum of those rows).
  - **`report`:** `by_set` is keyed by the top-level node name, plus `folders: {mapped, unsorted}`.
  - **Withdrawing:** `_withdraw_categories` ignores folder rows.
- [ ] **Step 5: Run `uv run pytest -q` until it passes, then commit:** `feat: seed scan maps curated folders onto the built-in tree`.

### Task 3: Keywords, keyword rules and the keyword suggestion

**Files:**
- Modify: `src/haversack/seed/store.py` (`keywords`, `edit`, `apply_confirmed`), `src/haversack/intake/builtin_rules.toml`, `src/haversack/intake/suggest.py`
- Test: `tests/test_seed_store.py`, `tests/test_curated_suggest.py`

**Interfaces:**
- Consumes: Task 1's `KeywordMatcher` and Task 2's proposal data (`data.keywords`).
- Produces:
  - `keywords(row) -> list[str]`: `data.keywords` + `data.extra_keywords`, minus `data.removed_keywords`, in order, without repeats.
  - `edit(..., add_keyword: str | None = None, remove_keyword: str | None = None)`: categories only.
  - `apply_confirmed()["categories"]["keyword_rules"]`: the count of rules created or updated.
  - Suggestion rule op `category_keyword`.

- [ ] **Step 1: Write the failing tests.**
  - **`test_keyword_edits`:** add "bonewalker" to Undead and remove "mummy". `keywords(row)` has "bonewalker" and no "mummy". A re-scan keeps both edits.
  - **`test_apply_writes_keyword_rules`:**
    - Confirm Undead and apply: one enabled `category_keyword` seed rule named `seed-category-miniatures/creatures/undead`, with the applied `category_id` and the keywords.
    - Apply twice: still one rule.
    - Drop Undead and apply: the rule is disabled.
  - **In `tests/test_curated_suggest.py`:**
    - `test_keyword_suggestion_for_downloads_candidate`: a candidate in a non-curated scope, folder `Downloads/Zombie Horde`, with Undead confirmed and applied, gets a `category` suggestion with the `category-keyword` rule id, confidence 0.4, and explanation `Category "Undead" from the word "zombie"`.
    - `test_keyword_never_uses_ancestors`: folder `Downloads/Zombie Release/Knight` gives no Undead suggestion from the ancestor.
    - `test_keyword_unconfirmed_never_suggests`: Undead proposed but not confirmed gives no suggestion.
    - `test_curated_beats_keyword`: a curated candidate gets only the `category-curated` suggestion.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - **`apply_confirmed`:** after placing categories, for each confirmed category whose `keywords(row)` is non-empty, upsert a Rule (`kind="category_keyword"`, `origin="seed"`, matched by `$.name`), enabled, with payload `{"name": f"seed-category-{row.key}", "category_id": row.applied_id, "keywords": keywords(row)}`. Disable every other enabled seed `category_keyword` rule.
  - **`suggest.py`:**
    - `_keyword_category(session, rules, name, folder, ids) -> Draft | None` builds a `KeywordMatcher` over `rules.category_keywords` payloads whose `category_id` row exists.
    - It tries the model name, then the last segment of the model's own folder.
    - Explanation: `f'Category "{cat.name}" from the word "{phrase}"'`.
    - It is called in `suggest_for` after `_curated_category`, only when that returned None. It runs whether or not `config` is given.
- [ ] **Step 4: Run `uv run pytest -q` until it passes, then commit:** `feat: category keyword rules and suggestion`.

### Task 4: API and Seed page

**Files:**
- Modify: `src/haversack/api/schemas.py`, `src/haversack/api/seed.py`, `frontend/src/api/schema.d.ts` (regenerate with the repo's openapi-typescript script), `frontend/src/pages/Seed.tsx`
- Test: `tests/test_seed_api.py`, `frontend/src/pages/Seed.test.tsx`

**Interfaces:**
- **`SeedProposalOut`:**
  - `kind` gains `"folder"`;
  - new fields `keywords: list[str]` (categories) and `pick: str | None` (folders: the classifier's node key);
  - for categories, `folders` is the mapped folder paths.
- **`SeedEditIn`** gains `add_keyword` and `remove_keyword`.
- **`GET /api/seed/proposals?kind=folder`** lists folder rows.
- **`SeedScanOut`** gains `folders`.

- [ ] **Step 1: Write the failing tests.**
  - **API tests:**
    - `kind=folder` lists rows;
    - PATCH a folder with `parent_id` re-maps it, and a non-category parent gives 422;
    - PATCH a category with `add_keyword` returns it in `keywords`.
  - **Vitest:**
    - the categories panel shows a category's keywords and folder count;
    - the Unsorted section lists unmapped folders;
    - **Map to…** on an Unsorted folder sends `PATCH {parent_id}`;
    - **Keywords…** adds and removes a keyword.
- [ ] **Step 2: Run them and see them fail.**
- [ ] **Step 3: Implement.**
  - **Categories panel:** each category row shows keyword chips (with × to remove, and an input to add) and its mapped folders, collapsed with a count.
  - **Unsorted section:** placed above the tree, listing unmapped folders, each with its file count and **Map to…**, which reuses `CategoryPicker` over category proposals, not applied Categories.
  - **Re-mapping:** mapped folders, in a category's expanded list, have **Map to…** too.
  - **Creators panel:** unchanged.
- [ ] **Step 4: Run `uv run pytest -q` and `npm --prefix frontend test -- --run` until they pass, then commit:** `feat: seed page folders, unsorted and keywords`.

---

## Deploy (controller, after merge)

1. Back up the DB, then pull and restart as usual.
2. Write `/data/taxonomy-local.toml` on the NAS with the product, franchise and character keywords from the spike. It is never committed.
3. Add `keywords = "/data/taxonomy-local.toml"` under `[curated]` in `/data/haversack.toml`, after backing up the file.
4. Run `haversack seed scan`, then `haversack seed report`. Check that:
   - the old proposals are gone;
   - most curated folders are mapped;
   - the Unsorted count is small.
5. Hashing has finished (`/data/hash-all-m4.log` ends `EXIT=0`), so grouping and resuggest follow once the owner applies the seed.
