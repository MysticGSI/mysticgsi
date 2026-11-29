"""Android A/B OTA payload.bin extractor."""

from collections import deque
from contextlib import nullcontext
from concurrent.futures import ThreadPoolExecutor
from typing import List, Optional, Set
import bz2
import hashlib
import re
import tempfile
import lzma
import os
import struct

from .delta import apply_bsdiff
from .puff import apply_puffdiff, find_puffpatch
from .verity import VerityError, regenerate_verity, validate_verity

try:
    import zstandard

    HAS_ZSTD = True
except ImportError:
    HAS_ZSTD = False

try:
    from . import update_metadata_pb2 as pb
except ImportError:
    pb = None

PAYLOAD_MAGIC = b"CrAU"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
BZ2_MAGIC = b"BZh"
XZ_MAGIC = b"\xfd7zXZ\x00"

# InstallOperation.Type values from update_metadata.proto.
OP_REPLACE = 0
OP_REPLACE_BZ = 1
OP_ZERO = 6
OP_DISCARD = 7
OP_REPLACE_XZ = 8
OP_REPLACE_ZSTD = 14
OP_SOURCE_COPY = 4
OP_SOURCE_BSDIFF = 5
OP_BROTLI_BSDIFF = 10
OP_PUFFDIFF = 9
DIFF_OPS = {OP_SOURCE_BSDIFF, OP_BROTLI_BSDIFF, OP_PUFFDIFF}
SOURCE_OPS = {OP_SOURCE_COPY} | DIFF_OPS
FULL_OPS = {
    OP_REPLACE,
    OP_REPLACE_BZ,
    OP_REPLACE_XZ,
    OP_REPLACE_ZSTD,
    OP_ZERO,
    OP_DISCARD,
}


class PayloadError(RuntimeError):
    pass


def is_payload(file_path: str, offset: int = 0) -> bool:
    if not os.path.isfile(file_path):
        return False
    try:
        with open(file_path, "rb") as f:
            f.seek(offset)
            return f.read(4) == PAYLOAD_MAGIC
    except OSError:
        return False


def _zstd_decompress(data: bytes) -> bytes:
    if not HAS_ZSTD:
        raise PayloadError(
            "zstandard package required for ZSTD payload extraction"
        )
    # Vendor streams may omit the content size, so decompress as a stream.
    decoder = zstandard.ZstdDecompressor().decompressobj()
    try:
        result = decoder.decompress(data)
    except zstandard.ZstdError as exc:
        raise PayloadError(f"Invalid ZSTD operation data: {exc}") from exc
    if not decoder.eof or decoder.unused_data:
        raise PayloadError("Incomplete or trailing ZSTD operation data")
    return result


def _sniff_replace(data: bytes) -> bytes:
    """
    Some vendors (e.g. Vivo/OriginOS) store compressed blobs in plain
    REPLACE ops. Decode by magic, keeping the raw bytes if the magic turns
    out to be a coincidence.
    """
    for magic, decompress in (
        (ZSTD_MAGIC, _zstd_decompress),
        (BZ2_MAGIC, bz2.decompress),
        (XZ_MAGIC, lzma.decompress),
    ):
        if data.startswith(magic):
            if magic == ZSTD_MAGIC and not HAS_ZSTD:
                raise PayloadError(
                    "zstandard package required for ZSTD payload extraction"
                )
            try:
                return decompress(data)
            except Exception:
                return data
    return data


DECODERS = {
    OP_REPLACE: _sniff_replace,
    OP_REPLACE_BZ: bz2.decompress,
    OP_REPLACE_XZ: lzma.decompress,
    OP_REPLACE_ZSTD: _zstd_decompress,
}


