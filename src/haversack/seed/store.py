"""Seed proposals in the database: scan (upsert keeping the owner's review), edit, apply, tree and report.

Only `apply_confirmed` writes Category / Creator / CreatorAlias / Rule rows, and only for confirmed proposals.
"""

from collections.abc import Iterable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import Category, Creator, CreatorAlias, Location, Rule, SeedProposal, SourceRoot
from haversack.intake.normalize import make_key
from haversack.intake.rules import active_rules
from haversack.seed.propose import propose_categories, propose_creators

KINDS = ("category", "creator")
STATUSES = ("proposed", "confirmed", "dropped", "merged")
ROLES = ("set", "group", "creature")
CATEGORY_FILE_KINDS = ("mesh", "slicer_project", "sliced")
CREATOR_ROOT_KINDS = ("library", "consolidated")
PATH_SEP = " › "
_CHUNK = 900


class NotFound(LookupError):
    """No seed proposal with that id."""


# --- inputs ------------------------------------------------------------------------------------


def _live():
    return (Location.missing.is_(False), Location.is_leftover.is_(False))


def _path(loc: Location) -> str:
    return loc.rel_path + (f"/{loc.member_path}" if loc.member_path else "")


def _curated_locations(session: Session, config: Config, kinds: Iterable[str]) -> list[tuple[Location, str]]:
    """Live curated Locations of `kinds`, each with its path relative to the curated prefix."""
    cur = config.curated
    if cur is None:
        return []
    root_id = session.scalar(select(SourceRoot.id).where(SourceRoot.name == cur.root))
    if root_id is None:
        return []
    q = select(Location).where(Location.root_id == root_id, Location.kind.in_(tuple(kinds)), *_live())
    if cur.prefix:
        q = q.where(Location.rel_path.startswith(cur.prefix + "/", autoescape=True))
    cut = len(cur.prefix) + 1 if cur.prefix else 0
    return [(loc, _path(loc)[cut:]) for loc in session.scalars(q.order_by(Location.id))]


def _creator_paths(session: Session) -> list[str]:
    q = (
        select(Location)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(SourceRoot.kind.in_(CREATOR_ROOT_KINDS), *_live())
        .order_by(Location.id)
    )
    return [_path(loc) for loc in session.scalars(q)]


# --- scan --------------------------------------------------------------------------------------


def _untouched(row: SeedProposal) -> bool:
    return row.status == "proposed" and not row.edited


def scan(session: Session, config: Config) -> dict:
    """Propose categories (from the curated tree) and creators (from library/consolidated roots) and
    upsert them by (kind, key). Reviewed rows (edited, or no longer `proposed`) keep their review state;
    only their folders/files/examples/spellings are refreshed. Rows the proposers no longer find stay."""
    if config.curated is None:
        raise ValueError("no [curated] section in the config")
    rules = active_rules(session)
    existing = {(r.kind, r.key): r for r in session.scalars(select(SeedProposal))}
    out = {"categories": {"new": 0, "kept": 0}, "creators": {"new": 0, "kept": 0}}

    # categories
    paths = [p for _, p in _curated_locations(session, config, CATEGORY_FILE_KINDS)]
    parents: list[tuple[SeedProposal, str | None]] = []
    for c in propose_categories(paths, rules):
        fresh = {"folders": list(c.folders), "files": c.files}
        row = existing.get(("category", c.key))
        if row is None:
            row = SeedProposal(kind="category", key=c.key, name=c.name, role=c.role, status="proposed",
                               data={**fresh, "source": "curated"}, edited=False)
            session.add(row)
            existing[("category", c.key)] = row
            out["categories"]["new"] += 1
            parents.append((row, c.parent_key))
        else:
            out["categories"]["kept"] += 1
            if _untouched(row):
                row.name, row.role = c.name, c.role
                row.data = {**(row.data or {}), **fresh, "source": "curated"}
                parents.append((row, c.parent_key))
            else:
                row.data = {**(row.data or {}), **fresh}
    session.flush()
    for row, parent_key in parents:
        parent = existing.get(("category", parent_key)) if parent_key else None
        row.parent_id = parent.id if parent is not None else None

    # creators
    by_key: dict[str, Creator] = {}
    for creator in session.scalars(select(Creator).order_by(Creator.id)):
        by_key.setdefault(make_key(creator.name), creator)
    found = [
        (c.key, c.name, {"spellings": list(c.spellings), "folders": c.folders, "examples": list(c.examples)}, c.source)
        for c in propose_creators(_creator_paths(session), rules)
    ]
    mined = {key for key, *_ in found}
    found += [  # existing creators are listed (as confirmed) even when no folder names them
        (key, creator.name, {"spellings": [creator.name], "folders": 0, "examples": []}, "existing")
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
) -> SeedProposal:
    """Apply the owner's edit. Any edit of a `proposed` entry confirms it unless a status is given."""
    row = _get(session, proposal_id)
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
        if row.kind != "category":
            raise ValueError("only categories have a parent")
        if parent_id is not None:
            parent = _target(session, parent_id, "parent_id")
            if parent.kind != "category":
                raise ValueError("a category's parent must be a category")
            if parent.id == row.id or any(a.id == row.id for a in _ancestors(session, parent)):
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
    if merged_into_id is not None:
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
    elif changed and row.status == "proposed":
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


