"""Test real protobuf manifests through the production extraction entrypoints."""

import bz2
import hashlib
import lzma
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch as mock_patch
import zipfile

import zstandard

import make
from tools.extractor.engine import extract_firmware
from tools.extractor.formats import payload
from tools.extractor.formats import update_metadata_pb2 as pb
from test_delta import patch
from test_puff import fixtures, HAS_HELPER
from test_verity import reference_fec


def sha(data):
    return hashlib.sha256(data).digest()


class PayloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.out = self.root / "out"
        self.base = self.root / "base.img"
        self.base.write_bytes(b"abcdefgh")
        self.manifest = pb.DeltaArchiveManifest(block_size=4)
        self.part = self.manifest.partitions.add(partition_name="system")
        self.blobs = bytearray()

    def op(self, kind, src=(), dst=(), data=b"", **kwargs):
        op = self.part.operations.add(type=kind, **kwargs)
        for start, count in src:
            op.src_extents.add(start_block=start, num_blocks=count)
        for start, count in dst:
            op.dst_extents.add(start_block=start, num_blocks=count)
        if data:
            op.data_offset = len(self.blobs)
            op.data_length = len(data)
            op.data_sha256_hash = sha(data)
            self.blobs.extend(data)
        return op

    def info(self, old=None, new=None):
        for data, info in (
            (old, self.part.old_partition_info),
            (new, self.part.new_partition_info),
        ):
            if data is not None:
                info.size = len(data)
                info.hash = sha(data)

    def package(self, container="direct"):
        manifest = self.manifest.SerializeToString()
        data = (
            b"CrAU"
            + struct.pack(">QQI", 2, len(manifest), 0)
            + manifest
            + self.blobs
        )
        path = self.root / "payload.bin"
        path.write_bytes(data)
        if container != "direct":
            path = self.root / "ota.zip"
            method = (
                zipfile.ZIP_DEFLATED
                if container == "compressed"
                else zipfile.ZIP_STORED
            )
            with zipfile.ZipFile(path, "w", compression=method) as archive:
                archive.writestr("payload.bin", data)
            if container == "nested":
                nested = self.root / "firmware.zip"
                with zipfile.ZipFile(nested, "w") as archive:
                    archive.write(path, "update.zip")
                path = nested
        return path

    def extract(self, sources=True):
        return payload.extract_payload(
            str(self.package()),
            str(self.out),
            {"system"},
            source_images={"system": self.base} if sources else None,
        )

    def test_copy_across_discontiguous_extents_and_zero(self):
        op = self.op(4, [(1, 1), (0, 1)], [(0, 2)])
        op.src_sha256_hash = sha(b"efghabcd")
        self.op(6, dst=[(1, 1)])
        self.info(b"abcdefgh", b"efgh" + bytes(4))
        self.extract()
        self.assertEqual(
            (self.out / "system.img").read_bytes(), b"efgh" + bytes(4)
        )

    def test_delta_through_all_archive_routes(self):
        for container in ("direct", "stored", "compressed", "nested"):
            with self.subTest(container=container):
                self.op(
                    10,
                    [(0, 2)],
                    [(0, 2)],
                    patch(
                        [(0, 0, 4), (4, 4, 0)], bytes(4), b"WXYZ", 8, (2, 2, 2)
                    ),
                )
                self.info(b"abcdefgh", b"efghWXYZ")
                rc = extract_firmware(
                    str(self.package(container)),
                    str(self.out),
                    ["system"],
                    lambda _: None,
                    {"system": self.base},
                )
                self.assertEqual(rc, 0)
                self.assertEqual(
                    (self.out / "system.img").read_bytes(), b"efghWXYZ"
                )
                self.part.ClearField("operations")
                self.blobs.clear()

    @unittest.skipUnless(HAS_HELPER, "Build tools/puffpatch first")
    def test_puffdiff_through_all_archive_routes(self):
        fixture = fixtures()[-1]
        source = fixture["source"]
        target = fixture["target"]
        for container in ("direct", "stored", "compressed", "nested"):
            with self.subTest(container=container):
                self.part.ClearField("operations")
                self.blobs.clear()
                # PUFFDIFF operates on full extent ranges, including any
                # original trailing bytes outside the deflate stream.
                self.manifest.block_size = 1
                self.base.write_bytes(source)
                op = self.op(
                    9, [(0, len(source))], [(0, len(target))], fixture["patch"]
                )
                op.src_sha256_hash = sha(source)
                self.info(source, target)
                self.assertEqual(
                    extract_firmware(
                        str(self.package(container)),
                        str(self.out),
                        ["system"],
                        lambda _: None,
                        {"system": self.base},
                    ),
                    0,
                )
                self.assertEqual(
                    (self.out / "system.img").read_bytes(), target
                )

    def test_missing_puffdiff_helper_rejected_before_any_output(self):
        product = self.manifest.partitions.add(partition_name="product")
        op = product.operations.add(type=0, data_length=4)
        op.dst_extents.add(start_block=0, num_blocks=1)
        self.op(9, [(0, 1)], [(0, 1)], b"PUF1")
        with mock_patch.object(
            payload,
            "find_puffpatch",
            side_effect=ValueError("missing PUFFDIFF helper"),
        ):
            with self.assertRaisesRegex(
                payload.PayloadError, "missing PUFFDIFF"
            ):
                payload.extract_payload(
                    str(self.package()),
                    str(self.out),
                    source_images={"system": self.base},
                )
        self.assertFalse((self.out / "product.img").exists())

    def test_full_replacements_pad_final_block(self):
        for kind, compress in (
            (0, lambda x: x),
            (1, bz2.compress),
            (8, lzma.compress),
            (14, zstandard.compress),
        ):
            with self.subTest(kind=kind):
                self.op(kind, dst=[(0, 1)], data=compress(b"abc"))
                self.info(new=b"abc\0")
                self.extract(False)
                self.assertEqual(
                    (self.out / "system.img").read_bytes(), b"abc\0"
                )
                self.part.ClearField("operations")
                self.blobs.clear()

    def test_replace_with_coincidental_compression_magic_stays_raw(self):
        for data in (payload.ZSTD_MAGIC, payload.BZ2_MAGIC, payload.XZ_MAGIC):
            with self.subTest(data=data):
                self.part.ClearField("operations")
                self.blobs.clear()
                blocks = (len(data) + 3) // 4
                self.op(0, dst=[(0, blocks)], data=data)
                expected = data.ljust(blocks * 4, b"\0")
                self.info(new=expected)
                self.extract(False)
                self.assertEqual(
                    (self.out / "system.img").read_bytes(), expected
                )

    def test_failed_result_does_not_replace_previous_image(self):
        self.out.mkdir()
        previous = self.out / "system.img"
        previous.write_bytes(b"keep me")
        self.op(0, dst=[(0, 1)], data=b"abcd")
        self.info(new=b"wrong!!!")
        with self.assertRaisesRegex(
            payload.PayloadError, "size mismatch|SHA-256"
        ):
            self.extract(False)
        self.assertEqual(previous.read_bytes(), b"keep me")
        self.assertEqual(list(self.out.iterdir()), [previous])

    def test_wrong_base_hash(self):
        self.op(4, [(0, 2)], [(0, 2)])
        self.info(b"wrong!!!", b"abcdefgh")
        with self.assertRaisesRegex(payload.PayloadError, "Previous.*SHA-256"):
            self.extract()
        self.assertFalse((self.out / "system.img").exists())

    def test_base_image_padding_is_outside_manifest_hash(self):
        self.base.write_bytes(b"abcdefgh" + b"padding")
        self.op(4, [(0, 2)], [(0, 2)])
        self.info(b"abcdefgh", b"abcdefgh")
        self.extract()
        self.assertEqual(self.base.read_bytes(), b"abcdefghpadding")

    def test_source_extents_cannot_read_past_hashed_prefix(self):
        self.base.write_bytes(b"abcdefghijkl")
        self.op(4, [(2, 1)], [(0, 1)])
        self.info(b"abcdefgh", b"ijkl")
        with self.assertRaisesRegex(payload.PayloadError, "Source extent"):
            self.extract()

    def test_per_operation_hashes(self):
        for source_hash in (False, True):
            with self.subTest(source_hash=source_hash):
                self.part.ClearField("operations")
                op = (
                    self.op(4, [(0, 1)], [(0, 1)])
                    if source_hash
                    else self.op(0, dst=[(0, 1)], data=b"abcd")
                )
                setattr(
                    op,
                    "src_sha256_hash" if source_hash else "data_sha256_hash",
                    bytes(32),
                )
                with self.assertRaisesRegex(
                    payload.PayloadError, "SHA-256 mismatch"
                ):
                    self.extract()
                self.assertFalse((self.out / "system.img").exists())

    def test_missing_source_and_invalid_extent(self):
        self.op(4, [(0, 3)], [(0, 3)])
        with self.assertRaisesRegex(payload.PayloadError, "previous"):
            self.extract(False)
        with self.assertRaisesRegex(payload.PayloadError, "Source extent"):
            self.extract()

    def test_destination_extent_cannot_be_truncated_away(self):
        self.op(0, dst=[(1, 1)], data=b"abcd")
        self.info(new=b"abcd")
        with self.assertRaisesRegex(
            payload.PayloadError, "Destination extent"
        ):
            self.extract(False)

    def test_source_output_alias_rejected_without_truncation(self):
        self.out.mkdir()
        (self.out / "system.img").hardlink_to(self.base)
        self.op(4, [(0, 2)], [(0, 2)])
        with self.assertRaisesRegex(payload.PayloadError, "output image"):
            self.extract()
        self.assertEqual(self.base.read_bytes(), b"abcdefgh")

    def test_archive_staging_cannot_hide_source_output_alias(self):
        self.out.mkdir()
        (self.out / "system.img").hardlink_to(self.base)
        self.op(4, [(0, 2)], [(0, 2)])
        self.assertEqual(
            extract_firmware(
                str(self.package("stored")),
                str(self.out),
                ["system"],
                lambda _: None,
                {"system": self.base},
            ),
            1,
        )
        self.assertEqual(self.base.read_bytes(), b"abcdefgh")

    def test_truncated_or_oversized_operation(self):
        for kind, data in (
            (1, bz2.compress(b"abcd")[:-3]),
            (14, zstandard.compress(b"abcd")[:-1]),
            (0, b"abcdefgh"),
        ):
            with self.subTest(kind=kind):
                self.part.ClearField("operations")
                self.blobs.clear()
                self.op(kind, dst=[(0, 1)], data=data)
                with self.assertRaises(payload.PayloadError):
                    self.extract(False)
                self.assertFalse((self.out / "system.img").exists())

    def test_unsupported_ops_and_invalid_verity_rejected_before_any_output(
        self,
    ):
        for feature in ("zucchini", "hash_tree", "fec"):
            with self.subTest(feature=feature):
                self.manifest.ClearField("partitions")
                first = self.manifest.partitions.add(partition_name="product")
                op = first.operations.add(type=0, data_length=4)
                op.dst_extents.add(start_block=0, num_blocks=1)
                self.part = self.manifest.partitions.add(
                    partition_name="system"
                )
                self.blobs = bytearray(b"abcd")
                if feature == "zucchini":
                    self.op(11, [(0, 1)], [(0, 1)], b"abcd")
                else:
                    self.op(4, [(0, 1)], [(0, 1)])
                    extent = (
                        self.part.hash_tree_extent
                        if feature == "hash_tree"
                        else self.part.fec_extent
                    )
                    extent.start_block = 1
                    extent.num_blocks = 1
                with self.assertRaisesRegex(
                    payload.PayloadError, "ZUCCHINI|[Vv]erity"
                ):
                    payload.extract_payload(
                        str(self.package()),
                        str(self.out),
                        source_images={"system": self.base},
                    )
                self.assertFalse((self.out / "product.img").exists())

    def test_truncated_header_and_manifest(self):
        for data in (
            b"CrAU",
            b"CrAU" + struct.pack(">QQI", 2, 1024, 0),
            b"CrAU" + struct.pack(">QQI", 2, 1, 0) + b"\xff",
        ):
            with self.subTest(data=data):
                path = self.root / "broken.bin"
                path.write_bytes(data)
                with self.assertRaises(payload.PayloadError):
                    payload.extract_payload(str(path), str(self.out))

    def test_zero_clears_queued_replace(self):
        self.op(0, dst=[(0, 2)], data=b"abcdefgh")
        self.op(6, dst=[(1, 1)])
        self.info(new=b"abcd" + bytes(4))
        self.extract(False)

    def test_verity_and_fec_generated_before_target_hash_check(self):
        block = 512
        self.manifest.block_size = block
        body = bytes(range(256)) * 4
        salt = b"test salt"
        tree = b"".join(
            sha(salt + body[offset : offset + block])
            for offset in range(0, len(body), block)
        ).ljust(block, b"\0")
        expected = body + tree + reference_fec(body + tree, block, 2)
        self.op(0, dst=[(0, 2)], data=body)
        self.info(new=expected)
        self.part.hash_tree_algorithm = "sha256"
        self.part.hash_tree_salt = salt
        for name, start, count in (
            ("hash_tree_data_extent", 0, 2),
            ("hash_tree_extent", 2, 1),
            ("fec_data_extent", 0, 3),
            ("fec_extent", 3, 2),
        ):
            value = getattr(self.part, name)
            value.start_block = start
            value.num_blocks = count
        self.extract(False)
        self.assertEqual((self.out / "system.img").read_bytes(), expected)
        self.part.hash_tree_salt = b"wrong salt"
        with self.assertRaisesRegex(payload.PayloadError, "Result.*SHA-256"):
            self.extract(False)
        self.assertEqual((self.out / "system.img").read_bytes(), expected)

    def test_build_base_firmware_archive_and_directory(self):
        self.op(0, dst=[(0, 2)], data=b"abcdefgh")
        full = self.package("stored")
        full.rename(self.root / "full.zip")
        self.part.ClearField("operations")
        self.blobs.clear()
        self.op(4, [(0, 2)], [(0, 2)])
        self.info(b"abcdefgh", b"abcdefgh")
        incremental = self.package()
        base_dir = self.root / "base"
        base_dir.mkdir()
        (base_dir / "system.img").write_bytes(b"abcdefgh")
        with mock_patch.object(make, "tmp_dir", str(self.root)):
            for base in (self.root / "full.zip", base_dir):
                with self.subTest(base=base):
                    porter = make.RomPorter("test")
                    Path(porter.work_dir).mkdir(exist_ok=True)
                    porter.base_firmware = str(base)
                    self.assertEqual(
                        porter._extract_firmware(str(incremental)), 0
                    )
                    self.assertEqual(
                        Path(porter.image_files["system"]).read_bytes(),
                        b"abcdefgh",
                    )
                    self.assertFalse(
                        list(Path(porter.work_dir).glob("base_images_*"))
                    )
        self.assertEqual((base_dir / "system.img").read_bytes(), b"abcdefgh")

    def test_base_inside_images_not_deleted(self):
        with mock_patch.object(make, "tmp_dir", str(self.root)):
            porter = make.RomPorter("test")
            base = Path(porter.work_dir) / "images"
            base.mkdir(parents=True)
            (base / "system.img").write_bytes(b"keep")
            porter.base_firmware = str(base)
            self.assertEqual(porter._extract_firmware("unused.zip"), -1)
            self.assertEqual((base / "system.img").read_bytes(), b"keep")