def _check_op(op, partition: str, has_source: bool):
    if not op.HasField("type"):
        raise PayloadError(f"Unknown operation type in {partition}")
    if op.type not in FULL_OPS | SOURCE_OPS:
        name = pb.InstallOperation.Type.Name(op.type)
        raise PayloadError(
            f"Unsupported incremental operation {name} in {partition}; "
            "supported delta types are SOURCE_COPY, BSDIFF and PUFFDIFF"
        )
    if op.type in SOURCE_OPS and not has_source:
        raise PayloadError(
            f"{partition} needs its previous partition image; "
            "supply --base-firmware"
        )
    if op.src_extents and op.type not in SOURCE_OPS:
        raise PayloadError(f"Unexpected source extents in {partition}")


def _workers() -> int:
    try:
        count = len(os.sched_getaffinity(0))
    except AttributeError:
        count = os.cpu_count() or 1
    return min(4, max(1, count))


def _decode(op_type, data: bytes, source: bytes, expected_size: int) -> bytes:
    try:
        if op_type in (OP_SOURCE_BSDIFF, OP_BROTLI_BSDIFF):
            return apply_bsdiff(source, data, expected_size)
        if op_type == OP_PUFFDIFF:
            return apply_puffdiff(source, data, expected_size)
        return DECODERS[op_type](data)
    except (ValueError, OSError, EOFError, lzma.LZMAError) as exc:
        raise PayloadError(
            f"Failed decoding operation {op_type}: {exc}"
        ) from exc


def _hash_and_size(path: str, limit=None):
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as stream:
        while limit is None or size < limit:
            buf = stream.read(
                1024 * 1024
                if limit is None
                else min(1024 * 1024, limit - size)
            )
            if not buf:
                break
            digest.update(buf)
            size += len(buf)
    return size, digest.digest()


def _verify_image(path: str, info, description: str, source=False):
    expected_size = info.size
    expected_hash = info.hash
    if not info.HasField("size") and not expected_hash:
        return
    # update_engine hashes only the old manifest's byte range. A full OTA
    # image or raw device dump can have additional padding after that range.
    limit = expected_size if source and info.HasField("size") else None
    actual_size, actual_hash = _hash_and_size(path, limit)
    if info.HasField("size") and actual_size != expected_size:
        raise PayloadError(
            f"{description} size mismatch: {actual_size} != {expected_size}"
        )
    if expected_hash and actual_hash != expected_hash:
        raise PayloadError(
            f"{description} SHA-256 does not match OTA manifest"
        )


def _extent_size(extents, block_size):
    return sum(ext.num_blocks * block_size for ext in extents)


def _verify_hash(data, expected, description):
    if expected and hashlib.sha256(data).digest() != expected:
        raise PayloadError(f"{description} SHA-256 mismatch")


def _check_extents(extents, block_size, limit, description):
    for ext in extents:
        if not ext.HasField("start_block") or not ext.HasField("num_blocks"):
            raise PayloadError(f"Incomplete {description} extent")
        if ext.start_block == (1 << 64) - 1:
            raise PayloadError(
                f"Sparse-hole {description} extents are unsupported"
            )
        end = (ext.start_block + ext.num_blocks) * block_size
        if end > (1 << 63) - 1 or (limit is not None and end > limit):
            raise PayloadError(f"{description} extent exceeds partition size")


