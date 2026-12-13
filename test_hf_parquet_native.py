"""Offline parity of the optional Rust kernels for public Parquet feeds."""
import base64
import math
import random
import struct
import unittest
from unittest.mock import patch

import hf_parquet as pq


def varint(n):
    out = bytearray()
    while n > 0x7f:
        out.append((n & 0x7f) | 0x80)
        n >>= 7
    out.append(n)
    return bytes(out)


class ParquetNativeTests(unittest.TestCase):
    def parity(self, call, *args):
        with patch.object(pq, "_native", None):
            expected = call(*args)
        self.assertEqual(call(*args), expected)
        return expected

    def test_whole_parquet_reader(self):
        # Valid synthetic flat two-column Parquet: names with UTF-8 and f64 scores.
        raw = base64.b64decode("UEFSMRUAFTIVMiwVBBUAFQAVAAAACQAAAOagt+acrOeUsggAAABTYW1wbGUgQhUAFSAVICwVBBUAFQAVAAAAAAAAAAAA8j8AAAAAAAAAgBUCGTxIBnNjaGVtYRUEABUMJQAYCm1vZGVsX25hbWUAFQolABgFc2NvcmUAFgQZHBksJgAcFQwZFQAZGAptb2RlbF9uYW1lFQAWBBZUFlQmCAAAJgAcFQoZFQAZGAVzY29yZRUAFgQWQhZCJlwAABaWARYEAAB2AAAAUEFSMQ==")
        rows = self.parity(pq.read_parquet, raw)
        self.assertEqual(rows, [
            {"model_name": "样本甲", "score": 1.125},
            {"model_name": "Sample B", "score": -0.0},
        ])
        self.assertEqual(math.copysign(1, pq.read_parquet(raw)[1]["score"]), -1)

    def test_snappy_literals_overlap_invalid_and_legacy_len(self):
        for size in (1, 11, 60, 61, 140, 512, 8192):
            value = b"a" * size
            n = size - 1
            length = b"" if size <= 60 else n.to_bytes((n.bit_length() + 7) // 8, "little")
            hdr = (n if not length else 59 + len(length)) << 2
            raw = varint(size) + bytes([hdr]) + length + value
            self.assertEqual(self.parity(pq.unsnappy, raw), value)
        for kind, tag, width in [(1, 1, 1), (2, (3 << 2) | 2, 2), (3, (3 << 2) | 3, 4)]:
            raw = b"\x05\x00a" + bytes([tag]) + b"\x01" + b"\x00" * (width - 1)
            self.assertEqual(self.parity(pq.unsnappy, raw), b"aaaaa", kind)
        # Bad header length still produces the legacy result, not a truncated new result.
        self.assertEqual(self.parity(pq.unsnappy, b"\x40\x00a"), b"a")
        for mode in (None, pq._native):
            with patch.object(pq, "_native", mode):
                with self.assertRaises(ValueError):
                    pq.unsnappy(b"\x04\x01\x00")

    def test_hybrid_rle_and_packed_random_order(self):
        rng = random.Random(792)
        for width in range(1, 33):
            for count in (1, 7, 8, 12, 20):
                vals = [rng.randrange(1 << width) for _ in range(16)]
                packed = sum(v << (i * width) for i, v in enumerate(vals))
                run = rng.randrange(1 << width)
                raw = b"\x05" + packed.to_bytes(2 * width, "little")
                raw += b"\x10" + run.to_bytes((width + 7) // 8, "little")
                self.assertEqual(self.parity(pq._decode_rle_hybrid, raw, width, count),
                                 (vals + [run] * 8)[:count])
        self.assertEqual(self.parity(pq._decode_rle_hybrid, b"", 0, 3), [0, 0, 0])
        self.parity(pq._decode_rle_hybrid, b"\x03\xff", 7, 8)
        self.parity(pq._decode_rle_hybrid, b"\x10\xff", 2, 4)

    def test_plain_physical_types_and_invalid_utf8_fallback(self):
        for fmt, kind, vals in (
            ("i", 1, [-2**31, 0, 2**31 - 1]),
            ("q", 2, [-2**63, 0, 2**63 - 1]),
            ("f", 4, [-0.0, 1.25, float("inf")]),
            ("d", 5, [-0.0, 1.25, float("-inf")]),
        ):
            raw = struct.pack("<3" + fmt, *vals)
            self.assertEqual(self.parity(pq._decode_plain, raw + b"padding", kind, 3), vals)
            actual = pq._decode_plain(raw, kind, 3)
            if kind in (4, 5):
                self.assertEqual(math.copysign(1, actual[0]), -1)
        self.assertEqual(self.parity(pq._decode_plain, b"\x5a\xff", 0, 9), [
            False, True, False, True, True, False, True, False, True
        ])
        for blob in (b"abc", "好".encode(), b"\xff\x00"):
            self.parity(pq._decode_plain, struct.pack("<I", len(blob)) + blob, 6, 1)
        self.assertEqual(self.parity(pq._decode_plain, b"\x09\x00\x00\x00two", 6, 1), ["two"])

    def test_compact_nested_metadata_offset_and_missing_extension(self):
        # Parent field 1 is a list of two substructures; field 2 is a signed int.
        b = bytes([0x19, 0x2C, 0x18, 1, ord("a"), 0, 0x18, 1, ord("b"), 0, 0x15, 5, 0])
        raw = b"prefix" + b + b"suffix"
        obj, end = self.parity(pq._decode_struct, raw, 6)
        self.assertEqual(obj, {1: [{1: b"a"}, {1: b"b"}], 2: -3})
        self.assertEqual(end, 6 + len(b))
        self.parity(pq._decode_struct, b"\x15\x02", 0)  # legacy no terminator
        with patch.object(pq, "_native", object()):
            self.assertEqual(pq._decode_struct(raw, 6), (obj, end))


if __name__ == "__main__":
    unittest.main()
