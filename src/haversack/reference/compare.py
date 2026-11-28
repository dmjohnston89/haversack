"""Compare the index against the November reference scan (inventory.csv, dups.json).

Reads only the imported copies under data_dir/reference and the database; never touches sources.
"""

import csv
import json
import shutil
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.config import Config, RootConfig
from haversack.db.models import File, Location, SourceRoot
from haversack.kinds import DEFAULT_EXTENSIONS
from haversack.sources.readonly import is_junk, matches_any

INVENTORY = "inventory.csv"
DUPS = "dups.json"
MAX_SAMPLES = 20


@dataclass
class RootComparison:
    root: str
    reference_files: int  # reference rows that pass the walker's filters
    indexed_files: int
    matched: int
    only_reference: int
    only_indexed: int
    reference_filtered: int = 0  # reference rows dropped by those filters
    only_reference_samples: list[str] = field(default_factory=list, compare=False)
    only_indexed_samples: list[str] = field(default_factory=list, compare=False)


@dataclass
class DupComparison:
    reference_groups: int
    confirmed: int
    split: int
    unhashed: int
    new_groups: int
    new_wasted_bytes: int
    unmatched: int = 0  # reference groups with fewer than 2 paths mapped to indexed files
    split_samples: list[str] = field(default_factory=list, compare=False)
    new_group_samples: list[str] = field(default_factory=list, compare=False)


def reference_dir(config: Config) -> Path:
    return config.data_dir / "reference"


def import_reference(src_dir: Path, config: Config) -> list[Path]:
    """Copy inventory.csv (required) and dups.json (optional) into data_dir/reference."""
    src_dir = Path(src_dir)
    if not (src_dir / INVENTORY).is_file():
        raise FileNotFoundError(f"{INVENTORY} not found in {src_dir}")
    dest = reference_dir(config)
    dest.mkdir(parents=True, exist_ok=True)
    copied = []
    for name in (INVENTORY, DUPS):
        src = src_dir / name
        if src.is_file():
            target = dest / name
            shutil.copy2(src, target)
            copied.append(target)
    return copied


def _require_inventory(config: Config) -> Path:
    path = reference_dir(config) / INVENTORY
    if not path.is_file():
        raise FileNotFoundError(f"no reference imported ({path} missing); run `haversack reference import <dir>` first")
    return path


def _rows(path: Path):
    """Stream (root, rel with '/', size, ext) from inventory.csv."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        for row in csv.DictReader(f):
            yield row["root"], row["rel"].replace("\\", "/"), int(row["size"]), (row["ext"] or "").lower()


def unconfigured_roots(config: Config) -> list[str]:
    """Root names present in the reference inventory but absent from the config."""
    known = {r.name for r in config.roots}
    with open(_require_inventory(config), newline="", encoding="utf-8-sig") as f:
        seen = {row["root"] for row in csv.DictReader(f)}
    return sorted(seen - known)


def _comparable(root: RootConfig, rel: str, ext: str) -> bool:
    """The same filters the walker applies."""
    allowed = DEFAULT_EXTENSIONS if root.extensions is None else root.extensions
    if is_junk(rel) or matches_any(rel, root.exclude):
        return False
    if ext not in allowed:
        return False
    return not (root.include and not matches_any(rel, root.include))


def _compare_roots(session: Session, config: Config, inventory: Path, max_samples: int) -> list[RootComparison]:
    cfg_roots = {r.name: r for r in config.roots}
    ref: dict[str, set[tuple[str, int]]] = {}
    filtered: dict[str, int] = defaultdict(int)
    for root, rel, size, ext in _rows(inventory):
        rc = cfg_roots.get(root)
        if rc is None:
            continue
        keys = ref.setdefault(root, set())
        if _comparable(rc, rel, ext):
            keys.add((rel, size))
        else:
            filtered[root] += 1

    out = []
    for root, keys in ref.items():
        idx = {
            (rel, size)
            for rel, size in session.execute(
                select(Location.rel_path, Location.size)
                .join(SourceRoot, SourceRoot.id == Location.root_id)
                .where(SourceRoot.name == root, Location.missing.is_(False), Location.member_path.is_(None))
            )
        }
        only_ref = keys - idx
        only_idx = idx - keys
        out.append(RootComparison(
            root=root,
            reference_files=len(keys),
            indexed_files=len(idx),
            matched=len(keys & idx),
            only_reference=len(only_ref),
            only_indexed=len(only_idx),
            reference_filtered=filtered[root],
            only_reference_samples=sorted(p for p, _ in only_ref)[:max_samples],
            only_indexed_samples=sorted(p for p, _ in only_idx)[:max_samples],
        ))
    return out


def _compare_dups(session: Session, config: Config, max_samples: int) -> DupComparison:
    dups_path = reference_dir(config) / DUPS
    groups = json.loads(dups_path.read_text(encoding="utf-8")) if dups_path.is_file() else []

    # (root name, rel) -> (location id, file_id) for non-missing walk rows.
    loc_map = {
        (root, rel): (lid, fid)
        for root, rel, lid, fid in session.execute(
            select(SourceRoot.name, Location.rel_path, Location.id, Location.file_id)
            .join(SourceRoot, SourceRoot.id == Location.root_id)
            .where(Location.missing.is_(False), Location.member_path.is_(None))
        )
    }

    referenced: set[int] = set()
    confirmed = split = unhashed = unmatched = 0
    split_samples: list[str] = []
    for g in groups:
        mapped = []
        for p in g["paths"]:
            root, _, rel = p.partition("|")
            hit = loc_map.get((root, rel.replace("\\", "/")))
            if hit is not None:
                mapped.append(hit)
        referenced.update(lid for lid, _ in mapped)
        if len(mapped) < 2:
            unmatched += 1
            continue
        fids = {fid for _, fid in mapped if fid is not None}
        if len(fids) >= 2:
            split += 1
            if len(split_samples) < max_samples:
                split_samples.append(g["paths"][0].partition("|")[2].replace("\\", "/"))
        elif len(fids) == 1 and all(fid is not None for _, fid in mapped):
            confirmed += 1
        else:
            unhashed += 1

    new_groups = 0
    new_wasted = 0
    new_samples: list[str] = []
    dup_files = session.execute(
        select(Location.file_id, File.size, func.count())
        .join(File, File.id == Location.file_id)
        .where(Location.missing.is_(False))
        .group_by(Location.file_id, File.size)
        .having(func.count() >= 2)
    ).all()
    for file_id, size, count in dup_files:
        lids = session.execute(
            select(Location.id, Location.rel_path).where(Location.file_id == file_id, Location.missing.is_(False))
        ).all()
        if any(lid in referenced for lid, _ in lids):
            continue
        new_groups += 1
        new_wasted += size * (count - 1)
        if len(new_samples) < max_samples:
            new_samples.append(min(rel for _, rel in lids))

    return DupComparison(
        reference_groups=len(groups),
        confirmed=confirmed,
        split=split,
        unhashed=unhashed,
        new_groups=new_groups,
        new_wasted_bytes=new_wasted,
        unmatched=unmatched,
        split_samples=split_samples,
        new_group_samples=new_samples,
    )


def compare_reference(
    session: Session, config: Config, max_samples: int = MAX_SAMPLES
) -> tuple[list[RootComparison], DupComparison]:
    inventory = _require_inventory(config)
    return _compare_roots(session, config, inventory, max_samples), _compare_dups(session, config, max_samples)
