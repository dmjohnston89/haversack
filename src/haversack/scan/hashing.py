"""BLAKE2b hashing of source files, read only through `open_ro`.

- `quick_fp`: BLAKE2b-256 over size (8 bytes LE) + first 1 MiB + last 1 MiB
  (for files of 2 MiB or less: size + the whole content).
- `full_hash`: BLAKE2b-256 over the whole content, streamed in 1 MiB chunks.
"""

import hashlib
from pathlib import Path

from haversack.sources.readonly import open_ro

CHUNK = 1024 * 1024
_SMALL = 2 * CHUNK


def quick_fp(path: Path, size: int) -> str:
    h = hashlib.blake2b(digest_size=32)
    h.update(size.to_bytes(8, "little"))
    with open_ro(path) as f:
        if size <= _SMALL:
            while data := f.read(CHUNK):
                h.update(data)
        else:
            h.update(f.read(CHUNK))
            f.seek(size - CHUNK)
            h.update(f.read(CHUNK))
    return h.hexdigest()


def full_hash(path: Path) -> str:
    h = hashlib.blake2b(digest_size=32)
    with open_ro(path) as f:
        while data := f.read(CHUNK):
            h.update(data)
    return h.hexdigest()
