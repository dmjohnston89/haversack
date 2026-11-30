"""`haversack support measure`: how accurate twin matching and the geometry detector are (read only).

Ground truth is every library-side mesh whose own path states its support. Twin matching hides
each labelled file's label and predicts it from its twins in the same model. Geometry reads a
stratified STL sample, tunes thresholds on one half and scores them on the other. Sources are
only read, through `open_ro`; nothing here writes (see report.py for the report files).
"""

import itertools
import os
import random
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np
import psutil
from sqlalchemy import select
from sqlalchemy.orm import Session

from haversack.config import Config
from haversack.db.models import File, Location, SourceRoot
from haversack.intake.analyze import Analyzer
from haversack.intake.rules import active_rules
from haversack.intake.twins import TwinFile, TwinKey, infer_twin_support, twin_key
from haversack.sources.locate import file_paths, location_path
from haversack.sources.readonly import fs_path, is_junk, open_ro
from haversack.support.geometry import GEOMETRY_EXTS, Signals, Thresholds, compute_signals, decide, read_stl

try:  # POSIX only; the NAS run is on Linux
    import resource
except ImportError:  # Windows
    resource = None

TWIN_OPS = ("support_twin", "support_twin_mirror")
LABELS = ("presupported", "unsupported")
PREDICTIONS = ("presupported", "unsupported", "unsure")
SKIP_REASONS = ("missing", "too_large", "unreadable", "not_cached")
DEFAULT_MAX_BYTES = 300 * 1024**2
SHIP_PRECISION = 0.90
MIN_SHIP_CALLS = 50  # presupported calls needed on the test half before the bar means anything

# Threshold grid searched on the train half (the defaults are on it).
GRID_RAFT = (0.05, 0.10, 0.15, 0.20, 0.30, 0.40, 0.50, 0.60)
GRID_STRUTS = (2.0, 3.0, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0)
GRID_FILL = (0.10, 0.20, 0.30, 0.40, 0.50, 0.70)
GRID_LOW = (0.05, 0.10, 0.15, 0.20, 0.30, 0.40)


@dataclass
class Labelled:
    location_id: int
    file_id: int  # the File id; -location_id for a Location that was never hashed (never collides with a File id)
    model_key: str  # "" when the path leaves no usable model name (such a file is never grouped)
    key: TwinKey
    label: str | None  # presupported | unsupported | None
    ext: str
    size: int


def ground_truth(session: Session, config: Config) -> list[Labelled]:
    """Every live mesh Location (hashed or not) outside import roots and leftover areas, labelled by its path."""
    rules = active_rules(session)
    roots = {r.id: r.name for r in session.scalars(select(SourceRoot).where(SourceRoot.kind != "import"))}
    locs = session.scalars(
        select(Location)
        .where(Location.root_id.in_(roots), Location.kind == "mesh", Location.missing.is_(False),
               Location.is_leftover.is_(False))
        .order_by(Location.id)
    ).all()
    archives: dict[int, Location | None] = {}

    def archive(i: int) -> Location | None:
        if i not in archives:
            archives[i] = session.get(Location, i)
        return archives[i]

    analyzer = Analyzer(rules, archive)
    out: list[Labelled] = []
    for loc in locs:
        if is_junk(loc.member_path or loc.rel_path):
            continue
        info = analyzer.analyze(loc)
        support = info.tokens.support
        out.append(Labelled(
            location_id=loc.id, file_id=loc.file_id if loc.file_id is not None else -loc.id,
            model_key=info.scope_key(roots[loc.root_id]) if info.name_key else "",
            key=twin_key(info, loc.ext, rules), label=support if support in LABELS else None,
            ext=loc.ext.lower(), size=loc.size,
        ))
    return out


def prevalence_pre(items: list[Labelled]) -> float:
    """The labelled library's presupported share (0.5 when nothing is labelled)."""
    counts = Counter(it.label for it in items if it.label is not None)
    total = counts["presupported"] + counts["unsupported"]
    return counts["presupported"] / total if total else 0.5


# ---------------------------------------------------------------- twins

