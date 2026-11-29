"""Path analysis for one indexed file (spec 8.3 steps 1-4): segments, model name, prefix, variant tokens.

A Location's path is its directory segments, then for an archive member the archive's stem (as a
folder-like segment) and the member's own directory segments; nested archives repeat that. The
file name is the member's (or the loose file's) name. Pure apart from looking up archive rows.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass

from haversack.db.models import Location
from haversack.intake.classify import SegClass, _covered_by, classify_segment
from haversack.intake.normalize import NormSeg, make_key, normalize_segment
from haversack.intake.rules import RuleSet
from haversack.intake.tokens import Tokens, detect_tokens, find_phrase, model_stem, strip_extension, tokenize


@dataclass(frozen=True)
class Seg:
    raw: str
    norm: NormSeg
    cls: SegClass
    archive_id: int | None  # container: None = the root's loose tree, else the archive Location
    folder: str  # this folder's path inside its container ("" = the archive itself)
    # Model-boundary view (spec 8.3 step 4): a name segment's key and display without support, scale,
    # edition and version tokens; role is cls.kind, or "part" for a name made only of part words.
    key: str = ""
    display: str = ""
    role: str = ""

    @property
    def is_archive(self) -> bool:
        return self.archive_id is not None and self.folder == ""


@dataclass(frozen=True)
class FileTokens:
    support: str  # presupported | unsupported | unknown
    support_rule: int | None
    scale_mm: int | None
    edition: str  # "full" when unmarked
    part: str | None  # humanized ("Arm Left")
    format: str | None


@dataclass(frozen=True)
class PathInfo:
    segs: tuple[Seg, ...]
    filename: str
    name_index: int | None  # index into segs of the model-name segment; None = name from the file stem
    name_key: str  # "" when nothing usable is left (such a file is not grouped)
    name_display: str
    prefix_key: str  # creator/release/name segment keys above the model name, joined by " / "
    tokens: FileTokens

    def scope_key(self, root_part: str) -> str:
        """`root_part` is the root name, or "<root>/<scope prefix>" for a scope with a prefix."""
        return f"{root_part}|{self.prefix_key}|{self.name_key}"


_WORD = re.compile(r"[^\W_]+")
_NOISE_LEAD = re.compile(r"\s+-\s+")


def humanize(key: str) -> str:
    return " ".join(w[:1].upper() + w[1:] for w in key.replace("_", " ").split())


def display_name(display: str) -> str:
    return " ".join(display.replace("_", " ").split())


def split_scope_key(scope_key: str) -> tuple[str, str, str]:
    """(root part, prefix key, name key); the root part may be "<root>/<scope prefix>"."""
    root, _, rest = scope_key.partition("|")
    prefix, _, name = rest.rpartition("|")
    return root, prefix, name


def scope_root_part(root: str, prefix: str) -> str:
    prefix = prefix.strip("/")
    return f"{root}/{prefix}" if prefix else root


def scope_skip(prefix: str) -> int:
    """How many leading loose folders a scope prefix covers."""
    prefix = prefix.strip("/")
    return len(prefix.split("/")) if prefix else 0


class Analyzer:
    """Analyses Locations against one RuleSet, caching per-segment work across files."""

    def __init__(self, rules: RuleSet, archive: Callable[[int], Location | None]):
        self.rules = rules
        self._archive = archive
        self._segs: dict[str, tuple[NormSeg, SegClass, str, str, str]] = {}
        self._seg_tokens: dict[str, Tokens] = {}
        self._support_ids = {e.rule_id for e in rules.support_tokens}

    def seg(self, raw: str, archive_id: int | None, folder: str) -> Seg:
        hit = self._segs.get(raw)
        if hit is None:
            norm = normalize_segment(raw, self.rules)
            cls = classify_segment(norm, self.rules)
            key, display, role = norm.key, display_name(norm.display), cls.kind
            if cls.kind == "name":
                named = self._without_noise_lead(norm)
                key, display = named.key, display_name(named.display)
                if self._parts_only(named.key):
                    role = "part"
                else:
                    key, display = self._model_name(named)
            hit = self._segs[raw] = (norm, cls, key, display, role)
        return Seg(raw, hit[0], hit[1], archive_id, folder, hit[2], hit[3], hit[4])

    def _without_noise_lead(self, norm: NormSeg) -> NormSeg:
        """Drop leading noise words followed by " - " ("3MF File - Porch Goose" -> "Porch Goose")."""
        pieces = _NOISE_LEAD.split(norm.display, maxsplit=1)
        if len(pieces) != 2 or not make_key(pieces[1]):
            return norm
        lead, rest = pieces
        lead_norm = NormSeg(display=lead, key=make_key(lead))
        if not lead_norm.key or not _covered_by(lead_norm, self.rules.noise_tokens):
            return norm
        return NormSeg(display=rest.strip(), key=make_key(rest), date_hint=norm.date_hint, fired=norm.fired)

    def _parts_only(self, key: str) -> bool:
        """True if the segment is nothing but part words ("Body", "Left Arm")."""
        tokens = tokenize(key)
        phrases = sorted((tokenize(e.value) for e in self.rules.part_tokens), key=len, reverse=True)
        i = 0
        while i < len(tokens):
            for phrase in phrases:
                if phrase and find_phrase(tokens[i : i + len(phrase)], phrase) == 0:
                    i += len(phrase)
                    break
            else:
                return False
        return bool(tokens)

    def _model_name(self, norm: NormSeg) -> tuple[str, str]:
        """Key and display of a name segment without its support/scale/edition/version tokens."""
        key = make_key(model_stem(norm.display, self.rules, ext=""))
        if not key or key == norm.key:
            return norm.key, display_name(norm.display)
        kept = key.split()
        words, j = [], 0
        for word in _WORD.findall(norm.display):
            if j < len(kept) and word.lower() == kept[j]:
                words.append(word)
                j += 1
        display = " ".join(words) if j == len(kept) else humanize(key)
        return key, display

    def chain(self, loc: Location) -> tuple[list[Seg], str]:
        """All segments of `loc`'s path (outermost first) and its file name."""
        if loc.archive_location_id is None:
            parts = loc.rel_path.split("/")
            return [self.seg(p, None, "/".join(parts[: i + 1])) for i, p in enumerate(parts[:-1])], parts[-1]
        parent = self._archive(loc.archive_location_id)
        if parent is None:  # should not happen; analyse what the row itself says
            parts = (loc.member_path or loc.rel_path).split("/")
            return [self.seg(p, loc.archive_location_id, "/".join(parts[: i + 1])) for i, p in enumerate(parts[:-1])], parts[-1]
        segs, archive_name = self.chain(parent)
        segs.append(self.seg(strip_extension(archive_name, parent.ext), parent.id, ""))
        parts = (loc.member_path or "").split("/")
        segs += [self.seg(p, parent.id, "/".join(parts[: i + 1])) for i, p in enumerate(parts[:-1])]
        return segs, parts[-1]

    def seg_tokens(self, seg: Seg) -> Tokens:
        hit = self._seg_tokens.get(seg.raw)
        if hit is None:
            hit = self._seg_tokens[seg.raw] = detect_tokens(seg.norm.display, "", self.rules)
        return hit

    def support_rule(self, tokens: Tokens) -> int | None:
        return next((i for i in tokens.fired if i in self._support_ids), None)

    def tokens(self, segs: list[Seg] | tuple[Seg, ...], filename: str, ext: str) -> FileTokens:
        """Variant tokens from the file name, falling back to the folders (deepest first)."""
        t = detect_tokens(filename, ext, self.rules)
        support, support_rule = t.support, self.support_rule(t) if t.support else None
        scale, edition, part = t.scale_mm, t.edition, t.part
        if part is None:  # a part-only folder ("Head/") names the part of the files inside
            part = next((self.seg_tokens(s).part for s in reversed(segs) if s.role == "part"), None)
        for seg in reversed(segs):
            if support and scale is not None and edition:
                break
            st = self.seg_tokens(seg)
            if support is None and st.support:
                support, support_rule = st.support, self.support_rule(st)
            if scale is None and st.scale_mm is not None:
                scale = st.scale_mm
            if edition is None and st.edition:
                edition = st.edition
        if part is not None and edition == part:  # "Base" names a part, not a base-only edition
            edition = None
        return FileTokens(
            support=support or "unknown",
            support_rule=support_rule,
            scale_mm=scale,
            edition=edition or "full",
            part=humanize(part) if part else None,
            format=t.format,
        )

    def analyze(self, loc: Location, skip: int = 0) -> PathInfo:
        """Analyse `loc`, ignoring its first `skip` loose folders (the scope prefix)."""
        segs, filename = self.chain(loc)
        n = 0
        while n < skip and n < len(segs) and segs[n].archive_id is None:
            n += 1
        segs = segs[n:]
        name_index = next(
            (i for i in range(len(segs) - 1, -1, -1) if segs[i].role == "name" and segs[i].key), None
        )
        if name_index is not None:
            seg = segs[name_index]
            name_key, name_display = seg.key, seg.display
            above = segs[:name_index]
        else:
            stem = model_stem(filename, self.rules, loc.ext)
            name_key = make_key(stem)
            name_display = humanize(name_key)
            above = segs
        # Every identifying folder above the model (noise, buckets and parts aside) keeps same-named
        # models apart; folders repeating the model name ("Goblin/Goblin/", "Behir/Behir.zip") and
        # adjacent repeats collapse, so nesting never splits a model.
        prefix: list[str] = []
        for s in above:
            if s.role in ("creator", "release", "name") and s.key and s.key != name_key:
                if not prefix or prefix[-1] != s.key:
                    prefix.append(s.key)
        prefix_key = " / ".join(prefix)
        return PathInfo(
            segs=tuple(segs),
            filename=filename,
            name_index=name_index,
            name_key=name_key,
            name_display=name_display,
            prefix_key=prefix_key,
            tokens=self.tokens(segs, filename, loc.ext),
        )
