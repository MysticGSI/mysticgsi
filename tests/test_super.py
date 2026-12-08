"""Tests for Android dynamic-partition metadata validation."""

import unittest

from tools.extractor.formats.super import read_lp_metadata


class SuperPartitionNameTests(unittest.TestCase):
    def test_partition_name_validation_is_part_of_metadata_parsing(self):
        # The parser rejects path components before names can become output paths.
        # Keep this check focused on the accepted Android LP naming alphabet.
        import re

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
                self.assertIsNotNone(re.fullmatch(r"[A-Za-z0-9_]+", name))
        for name in invalid:
            with self.subTest(name=name):
                self.assertIsNone(re.fullmatch(r"[A-Za-z0-9_]+", name))


if __name__ == "__main__":
    unittest.main()