def apply_confirmed(session: Session) -> dict:
    """Write confirmed proposals: Category rows (source seed) and Creators with seed aliases and rules.
    Rows written before are updated in place through `applied_id`; nothing is duplicated."""
    out = {"categories": {"created": 0, "updated": 0}, "creators": {"created": 0, "linked": 0, "aliases": 0}}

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

    creators = {r.id: r for r in session.scalars(
        select(SeedProposal).where(SeedProposal.kind == "creator").order_by(SeedProposal.id))}
    merged_in: dict[int, list[SeedProposal]] = {}
    for r in creators.values():
        if r.status == "merged":
            target = _resolve(creators, r)
            if target is not None:
                merged_in.setdefault(target.id, []).append(r)
    for row in (r for r in creators.values() if r.status == "confirmed"):
        creator = session.get(Creator, row.applied_id) if row.applied_id is not None else None
        if creator is not None:
            out["creators"]["linked"] += 1
            clash = session.scalars(select(Creator).where(
                func.lower(Creator.name) == row.name.lower(), Creator.id != creator.id)).first()
            if row.edited and creator.name.lower() != row.name.lower() and clash is None:
                creator.name = row.name
        else:
            creator = session.scalars(select(Creator).where(
                func.lower(Creator.name) == row.name.lower()).order_by(Creator.id)).first()
            if creator is not None:
                out["creators"]["linked"] += 1
            else:
                creator = Creator(name=row.name)
                session.add(creator)
                session.flush()
                out["creators"]["created"] += 1
            row.applied_id = creator.id
        keys: list[str] = []
        for r in (row, *merged_in.get(row.id, [])):
            keys += [r.key, *(make_key(s) for s in spellings(r))]
        for key in dict.fromkeys(k for k in keys if k):
            out["creators"]["aliases"] += _ensure_alias(session, creator, key)
    session.flush()
    return out


# --- tree and report ---------------------------------------------------------------------------


def category_tree(session: Session) -> list[dict]:
    """Confirmed categories with their Category id (None before apply), ` › `-joined path, files
    (their own plus merged duplicates') and folders, ordered by path."""
    cats = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "category"))}
    merged: dict[int, list[SeedProposal]] = {}
    for r in cats.values():
        if r.status == "merged":
            target = _resolve(cats, r)
            if target is not None:
                merged.setdefault(target.id, []).append(r)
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
        group = [row, *merged.get(row.id, [])]
        out.append({
            "id": row.applied_id,
            "proposal_id": row.id,
            "name": row.name,
            "path": PATH_SEP.join(reversed(names)),
            "files": sum(int((r.data or {}).get("files", 0)) for r in group),
            "folders": sorted({f for r in group for f in (r.data or {}).get("folders", [])}),
        })
    return sorted(out, key=lambda t: (t["path"].lower(), t["proposal_id"]))


def _alias_matcher(session: Session):
    """A test for whether a folder name names a confirmed creator: its key, or a Patreon-style name in it,
    matches an exact or prefix CreatorAlias or a creator's name."""
    exact = {make_key(n) for n in session.scalars(select(Creator.name))}
    prefix: set[str] = set()
    for pattern, ptype in session.execute(select(CreatorAlias.pattern, CreatorAlias.pattern_type)):
        (prefix if ptype == "prefix" else exact if ptype == "exact" else set()).add(make_key(pattern))
    patterns = [e.regex for e in active_rules(session).normalize if e.value == "creator_pattern" and e.regex]
    cache: dict[str, bool] = {}

    def hit(segment: str) -> bool:
        if segment not in cache:
            keys = {make_key(segment)}
            for rx in patterns:
                m = rx.search(segment)
                if m and m.groupdict().get("name"):
                    keys.add(make_key(m.group("name")))
            cache[segment] = any(
                k in exact or any(k == p or k.startswith(p + " ") for p in prefix) for k in keys if k)
        return cache[segment]

    return hit


def report(session: Session, config: Config) -> dict:
    """Counts for `haversack seed report` and the Seed screen."""
    cats = {r.id: r for r in session.scalars(select(SeedProposal).where(SeedProposal.kind == "category"))}

    def set_of(row: SeedProposal) -> str:
        top = row
        for a in _ancestors(session, row):
            top = a
        folders = (top.data or {}).get("folders") or []
        return folders[0].split("/", 1)[0] if folders else top.name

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
    }
