"""Configuration loading. Data and root paths are combined arithmetically only; nothing under them is touched."""

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal, get_args

from haversack.kinds import KIND_EXTENSIONS

RootKind = Literal["library", "consolidated", "import", "plates", "uploads"]
ROOT_KINDS: tuple[str, ...] = get_args(RootKind)

DEFAULT_DATA_DIR = ".haversack-data"
DEFAULT_LEFTOVER_PATTERNS = ["_cleanup/**", "_review/**", "Uploaded/**"]
DEFAULT_MIN_DUP_SIZE = 4096
DEFAULT_MAX_UNPACK_BYTES = 20 * 1024**3
DEFAULT_MIN_FREE_BYTES = 10 * 1024**3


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


@dataclass(frozen=True)
class ConsolidateSource:
    root: str  # name of a [[roots]] entry
    dest: str  # single folder name under the consolidation target
    kinds: frozenset[str]
    check_archives: bool = False


@dataclass
class ConsolidateConfig:
    target: Path
    sources: list[ConsolidateSource]


@dataclass(frozen=True)
class InboxScope:
    """A part of a root whose files the import inbox groups: `prefix` is a folder path ("" = the whole root)."""

    root: str  # name of a [[roots]] entry
    prefix: str = ""
    purchased: bool = False  # files under this scope are purchased (curated sets)


@dataclass(frozen=True)
class CuratedConfig:
    """The curated folder tree seeding categories and creators: `prefix` is a folder path under the root."""

    root: str  # name of a [[roots]] entry
    prefix: str
    keywords: Path | None = None  # extra category keywords (TOML: category path -> list)


@dataclass(frozen=True)
class AccessConfig:
    team_domain: str  # bare hostname, e.g. example.cloudflareaccess.com
    audience: str

    @property
    def issuer(self) -> str:
        return f"https://{self.team_domain}"

    @property
    def certs_url(self) -> str:
        return f"https://{self.team_domain}/cdn-cgi/access/certs"


@dataclass
class Config:
    data_dir: Path
    roots: list[RootConfig]
    leftover_patterns: list[str]
    db_path: Path | None = None
    min_dup_size: int = DEFAULT_MIN_DUP_SIZE  # smaller files never form duplicate groups
    max_unpack_bytes: int = DEFAULT_MAX_UNPACK_BYTES  # per-archive extraction cap
    min_free_bytes: int = DEFAULT_MIN_FREE_BYTES  # extraction never leaves less free on the data volume
    consolidate: ConsolidateConfig | None = None
    access: AccessConfig | None = None
    owner_emails: tuple[str, ...] = ()  # lowercased, stripped
    lan_owner_port: int | None = None
    lan_allowed_hosts: tuple[str, ...] = ()  # extra Host names the LAN port accepts, lowercased, no ports
    inbox_scopes: list[InboxScope] = field(default_factory=list)  # as configured; see all_inbox_scopes
    curated: CuratedConfig | None = None
    geometry_support_detection: bool = False  # M3d: only `support measure` (always on there) uses geometry

    def __post_init__(self) -> None:
        if self.db_path is None:
            self.db_path = self.data_dir / "haversack.db"

    def all_inbox_scopes(self) -> list[InboxScope]:
        """The configured scopes plus every root of kind "import" (whole root), without duplicates."""
        scopes = list(dict.fromkeys(self.inbox_scopes))
        for root in self.roots:
            whole = InboxScope(root.name)
            if root.kind == "import" and whole not in scopes:
                scopes.append(whole)
        return scopes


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


def _norm(path: Path | str, base: str) -> str:
    """Absolute, case-normalized path by pure path arithmetic (never touches the filesystem)."""
    return os.path.normcase(os.path.abspath(os.path.join(base, os.fspath(path))))


def _inside(path: str, parent: str) -> bool:
    return path == parent or path.startswith(parent.rstrip(os.sep) + os.sep)


