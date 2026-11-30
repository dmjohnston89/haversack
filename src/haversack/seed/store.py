"""Seed proposals in the database: scan (upsert keeping the owner's review), edit, apply, tree and report.

Only `apply_confirmed` writes Category / Creator / CreatorAlias / Rule rows, and only for confirmed proposals.
"""

import logging
import re
from collections.abc import Callable, Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import (
    Category, Creator, CreatorAlias, Location, ModelCategory, Rule, SeedProposal, SourceRoot,
)
from haversack.intake.normalize import make_key
from haversack.intake.rules import RuleSet, active_rules
from haversack.seed.propose import map_curated, node_key, propose_creators
from haversack.seed.taxonomy import Taxonomy, load_taxonomy

KINDS = ("category", "creator", "folder")
STATUSES = ("proposed", "confirmed", "dropped", "merged")
ROLES = ("set", "group", "creature")
CATEGORY_FILE_KINDS = ("mesh", "slicer_project", "sliced")
CREATOR_FILE_KINDS = (*CATEGORY_FILE_KINDS, "image")  # images for product-thumbnail names
CREATOR_ROOT_KINDS = ("library", "consolidated")
PATH_SEP = " › "
_CHUNK = 900
RETIRED_ROLES = ("set", "group", "creature")  # untouched curated proposals of these roles go on scan

log = logging.getLogger(__name__)


class NotFound(LookupError):
    """No seed proposal with that id."""


# --- inputs ------------------------------------------------------------------------------------


def _live():
    return (Location.missing.is_(False), Location.is_leftover.is_(False))


def _path(loc) -> str:
    """A Location's (or a row with its rel_path and member_path) path, archive members under their archive."""
    return loc.rel_path + (f"/{loc.member_path}" if loc.member_path else "")


def _curated_locations(session: Session, config: Config, kinds: Iterable[str]) -> list[tuple]:
    """Live curated Locations of `kinds` (as rows of file_id, rel_path, member_path, not full objects),
    each with its path relative to the curated prefix."""
    cur = config.curated
    if cur is None:
        return []
    root_id = session.scalar(select(SourceRoot.id).where(SourceRoot.name == cur.root))
    if root_id is None:
        return []
    q = (
        select(Location.file_id, Location.rel_path, Location.member_path)
        .where(Location.root_id == root_id, Location.kind.in_(tuple(kinds)), *_live())
    )
    if cur.prefix:
        q = q.where(Location.rel_path.startswith(cur.prefix + "/", autoescape=True))
    cut = len(cur.prefix) + 1 if cur.prefix else 0
    return [(row, _path(row)[cut:]) for row in session.execute(q.order_by(Location.id))]


def _creator_paths(session: Session) -> list[str]:
    """Paths of the live library/consolidated files the creator proposer reads (columns only: this runs in
    the web process over every such root)."""
    q = (
        select(Location.rel_path, Location.member_path)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(SourceRoot.kind.in_(CREATOR_ROOT_KINDS), Location.kind.in_(CREATOR_FILE_KINDS), *_live())
        .order_by(Location.id)
    )
    return [_path(row) for row in session.execute(q)]


# --- scan --------------------------------------------------------------------------------------


def _untouched(row: SeedProposal) -> bool:
    return row.status == "proposed" and not row.edited


def _taxonomy(config: Config) -> tuple[Taxonomy, str | None]:
    """The built-in tree plus the local keywords file, and how the file went: None when none is configured,
    "ok", or "skipped: <reason>" (an unreadable or malformed file is logged and skipped)."""
    extra = config.curated.keywords if config.curated is not None else None
    if extra is None:
        return load_taxonomy(None), None
    try:
        return load_taxonomy(extra), "ok"
    except Exception as exc:  # noqa: BLE001 - a bad local file must not break the scan
        log.warning("keywords file %s skipped (%s: %s); using the built-in keywords only",
                    extra, type(exc).__name__, exc)
        return load_taxonomy(None), f"skipped: {extra}: {type(exc).__name__}: {exc}"


def _retire(session: Session, doomed: list[SeedProposal]) -> None:
    """Delete `doomed` proposals; rows under them move to their nearest surviving ancestor."""
    if not doomed:
        return
    gone = {r.id: r for r in doomed}

    def survivor(pid: int | None) -> int | None:
        seen: set[int] = set()
        while pid in gone and pid not in seen:
            seen.add(pid)
            pid = gone[pid].parent_id
        return pid if pid not in gone else None

    for row in session.scalars(select(SeedProposal).where(SeedProposal.parent_id.in_(list(gone)))).all():
        if row.id not in gone:
            row.parent_id = survivor(row.parent_id)
    for row in doomed:
        row.parent_id = None
    session.flush()
    for row in doomed:
        session.delete(row)
    session.flush()


