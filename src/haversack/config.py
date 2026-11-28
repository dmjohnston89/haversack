"""Configuration loading. Paths are never resolved or touched at load time."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

RootKind = Literal["library", "consolidated", "import", "plates", "uploads"]
ROOT_KINDS: tuple[str, ...] = get_args(RootKind)

DEFAULT_DATA_DIR = ".haversack-data"
DEFAULT_LEFTOVER_PATTERNS = ["_cleanup/**", "_review/**", "Uploaded/**"]
DEFAULT_MIN_DUP_SIZE = 4096


@dataclass
class RootConfig:
    name: str
    path: Path
    kind: RootKind
    priority: int = 50
    include: list[str] = field(default_factory=list)
    exclude: list[str] = field(default_factory=list)
    extensions: set[str] | None = None
    priority_overrides: list[tuple[str, int]] = field(default_factory=list)
    enabled: bool = True


@dataclass
class Config:
    data_dir: Path
    roots: list[RootConfig]
    leftover_patterns: list[str]
    db_path: Path | None = None
    min_dup_size: int = DEFAULT_MIN_DUP_SIZE  # smaller files never form duplicate groups

    def __post_init__(self) -> None:
        if self.db_path is None:
            self.db_path = self.data_dir / "haversack.db"


def _parse_root(raw: dict) -> RootConfig:
    name = raw.get("name")
    if not name:
        raise ValueError("root is missing a 'name'")
    kind = raw.get("kind")
    if kind not in ROOT_KINDS:
        raise ValueError(f"root {name!r}: unknown kind {kind!r} (expected one of {', '.join(ROOT_KINDS)})")
    if "path" not in raw:
        raise ValueError(f"root {name!r}: missing 'path'")
    extensions = raw.get("extensions")
    return RootConfig(
        name=name,
        path=Path(raw["path"]),
        kind=kind,
        priority=int(raw.get("priority", 50)),
        include=list(raw.get("include", [])),
        exclude=list(raw.get("exclude", [])),
        extensions={e.lower().lstrip(".") for e in extensions} if extensions is not None else None,
        priority_overrides=[(o["prefix"], int(o["priority"])) for o in raw.get("priority_overrides", [])],
        enabled=bool(raw.get("enabled", True)),
    )


def load_config(path: Path | None = None) -> Config:
    """Load config from `path`, else $HAVERSACK_CONFIG, else ./haversack.toml, else defaults."""
    if path is None:
        env = os.environ.get("HAVERSACK_CONFIG")
        if env:
            path = Path(env)
        elif Path("haversack.toml").is_file():
            path = Path("haversack.toml")
    raw: dict = {}
    if path is not None:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    data_dir = Path(raw.get("data_dir", DEFAULT_DATA_DIR))
    db_path = Path(raw["db_path"]) if "db_path" in raw else None
    return Config(
        data_dir=data_dir,
        roots=[_parse_root(r) for r in raw.get("roots", [])],
        leftover_patterns=list(raw.get("leftover_patterns", DEFAULT_LEFTOVER_PATTERNS)),
        db_path=db_path,
    )
