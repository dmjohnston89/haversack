"""Built-in inbox rules: loading, syncing into the DB and compiling the active set.

Rules live in the `rule` table (so corrections can add to them). The shipped set is
`builtin_rules.toml`; `sync_builtin_rules` inserts the ones a database is missing.
"""

import logging
import re
import tomllib
from dataclasses import dataclass
from dataclasses import replace as with_fields  # not Path.replace: keeps the read-only check simple
from importlib import resources

from sqlalchemy import insert, select
from sqlalchemy.orm import Session

from haversack.db.models import RULE_KINDS, Rule, utcnow

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    """One compiled token or regex, tagged with the rule that produced it.

    value: literal token (lower-cased), regex source, or the normalize op.
    result: what a match means (support state, part name, edition), when the rule has one.
    regex: compiled (case-insensitive) pattern, or None for a literal token.
    """

    rule_id: int
    name: str
    value: str
    result: str | None = None
    regex: re.Pattern | None = None


@dataclass(frozen=True)
class AliasEntry:
    rule_id: int
    pattern: str
    pattern_type: str  # exact | prefix | regex
    creator: str
    regex: re.Pattern | None = None


@dataclass(frozen=True)
class RawRule:
    """A rule of a kind this module does not interpret (path rules, category keywords)."""

    rule_id: int
    payload: dict


@dataclass(frozen=True)
class RuleSet:
    noise_tokens: tuple[Entry, ...] = ()
    bucket_tokens: tuple[Entry, ...] = ()
    support_tokens: tuple[Entry, ...] = ()  # result: presupported | unsupported
    scale_regexes: tuple[Entry, ...] = ()  # group 1 is the scale in mm
    edition_tokens: tuple[Entry, ...] = ()
    part_tokens: tuple[Entry, ...] = ()  # result: part name
    normalize: tuple[Entry, ...] = ()  # value: op (url_decode, copy_suffix, site_id, ...)
    aliases: tuple[AliasEntry, ...] = ()
    path_rules: tuple[RawRule, ...] = ()
    category_keywords: tuple[RawRule, ...] = ()


def load_builtin_rules() -> list[dict]:
    """Rules from builtin_rules.toml, as flat dicts: kind, name and the rule fields."""
    text = resources.files("haversack.intake").joinpath("builtin_rules.toml").read_text(encoding="utf-8")
    return list(tomllib.loads(text)["rule"])


def _payload(rule: dict) -> dict:
    return {k: v for k, v in rule.items() if k != "kind"}


def sync_builtin_rules(session: Session) -> int:
    """Insert builtin rules missing from the DB (by kind + name). Never edits or deletes any rule."""
    have = {
        (r.kind, (r.payload or {}).get("name"))
        for r in session.scalars(select(Rule).where(Rule.origin == "builtin"))
    }
    added = 0
    for rule in load_builtin_rules():
        if (rule["kind"], rule["name"]) in have:
            continue
        # OR IGNORE: another process may have inserted the same rule since the read above;
        # the unique index on builtin (kind, name) turns that into a no-op.
        stmt = insert(Rule).prefix_with("OR IGNORE").values(
            kind=rule["kind"], payload=_payload(rule), origin="builtin", enabled=True, created_at=utcnow()
        )
        added += session.execute(stmt).rowcount
    return added


def _compile(rule_id: int, payload: dict, source: str) -> re.Pattern:
    try:
        return re.compile(source, re.IGNORECASE)
    except re.error as exc:
        log.warning("skipping rule %s (%s): invalid regex %r: %s", rule_id, payload.get("name"), source, exc)
        raise


def _token_entry(rule_id: int, payload: dict, source_key: str = "value") -> Entry:
    value = payload[source_key]
    regex = _compile(rule_id, payload, value) if payload.get("match") == "regex" else None
    return Entry(
        rule_id=rule_id,
        name=payload.get("name", ""),
        value=value if regex is not None else value.lower(),
        result=payload.get("result"),
        regex=regex,
    )