def _check_partition(part, source_path, block_size, data_size):
    name = part.partition_name
    for op in part.operations:
        _check_op(op, name, source_path is not None)
    try:
        validate_verity(part, block_size)
        if any(op.type == OP_PUFFDIFF for op in part.operations):
            find_puffpatch()
    except ValueError as exc:
        raise PayloadError(f"{name}: {exc}") from exc
    destination_size = (
        part.new_partition_info.size
        if part.new_partition_info.HasField("size")
        else None
    )
    source_size = os.path.getsize(source_path) if source_path else None
    if source_path and part.old_partition_info.HasField("size"):
        source_size = min(source_size, part.old_partition_info.size)
    for op in part.operations:
        _check_extents(
            op.dst_extents, block_size, destination_size, "Destination"
        )
        _check_extents(op.src_extents, block_size, source_size, "Source")
        allocated = _extent_size(op.dst_extents, block_size)
        if op.HasField("dst_length") and op.dst_length > allocated:
            raise PayloadError(f"{name} destination length exceeds extents")
        if op.HasField("src_length") and op.src_length > _extent_size(
            op.src_extents, block_size
        ):
            raise PayloadError(f"{name} source length exceeds extents")
        if op.type in SOURCE_OPS and not op.src_extents:
            raise PayloadError(
                f"{name} source operation has no source extents"
            )
        if op.src_sha256_hash and op.type not in SOURCE_OPS:
            raise PayloadError(
                f"Unexpected source hash for operation {op.type}"
            )
        if (
            op.type == OP_SOURCE_COPY
            and _extent_size(op.src_extents, block_size) != allocated
        ):
            raise PayloadError(
                "SOURCE_COPY source/destination extent sizes differ"
            )
        if op.type not in (OP_SOURCE_COPY, OP_ZERO, OP_DISCARD):
            if (
                not op.data_length
                or op.data_offset + op.data_length > data_size
            ):
                raise PayloadError(f"Truncated operation data for {name}")
        elif op.data_length:
            raise PayloadError(f"Unexpected data blob for operation {op.type}")
        for digest in (op.data_sha256_hash, op.src_sha256_hash):
            if digest and len(digest) != hashlib.sha256().digest_size:
                raise PayloadError(f"Invalid operation SHA-256 in {name}")


def _read_extents(source, extents, block_size, logical_length=0) -> bytes:
    chunks = []
    for ext in extents:
        size = ext.num_blocks * block_size
        source.seek(ext.start_block * block_size)
        data = source.read(size)
        if len(data) != size:
            raise PayloadError(
                "Previous partition has truncated source extents"
            )
        chunks.append(data)
    result = b"".join(chunks)
    if logical_length:
        if logical_length > len(result):
            raise PayloadError("Source length exceeds source extents")
        result = result[:logical_length]
    return result


def _copy_extents(source, target, op, block_size):
    """Stream SOURCE_COPY without buffering potentially huge extents in RAM."""
    src = [
        (e.start_block * block_size, e.num_blocks * block_size)
        for e in op.src_extents
        if e.num_blocks
    ]
    dst = [
        (e.start_block * block_size, e.num_blocks * block_size)
        for e in op.dst_extents
        if e.num_blocks
    ]
    if sum(length for _, length in src) != sum(length for _, length in dst):
        raise PayloadError(
            "SOURCE_COPY source/destination extent sizes differ"
        )
    si = 0
    src_offset = 0
    digest = hashlib.sha256()
    for dst_start, dst_length in dst:
        target.seek(dst_start)
        while dst_length:
            if si >= len(src):
                raise PayloadError("SOURCE_COPY exhausted source extents")
            src_start, src_size = src[si]
            count = min(dst_length, src_size - src_offset, 1024 * 1024)
            source.seek(src_start + src_offset)
            data = source.read(count)
            if len(data) != count:
                raise PayloadError("Truncated SOURCE_COPY input partition")
            target.write(data)
            digest.update(data)
            dst_length -= count
            src_offset += count
            if src_offset == src_size:
                si += 1
                src_offset = 0
    if op.src_sha256_hash and digest.digest() != op.src_sha256_hash:
        raise PayloadError("SOURCE_COPY source SHA-256 mismatch")


