"""Segment classification: creator alias, release, noise, bucket, else a model name. Pure."""

from dataclasses import dataclass

from haversack.intake.normalize import NormSeg, make_key
from haversack.intake.rules import Entry, RuleSet
from haversack.intake.tokens import tokenize


@dataclass(frozen=True)
class SegClass:
    kind: str  # noise | creator | release | bucket | name
    fired: tuple[int, ...] = ()


def _creator(norm: NormSeg, rules: RuleSet) -> list[int]:
    for a in rules.aliases:
        if a.pattern_type == "regex":
            hit = a.regex is not None and (a.regex.search(norm.display) or a.regex.search(norm.key))
        else:
            p = make_key(a.pattern)
            if a.pattern_type == "prefix":
                hit = bool(p) and (norm.key == p or norm.key.startswith(p + " "))
            else:
                hit = norm.key == p
        if hit:
            return [a.rule_id]
    return []


def _covered_by(norm: NormSeg, entries: tuple[Entry, ...]) -> list[int]:
    """Rule ids if the whole segment consists of tokens from `entries`, else []."""
    for e in entries:
        if e.regex is not None and e.regex.fullmatch(norm.key):
            return [e.rule_id]
    tokens = tokenize(norm.key)
    if not tokens:
        return []
    phrases = sorted(
        ((tokenize(e.value), e) for e in entries if e.regex is None), key=lambda p: -len(p[0])
    )
    ids: list[int] = []
    i = 0
    while i < len(tokens):
        used = None
        for phrase, e in phrases:
            if phrase and tokens[i : i + len(phrase)] == phrase:
                i += len(phrase)
                used = e
                break
        if used is None:
            for e in entries:
                if e.regex is not None and e.regex.fullmatch(tokens[i]):
                    i += 1
                    used = e
                    break
        if used is None:
            return []
        if used.rule_id not in ids:
            ids.append(used.rule_id)
    return ids


def classify_segment(norm: NormSeg, rules: RuleSet) -> SegClass:
    ids = _creator(norm, rules)
    if ids:
        return SegClass("creator", tuple(ids))
    if norm.date_hint is not None:
        date_ids = {e.rule_id for e in rules.normalize if e.value == "date_hint"}
        return SegClass("release", tuple(i for i in norm.fired if i in date_ids))
    for e in rules.normalize:
        if e.value == "transfer_prefix" and e.regex is not None and e.regex.fullmatch(norm.key):
            return SegClass("noise", (e.rule_id,))
    noise_only = _covered_by(norm, rules.noise_tokens)
    if noise_only:
        return SegClass("noise", tuple(noise_only))
    # Mixed noise and bucket words ("Heroes STL", "New Models") are a bucket.
    mixed = _covered_by(norm, rules.noise_tokens + rules.bucket_tokens)
    if mixed:
        return SegClass("bucket", tuple(mixed))
    return SegClass("name")
