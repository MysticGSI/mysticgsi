from pathlib import Path
import tempfile
import unittest

from tools.porting import assets
from tools.porting.context import PatchContext


class AndroidPreviewTests(unittest.TestCase):
    def make_context(self, root, codename, preview_sdk):
        system = root / "system"
        system.mkdir()
        product = root / "product"
        product.mkdir()
        (product / "build.prop").touch()
        (system / "build.prop").write_text(
            "ro.system.build.version.release=17\n"
            "ro.system.build.version.sdk=37\n"
            "ro.build.version.known_codenames=CinnamonBun,DEV\n"
            f"ro.build.version.codename={codename}\n"
            f"ro.build.version.preview_sdk={preview_sdk}\n"
        )
        ctx = PatchContext(
            partition_dirs={"system": str(system), "product": str(product)},
            image_files={},
            log=lambda _: None,
            patches_dir=str(root / "patches"),
            rom_type="test-rom",
        )
        ctx.capture_info()
        return ctx

    def test_preview_selects_a18_assets_without_changing_sdk(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            ctx = self.make_context(root, "DEV", "3801")
            system = root / "system"
            props = system / "build.prop"
            original_props = props.read_bytes()

            for version, sdk in (("17", "37"), ("18", "38"), ("DEV", "DEV")):
                generic = root / "patches" / "all" / version / "system"
                generic.mkdir(parents=True)
                (generic / "generic-test").write_text(version)
                rom = root / "patches" / sdk / "test-rom"
                (rom / "system").mkdir(parents=True)
                (rom / "config.json").write_text(
                    '{"use_stock_init": true, "no_device_overlays": true}'
                )
                (rom / "system" / "rom-test").write_text(sdk)

            assets.apply_generic_patches(ctx)
            assets.apply_rom_patches(ctx)

            self.assertEqual((system / "generic-test").read_text(), "18")
            self.assertEqual((system / "rom-test").read_text(), "38")
            self.assertEqual(ctx.info.android_version, "18")
            self.assertTrue(ctx.is_android_version(18))
            self.assertTrue(ctx.is_android_at_least(18))
            self.assertFalse(ctx.is_android_version(17))
            self.assertEqual(ctx.info.android_sdk, "37")
            self.assertEqual(props.read_bytes(), original_props)

    def test_a17_and_other_dev_builds_keep_existing_detection(self):
        cases = [
            ("REL", "0", "17"),
            ("CinnamonBun", "1", "CinnamonBun"),
            ("DEV", "3901", "DEV"),
            ("DEV", "", "DEV"),
        ]
        for codename, preview_sdk, expected in cases:
            with self.subTest(codename=codename, preview_sdk=preview_sdk):
                with tempfile.TemporaryDirectory() as work:
                    ctx = self.make_context(Path(work), codename, preview_sdk)
                    self.assertEqual(ctx.info.android_version, expected)
                    self.assertEqual(ctx.get_patch_sdk(), 37)
                    self.assertFalse(ctx.is_android_at_least(18))