def scan(session: Session, config: Config) -> dict:
    """Propose categories (the built-in tree, plus creatures from the curated folders), map curated folders
    onto them (`folder` rows), and propose creators (from library/consolidated roots); upsert all by
    (kind, key). Reviewed rows (edited, or no longer `proposed`) keep their review state (name, status,
    parent); only their data is refreshed. Untouched curated categories and folders the scan no longer
    finds are deleted, which retires the proposals of the old folder-derived scheme."""
    if config.curated is None:
        raise ValueError("no [curated] section in the config")
    rules = active_rules(session)
    taxonomy, keywords_file = _taxonomy(config)
    existing = {(r.kind, r.key): r for r in session.scalars(select(SeedProposal))}
    out = {"categories": {"new": 0, "kept": 0}, "creators": {"new": 0, "kept": 0},
           "folders": {"mapped": 0, "unsorted": 0}, "keywords_file": keywords_file}

    # categories: the tree's nodes, then curated creatures
    paths = [p for _, p in _curated_locations(session, config, CATEGORY_FILE_KINDS)]
    folder_cands, creature_cands = map_curated(paths, taxonomy, rules)
    found: list[tuple[str, str, str, str | None, dict, str]] = [
        (node_key(path), node.name, "set" if node.parent is None else "group",
         node_key(node.parent) if node.parent else None, {"keywords": list(node.keywords)}, "taxonomy")
        for path, node in taxonomy.nodes.items()
    ]
    found += [
        (c.key, c.name, "creature", c.parent_key,
         {"keywords": [c.name], "folders": list(c.folders), "files": c.files}, "curated")
        for c in creature_cands
    ]
    parents: list[tuple[SeedProposal, str | None]] = []
    for key, name, role, parent_key, fresh, source in found:
        row = existing.get(("category", key))
        if row is None:
            row = SeedProposal(kind="category", key=key, name=name, role=role, status="proposed",
                               data={**fresh, "source": source}, edited=False)
            session.add(row)
            existing[("category", key)] = row
            out["categories"]["new"] += 1
            parents.append((row, parent_key))
        else:
            out["categories"]["kept"] += 1
            if _untouched(row):
                row.name, row.role = name, role
                row.data = {**(row.data or {}), **fresh, "source": source}
                parents.append((row, parent_key))
            else:
                row.data = {**(row.data or {}), **fresh}
    session.flush()
    for row, parent_key in parents:
        parent = existing.get(("category", parent_key)) if parent_key else None
        row.parent_id = parent.id if parent is not None else None

    # folders: mapped to their category; a re-mapped (edited) folder keeps its mapping
    for f in folder_cands:
        fresh = {"files": f.files, "pick": f.target_key, "phrase": f.phrase}
        target = existing.get(("category", f.target_key)) if f.target_key else None
        row = existing.get(("folder", f.path))
        if row is None:
            row = SeedProposal(kind="folder", key=f.path, name=f.path.rsplit("/", 1)[-1], status="proposed",
                               data=fresh, edited=False)
            session.add(row)
            existing[("folder", f.path)] = row
        if not row.edited:
            row.name, row.data = f.path.rsplit("/", 1)[-1], fresh
            row.parent_id = target.id if target is not None else None
        else:
            row.data = {**(row.data or {}), **fresh}
    session.flush()

    # retire what the scan no longer finds, unless the owner reviewed it
    produced_folders = {f.path for f in folder_cands}
    _retire(session, [r for (kind, key), r in existing.items()
                      if kind == "folder" and key not in produced_folders and not r.edited])
    produced = {key for key, *_ in found}
    merge_targets = set(session.scalars(select(SeedProposal.merged_into_id).where(
        SeedProposal.merged_into_id.is_not(None))))
    _retire(session, [
        r for (kind, key), r in existing.items()
        if kind == "category" and key not in produced and _untouched(r) and r.role in RETIRED_ROLES
        and (r.data or {}).get("source") == "curated" and r.id not in merge_targets and r.applied_id is None
    ])
    for f in folder_cands:
        row = existing[("folder", f.path)]
        out["folders"]["mapped" if row.parent_id is not None else "unsorted"] += 1

    # creators
    by_key: dict[str, Creator] = {}
    for creator in session.scalars(select(Creator).order_by(Creator.id)):
        by_key.setdefault(make_key(creator.name), creator)
    found = [
        (c.key, c.name, {"spellings": list(c.spellings), "folders": c.folders, "files": c.files, "examples": list(c.examples)}, c.source)
        for c in propose_creators(_creator_paths(session), rules)
    ]
    mined = {key for key, *_ in found}
    found += [  # existing creators are listed (as confirmed) even when no folder names them
        (key, creator.name, {"spellings": [creator.name], "folders": 0, "files": 0, "examples": []}, "existing")
        for key, creator in by_key.items() if key and key not in mined
    ]
    for key, name, fresh, source in found:
        match = by_key.get(key)
        row = existing.get(("creator", key))
        if row is None or _untouched(row):
            if row is None:
                row = SeedProposal(kind="creator", key=key, status="proposed", data={}, edited=False)
                session.add(row)
                existing[("creator", key)] = row
                out["creators"]["new"] += 1
            else:
                out["creators"]["kept"] += 1
            row.name = match.name if match is not None else name
            row.data = {**(row.data or {}), **fresh, "source": "existing" if match is not None else source}
            if match is not None:
                row.status, row.applied_id = "confirmed", match.id
        else:
            out["creators"]["kept"] += 1
            row.data = {**(row.data or {}), **fresh}
    session.flush()
    return out