@dataclass
class TwinReport:
    labelled: int
    unlabelled: int
    per_rule: dict[str, dict]  # op -> {predicted, correct, precision}
    coverage: float  # predicted / labelled
    would_label: int  # unlabelled files the live rule would label
    # predictions whose agreeing sources carry the opposite label to the hidden file's own: {predicted, correct, precision}
    opposite_pairs: dict = field(default_factory=lambda: {"predicted": 0, "correct": 0, "precision": None})
    same_label_copies: int = 0  # predictions whose sources carry the same label as the hidden file (copies)


def _ratio(a: int, b: int) -> float | None:
    return a / b if b else None


def measure_twins(items: list[Labelled]) -> TwinReport:
    groups: dict[str, list[Labelled]] = defaultdict(list)
    for it in items:
        if it.model_key:
            groups[it.model_key].append(it)
    predicted: Counter[str] = Counter()
    correct: Counter[str] = Counter()
    would_label = 0
    opposite = same = opposite_correct = 0
    for group in groups.values():
        files = [TwinFile(ref=it.location_id, file_id=it.file_id, key=it.key, label=it.label, source=True)
                 for it in group]
        live = infer_twin_support(files)
        would_label += sum(1 for it in group if it.label is None and it.location_id in live)
        for i, it in enumerate(group):
            if it.label is None:
                continue
            hidden = [*files[:i], TwinFile(it.location_id, it.file_id, it.key, None, True), *files[i + 1:]]
            hit = infer_twin_support(hidden).get(it.location_id)
            if hit is None:
                continue
            predicted[hit.rule] += 1
            correct[hit.rule] += hit.support == it.label
            source_label = "unsupported" if hit.support == "presupported" else "presupported"
            if source_label != it.label:
                opposite += 1
                opposite_correct += hit.support == it.label
            else:
                same += 1
    labelled = sum(1 for it in items if it.label is not None)
    per_rule = {op: {"predicted": predicted[op], "correct": correct[op], "precision": _ratio(correct[op], predicted[op])}
                for op in TWIN_OPS}
    return TwinReport(
        labelled=labelled, unlabelled=len(items) - labelled, per_rule=per_rule,
        coverage=(sum(predicted.values()) / labelled) if labelled else 0.0, would_label=would_label,
        opposite_pairs={"predicted": opposite, "correct": opposite_correct, "precision": _ratio(opposite_correct, opposite)},
        same_label_copies=same,
    )


# ---------------------------------------------------------------- geometry sample

class GeometrySample(list):
    """A list of Labelled, plus what sampling left out."""

    def __init__(self, items=(), too_large: int = 0, short: dict[str, int] | None = None, requested: int = 0):
        super().__init__(items)
        self.too_large = too_large  # labelled STL files over the size cap
        self.short = short or {}  # class -> how many it fell short of its half
        self.requested = requested


