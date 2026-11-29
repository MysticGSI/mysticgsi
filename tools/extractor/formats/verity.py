"""Recreate update_engine's salted dm-verity tree and interleaved RS FEC.

Layout follows AOSP verity/hash_tree_builder.cpp and libfec's FEC_PARAMS /
fec_ecc_interleave: GF(256), polynomial 0x11d, first root 0, primitive 1.
"""

from functools import lru_cache
import hashlib


class VerityError(ValueError):
    pass


def _hasher(algorithm, salt):
    name = algorithm.lower()
    if name == "blake2b-256":
        result = hashlib.blake2b(digest_size=32)
    elif name in {"sha1", "sha256", "sha384", "sha512"}:
        result = hashlib.new(name)
    else:
        raise VerityError(f"Unsupported verity hash algorithm: {algorithm}")
    result.update(salt)
    return result


def _tree_sizes(data_size, block_size, digest_size):
    slot = 1 << (digest_size - 1).bit_length()
    if block_size <= slot * 2:
        raise VerityError("Verity block size is too small for its hash")
    sizes = []
    while True:
        hashes = (data_size + block_size - 1) // block_size
        size = (hashes * slot + block_size - 1) // block_size * block_size
        sizes.append(size)
        if size <= block_size:
            break
        data_size = size
    return sizes


def _range(extent, block_size, image_size, label):
    if not extent.HasField("start_block") or not extent.HasField("num_blocks"):
        raise VerityError(f"Missing {label} extent fields")
    start = extent.start_block * block_size
    size = extent.num_blocks * block_size
    if start + size > image_size:
        raise VerityError(f"{label} extent exceeds partition size")
    return start, size


def _overlaps(first, second):
    return first[0] < second[0] + second[1] and second[0] < first[0] + first[1]


def validate_verity(part, block_size):
    """Check generated regions before any extraction output is published."""
    tree = part.hash_tree_extent.num_blocks
    fec = part.fec_extent.num_blocks
    if not tree and not fec:
        return
    if not part.new_partition_info.HasField("size"):
        raise VerityError(
            "Verity/FEC generation requires a target partition size"
        )
    size = part.new_partition_info.size
    tree_range = None
    tree_data = None
    if tree:
        start, length = _range(
            part.hash_tree_data_extent, block_size, size, "Hash-tree data"
        )
        offset, allocated = _range(
            part.hash_tree_extent, block_size, size, "Hash-tree output"
        )
        if not length or _overlaps((start, length), (offset, allocated)):
            raise VerityError("Hash-tree output overlaps its input")
        digest_size = _hasher(
            part.hash_tree_algorithm, part.hash_tree_salt
        ).digest_size
        if sum(_tree_sizes(length, block_size, digest_size)) != allocated:
            raise VerityError("Hash-tree size does not match OTA manifest")
        tree_range = offset, allocated
        tree_data = start, length
    if fec:
        if not 0 < part.fec_roots < 255:
            raise VerityError("FEC roots must be between 1 and 254")
        start, length = _range(
            part.fec_data_extent, block_size, size, "FEC data"
        )
        offset, allocated = _range(
            part.fec_extent, block_size, size, "FEC output"
        )
        if not length or _overlaps((start, length), (offset, allocated)):
            raise VerityError("FEC output overlaps its input")
        rounds = (length // block_size + 254 - part.fec_roots) // (
            255 - part.fec_roots
        )
        if rounds * part.fec_roots * block_size != allocated:
            raise VerityError("FEC size does not match OTA manifest")
        if tree_range and _overlaps((offset, allocated), tree_range):
            raise VerityError("Hash-tree and FEC outputs overlap")
        if tree_data and _overlaps((offset, allocated), tree_data):
            raise VerityError("FEC output overlaps hash-tree input")


def _read(stream, offset, size):
    stream.seek(offset)
    data = stream.read(size)
    if len(data) != size:
        raise VerityError("Truncated verity/FEC input")
    return data


def _write_tree(stream, part, block_size):
    remaining = part.hash_tree_data_extent.num_blocks * block_size
    position = part.hash_tree_data_extent.start_block * block_size
    algorithm, salt = part.hash_tree_algorithm, part.hash_tree_salt
    prototype = _hasher(algorithm, salt)
    slot = 1 << (prototype.digest_size - 1).bit_length()
    sizes = _tree_sizes(remaining, block_size, prototype.digest_size)
    levels = []
    previous = None
    for size in sizes:
        level = bytearray(size)
        target = 0
        for offset in range(0, remaining, block_size):
            data = (
                _read(stream, position + offset, block_size)
                if previous is None
                else previous[offset : offset + block_size]
            )
            hasher = prototype.copy()
            hasher.update(data)
            level[target : target + hasher.digest_size] = hasher.digest()
            target += slot
        levels.append(level)
        previous = level
        remaining = size
    stream.seek(part.hash_tree_extent.start_block * block_size)
    # Root level first, leaves last, as in dm-verity format version 1.
    for level in reversed(levels):
        stream.write(level)


@lru_cache(maxsize=8)
def _rs_tables(roots):
    exponent = [0] * 510
    logarithm = [0] * 256
    value = 1
    for index in range(255):
        exponent[index] = value
        logarithm[value] = index
        value <<= 1
        if value & 256:
            value ^= 0x11D
    exponent[255:] = exponent[:255]

    def multiply(left, right):
        return (
            exponent[logarithm[left] + logarithm[right]]
            if left and right
            else 0
        )

    generator = [1]
    for root in range(roots):
        result = [0] * (len(generator) + 1)
        for index, coefficient in enumerate(generator):
            result[index] ^= coefficient
            result[index + 1] ^= multiply(coefficient, exponent[root])
        generator = result
    return tuple(
        bytes(multiply(value, coefficient) for value in range(256))
        for coefficient in generator[1:]
    )


def _write_fec(stream, part, block_size):
    roots = part.fec_roots
    symbols = 255 - roots
    blocks = part.fec_data_extent.num_blocks
    rounds = (blocks + symbols - 1) // symbols
    start = part.fec_data_extent.start_block * block_size
    output = part.fec_extent.start_block * block_size
    tables = _rs_tables(roots)
    for round_index in range(rounds):
        parity = [0] * roots
        for symbol in range(symbols):
            block = round_index + symbol * rounds
            data = (
                int.from_bytes(
                    _read(stream, start + block * block_size, block_size),
                    "little",
                )
                if block < blocks
                else 0
            )
            feedback = data ^ parity[0]
            next_parity = parity[1:] + [0]
            if feedback:
                feedback_bytes = feedback.to_bytes(block_size, "little")
                for index, table in enumerate(tables):
                    next_parity[index] ^= int.from_bytes(
                        feedback_bytes.translate(table), "little"
                    )
            parity = next_parity
        encoded = bytearray(roots * block_size)
        for index, values in enumerate(parity):
            encoded[index::roots] = values.to_bytes(block_size, "little")
        stream.seek(output + round_index * len(encoded))
        stream.write(encoded)


def regenerate_verity(path, part, block_size):
    validate_verity(part, block_size)
    with open(path, "r+b") as stream:
        if part.hash_tree_extent.num_blocks:
            _write_tree(stream, part, block_size)
        if part.fec_extent.num_blocks:
            _write_fec(stream, part, block_size)