# --- edit --------------------------------------------------------------------------------------


def _get(session: Session, proposal_id: int) -> SeedProposal:
    row = session.get(SeedProposal, proposal_id)
    if row is None:
        raise NotFound(f"no seed proposal {proposal_id}")
    return row


def _target(session: Session, target_id: int, what: str) -> SeedProposal:
    row = session.get(SeedProposal, target_id)
    if row is None:
        raise ValueError(f"{what}: no seed proposal {target_id}")
    return row


def _ancestors(session: Session, row: SeedProposal) -> Iterable[SeedProposal]:
    seen: set[int] = set()
    current = session.get(SeedProposal, row.parent_id) if row.parent_id is not None else None
    while current is not None and current.id not in seen:
        seen.add(current.id)
        yield current
        current = session.get(SeedProposal, current.parent_id) if current.parent_id is not None else None


def spellings(row: SeedProposal) -> list[str]:
    """Mined spellings plus the ones the owner added, in that order, without repeats."""
    data = row.data or {}
    return list(dict.fromkeys([*data.get("spellings", []), *data.get("extra_spellings", [])]))


def keywords(row: SeedProposal) -> list[str]:
    """A category's keywords: the scanned ones plus the owner's additions, minus removals, without repeats."""
    data = row.data or {}
    removed = {k.lower() for k in data.get("removed_keywords", [])}
    both = [*data.get("keywords", []), *data.get("extra_keywords", [])]
    return [k for k in dict.fromkeys(both) if k.lower() not in removed]


def edit(
    session: Session,
    proposal_id: int,
    *,
    name: str | None = None,
    status: str | None = None,
    role: str | None = None,
    parent_id: int | None = ...,  # type: ignore[assignment]  # ... = leave unchanged; None = top level
    merged_into_id: int | None = None,
    add_spelling: str | None = None,
    add_keyword: str | None = None,
    remove_keyword: str | None = None,
) -> SeedProposal:
    """Apply the owner's edit. Any edit of a `proposed` entry confirms it unless a status is given."""
    row = _get(session, proposal_id)
    if row.kind == "folder" and any(
            v is not None for v in (name, status, role, merged_into_id, add_spelling, add_keyword, remove_keyword)):
        raise ValueError("a folder can only be re-mapped (parent_id)")
    if status is not None and status not in STATUSES:
        raise ValueError(f"unknown status {status!r}")
    if status == "merged" and merged_into_id is None:
        raise ValueError("merging needs merged_into_id")
    if merged_into_id is not None and status not in (None, "merged"):
        raise ValueError("merged_into_id cannot go with another status")
    changed = False
    if name is not None:
        if not name.strip():
            raise ValueError("name is empty")
        row.name = name.strip()
        changed = True
    if role is not None:
        if row.kind != "category":
            raise ValueError("only categories have a role")
        if role not in ROLES:
            raise ValueError(f"unknown role {role!r}")
        row.role = role
        changed = True
    if parent_id is not ...:
        if row.kind not in ("category", "folder"):
            raise ValueError("only categories and folders have a parent")
        if parent_id is not None:
            parent = _target(session, parent_id, "parent_id")
            if parent.kind != "category":
                raise ValueError(f"a {row.kind}'s parent must be a category")
            if row.kind == "folder" and parent.status in ("dropped", "merged"):
                raise ValueError(f"cannot map a folder to a {parent.status} category")
            if row.kind == "category" and (
                    parent.id == row.id or any(a.id == row.id for a in _ancestors(session, parent))):
                raise ValueError("a category cannot sit under itself")
        row.parent_id = parent_id
        changed = True
    if add_spelling is not None:
        if row.kind != "creator":
            raise ValueError("only creators have spellings")
        spelling = " ".join(add_spelling.split())
        if not make_key(spelling):
            raise ValueError("spelling is empty")
        data = dict(row.data or {})
        if spelling not in spellings(row):
            data["extra_spellings"] = [*data.get("extra_spellings", []), spelling]
        row.data = data
        changed = True
    if add_keyword is not None or remove_keyword is not None:
        if row.kind != "category":
            raise ValueError("only categories have keywords")
        data = dict(row.data or {})
        if add_keyword is not None:
            word = " ".join(add_keyword.split())
            if not word:
                raise ValueError("keyword is empty")
            data["removed_keywords"] = [k for k in data.get("removed_keywords", []) if k.lower() != word.lower()]
            if word.lower() not in {k.lower() for k in data.get("keywords", [])}:
                if word.lower() not in {k.lower() for k in data.get("extra_keywords", [])}:
                    data["extra_keywords"] = [*data.get("extra_keywords", []), word]
        if remove_keyword is not None:
            word = " ".join(remove_keyword.split())
            if word and word.lower() not in {k.lower() for k in data.get("removed_keywords", [])}:
                data["removed_keywords"] = [*data.get("removed_keywords", []), word]
        row.data = data
        changed = True
    if merged_into_id is not None:
        if row.kind == "folder":
            raise ValueError("folders cannot be merged")
        target = _target(session, merged_into_id, "merged_into_id")
        if target.kind != row.kind:
            raise ValueError(f"cannot merge a {row.kind} into a {target.kind}")
        if target.id == row.id:
            raise ValueError("cannot merge an entry into itself")
        if target.status == "merged":
            raise ValueError("cannot merge into an entry that is itself merged")
        row.status, row.merged_into_id = "merged", target.id
        for other in session.scalars(select(SeedProposal).where(SeedProposal.merged_into_id == row.id)):
            other.merged_into_id = target.id  # keep merges one level deep
    elif status is not None:
        row.status, row.merged_into_id = status, None
    elif changed and row.status == "proposed" and row.kind != "folder":
        row.status = "confirmed"
    row.edited = True
    session.flush()
    return row


