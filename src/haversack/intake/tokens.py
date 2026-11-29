"""Variant-token detection and model-stem extraction from file names (pure, rule-driven).

Matching is whole-token: text is split on non-alphanumerics (camelCase is not split), so
"supported" never matches inside "unsupported". Multi-word literals match as consecutive tokens.
"""

import logging
import re
from dataclasses import dataclass

from haversack.intake.rules import Entry, RuleSet

_TOKEN = re.compile(r"[^\W_]+")
_VERSION = re.compile(r"v\d+")
_TOOL_PREFIXES = frozenset({"stl", "lys", "lychee", "chitubox", "obj", "3mf"})

log = logging.getLogger(__name__)


def tokenize(text: str) -> list[str]:
    return _TOKEN.findall(text.lower())


def find_phrase(tokens: list[str], phrase: list[str], start: int = 0) -> int:
    """Index of the first run of consecutive `tokens` equal to `phrase`, or -1."""
    n = len(phrase)
    if n == 0:
        return -1
    for i in range(start, len(tokens) - n + 1):
        if tokens[i : i + n] == phrase:
            return i
    return -1


def strip_extension(filename: str, ext: str | None = None) -> str:
    """Drop a trailing extension: the given one, or any short alphanumeric one when `ext` is None."""
    if ext is not None:
        if not ext.lstrip("."):
            return filename
        suffix = "." + ext.lstrip(".")
        if filename.lower().endswith(suffix.lower()):
            return filename[: -len(suffix)]
        return filename
    m = re.search(r"\.[A-Za-z0-9]{1,5}$", filename)
    return filename[: m.start()] if m else filename


@dataclass(frozen=True)
class Tokens:
    support: str | None = None  # presupported | unsupported | None (caller maps None to unknown)
    scale_mm: int | None = None
    edition: str | None = None
    format: str | None = None  # from the extension; no rule involved
    part: str | None = None
    version: str | None = None  # v\d+ is fixed syntax, not a rule
    fired: tuple[int, ...] = ()  # ids of the rules behind support, scale, edition and part


def _hit(entry: Entry, tokens: list[str], spaced: str) -> int:
    """Position of the entry in the text (token index), or -1."""
    if entry.regex is not None:
        return 0 if entry.regex.search(spaced) else -1
    return find_phrase(tokens, tokenize(entry.value))


def detect_tokens(text: str, ext: str, rules: RuleSet) -> Tokens:
    ext = (ext or "").lstrip(".").lower()
    stem = strip_extension(text, ext)
    tokens = tokenize(stem)
    spaced = stem.replace("_", " ")  # so \b in rule regexes sees "_" as a separator
    fired: list[int] = []

    def note(rule_id: int) -> None:
        if rule_id not in fired:
            fired.append(rule_id)

    support = None
    # Unsupported markers win over supported ones.
    for want_unsupported in (True, False):
        for e in rules.support_tokens:
            if (e.result == "unsupported") == want_unsupported and _hit(e, tokens, spaced) >= 0:
                support = e.result
                note(e.rule_id)
                break
        if support:
            break

    scale_mm = None
    for e in rules.scale_regexes:
        m = e.regex.search(spaced) if e.regex is not None else None
        if m and m.groups():
            try:
                scale_mm = int(m.group(1))
            except (TypeError, ValueError):
                log.warning("skipping scale rule %s: group 1 is not an integer", e.rule_id)
                continue
            note(e.rule_id)
            break

    edition = None
    for e in rules.edition_tokens:
        if _hit(e, tokens, spaced) >= 0:
            edition = e.result
            note(e.rule_id)
            break

    part = None
    part_rule = None
    best = 0
    for e in rules.part_tokens:
        phrase = tokenize(e.value)
        if len(phrase) > best and find_phrase(tokens, phrase) >= 0:
            part, part_rule, best = e.result, e.rule_id, len(phrase)
    if part_rule is not None:
        note(part_rule)

    version = next((t for t in tokens if _VERSION.fullmatch(t)), None)

    return Tokens(
        support=support,
        scale_mm=scale_mm,
        edition=edition,
        format=ext or None,
        part=part,
        version=version,
        fired=tuple(fired),
    )


def model_stem(filename: str, rules: RuleSet, ext: str | None = None) -> str:
    """Lower-case, single-spaced file stem for grouping.

    Support, version and scale markers and leading tool prefixes (STL_, LYS_, ...) are removed
    anywhere/at the start. Part and edition words are removed only from the trailing run, and
    never the first remaining token, so "Shield Maiden" and "Wings of Fire" keep their names.
    Never empty: falls back to the raw stem. `ext` strips exactly that extension; None guesses.
    """
    stem = strip_extension(filename, ext) if ext is not None else strip_extension(filename)
    spaced = stem.replace("_", " ")
    raw = " ".join(tokenize(spaced)) or stem.strip().lower() or filename.strip().lower()
    for e in rules.scale_regexes:
        if e.regex is not None:
            spaced = e.regex.sub(" ", spaced)
    tokens = tokenize(spaced)
    drop = [False] * len(tokens)

    def mark(phrase: list[str]) -> None:
        pos = find_phrase(tokens, phrase)
        while pos >= 0:
            for i in range(pos, pos + len(phrase)):
                drop[i] = True
            pos = find_phrase(tokens, phrase, pos + len(phrase))

    for e in rules.support_tokens:
        if e.regex is None:
            mark(tokenize(e.value))
    for i, t in enumerate(tokens):
        if _VERSION.fullmatch(t):
            drop[i] = True
    for i, t in enumerate(tokens):
        if t not in _TOOL_PREFIXES or i + 1 >= len(tokens):
            break
        drop[i] = True
    kept = [t for t, d in zip(tokens, drop) if not d]

    phrases = sorted(
        (tokenize(e.value) for e in (*rules.part_tokens, *rules.edition_tokens) if e.regex is None),
        key=len,
        reverse=True,
    )
    while len(kept) > 1:
        for phrase in phrases:
            n = len(phrase)
            if phrase and n < len(kept) and kept[-n:] == phrase:
                kept = kept[:-n]
                break
        else:
            break
    return " ".join(kept) or raw