def sample_geometry(items: list[Labelled], n: int, seed: int, max_bytes: int = DEFAULT_MAX_BYTES) -> GeometrySample:
    """Up to `n` labelled STL files, half presupported and half unsupported, each File once."""
    by_label: dict[str, list[Labelled]] = {label: [] for label in LABELS}
    seen: set[int] = set()
    too_large = 0
    for it in sorted(items, key=lambda i: i.location_id):
        if it.label not in LABELS or it.ext not in GEOMETRY_EXTS or it.file_id in seen:
            continue
        seen.add(it.file_id)
        if it.size > max_bytes:
            too_large += 1
            continue
        by_label[it.label].append(it)
    rng = random.Random(seed)
    want = {"presupported": (n + 1) // 2, "unsupported": n // 2}
    picked: list[Labelled] = []
    short: dict[str, int] = {}
    for label in LABELS:
        pool = by_label[label]
        rng.shuffle(pool)
        picked += pool[: want[label]]
        if len(pool) < want[label]:
            short[label] = want[label] - len(pool)
    return GeometrySample(sorted(picked, key=lambda i: i.location_id), too_large=too_large, short=short, requested=n)


# ---------------------------------------------------------------- geometry measurement

@dataclass
class GeometryReport:
    sampled: int  # samples read (parsed or not); the skipped ones are not in it
    skipped: dict[str, int]
    thresholds: Thresholds
    test: dict
    seconds_median: float
    seconds_p95: float
    peak_rss_mb: float
    ships: bool
    requested: int = 0
    per_class: dict[str, int] = field(default_factory=dict)  # sampled per label
    short: dict[str, int] = field(default_factory=dict)  # class -> shortfall against its half
    prevalence_pre: float = 0.5
    train_size: int = 0
    test_size: int = 0
    train: dict = field(default_factory=dict)
    rows: list[dict] = field(default_factory=list)  # one per sample, for samples.csv


@dataclass
class _Measured:
    item: Labelled
    signals: Signals | None
    row: dict


class _Rss:
    def __init__(self) -> None:
        self.proc = psutil.Process()
        self.peak = 0

    def sample(self) -> None:
        """Raise `peak` to the highest of: current RSS, Windows' peak working set, the OS high-water mark."""
        info = self.proc.memory_info()
        self.peak = max(self.peak, info.rss, getattr(info, "peak_wset", 0), _os_peak_rss())


def _os_peak_rss() -> int:
    """The process's peak RSS in bytes as the OS records it (getrusage, /proc VmHWM); 0 when unavailable."""
    peak = 0
    if resource is not None:
        try:
            maxrss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
            peak = maxrss if sys.platform == "darwin" else maxrss * 1024  # bytes on macOS, KiB on Linux
        except (OSError, ValueError):
            pass
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/status", encoding="ascii", errors="replace") as fh:
                for line in fh:
                    if line.startswith("VmHWM:"):
                        peak = max(peak, int(line.split()[1]) * 1024)
                        break
        except (OSError, ValueError, IndexError):
            pass
    return peak


def _path_text(loc: Location | None) -> str:
    if loc is None:
        return ""
    return f"{loc.rel_path}!{loc.member_path}" if loc.member_path else loc.rel_path


def _readable_path(session: Session, config: Config, loc: Location | None, item: Labelled):
    """(path, None) or (None, skip reason): the sampled copy first, else another live copy."""
    if loc is not None:
        path = location_path(session, config, loc)
        if path is not None:
            return path, None
    f = session.get(File, item.file_id) if item.file_id > 0 else None  # an unhashed sample has only its own Location
    for path in file_paths(session, config, f) if f is not None else ():
        return path, None
    return None, "not_cached" if loc is not None and loc.member_path is not None else "missing"


def _measure_one(session, config, item: Labelled, max_bytes: int | None, rss: _Rss) -> tuple[str, Signals | None, float]:
    """(status, signals, seconds); status is "ok", "unparsed", "signals_error" or a skip reason."""
    loc = session.get(Location, item.location_id)
    path, reason = _readable_path(session, config, loc, item)
    if path is None:
        return reason, None, 0.0
    started = time.perf_counter()
    try:
        if max_bytes is not None and os.path.getsize(fs_path(path)) > max_bytes:
            return "too_large", None, 0.0
        with open_ro(path) as fh:
            try:
                tris, _ = read_stl(fh)
            except ValueError:
                return "unparsed", None, time.perf_counter() - started
    except OSError:
        return "unreadable", None, 0.0
    status = "ok"
    try:
        signals = compute_signals(tris)
    except Exception:  # a pathological mesh is an unsure sample, never an aborted run
        signals, status = None, "signals_error"
    finally:
        rss.sample()
        del tris
    return status, signals, time.perf_counter() - started


def _arrays(ms: list[_Measured]):
    ok = np.array([m.signals is not None for m in ms], dtype=bool)
    def col(name):
        return np.array([getattr(m.signals, name) if m.signals is not None else 0.0 for m in ms], dtype=np.float64)
    truth_pre = np.array([m.item.label == "presupported" for m in ms], dtype=bool)
    return ok, col("raft_area_ratio"), col("strut_count"), col("strut_fill"), col("low_tri_share"), truth_pre


def _predict(arrays, t: Thresholds) -> tuple[np.ndarray, np.ndarray]:
    """(called presupported, called unsupported) masks, exactly as `decide` would call them."""
    ok, raft, struts, fill, low, _ = arrays
    pre = ok & (raft >= t.min_raft_area) & (struts >= t.min_struts) & (fill <= t.max_strut_fill) & (low >= t.min_low_share)
    unsup = ok & ~pre & (raft < t.min_raft_area / 4) & (struts <= 2)
    return pre, unsup


def _distance(a: Thresholds, b: Thresholds) -> float:
    """How far two threshold sets are apart, as summed absolute log ratios."""
    return sum(abs(float(np.log(getattr(a, k) / getattr(b, k)))) for k in Thresholds.__dataclass_fields__)


def _tune(train: list[_Measured]) -> tuple[Thresholds, dict]:
    """Thresholds with the best train coverage whose presupported precision is >= the ship bar and,
    when the point makes unsupported calls, whose unsupported precision is >= the bar too (so coverage
    is never bought with wrong unsupported labels).

    Ties go to higher precision, then to the grid point closest to the defaults (so a small or easy
    train half does not pick the loosest thresholds); with no qualifying grid point the defaults stand.
    """
    best: tuple | None = None
    best_t = Thresholds()
    best_unsup: float | None = None
    if train:
        arrays = _arrays(train)
        truth_pre = arrays[5]
        n = len(train)
        default = Thresholds()
        for r, s, f, lo in itertools.product(GRID_RAFT, GRID_STRUTS, GRID_FILL, GRID_LOW):
            t = Thresholds(min_raft_area=r, min_struts=s, max_strut_fill=f, min_low_share=lo)
            pre, unsup = _predict(arrays, t)
            calls = int(pre.sum())
            if not calls:
                continue
            precision = int((pre & truth_pre).sum()) / calls
            if precision < SHIP_PRECISION:
                continue
            unsup_calls = int(unsup.sum())
            unsup_precision = int((unsup & ~truth_pre).sum()) / unsup_calls if unsup_calls else None
            if unsup_precision is not None and unsup_precision < SHIP_PRECISION:
                continue
            coverage = int((pre | unsup).sum()) / n
            score = (coverage, precision, -_distance(t, default))
            if best is None or score > best:
                best, best_t, best_unsup = score, t, unsup_precision
    if best is None:
        return best_t, {}
    return best_t, {"coverage": best[0], "precision_pre": best[1], "precision_unsup": best_unsup}


def _score(test: list[_Measured], t: Thresholds, prevalence: float) -> dict:
    confusion = {(truth, pred): 0 for truth in LABELS for pred in PREDICTIONS}
    for m in test:
        confusion[(m.item.label, decide(m.signals, t))] += 1
    return _score_confusion(confusion, prevalence)


def _wilson_lower(successes: int, n: int, z: float = 1.96) -> float | None:
    """Lower end of the Wilson 95% interval for a proportion."""
    if n <= 0:
        return None
    p = successes / n
    centre = p + z * z / (2 * n)
    margin = z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5
    return (centre - margin) / (1 + z * z / n)


def _score_confusion(confusion: dict[tuple[str, str], int], prevalence: float) -> dict:
    """Test metrics from a (truth, predicted) confusion; weighted precision reweights the classes from
    their share of the test half to `prevalence` (the labelled library's presupported share)."""
    total = sum(confusion.values())
    tp = confusion[("presupported", "presupported")]
    fp = confusion[("unsupported", "presupported")]
    n_pre = sum(confusion[("presupported", p)] for p in PREDICTIONS)
    n_unsup = sum(confusion[("unsupported", p)] for p in PREDICTIONS)
    tn = confusion[("unsupported", "unsupported")]
    fn_unsup = confusion[("presupported", "unsupported")]
    weighted = None
    if tp + fp:
        # reweight each class from its share of the test half to its share of the labelled library
        w_pre = prevalence / (n_pre / total) if n_pre else 0.0
        w_unsup = (1 - prevalence) / (n_unsup / total) if n_unsup else 0.0
        denom = tp * w_pre + fp * w_unsup
        weighted = tp * w_pre / denom if denom else None
    covered = sum(v for (_, pred), v in confusion.items() if pred != "unsure")
    return {
        "precision_pre": _ratio(tp, tp + fp),
        "precision_pre_lower95": _wilson_lower(tp, tp + fp),
        "calls_pre": tp + fp,
        "precision_pre_weighted": weighted,
        "recall_pre": _ratio(tp, n_pre),
        "precision_unsup": _ratio(tn, tn + fn_unsup),
        "coverage": covered / total if total else 0.0,
        "confusion": confusion,
    }


def _ships(scored: dict) -> bool:
    """The ship bar: presupported precision on the test half >= 0.90, raw and reweighted, over at least
    MIN_SHIP_CALLS presupported calls (a handful of right calls proves nothing)."""
    p, pw = scored["precision_pre"], scored["precision_pre_weighted"]
    return bool(p is not None and pw is not None and scored["calls_pre"] >= MIN_SHIP_CALLS
                and p >= SHIP_PRECISION and pw >= SHIP_PRECISION)


def _p95(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(np.ceil(0.95 * len(ordered))) - 1)]


