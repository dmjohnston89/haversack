"""Metadata suggestions for candidate models (spec 8.4), each with confidence, rule id and explanation.

Facts are re-derived from the model's files (their Locations' paths), so suggestions can be re-run
after rules change. Accepted and ignored models are never touched; pinned fields are left alone.
"""

import json
import os
import re
from collections import Counter
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import (
    Category, Creator, File, Location, Model, Release, Rule, SourceRoot, Suggestion, Variant, VariantFile,
)
from haversack.intake.analyze import Analyzer, Seg, humanize, scope_root_part, scope_skip, split_scope_key
from haversack.intake.normalize import make_key, normalize_segment
from haversack.intake.rules import Entry, RuleSet
from haversack.intake.tokens import model_stem
from haversack.kinds import KIND_EXTENSIONS
from haversack.seed.store import category_for_path, creator_matcher
from haversack.seed.taxonomy import KeywordMatcher

NAME_SEGMENT, NAME_STEM = 0.8, 0.5
CREATOR_ALIAS, CREATOR_PATTERN = 0.9, 0.6
RELEASE_CONF = 0.7
RESIN, FDM, EITHER = 0.8, 0.7, 0.5
THUMBNAIL = 0.6
THUMBNAIL_3MF = 0.5  # the slicer's own preview inside a 3MF, used only when no image is found
THUMBNAIL_LYS = 0.45  # the preview inside a Lychee scene (shows supports), after a 3MF's
NO_CREATOR_FACTOR = 0.9
CATEGORY_CURATED, PURCHASED_CURATED, CREATOR_HASH = 0.8, 0.8, 0.7
CATEGORY_KEYWORD = 0.4

PROJECT_EXTS = frozenset(KIND_EXTENSIONS["slicer_project"])  # Lychee / Chitubox projects are resin-only
RESIN_SLICED_EXTS = frozenset(KIND_EXTENSIONS["sliced"] - {"gcode"})
FDM_EXTS = {"gcode": "FDM sliced files present", "3mf": "3MF project files present"}  # rank 0, 1
SUGGESTED_FIELDS = ("name", "creator", "release", "print_type", "purchased", "thumbnail", "category")
_WORD = re.compile(r"[^\W_]+")
_TRIM = " _-."
_IN_CHUNK = 900


@dataclass(frozen=True)
class Draft:
    field: str
    value: object
    confidence: float
    rule_id: int | None
    text: str  # explanation without the rule label


def builtin(rules: RuleSet, op: str) -> Entry | None:
    """A builtin suggestion-source rule (kind normalize) by op."""
    return next((e for e in rules.normalize if e.value == op), None)


def builtin_id(rules: RuleSet, op: str) -> int | None:
    e = builtin(rules, op)
    return e.rule_id if e is not None else None


def source_ids(session: Session, rules: RuleSet) -> dict[str, int]:
    """Rule id per suggestion-source op: the active rule, else the builtin row even if disabled,
    so a suggestion never goes out without a rule id."""
    fallback: dict[str, int] = {}
    for r in session.scalars(
        select(Rule).where(Rule.kind == "normalize", Rule.origin == "builtin").order_by(Rule.id)
    ):
        op = (r.payload or {}).get("op")
        if op:
            fallback.setdefault(op, r.id)
    active: dict[str, int] = {}
    for e in rules.normalize:
        active.setdefault(e.value, e.rule_id)
    return {**fallback, **active}


def rule_labels(session: Session, ids) -> dict[int, str]:
    ids = {i for i in ids if i is not None}
    if not ids:
        return {}
    return {
        r.id: f"{r.kind}/{(r.payload or {}).get('name') or r.id}"
        for r in session.scalars(select(Rule).where(Rule.id.in_(ids)))
    }


def explain(text: str, rule_id: int | None, labels: dict[int, str]) -> str:
    if rule_id is None:
        return text
    return f"{text} (rule {labels.get(rule_id, f'#{rule_id}')})"


