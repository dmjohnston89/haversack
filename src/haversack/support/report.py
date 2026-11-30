"""Measurement reports under data_dir/support-measure/<UTC timestamp>/ (git-ignored data; may hold real paths)."""

import csv
import json
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

from haversack.config import Config
from haversack.support.measure import GeometryReport, TwinReport

SAMPLE_COLUMNS = (
    "location_id", "file_id", "path", "size", "truth", "status", "split", "predicted", "seconds",
    "raft_area_ratio", "low_tri_share", "strut_count", "strut_fill", "height_mm",
)


def geometry_json(geo: GeometryReport) -> dict:
    out = asdict(geo)
    out.pop("rows")
    out["test"] = {**out["test"], "confusion": {f"{t}/{p}": n for (t, p), n in geo.test["confusion"].items()}}
    return out


def _folder(config: Config) -> Path:
    base = Path(config.data_dir) / "support-measure"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for n in range(1, 1000):
        folder = base / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            continue
    raise FileExistsError(f"no free report folder under {base}")


def write_reports(config: Config, twin: TwinReport, geo: GeometryReport | None, samples: list[dict]) -> Path:
    """Write report.json and samples.csv (one row per geometry sample) and return their folder."""
    folder = _folder(config)
    report = {
        "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "twins": asdict(twin),
        "geometry": geometry_json(geo) if geo is not None else None,
    }
    with open(folder / "report.json", "w", encoding="utf-8") as f:
        json.dump(report, f, indent=2)
    with open(folder / "samples.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=SAMPLE_COLUMNS, extrasaction="ignore")
        w.writeheader()
        for row in samples:
            w.writerow({k: ("" if row.get(k) is None else row.get(k)) for k in SAMPLE_COLUMNS})
    return folder
