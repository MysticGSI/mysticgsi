"""Tests for Android dynamic-partition metadata validation."""

import unittest

from tools.extractor.formats.super import _valid_partition_name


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
                self.assertTrue(_valid_partition_name(name))
        for name in invalid:
            with self.subTest(name=name):
                self.assertFalse(_valid_partition_name(name))


if __name__ == "__main__":
    unittest.main()
