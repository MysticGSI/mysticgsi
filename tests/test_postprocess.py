"""Tests for extracted image finalization."""

import os
import tempfile
import unittest
from unittest.mock import patch

from tools.extractor import postprocess


class ZstdFinalizationTests(unittest.TestCase):
    def test_missing_zstandard_dependency_fails_instead_of_publishing_compressed_data(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "system.img.zst")
            destination = os.path.join(directory, "system.img")
            with open(source, "wb") as output:
                output.write(postprocess.ZSTD_MAGIC + b"compressed-data")

            with patch.object(postprocess, "HAS_ZSTD", False):
                with self.assertRaisesRegex(RuntimeError, "zstandard package is required"):
                    postprocess._finalize_image(source, destination, None)

            self.assertTrue(os.path.exists(source))
            self.assertFalse(os.path.exists(destination))

    def test_corrupt_zstd_fails_instead_of_renaming_compressed_input(self):
        with tempfile.TemporaryDirectory() as directory:
            source = os.path.join(directory, "system.img.zst")
            destination = os.path.join(directory, "system.img")
            with open(source, "wb") as output:
                output.write(postprocess.ZSTD_MAGIC + b"corrupt-data")

            class BrokenDecompressor:
                def copy_stream(self, input_file, output_file):
                    output_file.write(b"partial output")
                    raise ValueError("corrupt zstd stream")

            class BrokenZstandard:
                @staticmethod
                def ZstdDecompressor():
                    return BrokenDecompressor()

            with patch.object(postprocess, "HAS_ZSTD", True), patch.object(
                postprocess, "zstandard", BrokenZstandard
            ):
                with self.assertRaisesRegex(RuntimeError, "Failed to decompress zstd"):
                    postprocess._finalize_image(source, destination, None)

            self.assertTrue(os.path.exists(source))
            self.assertFalse(os.path.exists(destination))


if __name__ == "__main__":
    unittest.main()