def _alias_remainder(alias, display: str) -> str:
    """What is left of a creator segment after the alias part ("Bestiarum 2021-10 - X" -> "2021-10 - X")."""
    if alias.pattern_type == "prefix":
        n = len(make_key(alias.pattern).split())
        words = list(_WORD.finditer(display))
        return display[words[n - 1].end():].strip(_TRIM) if 0 < n <= len(words) else ""
    if alias.pattern_type == "regex" and alias.regex is not None:
        m = alias.regex.search(display)
        return display[m.end():].strip(_TRIM) if m and m.start() == 0 else ""
    return ""


class _Facts:
    """Creator and release found in the folders above a model's name."""

    def __init__(self, rules: RuleSet, ids: dict[str, int]):
        self.rules = rules
        self.release_fallback = ids.get("release_date_led")
        self.aliases = {a.rule_id: a for a in rules.aliases}
        self.patterns = [e for e in rules.normalize if e.value == "creator_pattern" and e.regex is not None]
        self.date_ids = {e.rule_id for e in rules.normalize if e.value == "date_hint"}
        self.creator: Draft | None = None
        self.release: Draft | None = None

    def scan(self, above: list[Seg]) -> None:
        creator: Draft | None = None
        release: Draft | None = None
        for seg in above:
            display = seg.norm.display
            found: Draft | None = None
            if seg.cls.kind == "creator" and seg.cls.fired and seg.cls.fired[0] in self.aliases:
                alias = self.aliases[seg.cls.fired[0]]
                found = Draft("creator", alias.creator, CREATOR_ALIAS, alias.rule_id,
                              f'Creator from alias match on "{display}"')
                rest = _alias_remainder(alias, display)
                if rest and release is None:
                    norm = normalize_segment(rest, self.rules)
                    if norm.date_hint:
                        rule = next((i for i in norm.fired if i in self.date_ids), self.release_fallback)
                        release = Draft("release", {"title": norm.display, "date": norm.date_hint}, RELEASE_CONF,
                                        rule, f'Release "{norm.display}" ({norm.date_hint}) from folder "{display}"')
            else:
                for e in self.patterns:
                    m = e.regex.search(display)
                    name = m.groupdict().get("name") if m else None
                    if name and name.strip(_TRIM):
                        found = Draft("creator", name.strip(_TRIM), CREATOR_PATTERN, e.rule_id,
                                      f'Creator from Patreon-style folder name "{display}"')
                        break
            if found is not None and (creator is None or found.confidence > creator.confidence):
                creator = found
            if (
                found is None and creator is not None and release is None
                and seg.cls.kind == "release" and seg.norm.date_hint
            ):
                rule = next((i for i in seg.cls.fired if i in self.date_ids), self.release_fallback)
                release = Draft("release", {"title": display, "date": seg.norm.date_hint}, RELEASE_CONF, rule,
                                f'Release "{display}" ({seg.norm.date_hint}) from date-led folder "{display}" '
                                f'under creator "{creator.value}"')
        if creator is not None and (self.creator is None or creator.confidence > self.creator.confidence):
            self.creator = creator
            self.release = release
        elif self.release is None and release is not None and creator is not None:
            self.release = release


def _image_rows(session: Session, root_id: int, archive_id: int | None, folder: str, recursive: bool):
    """(Location, File) image rows in a folder (its subtree when `recursive`), hashed and live."""
    q = (
        select(Location, File)
        .join(File, File.id == Location.file_id)
        .where(Location.root_id == root_id, Location.kind == "image", Location.missing.is_(False))
    )
    if archive_id is None:
        if folder:
            q = q.where(Location.rel_path > folder + "/", Location.rel_path < folder + "0")
        elif not recursive:
            q = q.where(Location.rel_path.not_like("%/%"))
        if not recursive:
            q = q.where(Location.archive_location_id.is_(None))
    else:
        q = q.where(Location.archive_location_id == archive_id)
        if folder:
            q = q.where(Location.member_path > folder + "/", Location.member_path < folder + "0")
    rows = session.execute(q).all()
    if recursive:
        return rows
    return [
        (loc, f) for loc, f in rows
        if os.path.dirname((loc.member_path if archive_id is not None else loc.rel_path) or "") == folder
    ]


