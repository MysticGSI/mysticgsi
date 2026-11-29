"""BSDIFF40/BSDF2 compatibility and malformed-stream regressions."""

import bz2
import unittest

import brotli

from tools.extractor.formats.delta import DeltaPatchError, apply_bsdiff


def number(value):
    return (abs(value) | ((1 << 63) if value < 0 else 0)).to_bytes(8, "little")


def patch(controls, diff, extra, size, kinds=None):
    header = b"BSDIFF40" if kinds is None else b"BSDF2" + bytes(kinds)
    compressors = {1: bz2.compress, 2: brotli.compress}
    raw = (
        b"".join(number(n) for triple in controls for n in triple),
        diff,
        extra,
    )
    streams = [compressors[k](s) for k, s in zip(kinds or (1, 1, 1), raw)]
    return (
        header
        + number(len(streams[0]))
        + number(len(streams[1]))
        + number(size)
        + b"".join(streams)
    )


class DeltaTests(unittest.TestCase):
    def test_formats_and_mixed_compressors(self):
        for kinds in (None, (1, 2, 2), (2, 2, 2), (2, 1, 2)):
            with self.subTest(kinds=kinds):
                data = patch(
                    [(3, 3, 2), (3, 1, 0)], bytes(6), b"XYZ!", 10, kinds
                )
                self.assertEqual(
                    apply_bsdiff(b"abcdefgh", data, 10), b"abcXYZfgh!"
                )

    def test_seek_only_controls(self):
        data = patch([(0, 0, 2), (0, 0, 0), (2, 0, 0)], bytes(2), b"", 2)
        self.assertEqual(apply_bsdiff(b"abcd", data), b"cd")

    def test_negative_source_position_and_addition_wrap(self):
        data = patch([(0, 0, -1), (4, 0, 0)], bytes((1, 255, 2, 3)), b"", 4)
        self.assertEqual(
            apply_bsdiff(bytes((2, 255)), data), bytes((1, 1, 1, 3))
        )

    def test_bad_streams(self):
        valid = patch([(2, 0, 0)], bytes(2), b"", 2)
        invalid = [
            b"bad",
            valid[:-3],
            b"BADMAGIC" + valid[8:],
            patch([(-1, 0, 0)], b"", b"", 2),
            patch([(3, 0, 0)], bytes(3), b"", 2),
            patch([(2, 0, 0)], b"\0", b"", 2),
            patch([(0, 0, 0)], b"", b"", 2),
            patch([(2, 0, 0)], bytes(3), b"", 2),
            b"BSDF2\x03\x01\x01" + valid[8:],
        ]
        for data in invalid:
            with (
                self.subTest(data=data[:32]),
                self.assertRaises(DeltaPatchError),
            ):
                apply_bsdiff(b"ab", data)

    def test_destination_size_checked_before_decompression(self):
        with self.assertRaisesRegex(DeltaPatchError, "destination"):
            apply_bsdiff(b"ab", patch([(2, 0, 0)], bytes(2), b"", 2), 4)
