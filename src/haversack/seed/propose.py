"""Pure proposers for the curated-folder import: curated folders mapped onto the built-in tree, and
creator candidates from paths."""

import re
from collections import Counter
from dataclasses import dataclass

from haversack.intake.analyze import Analyzer, humanize
from haversack.intake.normalize import make_key, normalize_segment
from haversack.intake.rules import RuleSet
from haversack.seed.taxonomy import Taxonomy, normalize

_THUMBNAIL = re.compile(r"(?i)^product[ _]thumbnails?_([^_]+)_")
_SOURCE_ORDER = {"pattern": 0, "thumbnail": 1, "release-parent": 2}


@dataclass(frozen=True)
class FolderCandidate:
    path: str  # relative to the curated prefix
    files: int  # mesh paths beneath it
    target_key: str | None  # the category proposal key it maps to; None = Unsorted
    phrase: str | None  # the keyword phrase that placed it, if a keyword did


@dataclass(frozen=True)
class CreatureCandidate:
    key: str  # <family key>/<make_key(name)>
    name: str
    parent_key: str  # the family (or Miniatures/Creatures) node key
    folders: tuple[str, ...]
    files: int


@dataclass(frozen=True)
class CreatorCandidate:
    key: str
    name: str
    spellings: tuple[str, ...]
    folders: int
    files: int
    examples: tuple[str, ...]
    source: str


_CAMEL = re.compile(r"(?<=[a-z])(?=[A-Z])")
_LEAD_NOISE = {"dd", "d&d", "dnd"}
_TRAIL_NOISE = {"files", "file"}
_DATE_LED = re.compile(r"^(19|20)\d{2}[-_. ]?(0[1-9]|1[0-2])(?!\d)")


def clean_creature_name(display: str, key: str = "") -> str:
    """Tidy a folder's model name: split camelCase, drop DD/files/number noise, title-case lowercase words.

    Local to the seed proposer (the global normalizer is untouched). Never returns an empty name.
    """
    fallback = display.strip() or humanize(key)
    words = [w for t in re.split(r"[\s_\-]+", display) if t for w in _CAMEL.split(t) if w]
    if len(words) > 1 and words[0].lower() in _LEAD_NOISE:
        words = words[1:]
    if len(words) > 1 and words[-1].lower() in _TRAIL_NOISE:
        words = words[:-1]
    if len(words) > 1 and words[-1].isdigit():
        words = words[:-1]
    if not words:
        return fallback
    return " ".join(w[:1].upper() + w[1:] if w.islower() else w for w in words)


CREATURES = "Miniatures/Creatures"
_MAX_DEPTH = 4
_TRAIL_TOKEN = re.compile(r"^(?:[A-Za-z]|\d+)$")


def node_key(path: str) -> str:
    """A tree node's proposal key: `make_key` of each segment, joined by "/"."""
    return "/".join(make_key(seg) for seg in path.split("/"))


_VARIANT_NOISE = re.compile(
    r"(?i)^(?:\d+|[a-z]|lv|lvl|level|l\d+|lvl?\d+|level\d+|stls?|obj|3mf|files?|images?|renders?|pre|presupported"
    r"|supported|unsupported"
    r"|tiny|small|medium|large|huge|gargantuan)$")


def base_words(display: str, key: str = "") -> list[str]:
    """A model folder's name with variant noise removed: numbers, single letters, level tags ("LvL2"),
    format words ("stls", "obj"), support and size words. Empty when the name is only noise ("A", "obj")."""
    words = (w.strip("()[]{}.,") for w in clean_creature_name(display, key).split())
    return [w for w in words if w and not _VARIANT_NOISE.match(w)]


def creature_name(display: str, key: str = "") -> str:
    """The folder's base words ("Air_Elemental_LvL2_Stls" -> "Air Elemental"), so variants merge; when the
    name is only noise, `clean_creature_name` with a single trailing letter or number token dropped."""
    base = base_words(display, key)
    if base:
        return " ".join(base)
    name = clean_creature_name(display, key)
    words = name.split()
    if len(words) > 1 and _TRAIL_TOKEN.match(words[-1]):
        name = " ".join(words[:-1])
    return name