def _extract_partition(
    f, part, out_path, data_offset, block_size, pool, window, source_path=None
):
    """Rebuild one partition from full/delta operations in manifest order."""
    for op in part.operations:
        _check_op(op, part.partition_name, source_path is not None)

    def write(op, data):
        allocated = _extent_size(op.dst_extents, block_size)
        logical = op.dst_length if op.HasField("dst_length") else allocated
        # REPLACE operations pad their final block; BSDIFF sizes are exact.
        valid = len(data) == logical
        if op.type not in DIFF_OPS and not op.HasField("dst_length"):
            valid = (
                len(data) + block_size - 1
            ) // block_size * block_size == allocated
        if not valid or len(data) > allocated:
            raise PayloadError(
                f"{part.partition_name} operation {op.type}: "
                f"decoded {len(data)} bytes, expected {logical}"
            )
        pos = 0
        for ext in op.dst_extents:
            size = ext.num_blocks * block_size
            out_f.seek(ext.start_block * block_size)
            chunk = data[pos : pos + size]
            out_f.write(chunk.ljust(size, b"\x00"))
            pos += size

    with (
        open(out_path, "wb") as out_f,
        open(source_path, "rb") if source_path else nullcontext(None) as old_f,
    ):
        end = 0
        pending = deque()

        def flush_one():
            done_op, future = pending.popleft()
            write(done_op, future.result())

        for op in part.operations:
            for ext in op.dst_extents:
                end = max(end, (ext.start_block + ext.num_blocks) * block_size)
            if op.type in (OP_ZERO, OP_DISCARD):
                # Existing queued writes must finish before clearing blocks.
                while pending:
                    flush_one()
                zeros = b"\x00" * (1024 * 1024)
                for ext in op.dst_extents:
                    out_f.seek(ext.start_block * block_size)
                    remaining = ext.num_blocks * block_size
                    while remaining:
                        size = min(remaining, len(zeros))
                        out_f.write(zeros[:size])
                        remaining -= size
                continue
            if op.type == OP_SOURCE_COPY:
                # Preserve order if a later op overwrites the same blocks.
                while pending:
                    flush_one()
                _copy_extents(old_f, out_f, op, block_size)
                continue

            f.seek(data_offset + op.data_offset)
            data = f.read(op.data_length)
            if len(data) != op.data_length:
                raise PayloadError(
                    f"Truncated operation data for {part.partition_name}"
                )
            _verify_hash(data, op.data_sha256_hash, "Operation data")
            source = (
                _read_extents(old_f, op.src_extents, block_size, op.src_length)
                if op.type in DIFF_OPS
                else b""
            )
            if op.type in SOURCE_OPS:
                _verify_hash(source, op.src_sha256_hash, "Operation source")
            expected = (
                op.dst_length
                if op.HasField("dst_length")
                else _extent_size(op.dst_extents, block_size)
            )
            pending.append(
                (op, pool.submit(_decode, op.type, data, source, expected))
            )
            if len(pending) >= window:
                flush_one()

        while pending:
            flush_one()
        if part.new_partition_info.HasField("size"):
            end = part.new_partition_info.size
        out_f.truncate(end)


