"""Tests for filesystem image builder metadata handling."""

import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from tools.image.builder import _strip_host_xattrs


class StripHostXattrsTests(unittest.TestCase):
    def test_removes_host_xattrs_and_retains_android_security_attributes(self):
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
                    "user.build_host_marker",
                ]

            def removexattr(target, name, follow_symlinks=False):
                removed.append((target, name))

            with (
                patch.object(os, "listxattr", side_effect=listxattr, create=True),
                patch.object(
                    os, "removexattr", side_effect=removexattr, create=True
                ),
            ):
                _strip_host_xattrs(source_dir)

            self.assertEqual(
                removed,
                [
                    (source_dir, "system.posix_acl_access"),
                    (source_dir, "system.posix_acl_default"),
                    (source_dir, "user.build_host_marker"),
                    (path, "system.posix_acl_access"),
                    (path, "system.posix_acl_default"),
                    (path, "user.build_host_marker"),
                ],
            )

    @unittest.skipUnless(hasattr(os, "setxattr"), "Requires Linux xattrs")
    def test_removes_host_xattr_from_read_only_file_and_restores_mode(self):
        with tempfile.TemporaryDirectory() as source_dir:
            path = Path(source_dir, "binary")
            path.write_bytes(b"test")
            attribute = "user.build_host_marker"
            try:
                os.setxattr(path, attribute, b"host data")
            except OSError as error:
                self.skipTest(f"Temporary filesystem rejects user xattrs: {error}")
            path.chmod(0o555)

            _strip_host_xattrs(source_dir)

            self.assertNotIn(attribute, os.listxattr(path))
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o555)


if __name__ == "__main__":
    unittest.main()