def _display_path(loc: Location) -> str:
    return f"{loc.rel_path}/{loc.member_path}" if loc.member_path else loc.rel_path


def infer_print_type(
    files: list[tuple[str | None, str, str]], rules: RuleSet, ids: dict[str, int],
    presupported_rule: int | None = None,
) -> Draft:
    """The print type a model's files point to: resin evidence, else fdm evidence, else either.

    Each file is (format, support, path text) in the model's file order; the path text is the file's
    folders and name joined by " / ". `presupported_rule` is cited when presupported files decide it
    (`compute` passes the first presupported file's support rule); default the print-type-resin rule.
    """
    resin: Draft | None = None
    resin_rank = 99
    fdm: Draft | None = None  # used only when nothing says resin
    fdm_rank = 99
    fdm_words = [e for e in rules.normalize if e.value == "print_type_fdm" and e.regex is not None]
    for fmt, support, text in files:
        fmt = (fmt or "").lower()
        if fmt in PROJECT_EXTS and resin_rank > 0:
            resin_rank, resin = 0, Draft("print_type", "resin", RESIN, ids.get("print_type_resin"),
                                         "Print type resin: Lychee/Chitubox project files present")
        elif support == "presupported" and resin_rank > 1:
            resin_rank, resin = 1, Draft("print_type", "resin", RESIN,
                                         presupported_rule or ids.get("print_type_resin"),
                                         "Print type resin: presupported files present")
        elif fmt in RESIN_SLICED_EXTS and resin_rank > 2:
            resin_rank, resin = 2, Draft("print_type", "resin", RESIN, ids.get("print_type_resin"),
                                         f"Print type resin: resin sliced files present (.{fmt})")
        if resin is None and fdm_rank > 0:
            if fmt in FDM_EXTS:
                rank = list(FDM_EXTS).index(fmt)
                if rank < fdm_rank:
                    fdm_rank, fdm = rank, Draft("print_type", "fdm", FDM, ids.get("print_type_fdm"),
                                                f"Print type fdm: {FDM_EXTS[fmt]} (.{fmt})")
            elif fdm_rank > 2:
                for e in fdm_words:
                    m = e.regex.search(text)
                    if m:
                        fdm_rank, fdm = 2, Draft("print_type", "fdm", FDM, e.rule_id,
                                                 f'Print type fdm: "{m.group(0)}" in the path')
                        break
    return resin or fdm or Draft("print_type", "either", EITHER, ids.get("print_type_either"),
                                 "Print type either: no resin-only files present")


def _model_folder(session: Session, loc: Location, seg: Seg | None) -> str:
    """The path (from the root) of the folder holding a model's file: its model folder `seg` when one was
    found, else the file's own folder. Inside an archive it is the archive's path plus the inner folder."""
    if seg is None:
        return os.path.dirname(_display_path(loc))
    if seg.archive_id is None:
        return seg.folder
    archive = session.get(Location, seg.archive_id)
    base = _display_path(archive) if archive is not None else ""
    return f"{base}/{seg.folder}" if seg.folder else base


