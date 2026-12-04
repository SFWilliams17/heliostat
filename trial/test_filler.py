#!/usr/bin/env python3
"""Unit tests for filler.py. Run: python3 test_filler.py"""
import unittest

from filler import strip_filler

SC3, SC4 = b"\x00\x00\x01", b"\x00\x00\x00\x01"
# HEVC: VPS 32, SPS 33, PPS 34, IDR slice 19, trailing slice 1, filler 38 (header bytes: type << 1, then 0x01).
VPS, SPS, PPS = SC4 + b"\x40\x01\x0c\x01", SC4 + b"\x42\x01\x01\x60", SC4 + b"\x44\x01\xc1\x72"
SLICE = SC4 + b"\x02\x01\xd0\x00\x00\x03\x00\x12\x34\x80"   # has an emulation prevention 03
FILL = SC4 + b"\x4c\x01" + b"\xff" * 300 + b"\x80"
H264_SLICE = SC4 + b"\x41\x9a\x00\x00\x03\x01\x55"
H264_FILL = SC3 + b"\x0c" + b"\xff" * 50 + b"\x80"


class FillerTest(unittest.TestCase):
    def test_a_frame_without_filler_is_left_alone(self):
        frame = VPS + SPS + PPS + SLICE
        self.assertIs(strip_filler(frame, "hevc"), frame)

    def test_hevc_filler_after_the_slice_goes(self):
        self.assertEqual(strip_filler(SLICE + FILL, "hevc"), SLICE)
        self.assertEqual(strip_filler(VPS + SPS + PPS + SLICE + FILL, "hevc"), VPS + SPS + PPS + SLICE)

    def test_filler_between_units_goes_and_the_rest_stays_in_order(self):
        self.assertEqual(strip_filler(SLICE + FILL + SLICE, "hevc"), SLICE + SLICE)

    def test_only_filler(self):
        self.assertEqual(strip_filler(FILL + FILL, "hevc"), b"")

    def test_h264(self):
        self.assertEqual(strip_filler(H264_SLICE + H264_FILL, "h264"), H264_SLICE)
        self.assertEqual(strip_filler(H264_SLICE, "h264"), H264_SLICE)

    def test_h264_444_is_parsed_as_h264(self):
        # The sender names the 4:4:4 stream "h264-444"; that once raised KeyError on every frame.
        self.assertEqual(strip_filler(H264_SLICE + H264_FILL, "h264-444"), H264_SLICE)
        self.assertEqual(strip_filler(H264_SLICE, "h264-444"), H264_SLICE)

    def test_three_byte_start_codes(self):
        frame = SLICE + SC3 + b"\x4c\x01\xff\x80" + SC3 + SLICE[4:]
        self.assertEqual(strip_filler(frame, "hevc"), SLICE + SC3 + SLICE[4:])

    def test_trailing_zero_bytes_stay_with_the_unit_before(self):
        self.assertEqual(strip_filler(SLICE + b"\x00\x00" + FILL, "hevc"), SLICE + b"\x00\x00")


if __name__ == "__main__":
    unittest.main()
