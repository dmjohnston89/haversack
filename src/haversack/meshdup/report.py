"""Geometry-duplicate report files under data_dir/geometry-report/<UTC timestamp>/ (git-ignored data; holds real paths)."""

import csv
from datetime import UTC, datetime
from pathlib import Path

from haversack.config import Config
from haversack.meshdup.store import GeoReport

COLUMNS = ("group", "tier", "file_id", "size", "ext", "triangles", "copies", "path")


def write_groups_csv(config: Config, report: GeoReport) -> Path:
    """Write every group to groups.csv (one row per file) and return the file's path."""
    base = Path(config.data_dir) / "geometry-report"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for n in range(1, 1000):
        folder = base / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            folder.mkdir(parents=True)
            break
        except FileExistsError:
            continue
    else:
        raise FileExistsError(f"no free report folder under {base}")
    out = folder / "groups.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        for n, g in enumerate(report.groups, start=1):
            for f in g.files:
                w.writerow([n, g.tier, f.file_id, f.size, f.ext, f.triangles, f.copies, f.path])
    return out
