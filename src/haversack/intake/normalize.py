"""Path-segment normalization (spec 8.3 step 1): strip copy markers, site ids, archive suffixes
and transfer prefixes, and pull out a release date hint. Pure, driven by the `normalize` rules."""

import re
from dataclasses import dataclass
from urllib.parse import unquote_plus

from haversack.intake.rules import Entry, RuleSet

_SEPARATORS = re.compile(r"[_\-\s.]+")
_PERCENT_ESCAPE = re.compile(r"%[0-9A-Fa-f]{2}")
_TRIM = " _-."
_MONTHS = {
    name: i
    for i, name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"], start=1)
}
_MONTHS.update({name[:3]: i for name, i in list(_MONTHS.items())})
_MONTHS["sept"] = 9
_STRIP_OPS = ("copy_suffix", "site_id", "archive_suffix")


@dataclass(frozen=True)
class NormSeg:
    display: str  # original case, suffixes stripped
    key: str  # lower-case, separators collapsed to single spaces
    date_hint: str | None = None  # YYYY-MM
    fired: tuple[int, ...] = ()


def make_key(text: str) -> str:
    return _SEPARATORS.sub(" ", text.lower()).strip()


def _ops(rules: RuleSet, *ops: str) -> list[Entry]:
    return [e for e in rules.normalize if e.value in ops]


def _date(m: re.Match) -> str | None:
    g = m.groupdict()
    year = g.get("year")
    if year is None:
        return None
    y = int(year) + (2000 if len(year) == 2 else 0)
    if g.get("month") is not None:
        mo = int(g["month"])
    else:
        mo = _MONTHS.get((g.get("monthname") or "").lower(), 0)
    return f"{y:04d}-{mo:02d}" if 1 <= mo <= 12 else None


def normalize_segment(seg: str, rules: RuleSet) -> NormSeg:
    fired: list[int] = []

    def note(rule_id: int) -> None:
        if rule_id not in fired:
            fired.append(rule_id)

    original = seg.strip()
    text = original
    if _PERCENT_ESCAPE.search(text):
        for e in _ops(rules, "url_decode"):
            decoded = unquote_plus(text)
            if decoded != text:
                text = decoded.strip()
                note(e.rule_id)

    # Suffixes can stack ("Pack (2).zip"), so repeat until nothing more comes off.
    entries = [e for e in rules.normalize if e.value in _STRIP_OPS and e.regex is not None]
    changed = True
    while changed:
        changed = False
        for e in entries:
            m = e.regex.search(text)
            if m and text[: m.start()].strip(_TRIM):
                text = text[: m.start()].rstrip(_TRIM)
                note(e.rule_id)
                changed = True

    for e in _ops(rules, "transfer_prefix"):
        if e.regex is None:
            continue
        m = e.regex.search(text)
        if m and m.start() == 0:
            note(e.rule_id)
            rest = text[m.end():].lstrip(_TRIM)
            if rest:
                text = rest

    date_hint = None
    for e in _ops(rules, "date_hint"):
        m = e.regex.match(text) if e.regex is not None else None
        if not m:
            continue
        hint = _date(m)
        rest = text[m.end():].strip(_TRIM)
        if hint and rest:
            date_hint, text = hint, rest
            note(e.rule_id)
            break

    display = text.strip(_TRIM) or original
    return NormSeg(display=display, key=make_key(display), date_hint=date_hint, fired=tuple(fired))
