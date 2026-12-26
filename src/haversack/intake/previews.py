"""The preview image a slicer stores inside one of its project files. Pure: reads a file object."""

from typing import BinaryIO

from haversack.intake.preview3mf import embedded_preview as _preview_3mf
from haversack.meshdup.lys import embedded_preview as _preview_lys

_READERS = {"3mf": _preview_3mf, "lys": _preview_lys}
PREVIEW_EXTS = tuple(_READERS)  # in order of preference when a model has several


def project_preview(fh: BinaryIO, ext: str) -> tuple[str, bytes] | None:
    """(media type, image bytes) of the preview inside a 3MF or Lychee project, else None."""
    reader = _READERS.get((ext or "").lower())
    return reader(fh) if reader is not None else None
