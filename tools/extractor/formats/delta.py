"""Apply update_engine's BSDIFF40/BSDF2 source-partition patches.

BSDIFF40 uses bzip2 for its three data streams. BSDF2 encodes a
compressor ID for each stream (1 = bzip2, 2 = Brotli). Neither format
is a single Brotli-compressed BSDIFF40 blob.
"""

import bz2

import brotli


class DeltaPatchError(ValueError):
    pass


def _number(raw: bytes) -> int:
    """Read a signed-magnitude int64 from a bsdiff header/control triple."""
    if len(raw) != 8:
        raise DeltaPatchError("Truncated bsdiff integer")
    n = int.from_bytes(raw, "little")
    return -(n & ((1 << 63) - 1)) if n & (1 << 63) else n


def _decompress(kind: int, data: bytes) -> bytes:
    try:
        if kind == 1:
            return bz2.decompress(data)
        if kind == 2:
            return brotli.decompress(data)
    except (OSError, ValueError, brotli.error) as exc:
        raise DeltaPatchError(
            f"Corrupt bsdiff compressed stream: {exc}"
        ) from exc
    raise DeltaPatchError(f"Unsupported BSDF2 compressor ID: {kind}")


def apply_bsdiff(
    source: bytes, patch: bytes, expected_size: int | None = None
) -> bytes:
    """Reconstruct target bytes from bsdiff patch and the old source extents.

    Handles legacy BSDIFF40 and Google's BSDF2 format used for
    BROTLI_BSDIFF operations. Keeps source immutable and rejects bad bounds.
    """
    if len(patch) < 32:
        raise DeltaPatchError("Truncated bsdiff patch header")
    if patch.startswith(b"BSDIFF40"):
        kinds = (1, 1, 1)
    elif patch.startswith(b"BSDF2"):
        kinds = tuple(patch[5:8])
    else:
        raise DeltaPatchError("Unsupported bsdiff patch magic")

    ctrl_len = _number(patch[8:16])
    diff_len = _number(patch[16:24])
    out_size = _number(patch[24:32])
    if ctrl_len < 0 or diff_len < 0 or out_size < 0:
        raise DeltaPatchError("Negative bsdiff patch lengths")
    if expected_size is not None and out_size != expected_size:
        raise DeltaPatchError("Bsdiff size does not match destination extents")
    if 32 + ctrl_len + diff_len > len(patch):
        raise DeltaPatchError("Truncated bsdiff patch streams")
    ctrl = _decompress(kinds[0], patch[32 : 32 + ctrl_len])
    diff = _decompress(
        kinds[1], patch[32 + ctrl_len : 32 + ctrl_len + diff_len]
    )
    extra = _decompress(kinds[2], patch[32 + ctrl_len + diff_len :])

    target = bytearray()
    ctrl_pos = diff_pos = extra_pos = old_pos = 0
    while len(target) < out_size:
        if ctrl_pos + 24 > len(ctrl):
            raise DeltaPatchError("Truncated bsdiff control triple")
        x = _number(ctrl[ctrl_pos : ctrl_pos + 8])
        y = _number(ctrl[ctrl_pos + 8 : ctrl_pos + 16])
        z = _number(ctrl[ctrl_pos + 16 : ctrl_pos + 24])
        ctrl_pos += 24
        # A control entry may only seek in the old file. Consuming each
        # triple guarantees termination even when it produces no output.
        if x < 0 or y < 0:
            raise DeltaPatchError("Invalid bsdiff control triple")
        if len(target) + x + y > out_size:
            raise DeltaPatchError("Bsdiff output exceeds declared size")
        if diff_pos + x > len(diff) or extra_pos + y > len(extra):
            raise DeltaPatchError("Truncated bsdiff data stream")

        # Bytes beyond the source bounds are zero, as in bsdiff's bspatch.
        segment = bytearray(diff[diff_pos : diff_pos + x])
        for i in range(x):
            p = old_pos + i
            if 0 <= p < len(source):
                segment[i] = (segment[i] + source[p]) & 0xFF
        target.extend(segment)
        diff_pos += x
        target.extend(extra[extra_pos : extra_pos + y])
        extra_pos += y
        old_pos += x + z

    if (
        ctrl_pos != len(ctrl)
        or diff_pos != len(diff)
        or extra_pos != len(extra)
    ):
        raise DeltaPatchError("Unused data after bsdiff reconstruction")
    return bytes(target)
