#!/usr/bin/env python3
"""Tests for the datagram packetizer and its XOR error correction. Run: python3 test_datagram_fec.py
Needs aioquic only because datagram_transport.py imports it; the tests do not open a network connection."""
import random
import unittest

from datagram_transport import HEADER, KIND_DATA, KIND_PARITY, PAYLOAD, packetize, reassemble


def frame(size, seed=1):
    return random.Random(seed).randbytes(size)


class FecTest(unittest.TestCase):
    def test_sizes_fit_chrome(self):
        for p in packetize(1, frame(25000), True, 0.0):
            self.assertLessEqual(len(p), 1211)  # Chrome's datagrams.maxDatagramSize seen over a Tailscale link

    def test_no_loss(self):
        f = frame(12345)
        self.assertEqual(reassemble(packetize(7, f, False, 0.0)), f)

    def test_small_frame(self):
        f = frame(40)
        packets = packetize(1, f, False, 0.0)
        self.assertEqual(len(packets), 2)  # one data, one parity
        self.assertEqual(reassemble(packets[1:]), f)  # data lost, rebuilt from parity alone

    def test_one_loss_per_group_is_rebuilt(self):
        f = frame(23456)
        packets = packetize(1, f, False, 0.0)
        data = [p for p in packets if p[0] == KIND_DATA]
        groups = HEADER.unpack_from(data[0])[5]
        lost = set(range(groups))  # data packets 0..groups-1 are each in a different group
        kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] in lost)]
        self.assertEqual(reassemble(kept), f)

    def test_burst_is_spread_over_groups(self):
        f = frame(30000)  # 30 data packets, 6 groups
        packets = packetize(1, f, True, 0.0)
        data_count, groups = HEADER.unpack_from(packets[0])[4:6]
        burst = set(range(10, 10 + groups))  # consecutive losses, one per group thanks to interleaving
        kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] in burst)]
        self.assertEqual(reassemble(kept), f)

    def test_two_losses_in_one_group_fail(self):
        f = frame(30000)
        packets = packetize(1, f, False, 0.0)
        groups = HEADER.unpack_from(packets[0])[5]
        kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] in (0, groups))]
        self.assertIsNone(reassemble(kept))

    def test_last_packet_rebuilt_to_right_length(self):
        f = frame(PAYLOAD * 3 + 17)
        packets = packetize(1, f, False, 0.0)
        data_count = HEADER.unpack_from(packets[0])[4]
        kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] == data_count - 1)]
        self.assertEqual(reassemble(kept), f)

    def test_random_loss_recovery_rate(self):
        rng = random.Random(3)
        ok = total = 0
        for n in range(300):
            f = frame(rng.randint(800, 40000), seed=n)
            kept = [p for p in packetize(n, f, False, 0.0) if rng.random() > 0.03]  # 3% loss
            total += 1
            ok += reassemble(kept) == f if kept else 0
        self.assertGreater(ok / total, 0.9)


if __name__ == "__main__":
    unittest.main(verbosity=2)