def _check_paths(config: Config, base: str) -> None:
    """The app writes only under data_dir, which must stay clear of every source root."""
    data_dir = _norm(config.data_dir, base)
    db_path = _norm(config.db_path, base)
    if not _inside(db_path, data_dir):
        raise ValueError(f"db_path {config.db_path} must be inside data_dir {config.data_dir}")
    for root in config.roots:
        root_path = _norm(root.path, base)
        for label, value, norm in (("data_dir", config.data_dir, data_dir), ("db_path", config.db_path, db_path)):
            if _inside(norm, root_path):
                raise ValueError(f"{label} {value} is inside root {root.name!r} ({root.path}); roots are read-only")


def _parse_consolidate(raw: dict, base: str, roots: list[RootConfig]) -> ConsolidateConfig:
    if "target" not in raw:
        raise ValueError("consolidate: missing 'target'")
    target = Path(os.path.abspath(os.path.join(base, raw["target"])))
    root_names = {r.name for r in roots}
    sources: list[ConsolidateSource] = []
    seen_dests: set[str] = set()
    for item in raw.get("sources", []):
        root = item.get("root")
        if root not in root_names:
            raise ValueError(f"consolidate source: unknown root {root!r} (not in [[roots]])")
        dest = item.get("dest")
        if not isinstance(dest, str) or not dest or dest in (".", "..") or "/" in dest or "\\" in dest:
            raise ValueError(f"consolidate source {root!r}: dest {dest!r} must be a single folder name")
        if dest.endswith((".", " ")) or any(c in dest for c in '<>:"|?*'):
            raise ValueError(
                f"consolidate source {root!r}: dest {dest!r} must not end with a dot or space "
                "or contain any of < > : \" | ? *"
            )
        if dest.casefold() in seen_dests:
            raise ValueError(f"consolidate source {root!r}: duplicate dest {dest!r}")
        seen_dests.add(dest.casefold())
        if "kinds" not in item:
            raise ValueError(f"consolidate source {root!r}: missing 'kinds'")
        kinds = frozenset(item["kinds"])
        unknown = sorted(kinds - KIND_EXTENSIONS.keys())
        if unknown:
            raise ValueError(
                f"consolidate source {root!r}: unknown kind(s) {', '.join(unknown)} "
                f"(expected from {', '.join(KIND_EXTENSIONS)})"
            )
        sources.append(ConsolidateSource(root, dest, kinds, bool(item.get("check_archives", False))))
    target_norm = _norm(target, base)
    for r in roots:
        if _inside(target_norm, _norm(r.path, base)):
            raise ValueError(f"consolidate target {target} is inside root {r.name!r} ({r.path}); roots are read-only")
    return ConsolidateConfig(target=target, sources=sources)


def _clean_prefix(prefix, what: str) -> str:
    prefix = str(prefix).replace("\\", "/").strip("/")
    if any(part in (".", "..") for part in prefix.split("/")):
        raise ValueError(f"{what}: prefix {prefix!r} must not contain '.' or '..'")
    return prefix


def _parse_curated(raw: dict, roots: list[RootConfig]) -> CuratedConfig:
    root = raw.get("root")
    if root not in {r.name for r in roots}:
        raise ValueError(f"curated: unknown root {root!r} (not in [[roots]])")
    keywords = Path(raw["keywords"]) if "keywords" in raw else None
    return CuratedConfig(root=root, prefix=_clean_prefix(raw.get("prefix", ""), "curated"), keywords=keywords)


def _parse_inbox(raw: dict, roots: list[RootConfig]) -> list[InboxScope]:
    root_names = {r.name for r in roots}
    scopes: list[InboxScope] = []
    for item in raw.get("scopes", []):
        root = item.get("root")
        if root not in root_names:
            raise ValueError(f"inbox scope: unknown root {root!r} (not in [[roots]])")
        prefix = _clean_prefix(item.get("prefix", ""), f"inbox scope {root!r}")
        purchased = item.get("purchased", False)
        if not isinstance(purchased, bool):
            raise ValueError(f"inbox scope {root!r}: purchased must be true or false, not {purchased!r}")
        scopes.append(InboxScope(root=root, prefix=prefix, purchased=purchased))
    return scopes


def _env(name: str) -> str | None:
    """An environment variable, with unset and empty both meaning None."""
    return os.environ.get(name) or None


def _parse_emails(values) -> tuple[str, ...]:
    if isinstance(values, str):
        raise ValueError("owner_emails must be a list of email addresses")
    return tuple(e for e in (str(v).strip().lower() for v in values) if e)