def measure_geometry(
    session: Session, config: Config, samples: list[Labelled], seed: int, prevalence_pre: float,
    max_bytes: int | None = DEFAULT_MAX_BYTES, progress: Callable[[int, int], None] | None = None,
) -> GeometryReport:
    """Read each sample once (unreadable ones are skipped and counted), tune on train, score on test."""
    skipped = {reason: 0 for reason in SKIP_REASONS}
    skipped["too_large"] = getattr(samples, "too_large", 0)
    rss = _Rss()
    rss.sample()
    measured: list[_Measured] = []
    rows: list[dict] = []
    seconds: list[float] = []
    for n, item in enumerate(samples, 1):
        status, signals, secs = _measure_one(session, config, item, max_bytes, rss)
        loc = session.get(Location, item.location_id)
        row = {"location_id": item.location_id, "file_id": item.file_id if item.file_id > 0 else None, "path": _path_text(loc), "size": item.size,
               "truth": item.label, "status": status, "split": "", "predicted": "", "seconds": round(secs, 4),
               **{k: (getattr(signals, k) if signals is not None else None) for k in Signals.__dataclass_fields__}}
        rows.append(row)
        if status in SKIP_REASONS:
            skipped[status] += 1
        else:
            measured.append(_Measured(item, signals, row))
            seconds.append(secs)
        if progress is not None:
            progress(n, len(samples))

    # split by model so no model's parts sit in both halves; a sample with no model key is its own group
    by_model: dict[object, list[_Measured]] = defaultdict(list)
    for m in measured:
        by_model[m.item.model_key or ("", m.item.location_id)].append(m)
    keys = sorted(by_model, key=repr)
    random.Random(seed).shuffle(keys)
    half = len(measured) // 2
    train: list[_Measured] = []
    test: list[_Measured] = []
    for k in keys:
        (train if len(train) < half else test).extend(by_model[k])
    thresholds, train_score = _tune(train)
    for split, ms in (("train", train), ("test", test)):
        for m in ms:
            m.row["split"] = split
            m.row["predicted"] = decide(m.signals, thresholds)
    scored = _score(test, thresholds, prevalence_pre)
    return GeometryReport(
        sampled=len(measured), skipped=skipped, thresholds=thresholds, test=scored,
        seconds_median=statistics.median(seconds) if seconds else 0.0, seconds_p95=_p95(seconds),
        peak_rss_mb=rss.peak / 1024**2,
        ships=_ships(scored),
        requested=getattr(samples, "requested", len(samples)),
        per_class={label: sum(1 for m in measured if m.item.label == label) for label in LABELS},
        short=dict(getattr(samples, "short", {})), prevalence_pre=prevalence_pre,
        train_size=len(train), test_size=len(test), train=train_score, rows=rows,
    )