def add_category(session: Session, name: str, parent_id: int | None) -> SeedProposal:
    """A manual category (confirmed) under `parent_id`, or at the top level."""
    name = (name or "").strip()
    if not make_key(name):
        raise ValueError("name is empty")
    parent = None
    if parent_id is not None:
        parent = _target(session, parent_id, "parent_id")
        if parent.kind != "category":
            raise ValueError("a category's parent must be a category")
    base = f"{parent.key}/{make_key(name)}" if parent is not None else make_key(name)
    taken = set(session.scalars(select(SeedProposal.key).where(SeedProposal.kind == "category")))
    key, n = base, 2
    while key in taken:
        key, n = f"{base} {n}", n + 1
    row = SeedProposal(
        kind="category", key=key, name=name, role="set" if parent is None else "creature",
        parent_id=parent_id, status="confirmed", data={"folders": [], "files": 0, "source": "manual"}, edited=True,
    )
    session.add(row)
    session.flush()
    return row


# --- apply -------------------------------------------------------------------------------------


def _resolve(by_id: dict[int, SeedProposal], row: SeedProposal | None) -> SeedProposal | None:
    """Follow merges to the entry that stands for `row`."""
    seen: set[int] = set()
    while row is not None and row.status == "merged" and row.id not in seen:
        seen.add(row.id)
        row = by_id.get(row.merged_into_id) if row.merged_into_id is not None else None
    return row


def _confirmed_parent(by_id: dict[int, SeedProposal], row: SeedProposal) -> SeedProposal | None:
    """The nearest confirmed ancestor; a merged ancestor stands for its merge target."""
    seen = {row.id}
    pid = row.parent_id
    while pid is not None and pid not in seen:
        seen.add(pid)
        p = by_id.get(pid)
        if p is None:
            return None
        stand_in = _resolve(by_id, p)
        if stand_in is not None and stand_in.status == "confirmed" and stand_in.id != row.id:
            return stand_in
        pid = p.parent_id
    return None


def _ensure_alias(session: Session, creator: Creator, key: str) -> bool:
    """A seed CreatorAlias and creator_alias Rule for `key`, reusing what exists. True if an alias was added."""
    added = False
    alias = session.scalars(select(CreatorAlias).where(
        CreatorAlias.creator_id == creator.id, CreatorAlias.pattern == key, CreatorAlias.pattern_type == "exact",
    ).order_by(CreatorAlias.id)).first()
    if alias is None:
        alias = session.scalars(select(CreatorAlias).where(
            CreatorAlias.source == "seed", CreatorAlias.pattern == key, CreatorAlias.pattern_type == "exact",
        ).order_by(CreatorAlias.id)).first()
        if alias is not None:
            alias.creator_id = creator.id  # the seed alias moved to another creator
        else:
            session.add(CreatorAlias(creator_id=creator.id, pattern=key, pattern_type="exact", source="seed"))
            added = True
    payload = {"name": f"seed-alias-{key}", "pattern": key, "pattern_type": "exact", "creator": creator.name}
    rule = session.scalars(select(Rule).where(
        Rule.kind == "creator_alias", Rule.origin == "seed",
        func.json_extract(Rule.payload, "$.name") == payload["name"],
    ).order_by(Rule.id)).first()
    if rule is None:
        session.add(Rule(kind="creator_alias", origin="seed", enabled=True, payload=payload))
    elif rule.payload != payload or not rule.enabled:
        rule.payload, rule.enabled = payload, True
    session.flush()
    return added