def _curated_category(session: Session, config: Config, folders: list[tuple[int, str]], ids) -> Draft | None:
    """The category of the confirmed tree that the model folder (relative to the curated prefix) falls in."""
    cur = config.curated
    rule_id = ids.get("category_curated")
    if cur is None or rule_id is None:
        return None
    root_id = session.scalar(select(SourceRoot.id).where(SourceRoot.name == cur.root))
    prefix = cur.prefix.strip("/")
    found: dict[str, int | None] = {}
    votes: Counter[int] = Counter()
    for loc_root, folder in folders:
        if loc_root != root_id or (prefix and not folder.startswith(prefix + "/")):
            continue
        rel = folder[len(prefix) + 1:] if prefix else folder
        if rel not in found:
            found[rel] = category_for_path(session, rel)
        if found[rel] is not None:
            votes[found[rel]] += 1
    if not votes:
        return None
    cat_id = votes.most_common(1)[0][0]  # ties: the first file's
    cat = session.get(Category, cat_id)
    return Draft("category", [cat_id], CATEGORY_CURATED, rule_id,
                 f'Category "{cat.name if cat else cat_id}" from the curated folder tree')


def _keyword_category(session: Session, rules: RuleSet, names: list[str], ids) -> Draft | None:
    """The category whose keywords match the model's own name, else its own folder's name (never an ancestor)."""
    rule_id = ids.get("category_keyword")
    if rule_id is None:
        return None
    entries = []
    for raw in rules.category_keywords:
        try:
            cat_id, words = int(raw.payload["category_id"]), list(raw.payload["keywords"])
        except (KeyError, TypeError, ValueError):
            continue
        if session.get(Category, cat_id) is not None:
            entries.append((cat_id, words))
    if not entries:
        return None
    matcher = KeywordMatcher(entries)
    for name in names:
        hit = _deepest_on_one_chain(session, matcher.best(name))
        if hit is not None:
            cat = session.get(Category, hit[0])
            return Draft("category", [hit[0]], CATEGORY_KEYWORD, rule_id,
                         f'Category "{cat.name}" from the word "{hit[1]}"')
    return None


def _deepest_on_one_chain(session: Session, hits: list[tuple[int, str]]) -> tuple[int, str] | None:
    """The one best keyword hit, or, when the tied categories all lie on one Category ancestor chain (a
    creature and its family), the deepest of them. A tie across unrelated categories gives None."""
    for cat_id, phrase in hits:
        above: set[int] = set()
        cat = session.get(Category, cat_id)
        while cat is not None and cat.parent_id is not None and cat.parent_id not in above:
            above.add(cat.parent_id)
            cat = session.get(Category, cat.parent_id)
        if all(other == cat_id or other in above for other, _ in hits):
            return cat_id, phrase
    return None


def _hash_creator(session: Session, analyzer: Analyzer, facts: _Facts, locs: list[Location], ids) -> Draft | None:
    """The creator that the library (NAS) copies of the model's mesh files sit under: one creator must hold
    a strict majority of the files that have a copy under any creator."""
    rule_id = ids.get("creator_hash_match")
    own = {loc.id for loc in locs}
    file_ids = list(dict.fromkeys(loc.file_id for loc in locs if loc.kind == "mesh" and loc.file_id is not None))
    if rule_id is None or not file_ids:
        return None
    copies = sorted((c for i in range(0, len(file_ids), _IN_CHUNK) for c in session.scalars(
        select(Location)
        .join(SourceRoot, SourceRoot.id == Location.root_id)
        .where(SourceRoot.kind == "library", Location.file_id.in_(file_ids[i:i + _IN_CHUNK]),
               Location.missing.is_(False), Location.is_leftover.is_(False))
    ) if c.id not in own), key=lambda c: c.id)
    if not copies:
        return None
    match = creator_matcher(session, facts.rules)
    per_file: dict[int, dict[str, str]] = {}  # file -> creator -> first folder naming it
    for copy in copies:
        for seg in analyzer.chain(copy)[0]:
            name = None
            if seg.cls.kind == "creator" and seg.cls.fired and seg.cls.fired[0] in facts.aliases:
                name = facts.aliases[seg.cls.fired[0]].creator
            if name is None:
                name = match(seg.raw)
            if name is not None:
                per_file.setdefault(copy.file_id, {}).setdefault(name, seg.raw)
                break  # the outermost creator folder of this copy
    n = len(per_file)
    ranked = Counter(name for names in per_file.values() for name in names).most_common(2)
    if not ranked or ranked[0][1] * 2 <= n or (len(ranked) > 1 and ranked[1][1] == ranked[0][1]):
        return None
    name, k = ranked[0]
    folder = next(per_file[f][name] for f in file_ids if name in per_file.get(f, {}))
    return Draft("creator", name, CREATOR_HASH, rule_id,
                 f'Creator from NAS copies under "{folder}" ({k} of {n} files)')


