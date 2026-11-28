import hashlib
import random

from haversack.scan.hashing import full_hash, quick_fp

MIB = 1024 * 1024


def _b2(data: bytes) -> str:
    return hashlib.blake2b(data, digest_size=32).hexdigest()


def _write(path, data: bytes):
    path.write_bytes(data)
    return path


def test_full_hash_matches_hashlib(tmp_path):
    data = bytes(range(256)) * (3 * MIB // 256)
    p = _write(tmp_path / "big.bin", data)
    assert full_hash(p) == _b2(data)


def test_quick_fp_small_file(tmp_path):
    data = bytes((i * 7) % 256 for i in range(1000))
    p = _write(tmp_path / "small.bin", data)
    assert quick_fp(p, len(data)) == _b2((1000).to_bytes(8, "little") + data)


def test_quick_fp_large_file(tmp_path):
    data = random.Random(0).randbytes(5 * MIB)
    p = _write(tmp_path / "large.bin", data)
    expected = _b2(len(data).to_bytes(8, "little") + data[:MIB] + data[-MIB:])
    assert quick_fp(p, len(data)) == expected


def test_quick_fp_exactly_2mib_is_whole_file(tmp_path):
    data = random.Random(1).randbytes(2 * MIB)
    p = _write(tmp_path / "edge.bin", data)
    assert quick_fp(p, len(data)) == _b2(len(data).to_bytes(8, "little") + data)


def test_quick_fp_just_over_2mib_uses_head_tail(tmp_path):
    data = random.Random(2).randbytes(2 * MIB + 1)
    p = _write(tmp_path / "edge1.bin", data)
    expected = _b2(len(data).to_bytes(8, "little") + data[:MIB] + data[-MIB:])
    assert quick_fp(p, len(data)) == expected


def test_quick_fp_differs_on_size(tmp_path):
    head = b"A" * MIB
    tail = b"B" * MIB
    a = _write(tmp_path / "a.bin", head + b"x" * MIB + tail)
    b = _write(tmp_path / "b.bin", head + b"x" * (MIB + 10) + tail)
    fp_a = quick_fp(a, a.stat().st_size)
    fp_b = quick_fp(b, b.stat().st_size)
    assert fp_a != fp_b