def _withdraw_categories(session: Session, cats: dict[int, SeedProposal]) -> int:
    """Reconcile the Category rows of proposals no longer confirmed; returns how many were deleted.

    A merged entry's model links move to its target's Category, and its own Category goes. A dropped
    (or otherwise unconfirmed) entry's Category goes only if no model uses it; one in use stays, since
    the owner's assignments stand, but `category_tree` leaves it out."""
    deleted = 0
    for row in cats.values():
        if row.status == "confirmed" or row.applied_id is None:
            continue
        old = session.get(Category, row.applied_id)
        if old is None:
            row.applied_id = None
            continue
        target = _resolve(cats, row) if row.status == "merged" else None
        new_cat = target.applied_id if target is not None and target.status == "confirmed" else None
        if new_cat is not None:
            taken = set(session.scalars(select(ModelCategory.model_id).where(ModelCategory.category_id == new_cat)))
            for link in session.scalars(select(ModelCategory).where(ModelCategory.category_id == old.id)).all():
                if link.model_id not in taken:
                    session.add(ModelCategory(model_id=link.model_id, category_id=new_cat))
                session.delete(link)
            session.flush()
        elif session.scalar(select(func.count()).select_from(ModelCategory).where(
                ModelCategory.category_id == old.id)):
            continue  # dropped but in use: keep it
        # Child Categories move to the nearest surviving confirmed ancestor's Category.
        ancestor = _confirmed_parent(cats, row)
        fallback = new_cat if new_cat is not None else (ancestor.applied_id if ancestor is not None else None)
        owners = {r.applied_id: r for r in cats.values() if r.applied_id is not None}
        for child in session.scalars(select(Category).where(Category.parent_id == old.id)).all():
            owner = owners.get(child.id)
            parent = _confirmed_parent(cats, owner) if owner is not None else None
            child.parent_id = (parent.applied_id if parent is not None and parent.applied_id != old.id
                               else fallback)
        session.flush()
        session.delete(old)
        row.applied_id = None
        deleted += 1
    session.flush()
    return deleted


def _withdraw_aliases(session: Session, claimed: set[tuple[str, int]], names: dict[int, str]) -> tuple[int, int]:
    """Delete seed CreatorAliases and disable seed creator_alias Rules that no confirmed creator claims.
    Aliases and rules of other sources, and Creator rows, are never touched."""
    aliases = rules = 0
    for alias in session.scalars(select(CreatorAlias).where(CreatorAlias.source == "seed")).all():
        if (make_key(alias.pattern), alias.creator_id) not in claimed:
            session.delete(alias)
            aliases += 1
    claimed_rules = {(key, names[cid].lower()) for key, cid in claimed}
    for rule in session.scalars(select(Rule).where(
            Rule.kind == "creator_alias", Rule.origin == "seed", Rule.enabled.is_(True))).all():
        p = rule.payload or {}
        if (make_key(str(p.get("pattern", ""))), str(p.get("creator", "")).lower()) not in claimed_rules:
            rule.enabled = False
            rules += 1
    session.flush()
    return aliases, rules


def _sync_keyword_rules(session: Session, cats: dict[int, SeedProposal]) -> int:
    """One enabled seed `category_keyword` Rule per confirmed, placed category that has keywords; every
    other seed rule of that kind is disabled. Returns how many rules were created or updated."""
    existing: dict[str, Rule] = {}
    for rule in session.scalars(select(Rule).where(Rule.kind == "category_keyword", Rule.origin == "seed").order_by(Rule.id)):
        existing.setdefault((rule.payload or {}).get("name"), rule)
    wanted: set[str] = set()
    changed = 0
    for row in cats.values():
        words = keywords(row)
        if row.status != "confirmed" or row.applied_id is None or not words:
            continue
        payload = {"name": f"seed-category-{row.key}", "category_id": row.applied_id, "keywords": words}
        wanted.add(payload["name"])
        rule = existing.get(payload["name"])
        if rule is None:
            session.add(Rule(kind="category_keyword", origin="seed", enabled=True, payload=payload))
            changed += 1
        elif rule.payload != payload or not rule.enabled:
            rule.payload, rule.enabled = payload, True
            changed += 1
    for rule in session.scalars(select(Rule).where(
            Rule.kind == "category_keyword", Rule.origin == "seed", Rule.enabled.is_(True))).all():
        if (rule.payload or {}).get("name") not in wanted:
            rule.enabled = False
    session.flush()
    return changed


