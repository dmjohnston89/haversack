"""Pure proposers for the curated-folder import: a category tree and creator candidates from paths."""

import re
from collections import Counter
from dataclasses import dataclass

from haversack.intake.analyze import Analyzer, humanize
from haversack.intake.normalize import make_key, normalize_segment
from haversack.intake.rules import RuleSet

_THUMBNAIL = re.compile(r"(?i)^product[ _]thumbnails?_([^_]+)_")
_SOURCE_ORDER = {"pattern": 0, "thumbnail": 1, "release-parent": 2}


@dataclass(frozen=True)
class CategoryCandidate:
    key: str
    name: str
    role: str  # set | group | creature
    parent_key: str | None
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


def propose_categories(paths: list[str], rules: RuleSet) -> list[CategoryCandidate]:
    analyzer = Analyzer(rules, lambda _id: None)

    def model(raw: str, clean: bool = True) -> tuple[str, str]:
        seg = analyzer.seg(raw, None, "")
        name = clean_creature_name(seg.display, seg.key) if clean else seg.display or humanize(seg.key)
        return make_key(name), name

    split = sorted(p.strip("/").split("/") for p in paths if p.strip("/"))
    # (set, second) -> child folders that hold files (name-like only); files sitting directly in second
    folder_children: dict[tuple[str, str], set[str]] = {}
    direct_files: set[tuple[str, str]] = set()
    for parts in split:
        if len(parts) == 3:
            direct_files.add((parts[0], parts[1]))
        elif len(parts) >= 4 and analyzer.seg(parts[2], None, "").role == "name":
            folder_children.setdefault((parts[0], parts[1]), set()).add(model(parts[2])[0])

    acc: dict[str, dict] = {}

    def add(key: str, name: str, role: str, parent: str | None, folder: str) -> None:
        c = acc.setdefault(key, {"name": name, "role": role, "parent": parent, "folders": set(), "files": 0})
        c["folders"].add(folder)
        c["files"] += 1

    for parts in split:
        if len(parts) < 2:
            continue
        set_key, set_name = model(parts[0], clean=False)
        add(set_key, set_name, "set", None, parts[0])
        if set_key != "monsters" or len(parts) < 3:
            continue
        second = (parts[0], parts[1])
        is_group = len(folder_children.get(second, ())) >= 2 and second not in direct_files
        second_key, second_name = model(parts[1])
        if not is_group:
            add(f"{set_key}/{second_key}", second_name, "creature", set_key, f"{parts[0]}/{parts[1]}")
            continue
        group_key = f"{set_key}/{second_key}"
        add(group_key, second_name, "group", set_key, f"{parts[0]}/{parts[1]}")
        if len(parts) >= 4 and analyzer.seg(parts[2], None, "").role == "name":
            ck, cn = model(parts[2])
            add(f"{group_key}/{ck}", cn, "creature", group_key, f"{parts[0]}/{parts[1]}/{parts[2]}")

    return [
        CategoryCandidate(key, c["name"], c["role"], c["parent"], tuple(sorted(c["folders"])), c["files"])
        for key, c in sorted(acc.items())
    ]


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