# Creator alias precedence: correction > seed > builtin; within an origin the newest rule first.
ALIAS_ORIGIN_RANK = {"correction": 0, "seed": 1, "builtin": 2}


def active_rules(session: Session, extra: tuple[tuple[int, str, dict, str], ...] = ()) -> RuleSet:
    """Compile every enabled rule. A malformed rule is skipped with a warning, never fatal.

    `extra` adds unsaved (id, kind, payload, origin) rules, e.g. to preview a rule before saving it.
    Aliases are ordered by precedence, so a correction overrides an older or seeded alias.
    """
    rows = [
        (r.id, r.kind, r.payload or {}, r.origin)
        for r in session.scalars(select(Rule).where(Rule.enabled.is_(True)).order_by(Rule.id))
    ]
    rows.extend(extra)
    rs = _build_ruleset((i, kind, payload) for i, kind, payload, _ in rows)
    origins = {i: origin for i, _, _, origin in rows}
    aliases = sorted(rs.aliases, key=lambda a: (ALIAS_ORIGIN_RANK.get(origins.get(a.rule_id), 9), -a.rule_id))
    return with_fields(rs, aliases=tuple(aliases))


def ruleset_from_rules(rules: list[dict]) -> RuleSet:
    """Compile flat rule dicts (as `load_builtin_rules` returns them) without a database.

    Rules get the synthetic ids 1..n in list order, so the same input always gives the same ids.
    """
    return _build_ruleset((i, r["kind"], _payload(r)) for i, r in enumerate(rules, start=1))


def _build_ruleset(rows) -> RuleSet:
    groups: dict[str, list] = {
        "noise": [], "bucket": [], "support": [], "scale": [], "edition": [],
        "part": [], "normalize": [], "alias": [], "path": [], "category": [],
    }
    for rule_id, kind, payload in rows:
        if kind not in RULE_KINDS:
            log.warning("skipping rule %s: unknown kind %r", rule_id, kind)
            continue
        try:
            if kind == "noise_token":
                groups["bucket" if payload.get("role") == "bucket" else "noise"].append(_token_entry(rule_id, payload))
            elif kind == "variant_token":
                facet = payload.get("facet")
                if facet not in ("support", "scale", "edition"):
                    log.warning("skipping rule %s: unknown variant facet %r", rule_id, facet)
                    continue
                groups[facet].append(_token_entry(rule_id, payload))
            elif kind == "part_token":
                groups["part"].append(
                    Entry(rule_id, payload.get("name", ""), payload["token"].lower(), payload.get("part"))
                )
            elif kind == "normalize":
                pattern = payload.get("pattern")
                regex = _compile(rule_id, payload, pattern) if pattern else None
                groups["normalize"].append(Entry(rule_id, payload.get("name", ""), payload["op"], None, regex))
            elif kind == "creator_alias":
                ptype = payload.get("pattern_type", "exact")
                regex = _compile(rule_id, payload, payload["pattern"]) if ptype == "regex" else None
                groups["alias"].append(AliasEntry(rule_id, payload["pattern"], ptype, payload["creator"], regex))
            elif kind == "path_rule":
                groups["path"].append(RawRule(rule_id, payload))
            else:
                groups["category"].append(RawRule(rule_id, payload))
        except re.error:
            continue  # already logged by _compile
        except (KeyError, TypeError, AttributeError) as exc:
            log.warning("skipping rule %s (%s): malformed payload: %r", rule_id, payload.get("name"), exc)
    return RuleSet(
        noise_tokens=tuple(groups["noise"]),
        bucket_tokens=tuple(groups["bucket"]),
        support_tokens=tuple(groups["support"]),
        scale_regexes=tuple(groups["scale"]),
        edition_tokens=tuple(groups["edition"]),
        part_tokens=tuple(groups["part"]),
        normalize=tuple(groups["normalize"]),
        aliases=tuple(groups["alias"]),
        path_rules=tuple(groups["path"]),
        category_keywords=tuple(groups["category"]),
    )
