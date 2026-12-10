"""Tests for Android dynamic-partition metadata validation."""

import hashlib
import io
import struct
import unittest

from tools.extractor.formats import super as lp


def _metadata_slot(names):
    partitions = b"".join(
        struct.pack("<36sIIII", name, 0, index, 1, 0)
        for index, name in enumerate(names)
    )
    extents = b"".join(
        struct.pack("<QIQI", 1, lp.LP_TARGET_TYPE_ZERO, 0, 0)
        for _ in names
    )
    tables = partitions + extents
    header = bytearray(struct.pack(
        lp.HEADER_FORMAT, lp.LP_METADATA_HEADER_MAGIC, 10, 0, 128,
        bytes(32), len(tables), hashlib.sha256(tables).digest(),
        0, len(names), 52, len(partitions), len(names), 24, 0, 0, 0, 0, 0, 0,
    ))
    header[lp.HEADER_CHECKSUM] = hashlib.sha256(header).digest()
    return (header + tables).ljust(lp.LP_METADATA_GEOMETRY_SIZE, b"\0")


def _metadata_image(primary_names, backup_names):
    geometry = struct.pack(
        lp.GEOMETRY_FORMAT, lp.LP_METADATA_GEOMETRY_MAGIC, 52, bytes(32),
        lp.LP_METADATA_GEOMETRY_SIZE, 1, 4096,
    ).ljust(lp.LP_METADATA_GEOMETRY_SIZE, b"\0")
    return io.BytesIO(
        geometry * 2 + _metadata_slot(primary_names) + _metadata_slot(backup_names)
    )


class SuperPartitionNameTests(unittest.TestCase):
    def test_partition_name_validation_rejects_path_components(self):
        valid = ("system", "system_a", "vendor_dlkm_b", "odm2")
        invalid = (
            "../outside",
            "../../tmp/evil",
            "system/vendor",
            r"..\\outside",
            ".",
            "..",
            "",
        )
        for name in valid:
            with self.subTest(name=name):
                self.assertTrue(lp._valid_partition_name(name))
        for name in invalid:
            with self.subTest(name=name):
                self.assertFalse(lp._valid_partition_name(name))

    def test_invalid_primary_partition_name_falls_back_to_backup(self):
        for name in (b"", b"vendor\xff", b"system_a"):
            with self.subTest(name=name):
                image = _metadata_image((b"system_a", name), (b"system_b",))
                partitions = lp.read_lp_metadata(image)
                self.assertEqual(list(partitions), ["system_b"])

    def test_valid_primary_partition_names_take_precedence(self):
        long_name = "a" * 36
        image = _metadata_image((b"system_a", long_name.encode()), (b"system_b",))
        partitions = lp.read_lp_metadata(image)
        self.assertEqual(list(partitions), ["system_a", long_name])

    def test_invalid_names_in_all_slots_fail_metadata_read(self):
        image = _metadata_image((b"",), (b"vendor\xff",))
        self.assertIsNone(lp.read_lp_metadata(image))


if __name__ == "__main__":
    unittest.main()