def map_curated(
    paths: list[str], taxonomy: Taxonomy, rules: RuleSet,
) -> tuple[list[FolderCandidate], list[CreatureCandidate]]:
    """Map curated folders onto the built-in tree. Each top-level folder is classified by its own name;
    a match maps it whole, otherwise its children are tried the same way. Under a creature node
    ("Monsters"), child folders are named creatures, family folders ("Undead") or habitat folders
    ("Marshland", no row of its own). Only a folder's own name is ever classified."""
    analyzer = Analyzer(rules, lambda _id: None)
    kids: dict[str, set[str]] = {}
    direct: set[str] = set()  # folders holding a file directly
    files: Counter[str] = Counter()
    for p in paths:
        dirs = p.strip("/").split("/")[:-1]
        if not dirs:
            continue
        direct.add("/".join(dirs))
        for i in range(len(dirs)):
            folder = "/".join(dirs[: i + 1])
            kids.setdefault("/".join(dirs[:i]), set()).add(folder)
            files[folder] += 1

    def name(folder: str) -> str:
        return folder.rsplit("/", 1)[-1]

    def depth(folder: str) -> int:
        return folder.count("/") + 1

    def children(folder: str) -> list[str]:
        return sorted(kids.get(folder, ()))

    def parent_of(path: str) -> str | None:
        node = taxonomy.nodes.get(path)
        return node.parent if node is not None else None

    def is_family(path: str) -> bool:
        return parent_of(path) == CREATURES

    def names_node(text: str, path: str) -> bool:
        node = taxonomy.nodes[path]
        words = normalize(text)
        return words == normalize(node.name) or any(words == normalize(k) for k in node.keywords)

    rows: list[FolderCandidate] = []
    found: dict[str, dict] = {}
    node_keys = {node_key(p) for p in taxonomy.nodes}

    def row(folder: str, key: str | None, phrase: str | None) -> None:
        rows.append(FolderCandidate(folder, files[folder], key, phrase))

    def visit(folder: str, inherited: str | None) -> None:
        m = taxonomy.classify(name(folder))
        node, phrase = m if m else (None, None)
        sub = children(folder) if depth(folder) < _MAX_DEPTH else []
        if node is not None and is_family(node) and sub and noise_only(sub):
            creature_or_container(folder, node)  # one model packaged in "files"/"images" sub-folders
        elif node is not None and (node == CREATURES or is_family(node)) and sub:
            row(folder, node_key(node), phrase)
            for child in sub:
                creature_or_container(child, node)
        elif node is not None and not taxonomy.is_leaf(node) and sub:
            row(folder, node_key(node), phrase)
            for child in sub:
                cm = taxonomy.classify(name(child))
                if cm and cm[0].startswith(node + "/"):
                    visit(child, node)
        elif node is not None:
            row(folder, node_key(node), phrase)
        elif sub:
            if folder in direct:  # loose files beside the child folders
                row(folder, node_key(inherited) if inherited else None, None)
            for child in sub:
                visit(child, inherited)
        else:
            row(folder, node_key(inherited) if inherited else None, None)

    def variants_of_one(named: list[str]) -> bool:
        """Child folders that are versions of one model: every base name is empty ("A", "obj") or they
        all start with the same word ("Tentacle Rock", "Tentacle Rock Angry")."""
        bases = []
        for c in named:
            seg = analyzer.seg(name(c), None, "")
            bases.append(base_words(seg.display, seg.key))
        firsts = {b[0].lower() for b in bases if b}
        return len(firsts) <= 1

    def noise_only(folders: list[str]) -> bool:
        """Every folder's name is only variant or packaging noise ("files", "images", "A", "obj")."""
        for c in folders:
            seg = analyzer.seg(name(c), None, "")
            if base_words(seg.display, seg.key):
                return False
        return True

    def creature_or_container(folder: str, family: str) -> None:
        m = taxonomy.classify(name(folder))
        path, phrase = m if m else (None, None)
        named = [c for c in children(folder) if analyzer.seg(name(c), None, "").role == "name"]
        if path and is_family(path) and normalize(name(folder)) == normalize(taxonomy.nodes[path].name):
            row(folder, node_key(path), phrase)  # a family's own folder ("Monstrosities"), loose files and all
            if depth(folder) < _MAX_DEPTH:
                for child in named:
                    creature_or_container(child, path)
            return
        if (len(named) >= 2 and folder not in direct and depth(folder) < _MAX_DEPTH
                and not variants_of_one(named)):
            fam = path if path and is_family(path) and names_node(name(folder), path) else None
            if fam:
                row(folder, node_key(fam), phrase)
            for child in named:
                creature_or_container(child, fam or family)
            return
        own = path is not None and is_family(path)
        fam = path if own else family
        seg = analyzer.seg(name(folder), None, "")
        cname = creature_name(seg.display, seg.key)
        if not make_key(cname) or not base_words(seg.display, seg.key):  # "files", "A": never a creature
            row(folder, node_key(fam), phrase if own else None)
            return
        key = f"{node_key(fam)}/{make_key(cname)}"
        if key in node_keys:  # a creature never takes a tree node's key: the folder maps to the node
            row(folder, key, phrase if own else None)
            return
        c = found.setdefault(key, {"name": cname, "parent": node_key(fam), "folders": []})
        c["folders"].append(folder)
        row(folder, key, phrase if own else None)

    for top in children(""):
        visit(top, None)

    creatures = [
        CreatureCandidate(key, c["name"], c["parent"], tuple(sorted(c["folders"])), sum(files[f] for f in c["folders"]))
        for key, c in sorted(found.items())
    ]
    return sorted(rows, key=lambda r: r.path), creatures


