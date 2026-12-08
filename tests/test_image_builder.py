"""Tests for filesystem image builder metadata handling."""

import os
import tempfile
import unittest
from unittest.mock import patch

from tools.image.builder import _strip_host_xattrs


class StripHostXattrsTests(unittest.TestCase):
    def test_only_removes_host_posix_acl_xattrs(self):
        with tempfile.TemporaryDirectory() as source_dir:
            path = os.path.join(source_dir, "binary")
            with open(path, "wb") as output:
                output.write(b"test")

            removed = []

            def listxattr(target, follow_symlinks=False):
                return [
                    "system.posix_acl_access",
                    "system.posix_acl_default",
                    "security.capability",
                    "security.selinux",
                    "user.android.metadata",
                ]

            def removexattr(target, name, follow_symlinks=False):
                removed.append((target, name))

            with patch("tools.image.builder.os.listxattr", side_effect=listxattr), patch(
                "tools.image.builder.os.removexattr", side_effect=removexattr
            ):
                _strip_host_xattrs(source_dir)

            self.assertEqual(
                removed,
                [
                    (source_dir, "system.posix_acl_access"),
                    (source_dir, "system.posix_acl_default"),
                    (path, "system.posix_acl_access"),
                    (path, "system.posix_acl_default"),
                ],
            )


if __name__ == "__main__":
    unittest.main()
