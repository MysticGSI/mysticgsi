"""Regression tests for extraction post-processing failures."""

import os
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


if __name__ == "__main__":
    unittest.main()