def apply_confirmed(session: Session) -> dict:
    """Write confirmed proposals: Category rows (source seed) and Creators with seed aliases and rules.
    Rows written before are updated in place through `applied_id`; nothing is duplicated. Then withdraw
    what no confirmed proposal claims any more (`_withdraw_categories`, `_withdraw_aliases`)."""
    out = {
        "categories": {"created": 0, "updated": 0, "keyword_rules": 0},
        "creators": {"created": 0, "linked": 0, "aliases": 0},
        "withdrawn": {"categories": 0, "aliases": 0, "rules": 0},
    }

    cats = {r.id: r for r in session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "category").order_by(SeedProposal.id))}
    done: set[int] = set()

    def place(row: SeedProposal, visiting: frozenset[int]) -> None:
        """Write `row`'s Category after its parent's, so the parent's id is known."""
        if row.id in done:
            return
        parent = _confirmed_parent(cats, row)
        if parent is not None and parent.id not in visiting:
            place(parent, visiting | {parent.id})
        parent_cat = parent.applied_id if parent is not None else None
        cat = session.get(Category, row.applied_id) if row.applied_id is not None else None
        if cat is None:
            cat = Category(name=row.name, parent_id=parent_cat, source="seed")
            session.add(cat)
            session.flush()
            row.applied_id = cat.id
            out["categories"]["created"] += 1
        elif (cat.name, cat.parent_id, cat.source) != (row.name, parent_cat, "seed"):
            cat.name, cat.parent_id, cat.source = row.name, parent_cat, "seed"
            out["categories"]["updated"] += 1
        done.add(row.id)

    for row in cats.values():
        if row.status == "confirmed":
            place(row, frozenset({row.id}))
    session.flush()
    out["withdrawn"]["categories"] = _withdraw_categories(session, cats)
    out["categories"]["keyword_rules"] = _sync_keyword_rules(session, cats)

    creators = {r.id: r for r in session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "creator").order_by(SeedProposal.id))}
    merged_in: dict[int, list[SeedProposal]] = {}
    for r in creators.values():
        if r.status == "merged":
            target = _resolve(creators, r)
            if target is not None:
                merged_in.setdefault(target.id, []).append(r)
    by_key: dict[str, Creator] = {}  # matched in Python by make_key, not SQLite lower() (ASCII only)
    for c in session.scalars(select(Creator).order_by(Creator.id)):
        by_key.setdefault(make_key(c.name), c)
    claimed: set[tuple[str, int]] = set()
    names: dict[int, str] = {}
    for row in (r for r in creators.values() if r.status == "confirmed"):
        creator = session.get(Creator, row.applied_id) if row.applied_id is not None else None
        if creator is not None:
            out["creators"]["linked"] += 1
            if row.edited and make_key(creator.name) != make_key(row.name) and make_key(row.name) not in by_key:
                by_key.pop(make_key(creator.name), None)
                creator.name = row.name
                by_key[make_key(row.name)] = creator
        else:
            creator = by_key.get(make_key(row.name))
            if creator is not None:
                out["creators"]["linked"] += 1
            else:
                creator = Creator(name=row.name)
                session.add(creator)
                session.flush()
                by_key[make_key(row.name)] = creator
                out["creators"]["created"] += 1
            row.applied_id = creator.id
        names[creator.id] = creator.name
        keys: list[str] = []
        for r in (row, *merged_in.get(row.id, [])):
            keys += [r.key, *(make_key(s) for s in spellings(r))]
        for key in dict.fromkeys(k for k in keys if k):
            out["creators"]["aliases"] += _ensure_alias(session, creator, key)
            claimed.add((key, creator.id))
    session.flush()
    out["withdrawn"]["aliases"], out["withdrawn"]["rules"] = _withdraw_aliases(session, claimed, names)
    return out


# --- tree and report ---------------------------------------------------------------------------


def folder_mapping(session: Session) -> dict[int, tuple[int | None, str | None]]:
    """Folder proposal id -> (id of the category proposal it shows under, name of its category when that
    needs re-mapping). A merged category stands for its merge target. A folder whose category is dropped
    (or merged into one that is dropped or gone) shows under none and needs re-mapping; an Unsorted
    folder gives (None, None)."""
    cats = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "category"))}
    out: dict[int, tuple[int | None, str | None]] = {}
    for f in session.scalars(select(SeedProposal).where(SeedProposal.kind == "folder")):
        cat = cats.get(f.parent_id) if f.parent_id is not None else None
        if cat is None:
            out[f.id] = (None, None)
            continue
        stand_in = _resolve(cats, cat)
        if stand_in is None or stand_in.status in ("dropped", "merged"):
            out[f.id] = (None, cat.name)
        else:
            out[f.id] = (stand_in.id, None)
    return out


