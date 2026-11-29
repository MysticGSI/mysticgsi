"""Independent Merkle and scalar Reed-Solomon checks for generated metadata."""

import hashlib
import io
from pathlib import Path
import tempfile
import unittest

from tools.avb.avbtool import calc_hash_level_offsets, generate_hash_tree
from tools.extractor.formats import update_metadata_pb2 as pb
from tools.extractor.formats.verity import (
    regenerate_verity,
    validate_verity,
    VerityError,
)


def extent(part, name, start, count):
    value = getattr(part, name)
    value.start_block = start
    value.num_blocks = count


def multiply(left, right):
    """Scalar polynomial multiplication, independent of production log tables."""
    result = 0
    for _ in range(8):
        if right & 1:
            result ^= left
        left <<= 1
        if left & 256:
            left ^= 0x11D
        right >>= 1
    return result


def reference_fec(data, block_size, roots):
    # Known RS generator coefficients, first consecutive root = alpha**0.
    coefficients = {2: (3, 2), 4: (15, 54, 120, 64)}[roots]
    symbols = 255 - roots
    blocks = len(data) // block_size
    rounds = (blocks + symbols - 1) // symbols
    result = bytearray()
    for round_index in range(rounds):
        for byte in range(block_size):
            parity = [0] * roots
            for symbol in range(symbols):
                index = (symbol * rounds + round_index) * block_size + byte
                value = data[index] if index < len(data) else 0
                feedback = value ^ parity[0]
                parity = parity[1:] + [0]
                for i, coefficient in enumerate(coefficients):
                    parity[i] ^= multiply(feedback, coefficient)
            result.extend(parity)
    return bytes(result)


class VerityTests(unittest.TestCase):
    def regenerate(self, data, part, block_size):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image"
            path.write_bytes(data)
            regenerate_verity(path, part, block_size)
            return path.read_bytes()

    def test_salted_multilevel_trees_match_avb_reference(self):
        block_size = 512
        data = bytes((i * 13) % 251 for i in range(50 * block_size))
        salt = b"independent salt"
        for algorithm in ("sha1", "sha256", "sha384", "sha512"):
            with self.subTest(algorithm=algorithm):
                raw_size = hashlib.new(algorithm).digest_size
                slot = 1 << (raw_size - 1).bit_length()
                offsets, size = calc_hash_level_offsets(
                    len(data), block_size, slot
                )
                _, expected = generate_hash_tree(
                    io.BytesIO(data),
                    len(data),
                    block_size,
                    algorithm,
                    salt,
                    slot - raw_size,
                    offsets,
                    size,
                )
                part = pb.PartitionUpdate(partition_name="system")
                part.hash_tree_algorithm = algorithm.upper()
                part.hash_tree_salt = salt
                part.new_partition_info.size = (
                    len(data) + size + block_size * 2
                )
                extent(part, "hash_tree_data_extent", 1, 50)
                extent(part, "hash_tree_extent", 51, size // block_size)
                prefix, tail = b"P" * block_size, b"T" * block_size
                result = self.regenerate(
                    prefix + data + bytes(size) + tail, part, block_size
                )
                self.assertEqual(result, prefix + data + expected + tail)

    def test_single_block_has_a_stored_tree_level(self):
        block_size = 512
        data = bytes(block_size)
        part = pb.PartitionUpdate(partition_name="system")
        part.hash_tree_algorithm = "sha256"
        part.hash_tree_salt = b"salt"
        part.new_partition_info.size = block_size * 2
        extent(part, "hash_tree_data_extent", 0, 1)
        extent(part, "hash_tree_extent", 1, 1)
        expected = (
            hashlib.sha256(b"salt" + data).digest().ljust(block_size, b"\0")
        )
        self.assertEqual(
            self.regenerate(data * 2, part, block_size), data + expected
        )

    def test_generated_regions_can_precede_their_inputs(self):
        part = pb.PartitionUpdate(partition_name="system", fec_roots=2)
        data = b"data"
        part.new_partition_info.size = 12
        extent(part, "fec_data_extent", 2, 1)
        extent(part, "fec_extent", 0, 2)
        self.assertEqual(
            self.regenerate(bytes(8) + data, part, 4),
            reference_fec(data, 4, 2) + data,
        )

    def test_interleaved_fec_matches_scalar_reference(self):
        for blocks, roots in ((1, 2), (253, 2), (254, 2), (509, 2), (504, 4)):
            with self.subTest(blocks=blocks, roots=roots):
                block_size = 4
                data = bytes(
                    (index * 7 + 5) % 256
                    for index in range(blocks * block_size)
                )
                expected = reference_fec(data, block_size, roots)
                part = pb.PartitionUpdate(
                    partition_name="system", fec_roots=roots
                )
                prefix, tail = b"keep", b"tail"
                part.new_partition_info.size = len(
                    prefix + data + expected + tail
                )
                extent(part, "fec_data_extent", 1, blocks)
                extent(
                    part, "fec_extent", blocks + 1, len(expected) // block_size
                )
                result = self.regenerate(
                    prefix + data + bytes(len(expected)) + tail,
                    part,
                    block_size,
                )
                self.assertEqual(result, prefix + data + expected + tail)

    def test_invalid_metadata_rejected_before_write(self):
        for problem in (
            "hash",
            "overlap",
            "size",
            "bounds",
            "missing",
            "roots",
        ):
            with self.subTest(problem=problem):
                part = pb.PartitionUpdate(partition_name="system")
                part.new_partition_info.size = 4096 * 4
                part.hash_tree_algorithm = "sha256"
                extent(part, "hash_tree_data_extent", 0, 2)
                extent(part, "hash_tree_extent", 2, 1)
                if problem == "hash":
                    part.hash_tree_algorithm = "unknown"
                elif problem == "overlap":
                    part.hash_tree_extent.start_block = 1
                elif problem == "size":
                    part.hash_tree_extent.num_blocks = 2
                elif problem == "bounds":
                    part.hash_tree_extent.start_block = 4
                elif problem == "missing":
                    part.hash_tree_data_extent.ClearField("start_block")
                elif problem == "roots":
                    extent(part, "fec_data_extent", 0, 3)
                    extent(part, "fec_extent", 3, 1)
                    part.fec_roots = 0
                with self.assertRaises(VerityError):
                    validate_verity(part, 4096)