def _parse_hosts(values) -> tuple[str, ...]:
    if isinstance(values, str):
        raise ValueError("lan_allowed_hosts must be a list of host names")
    return tuple(h for h in (str(v).strip().lower() for v in values) if h)


def _parse_port(value) -> int | None:
    if value is None:
        return None
    try:
        if isinstance(value, bool):
            raise ValueError
        port = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"lan_owner_port must be an integer, got {value!r}") from None
    if not 1 <= port <= 65535:
        raise ValueError(f"lan_owner_port {port} must be between 1 and 65535")
    return port


def _parse_access(raw: dict) -> AccessConfig | None:
    team_domain = _env("HAVERSACK_ACCESS_TEAM_DOMAIN") or raw.get("team_domain") or None
    audience = _env("HAVERSACK_ACCESS_AUDIENCE") or raw.get("audience") or None
    if team_domain is None and audience is None:
        return None
    if team_domain is None or audience is None:
        raise ValueError("access: team_domain and audience must both be set")
    team_domain = str(team_domain).strip().lower()
    if not team_domain or "://" in team_domain or "/" in team_domain or any(c.isspace() for c in team_domain):
        raise ValueError(f"access: team_domain {team_domain!r} must be a bare hostname (no scheme or slash)")
    audience = str(audience).strip()
    if not audience:
        raise ValueError("access: team_domain and audience must both be set")
    return AccessConfig(team_domain=team_domain, audience=audience)


def load_config(path: Path | None = None) -> Config:
    """Load config from `path`, else $HAVERSACK_CONFIG, else ./haversack.toml, else defaults.

    Relative data_dir/db_path resolve against the config file's folder (the cwd without a file).
    """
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
    base = os.path.dirname(os.path.abspath(path)) if path is not None else os.getcwd()
    data_dir = Path(os.path.abspath(os.path.join(base, raw.get("data_dir", DEFAULT_DATA_DIR))))
    db_path = Path(os.path.abspath(os.path.join(base, raw["db_path"]))) if "db_path" in raw else None
    roots = [_parse_root(r) for r in raw.get("roots", [])]
    consolidate = _parse_consolidate(raw["consolidate"], base, roots) if "consolidate" in raw else None
    env_emails = _env("HAVERSACK_OWNER_EMAILS")
    owner_emails = _parse_emails(env_emails.split(",") if env_emails else raw.get("owner_emails", []))
    lan_owner_port = _parse_port(_env("HAVERSACK_LAN_OWNER_PORT") or raw.get("lan_owner_port"))
    env_hosts = _env("HAVERSACK_LAN_ALLOWED_HOSTS")
    lan_allowed_hosts = _parse_hosts(env_hosts.split(",") if env_hosts else raw.get("lan_allowed_hosts", []))
    access = _parse_access(raw.get("access", {}))
    inbox_scopes = _parse_inbox(raw.get("inbox", {}), roots)
    curated = _parse_curated(raw["curated"], roots) if "curated" in raw else None
    geometry = raw.get("geometry_support_detection", False)
    if not isinstance(geometry, bool):
        raise ValueError(f"geometry_support_detection must be true or false, not {geometry!r}")
    config = Config(
        data_dir=data_dir,
        roots=roots,
        leftover_patterns=list(raw.get("leftover_patterns", DEFAULT_LEFTOVER_PATTERNS)),
        db_path=db_path,
        min_dup_size=int(raw.get("min_dup_size", DEFAULT_MIN_DUP_SIZE)),
        max_unpack_bytes=int(raw.get("max_unpack_bytes", DEFAULT_MAX_UNPACK_BYTES)),
        min_free_bytes=int(raw.get("min_free_bytes", DEFAULT_MIN_FREE_BYTES)),
        consolidate=consolidate,
        access=access,
        owner_emails=owner_emails,
        lan_owner_port=lan_owner_port,
        lan_allowed_hosts=lan_allowed_hosts,
        inbox_scopes=inbox_scopes,
        curated=curated,
        geometry_support_detection=geometry,
    )
    _check_paths(config, base)
    return config
