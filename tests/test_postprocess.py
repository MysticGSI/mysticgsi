"""Regression tests for extraction post-processing failures."""

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.extractor import postprocess


class SparseChunkFailureTests(unittest.TestCase):
    def test_failed_merge_keeps_original_sparse_chunks(self):
        with tempfile.TemporaryDirectory() as directory:
            chunk = os.path.join(directory, "system_sparsechunk.0")
            with open(chunk, "wb") as output:
                output.write(b"original sparse chunk")

            with patch.object(postprocess.glob, "glob", return_value=[chunk]), patch.object(
                postprocess.sparse, "unsparse", return_value=False
            ):
                with self.assertRaisesRegex(
                    RuntimeError, "Failed to reconstruct sparse chunks for system"
                ):
                    postprocess._merge_sparse_chunks(directory, None)

            self.assertTrue(os.path.exists(chunk))
            with open(chunk, "rb") as source:
                self.assertEqual(source.read(), b"original sparse chunk")

    def test_bad_sparse_group_for_unrequested_partition_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            staging = Path(directory, "staging")
            staging.mkdir()
            modem_chunk = staging / "modem_sparsechunk.0"
            modem_chunk.touch()
            (staging / "system_a.img_sparsechunk.1").write_bytes(b"second")
            (staging / "system_a.img_sparsechunk.0").write_bytes(b"first")

            images = postprocess.postprocess_extracted_images(
                str(staging), os.path.join(directory, "output"), {"system"}
            )

            self.assertEqual(set(images), {"system"})
            self.assertEqual(Path(images["system"]).read_bytes(), b"firstsecond")
            self.assertTrue(modem_chunk.exists())

    def test_sparse_group_with_missing_or_duplicate_index_is_rejected(self):
        invalid_groups = (
            ("system_sparsechunk.1",),
            ("system_sparsechunk.0", "system_sparsechunk.2"),
            ("system_sparsechunk.0", "system.img_sparsechunk.0"),
        )
        for names in invalid_groups:
            with self.subTest(names=names), tempfile.TemporaryDirectory() as work:
                paths = [Path(work, name) for name in names]
                for path in paths:
                    path.write_bytes(b"chunk data")

                with self.assertRaisesRegex(RuntimeError, "consecutive from 0"):
                    postprocess._merge_sparse_chunks(work, None)

                self.assertTrue(all(path.is_file() for path in paths))
                self.assertFalse(Path(work, "system.img").exists())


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
