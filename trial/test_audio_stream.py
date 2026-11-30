#!/usr/bin/env python3
"""Tests for audio_stream.py's datagram layout. Needs PyGObject (python3-gi), as the sender does."""
import unittest

from audio_stream import AUDIO, REDUNDANCY_BACK, pack, unpack


class AudioPacketTest(unittest.TestCase):
    def test_round_trip_with_earlier_packet(self):
        data = pack(7, 70000.0, b"seven", (50000.0, b"five!"))
        self.assertEqual(unpack(data), [(7, 70000.0, b"seven"), (7 - REDUNDANCY_BACK, 50000.0, b"five!")])

    def test_first_packets_carry_nothing_earlier(self):
        data = pack(1, 10000.0, b"one")
        self.assertEqual(len(data), AUDIO.size + 3)
        self.assertEqual(unpack(data), [(1, 10000.0, b"one")])

    def test_fits_a_datagram(self):
        # 96 kbit/s in 10 ms is 120 bytes a packet; two of them and the header stay far under Chrome's limit.
        self.assertLess(len(pack(9, 0.0, b"x" * 400, (0.0, b"y" * 400))), 1200)


if __name__ == "__main__":
    unittest.main()
