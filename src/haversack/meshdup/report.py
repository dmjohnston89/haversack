"""Geometry report files under data_dir/geometry-report/<UTC timestamp>/ (git-ignored data; holds real paths)."""

import csv
from datetime import UTC, datetime
from pathlib import Path

from haversack.config import Config
from haversack.meshdup.scenes import SceneReport
from haversack.meshdup.store import GeoReport

COLUMNS = ("group", "tier", "file_id", "size", "ext", "triangles", "copies", "path")
SCENE_COLUMNS = ("scene_file_id", "scene_path", "mesh", "triangles", "tier", "file_id", "copies", "path")


def _new_folder(config: Config) -> Path:
    base = Path(config.data_dir) / "geometry-report"
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    for n in range(1, 1000):
        folder = base / (stamp if n == 1 else f"{stamp}-{n}")
        try:
            folder.mkdir(parents=True)
            return folder
        except FileExistsError:
            continue
    raise FileExistsError(f"no free report folder under {base}")


def write_groups_csv(config: Config, report: GeoReport) -> Path:
    """Write every group to groups.csv (one row per file) and return the file's path."""
    out = _new_folder(config) / "groups.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(COLUMNS)
        for n, g in enumerate(report.groups, start=1):
            for f in g.files:
                w.writerow([n, g.tier, f.file_id, f.size, f.ext, f.triangles, f.copies, f.path])
    return out


def write_scenes_csv(config: Config, report: SceneReport) -> Path:
    """Write every scene mesh to scenes.csv (one row per match, or one with no file when none) and
    return the file's path."""
    out = _new_folder(config) / "scenes.csv"
    with open(out, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(SCENE_COLUMNS)
        for s in report.scenes:
            for m in s.meshes:
                head = [s.file_id, s.path, m.name, m.triangles]
                if not m.matches:
                    w.writerow([*head, "", "", "", ""])
                for match in m.matches:
                    w.writerow([*head, match.tier, match.file.file_id, match.file.copies, match.file.path])
    return out
