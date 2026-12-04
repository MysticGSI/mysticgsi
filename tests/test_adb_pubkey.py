import base64
from pathlib import Path
import struct
import tempfile
import unittest

from tools.image.adb import (
    install_public_key,
    read_public_key,
    set_auth_mode,
)


class AdbPublicKeyTests(unittest.TestCase):
    def test_public_key_is_written_at_image_root_without_host_comment(self):
        blob = struct.pack("<II256s256sI", 64, 0, b"\x03", b"", 65537)
        token = base64.b64encode(blob)
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "system").mkdir()
            public = root / "host.pub"
            public.write_bytes(token + b" local-user@local-host\n")

            install_public_key(work, read_public_key(str(public)))

            key = root / "adb_keys"
            self.assertEqual(key.read_bytes(), token + b"\n")
            self.assertEqual(key.stat().st_mode & 0o777, 0o644)
            self.assertFalse((root / "system" / "adb_keys").exists())

    def test_rejects_private_key_and_malformed_public_key(self):
        with tempfile.TemporaryDirectory() as work:
            key = Path(work) / "key"
            for data in (b"-----BEGIN PRIVATE KEY-----\n", b"aGVsbG8=\n"):
                with self.subTest(data=data):
                    key.write_bytes(data)
                    with self.assertRaisesRegex(ValueError, "ADB public key"):
                        read_public_key(str(key))

    def test_rejects_legacy_layout_and_replaces_symlink_safely(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            with self.assertRaisesRegex(ValueError, "system-as-root"):
                install_public_key(work, b"key\n")
            (root / "system").mkdir()
            outside = root / "other"
            outside.write_text("unchanged")
            (root / "adb_keys").symlink_to(outside)
            install_public_key(work, b"key\n")
            self.assertFalse((root / "adb_keys").is_symlink())
            self.assertEqual((root / "adb_keys").read_bytes(), b"key\n")
            self.assertEqual(outside.read_text(), "unchanged")

    def test_auth_is_required_in_merged_product_even_if_system_ext_disagrees(
        self,
    ):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            props = root / "system" / "product" / "etc" / "build.prop"
            props.parent.mkdir(parents=True)
            props.write_text(
                "ro.adb.secure=0\nro.example=keep\nro.adb.secure=0"
            )
            (root / "product").symlink_to("/system/product")
            ext = root / "system" / "system_ext" / "etc" / "build.prop"
            ext.parent.mkdir(parents=True)
            ext.write_text("ro.adb.secure=0\n")

            set_auth_mode(work, require_auth=True)

            self.assertEqual(
                props.read_text(), "ro.example=keep\nro.adb.secure=1\n"
            )
            self.assertEqual(ext.read_text(), "ro.adb.secure=0\n")

    def test_insecure_mode_targets_product_only_when_it_is_emitted(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            system = root / "system-image"
            system.mkdir()
            product = root / "product-image"
            props = product / "etc" / "build.prop"
            props.parent.mkdir(parents=True)
            props.write_text("ro.example=keep")
            with self.assertRaisesRegex(ValueError, "must include"):
                set_auth_mode(str(system), require_auth=False)

            set_auth_mode(
                str(system), require_auth=False, separate_product=str(product)
            )

            self.assertEqual(
                props.read_text(), "ro.example=keep\nro.adb.secure=0\n"
            )