def mapped_folders(session: Session) -> dict[int, list[SeedProposal]]:
    """Folder rows grouped by the category proposal they show under (see `folder_mapping`)."""
    targets = folder_mapping(session)
    out: dict[int, list[SeedProposal]] = {}
    for f in session.scalars(select(SeedProposal).where(SeedProposal.kind == "folder")):
        target = targets.get(f.id, (None, None))[0]
        if target is not None:
            out.setdefault(target, []).append(f)
    return out


def category_tree(session: Session) -> list[dict]:
    """Confirmed categories with their Category id (None before apply), ` › `-joined path, keyword count,
    and the folder rows shown under them (their own plus merged duplicates'): folder paths and summed
    files, ordered by path."""
    cats = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "category"))}
    mapped = mapped_folders(session)
    out = []
    for row in cats.values():
        if row.status != "confirmed":
            continue
        names, p = [row.name], _confirmed_parent(cats, row)
        seen = {row.id}
        while p is not None and p.id not in seen:
            seen.add(p.id)
            names.append(p.name)
            p = _confirmed_parent(cats, p)
        folders = mapped.get(row.id, [])
        out.append({
            "id": row.applied_id,
            "proposal_id": row.id,
            "name": row.name,
            "path": PATH_SEP.join(reversed(names)),
            "files": sum(int((f.data or {}).get("files", 0)) for f in folders),
            "folders": sorted({f.key for f in folders}),
            "keywords": len(keywords(row)),
        })
    return sorted(out, key=lambda t: (t["path"].lower(), t["proposal_id"]))


_DASH = re.compile(r"\s+-\s+")


def _matched_names(session: Session) -> dict[int, str]:
    """Creator id -> the creator name a match on it yields. A Creator whose seed proposals (by `applied_id`)
    are all dropped or merged, with no non-seed alias or enabled non-seed creator_alias rule, is only known
    through rejected seed entries: a dropped one is left out, a merged one yields its merge target's
    creator (left out when the target has no Creator). Creators with a confirmed proposal, a non-seed
    alias or rule, or no seed proposal at all keep their own name."""
    creators = {c.id: c.name for c in session.scalars(select(Creator).order_by(Creator.id))}
    rows = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "creator"))}
    by_creator: dict[int, list[SeedProposal]] = {}
    for r in rows.values():
        if r.applied_id is not None:
            by_creator.setdefault(r.applied_id, []).append(r)
    kept = set(session.scalars(select(CreatorAlias.creator_id).where(CreatorAlias.source != "seed")))
    ruled = {str((rule.payload or {}).get("creator", "")).lower() for rule in session.scalars(select(Rule).where(
        Rule.kind == "creator_alias", Rule.origin != "seed", Rule.enabled.is_(True)))}
    out: dict[int, str] = {}
    for cid, name in creators.items():
        own = by_creator.get(cid)
        if (not own or any(r.status not in ("dropped", "merged") for r in own)
                or cid in kept or name.lower() in ruled):
            out[cid] = name
            continue
        for r in own:
            target = _resolve(rows, r) if r.status == "merged" else None
            if target is not None and target.status == "confirmed" and target.applied_id in creators:
                out[cid] = creators[target.applied_id]
                break
    return out


def creator_matcher(session: Session, rules: RuleSet | None = None) -> Callable[[str], str | None]:
    """The creator a folder name names, or None. A folder names a creator when its key, the Patreon-style
    name in it, or its part before the first " - " ("Creator A - 2021-03 - March") matches the name of a
    Creator or an exact or prefix CreatorAlias (every source: seed, correction, manual). Only confirmed
    creators have rows, so nothing merely proposed ever matches; see `_matched_names` for creators the
    owner dropped or merged in the seed review."""
    names = _matched_names(session)
    exact: dict[str, str] = {}
    for name in names.values():
        exact.setdefault(make_key(name), name)
    prefix: dict[str, str] = {}
    for pattern, ptype, cid in session.execute(
            select(CreatorAlias.pattern, CreatorAlias.pattern_type, CreatorAlias.creator_id).order_by(CreatorAlias.id)):
        if cid in names and ptype in ("exact", "prefix"):
            (prefix if ptype == "prefix" else exact).setdefault(make_key(pattern), names[cid])
    rules = rules if rules is not None else active_rules(session)
    patterns = [e.regex for e in rules.normalize if e.value == "creator_pattern" and e.regex]
    cache: dict[str, str | None] = {}

    def match(segment: str) -> str | None:
        if segment not in cache:
            keys = [make_key(segment), make_key(_DASH.split(segment.strip(), 1)[0])]
            for rx in patterns:
                m = rx.search(segment)
                if m and m.groupdict().get("name"):
                    keys.append(make_key(m.group("name")))
            found = next((exact[k] for k in keys if k and k in exact), None)
            if found is None:
                hits = [(len(p), p) for k in keys if k for p in prefix if k == p or k.startswith(p + " ")]
                found = prefix[max(hits)[1]] if hits else None
            cache[segment] = found
        return cache[segment]

    return match


