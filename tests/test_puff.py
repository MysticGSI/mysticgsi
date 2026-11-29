"""Bit-exact PUF1 fixtures from non-firmware stored/fixed/dynamic deflate."""

import base64
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import setup_host
from tools.extractor.formats.puff import (
    apply_puffdiff,
    find_puffpatch,
    PuffPatchError,
)


def fixtures():
    rows = json.loads(
        (
            Path(__file__).parent / "fixtures/puffdiff/roundtrips.json"
        ).read_text()
    )
    return [
        {
            key: value if key == "name" else base64.b64decode(value)
            for key, value in row.items()
        }
        for row in rows
    ]


try:
    find_puffpatch()
    HAS_HELPER = True
except PuffPatchError:
    HAS_HELPER = False


@unittest.skipUnless(
    HAS_HELPER, "Build tools/puffpatch first to test PUFFDIFF"
)
class PuffTests(unittest.TestCase):
    def test_bit_exact_deflate_formats(self):
        for row in fixtures():
            with self.subTest(format=row["name"]):
                self.assertEqual(
                    apply_puffdiff(
                        row["source"], row["patch"], len(row["target"])
                    ),
                    row["target"],
                )

    def test_corruption_and_size_mismatch(self):
        row = fixtures()[-1]
        for delta, size in (
            (b"bad", len(row["target"])),
            (row["patch"][:-7], len(row["target"])),
            (row["patch"], len(row["target"]) + 1),
        ):
            with (
                self.subTest(size=size, length=len(delta)),
                self.assertRaises(PuffPatchError),
            ):
                apply_puffdiff(row["source"], delta, size)


class PuffSetupTests(unittest.TestCase):
    def test_setup_flag_dispatch(self):
        for enabled in (False, True):
            with self.subTest(puffdiff=enabled):
                args = ["setup_host.py", "--dev"] + (
                    ["--puffdiff"] if enabled else []
                )
                with (
                    patch.object(setup_host.sys, "argv", args),
                    patch.object(
                        setup_host.platform, "system", return_value="Darwin"
                    ),
                    patch.object(setup_host, "setup_macos") as host,
                    patch.object(setup_host, "build_puffpatch") as native,
                ):
                    setup_host.main()
                host.assert_called_once_with(True)
                self.assertEqual(native.call_count, int(enabled))

    def test_invalid_override_does_not_fall_back(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict(
                os.environ, {"PUFFPATCH": str(Path(directory) / "missing")}
            ):
                with self.assertRaisesRegex(PuffPatchError, "cargo build"):
                    find_puffpatch()

    def test_setup_builds_with_lockfile(self):
        with (
            patch.object(setup_host.shutil, "which", return_value="cargo"),
            patch.object(setup_host.subprocess, "run") as run,
        ):
            setup_host.build_puffpatch()
        command = run.call_args.args[0]
        self.assertIn("--locked", command)
        self.assertIn(
            str(setup_host.ROOT / "tools/puffpatch/Cargo.toml"), command
        )
        self.assertTrue(run.call_args.kwargs["check"])

    def test_missing_rust_is_an_actionable_setup_error(self):
        with patch.object(setup_host.shutil, "which", return_value=None):
            with self.assertRaisesRegex(RuntimeError, "Rust/Cargo"):
                setup_host.build_puffpatch()