def compute(session: Session, model: Model, rules: RuleSet, config: Config | None = None) -> list[Draft]:
    """The suggestions the model's files support right now (not yet written).

    Only with a `config` do curated models get a category and purchased-scope models get purchased."""
    root_part, _, name_key = split_scope_key(model.scope_key or "")
    rows = session.execute(
        select(VariantFile, Variant, Location)
        .join(Variant, Variant.id == VariantFile.variant_id)
        .join(Location, Location.id == VariantFile.location_id)
        .where(Variant.model_id == model.id)
        .order_by(Location.id)
    ).all()
    if not rows:
        return []
    analyzer = Analyzer(rules, lambda i: session.get(Location, i))
    ids = source_ids(session, rules)
    facts = _Facts(rules, ids)
    root_names = {r.id: r.name for r in session.scalars(select(SourceRoot))}
    drafts: list[Draft] = []
    name: Draft | None = None
    folders: dict[tuple, None] = {}  # (root_id, archive_id, folder, recursive) -> thumbnail search places
    print_files: list[tuple[str | None, str, str]] = []  # (format, support, path text) for infer_print_type
    presupported_rule: int | None = None  # the first presupported file's support rule
    seen_presupported = False
    project_3mf: Location | None = None  # first 3MF file, for its embedded preview
    project_lys: Location | None = None  # first Lychee scene, likewise
    model_folders: list[tuple[int, str]] = []  # (root id, model folder path) per file
    for vf, variant, loc in rows:
        # Skip the scope prefix folders exactly as grouping did (the key's root part is "<root>/<prefix>").
        root_name = root_names.get(loc.root_id, "")
        prefix = root_part[len(root_name) + 1:] if root_part.startswith(root_name + "/") else ""
        segs, filename = analyzer.chain(loc)
        n = 0
        while n < scope_skip(prefix) and n < len(segs) and segs[n].archive_id is None:
            n += 1
        segs = segs[n:]
        # The model folder is the outermost one carrying the model name ("Behir/" of "Behir/Behir 32mm/").
        idx = next((i for i in range(len(segs)) if segs[i].key == name_key and segs[i].role == "name"), None)
        if idx is not None:
            deepest = max(i for i in range(len(segs)) if segs[i].key == name_key and segs[i].role == "name")
            seg = segs[idx]
            if name is None or name.confidence < NAME_SEGMENT:
                where = "archive" if segs[deepest].is_archive else "folder"
                name = Draft("name", segs[deepest].display, NAME_SEGMENT,
                             ids.get("name_segment"), f'Name from {where} "{segs[deepest].norm.display}"')
            facts.scan(segs[:idx])
            folders[(loc.root_id, seg.archive_id, seg.folder, True)] = None
            model_folders.append((loc.root_id, _model_folder(session, loc, seg)))
        else:
            if name is None:
                name = Draft("name", humanize(name_key), NAME_STEM, ids.get("name_stem"),
                             f'Name from file name "{filename}"')
            facts.scan(segs)
            model_folders.append((loc.root_id, _model_folder(session, loc, None)))
            container = loc.archive_location_id
            inner = loc.member_path if container is not None else loc.rel_path
            folders[(loc.root_id, container, os.path.dirname(inner or ""), False)] = None
        fmt = (vf.format or loc.ext or "").lower()
        if fmt == "3mf" and project_3mf is None and loc.file_id is not None:
            project_3mf = loc
        if fmt == "lys" and project_lys is None and loc.file_id is not None:
            project_lys = loc
        if variant.support == "presupported" and not seen_presupported:
            seen_presupported = True
            presupported_rule = analyzer.tokens(segs, filename, loc.ext).support_rule
        print_files.append((fmt, variant.support, " / ".join([*(s.raw for s in segs), filename])))
    if name is not None:
        drafts.append(name)
    creator = facts.creator
    if creator is None or creator.rule_id not in facts.aliases:
        # No alias match on the model's own path: its library copies' creator beats a mere pattern name.
        hashed = _hash_creator(session, analyzer, facts, [loc for _, _, loc in rows], ids)
        if hashed is not None:
            creator = hashed
    if creator is not None:
        drafts.append(creator)
    scope_purchased = config is not None and ids.get("purchased_curated") is not None and any(
        s.purchased and scope_root_part(s.root, s.prefix) == root_part for s in config.all_inbox_scopes())
    if scope_purchased:
        drafts.append(Draft("purchased", True, PURCHASED_CURATED, ids.get("purchased_curated"),
                            "Purchased: everything in this inbox scope is purchased"))
    if facts.release is not None:
        drafts.append(facts.release)
        value = facts.release.value
        # A release is only ever suggested under a creator; match the release of that creator only.
        purchased = None
        if creator is not None:
            purchased = session.scalars(
                select(Release)
                .join(Creator, Creator.id == Release.creator_id)
                .where(
                    func.lower(Creator.name) == str(creator.value).lower(),
                    func.lower(Release.title) == value["title"].lower(),
                    Release.purchased.is_(True),
                    (Release.date_hint.is_(None)) | (Release.date_hint == value["date"]),
                )
                .limit(1)
            ).first()
        if purchased is not None and not scope_purchased:
            drafts.append(Draft("purchased", True, RELEASE_CONF, ids.get("purchased_release"),
                                f'Purchased: release "{purchased.title}" is marked purchased'))
    drafts.append(infer_print_type(print_files, rules, ids, presupported_rule))
    best = None
    for root_id, archive_id, folder, recursive in folders:
        for loc, f in _image_rows(session, root_id, archive_id, folder, recursive):
            if not recursive:
                fname = (loc.member_path or loc.rel_path).rsplit("/", 1)[-1]
                if make_key(model_stem(fname, rules, loc.ext)) != name_key:
                    continue
            if best is None or (f.size, -f.id) > (best[1].size, -best[1].id):
                best = (loc, f)
    if best is not None:
        drafts.append(Draft("thumbnail", best[1].id, THUMBNAIL, ids.get("thumbnail_image"),
                            f'Thumbnail from image "{_display_path(best[0])}"'))
    elif project_3mf is not None:
        drafts.append(Draft("thumbnail", project_3mf.file_id, THUMBNAIL_3MF, ids.get("thumbnail_3mf"),
                            f'Thumbnail from the preview inside 3MF "{_display_path(project_3mf)}"'))
    elif project_lys is not None:
        drafts.append(Draft("thumbnail", project_lys.file_id, THUMBNAIL_LYS, ids.get("thumbnail_lys"),
                            f'Thumbnail from the preview inside Lychee scene "{_display_path(project_lys)}"'))
    if config is not None:
        category = _curated_category(session, config, model_folders, ids)
        if category is not None:
            drafts.append(category)
    if not any(d.field == "category" for d in drafts):
        own = [model.name or ""]
        for _, folder in model_folders:
            last = folder.rsplit("/", 1)[-1]
            if last and last not in own:
                own.append(last)
        keyword = _keyword_category(session, rules, own, ids)
        if keyword is not None:
            drafts.append(keyword)
    return [d for d in drafts if d.rule_id is not None]  # every suggestion carries a rule id