def extract_payload(
    payload_path: str,
    output_dir: str,
    target_partitions: Optional[Set[str]] = None,
    logger=None,
    offset: int = 0,
    source_images=None,
) -> List[str]:
    """Extract full or supported incremental payload.bin operations."""
    if not is_payload(payload_path, offset):
        if logger:
            logger(f"Not a valid payload.bin: {payload_path}")
        return []
    if pb is None:
        raise PayloadError("protobuf package required for payload.bin")

    os.makedirs(output_dir, exist_ok=True)
    extracted: List[str] = []
    targets = (
        {p.lower() for p in target_partitions} if target_partitions else None
    )
    source_images = {
        key.lower(): value for key, value in (source_images or {}).items()
    }

    workers = _workers()
    with open(payload_path, "rb") as f, ThreadPoolExecutor(workers) as pool:
        f.seek(offset + len(PAYLOAD_MAGIC))
        version_bytes = f.read(8)
        manifest_bytes = f.read(8)
        if len(version_bytes) != 8 or len(manifest_bytes) != 8:
            raise PayloadError("Truncated payload header")
        version = struct.unpack(">Q", version_bytes)[0]
        if version != 2:
            raise PayloadError(f"Unsupported payload major version: {version}")
        manifest_size = struct.unpack(">Q", manifest_bytes)[0]
        metadata_sig_size = 0
        if version >= 2:
            sig_bytes = f.read(4)
            if len(sig_bytes) != 4:
                raise PayloadError("Truncated payload signature header")
            metadata_sig_size = struct.unpack(">I", sig_bytes)[0]

        file_size = os.fstat(f.fileno()).st_size
        remaining = file_size - f.tell()
        if (
            manifest_size > 64 * 1024 * 1024
            or manifest_size + metadata_sig_size > remaining
        ):
            raise PayloadError("Truncated or oversized payload metadata")
        manifest_raw = f.read(manifest_size)
        if len(manifest_raw) != manifest_size:
            raise PayloadError("Truncated payload manifest")
        f.seek(metadata_sig_size, os.SEEK_CUR)
        data_offset = f.tell()

        manifest = pb.DeltaArchiveManifest()
        try:
            manifest.ParseFromString(manifest_raw)
        except Exception as exc:
            raise PayloadError(f"Invalid payload manifest: {exc}") from exc
        if not manifest.IsInitialized():
            raise PayloadError("Payload manifest is missing required fields")
        block_size = manifest.block_size
        if (
            block_size <= 0
            or block_size > 1024 * 1024
            or block_size & (block_size - 1)
        ):
            raise PayloadError("Invalid OTA payload block size")

        selected = []
        seen = set()
        sources = [
            path for path in source_images.values() if os.path.isfile(path)
        ]
        for part in manifest.partitions:
            name = part.partition_name
            if not re.fullmatch(r"[A-Za-z0-9_]+", name):
                raise PayloadError(f"Invalid partition name: {name!r}")
            if targets is not None and name.lower() not in targets:
                continue
            if name.lower() in seen:
                raise PayloadError(f"Duplicate payload partition: {name}")
            seen.add(name.lower())

            source_path = source_images.get(name.lower())
            needs_source = part.HasField("old_partition_info") or any(
                op.type in SOURCE_OPS for op in part.operations
            )
            if not needs_source:
                source_path = None
            if needs_source:
                if not source_path or not os.path.isfile(source_path):
                    raise PayloadError(
                        f"Incremental OTA needs previous {name}.img; "
                        "supply the matching --base-firmware"
                    )
            _check_partition(
                part, source_path, block_size, file_size - data_offset
            )
            if needs_source:
                if part.HasField("old_partition_info"):
                    _verify_image(
                        source_path,
                        part.old_partition_info,
                        f"Previous {name}.img",
                        source=True,
                    )

            out_path = os.path.join(output_dir, f"{name}.img")
            if os.path.exists(out_path) and any(
                os.path.samefile(source, out_path) for source in sources
            ):
                raise PayloadError(
                    f"Previous {name}.img cannot also be the output image"
                )
            selected.append(
                (part, source_path if needs_source else None, out_path)
            )

        # Validate every selected partition before publishing any output.
        for part, source_path, out_path in selected:
            if logger:
                logger(
                    f"Extracting payload partition {part.partition_name}..."
                )
            fd, temporary = tempfile.mkstemp(
                prefix=".payload-", suffix=".img", dir=output_dir
            )
            os.close(fd)
            try:
                _extract_partition(
                    f,
                    part,
                    temporary,
                    data_offset,
                    block_size,
                    pool,
                    workers,
                    source_path,
                )
                try:
                    if logger and (
                        part.hash_tree_extent.num_blocks
                        or part.fec_extent.num_blocks
                    ):
                        logger(
                            f"Regenerating verity/FEC for {part.partition_name}..."
                        )
                    regenerate_verity(temporary, part, block_size)
                except VerityError as exc:
                    raise PayloadError(
                        f"{part.partition_name}: {exc}"
                    ) from exc
                if part.HasField("new_partition_info"):
                    _verify_image(
                        temporary,
                        part.new_partition_info,
                        f"Result {part.partition_name}.img",
                    )
                os.replace(temporary, out_path)
            finally:
                if os.path.exists(temporary):
                    os.unlink(temporary)
            if os.path.getsize(out_path) > 0:
                extracted.append(out_path)

    return extracted