def _alias_matcher(session: Session) -> Callable[[str], bool]:
    """Whether a folder name names a creator (see `creator_matcher`)."""
    match = creator_matcher(session)
    return lambda segment: match(segment) is not None


def category_for_path(session: Session, curated_rel_path: str) -> int | None:
    """The Category id for a path relative to the curated prefix: that of the category the deepest folder
    row holding the path maps to. A merged proposal stands for its merge target; a dropped or proposed
    one (or a confirmed one not yet applied) gives way to its nearest confirmed, applied ancestor.
    None when nothing qualifies or the folder is Unsorted: an unconfirmed proposal never decides a category."""
    parts = [p for p in curated_rel_path.strip("/").split("/") if p]
    prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
    if not prefixes:
        return None
    rows = session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "folder", SeedProposal.key.in_(prefixes))).all()
    if not rows:
        return None
    deepest = max(rows, key=lambda r: r.key.count("/"))
    if deepest.parent_id is None:
        return None
    cats = {r.id: r for r in session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "category").order_by(SeedProposal.id))}
    seen: set[int] = set()
    row = cats.get(deepest.parent_id)
    while row is not None and row.id not in seen:
        seen.add(row.id)
        stand_in = _resolve(cats, row) or row
        seen.add(stand_in.id)
        if (stand_in.status == "confirmed" and stand_in.applied_id is not None
                and session.get(Category, stand_in.applied_id) is not None):
            return stand_in.applied_id
        row = cats.get(stand_in.parent_id) if stand_in.parent_id is not None else None
    return None


def report(session: Session, config: Config) -> dict:
    """Counts for `haversack seed report` and the Seed screen; `by_set` is keyed by top-level category."""
    cats = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "category"))}

    def set_of(row: SeedProposal) -> str:
        """The name of the top-level category above `row`."""
        top = row
        for a in _ancestors(session, row):
            top = a
        return top.name

    by_set: dict[str, dict[str, int]] = {}
    for row in cats.values():
        if row.status in ("confirmed", "proposed"):
            entry = by_set.setdefault(set_of(row), {"confirmed": 0, "proposed": 0})
            entry[row.status] += 1
    creator_rows = session.scalars(select(SeedProposal).where(SeedProposal.kind == "creator")).all()
    creator_items = []
    for row in sorted((r for r in creator_rows if r.status == "confirmed"), key=lambda r: r.name.lower()):
        n = session.scalar(select(func.count()).select_from(CreatorAlias).where(
            CreatorAlias.creator_id == row.applied_id)) if row.applied_id is not None else 0
        creator_items.append({"name": row.name, "applied": row.applied_id is not None, "aliases": n or 0,
                              "source": (row.data or {}).get("source")})

    curated = _curated_locations(session, config, ("mesh",))
    file_ids = sorted({loc.file_id for loc, _ in curated if loc.file_id is not None})
    copies: dict[int, list[str]] = {}
    for i in range(0, len(file_ids), _CHUNK):
        q = (
            select(Location)
            .join(SourceRoot, SourceRoot.id == Location.root_id)
            .where(SourceRoot.kind == "library", Location.file_id.in_(file_ids[i:i + _CHUNK]), *_live())
        )
        for loc in session.scalars(q):
            copies.setdefault(loc.file_id, []).append(_path(loc))
    names_creator = _alias_matcher(session)
    files = {"total": 0, "with_nas_copy": 0, "nas_copy_under_creator": 0, "by_set": {}}
    for loc, rel in curated:
        entry = files["by_set"].setdefault(rel.split("/", 1)[0] if "/" in rel else "", {"total": 0, "with_nas_copy": 0})
        files["total"] += 1
        entry["total"] += 1
        nas = copies.get(loc.file_id, []) if loc.file_id is not None else []
        if nas:
            files["with_nas_copy"] += 1
            entry["with_nas_copy"] += 1
            if any(names_creator(seg) for p in nas for seg in p.split("/")[:-1]):
                files["nas_copy_under_creator"] += 1
    files["by_set"] = dict(sorted(files["by_set"].items()))
    folder_parents = session.scalars(select(SeedProposal.parent_id).where(SeedProposal.kind == "folder")).all()
    return {
        "categories": {
            "confirmed": sum(r.status == "confirmed" for r in cats.values()),
            "proposed": sum(r.status == "proposed" for r in cats.values()),
            "by_set": dict(sorted(by_set.items())),
            "tree": category_tree(session),
        },
        "creators": {
            "confirmed": len(creator_items),
            "aliases": session.scalar(select(func.count()).select_from(CreatorAlias)) or 0,
            "items": creator_items,
        },
        "curated_files": files,
        "folders": {"mapped": sum(p is not None for p in folder_parents),
                    "unsorted": sum(p is None for p in folder_parents)},
    }