def propose_creators(
    paths: list[str], rules: RuleSet, min_folders: int = 2, min_files: int = 3,
) -> list[CreatorCandidate]:
    patterns = [e.regex for e in rules.normalize if e.value == "creator_pattern" and e.regex is not None]
    # key -> {source -> set(folder ids)}, plus spellings
    found: dict[str, dict] = {}

    def hit(name: str, source: str, folder_id: str) -> None:
        name = " ".join(name.replace("_", " ").split()) if source == "thumbnail" else name.strip()
        key = make_key(name)
        if not key:
            return
        c = found.setdefault(key, {"spellings": Counter(), "ids": {}})
        ids = c["ids"].setdefault(source, set())
        if folder_id not in ids:
            c["spellings"][name] += 1
            ids.add(folder_id)

    split = [p.strip("/").split("/") for p in paths if p.strip("/")]
    seen_folders: set[str] = set()
    folder_files: dict[str, set[str]] = {}  # folder -> distinct file paths beneath it
    dated_children: dict[str, dict[str, bool]] = {}
    for parts in split:
        *dirs, fname = parts
        path = "/".join(parts)
        m = _THUMBNAIL.match(fname)
        if m:
            hit(m.group(1), "thumbnail", path)
        for i, seg in enumerate(dirs):
            folder = "/".join(dirs[: i + 1])
            folder_files.setdefault(folder, set()).add(path)
            if folder in seen_folders:
                continue
            seen_folders.add(folder)
            if i >= 1:
                parent = "/".join(dirs[:i])
                dated_children.setdefault(parent, {})[folder] = (
                    normalize_segment(seg, rules).date_hint is not None or bool(_DATE_LED.match(seg)))
            for rx in patterns:
                pm = rx.match(seg)
                if pm and pm.groupdict().get("name"):
                    hit(pm.group("name"), "pattern", folder)
                    break

    # release-parent: a folder whose child folders are mostly date-led (>=2 and >=50%) is the creator;
    # the dated children are the folders counted.
    for parent, kids in dated_children.items():
        dated = [f for f, is_dated in kids.items() if is_dated]
        if len(dated) >= 2 and len(dated) * 2 >= len(kids):
            for f in dated:
                hit(parent.rsplit("/", 1)[-1], "release-parent", f)

    out = []
    for key, c in found.items():
        ids = set().union(*c["ids"].values())
        files = set(c["ids"].get("thumbnail", ()))  # a thumbnail id is the file itself, the others are folders
        for src in ("pattern", "release-parent"):
            for folder in c["ids"].get(src, ()):
                files |= folder_files[folder]
        if len(ids) < min_folders and len(files) < min_files:
            continue
        source = min(c["ids"], key=_SOURCE_ORDER.__getitem__)
        spellings = c["spellings"]
        name = sorted(spellings, key=lambda s: (-spellings[s], s))[0]
        out.append(CreatorCandidate(
            key, name, tuple(sorted(spellings)), len(ids), len(files), tuple(sorted(ids))[:3], source))
    return sorted(out, key=lambda c: c.key)
