"""The preview image a slicer stores inside a 3MF project file (a zip). Pure: reads a file object."""

import zipfile
from typing import BinaryIO

MAX_PREVIEW_BYTES = 8 * 1024 * 1024  # a preview is a small PNG; anything bigger is refused unread
PREVIEW_TYPES = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}

# Most specific first: the 3MF package thumbnail, the thumbnail Bambu Studio/Orca shows for the
# project, then the first plate's render. Any other image under these folders comes last.
_PREFERRED = (
    "metadata/thumbnail.png",
    "metadata/thumbnail.jpg",
    "metadata/thumbnail.jpeg",
    "auxiliaries/.thumbnails/thumbnail_3mf.png",
    "metadata/plate_1.png",
    "auxiliaries/.thumbnails/thumbnail_middle.png",
)
_FOLDERS = ("metadata/", "auxiliaries/.thumbnails/")


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def embedded_preview(fh: BinaryIO) -> tuple[str, bytes] | None:
    """(media type, image bytes) of the 3MF's preview, or None when there is none or it can't be read."""
    try:
        with zipfile.ZipFile(fh) as zf:
            infos = {i.filename.lower(): i for i in zf.infolist() if not i.is_dir()}
            pick = next((infos[n] for n in _PREFERRED if n in infos), None)
            if pick is None:
                others = sorted(
                    (i for n, i in infos.items() if n.startswith(_FOLDERS) and _ext(n) in PREVIEW_TYPES),
                    key=lambda i: i.filename.lower(),
                )
                pick = others[0] if others else None
            if pick is None or pick.file_size > MAX_PREVIEW_BYTES:
                return None
            # zipfile never decompresses past the header's file_size (checked above), so this is bounded.
            return PREVIEW_TYPES[_ext(pick.filename)], zf.read(pick)
    except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, KeyError, RuntimeError, NotImplementedError):
        return None