def json_key(value) -> str:
    return json.dumps(value, sort_keys=True)


def model_confidence(model: Model, drafts: list[Draft]) -> float | None:
    pinned = set(model.pinned_fields or [])
    by_field = {d.field: d for d in drafts}
    name = 1.0 if "name" in pinned else (by_field["name"].confidence if "name" in by_field else None)
    creator = 1.0 if "creator" in pinned else (by_field["creator"].confidence if "creator" in by_field else None)
    if name is None:
        return None
    return round(min(name, creator) if creator is not None else name * NO_CREATOR_FACTOR, 4)


@dataclass
class SuggestPlan:
    """What `suggest_for` would write for a candidate, computed without writing anything."""

    keep: list[Suggestion]
    supersede: list[Suggestion]
    add: list[tuple[Draft, str]]  # (draft, explanation)
    name: str | None  # the new model name, if it changes
    confidence: float | None

    def changes(self, model: Model) -> bool:
        return bool(self.supersede or self.add or self.name is not None or self.confidence != model.confidence)


def plan_suggestions(
    session: Session, model: Model, rules: RuleSet, config: Config | None = None
) -> SuggestPlan | None:
    """The pending-suggestion changes for a candidate under `rules`; None for non-candidates. Read-only."""
    if model.status != "candidate":
        return None
    pinned = set(model.pinned_fields or [])
    drafts = [d for d in compute(session, model, rules, config) if d.field not in pinned]
    labels = rule_labels(session, (d.rule_id for d in drafts))
    wanted = {d.field: (d, explain(d.text, d.rule_id, labels)) for d in drafts}
    pending = session.scalars(
        select(Suggestion)
        .where(Suggestion.model_id == model.id, Suggestion.status == "pending", Suggestion.field.in_(SUGGESTED_FIELDS))
        .order_by(Suggestion.id)
    ).all()
    rejected = {
        (s.field, json_key(s.value))
        for s in session.scalars(
            select(Suggestion).where(Suggestion.model_id == model.id, Suggestion.status == "rejected")
        )
    }
    wanted = {f: w for f, w in wanted.items() if (f, json_key(w[0].value)) not in rejected}  # never resurrect
    keep: list[Suggestion] = []
    supersede: list[Suggestion] = []
    kept: set[str] = set()
    for s in pending:
        if s.field in pinned:
            continue
        want = wanted.get(s.field)
        if want is not None and s.field not in kept and (s.value, s.confidence, s.rule_id, s.explanation) == (
            want[0].value, want[0].confidence, want[0].rule_id, want[1]
        ):
            kept.add(s.field)
            keep.append(s)
        else:
            supersede.append(s)
    add = [w for field, w in wanted.items() if field not in kept]
    name = None
    if "name" not in pinned and "name" in wanted and model.name != wanted["name"][0].value:
        name = wanted["name"][0].value
    confidence = model_confidence(model, [d for d, _ in wanted.values()])  # rejected ones do not count
    return SuggestPlan(keep, supersede, add, name, confidence)


def suggest_for(session: Session, model: Model, rules: RuleSet, config: Config | None = None) -> list[Suggestion]:
    """(Re)write the pending suggestions of a candidate model; returns its pending suggestions.

    A pending suggestion identical to a fresh one is kept; others for unpinned fields are
    superseded. Pinned fields' suggestions are never touched. Non-candidates return []. Without a
    `config` there are no curated category or purchased-scope suggestions.
    """
    plan = plan_suggestions(session, model, rules, config)
    if plan is None:
        return []
    for s in plan.supersede:
        s.status = "superseded"
    result = list(plan.keep)
    for d, text in plan.add:
        s = Suggestion(model_id=model.id, field=d.field, value=d.value, confidence=d.confidence,
                       rule_id=d.rule_id, explanation=text, status="pending")
        session.add(s)
        result.append(s)
    if plan.name is not None:
        model.name = plan.name
    if model.confidence != plan.confidence:
        model.confidence = plan.confidence
    session.flush()
    return result
