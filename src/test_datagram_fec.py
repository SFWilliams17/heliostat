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

    def test_packet_layout(self):
        f = frame(PAYLOAD * 2 + 300)
        packets = packetize(0xFFFFFFFF, f, True, 1234567.5)
        self.assertEqual([len(p) - HEADER.size for p in packets], [PAYLOAD, PAYLOAD, 300, PAYLOAD])
        for i, p in enumerate(packets[:3]):
            self.assertEqual(HEADER.unpack_from(p), (KIND_DATA, 1, 0xFFFFFFFF, i, 3, 1, len(f), 1234567.5))
            self.assertEqual(p[HEADER.size:], f[i * PAYLOAD:(i + 1) * PAYLOAD])
        self.assertEqual(HEADER.unpack_from(packets[3]), (KIND_PARITY, 1, 0xFFFFFFFF, 0, 3, 1, len(f), 1234567.5))
        self.assertEqual(HEADER.unpack_from(packetize(1, f, False, 0.0)[0])[1], 0)

    def test_sizes_at_the_edges(self):
        # (frame bytes, data packets, parity packets)
        for size, data_count, groups in ((0, 1, 1), (1, 1, 1), (PAYLOAD - 1, 1, 1), (PAYLOAD, 1, 1),
                                         (PAYLOAD + 1, 2, 1), (5 * PAYLOAD, 5, 1), (5 * PAYLOAD + 1, 6, 2),
                                         (10 * PAYLOAD, 10, 2), (10 * PAYLOAD + 1, 11, 3)):
            f = frame(size)
            packets = packetize(1, f, False, 0.0)
            self.assertEqual([p[0] for p in packets], [KIND_DATA] * data_count + [KIND_PARITY] * groups, size)
            self.assertEqual(HEADER.unpack_from(packets[0])[4:7], (data_count, groups, size))
            self.assertEqual(reassemble(packets), f)

    def test_parity_is_the_xor_of_its_group(self):
        for size in (0, 1, 999, PAYLOAD, 3 * PAYLOAD + 17, 12345, 30000):
            f = frame(size, seed=size)
            packets = packetize(1, f, False, 0.0)
            data = [p[HEADER.size:] for p in packets if p[0] == KIND_DATA]
            parity = [p[HEADER.size:] for p in packets if p[0] == KIND_PARITY]
            for g, got in enumerate(parity):
                want = bytearray(PAYLOAD)
                for chunk in data[g::len(parity)]:
                    for j, b in enumerate(chunk):
                        want[j] ^= b
                self.assertEqual(got, bytes(want), f"{size} bytes, group {g}")

    def test_no_group_is_larger_than_asked(self):
        for data_count in range(1, 200):
            for group_size in (1, 2, 5, 7):
                groups = HEADER.unpack_from(packetize(1, bytes(data_count * PAYLOAD), False, 0.0, group_size)[0])[5]
                self.assertLessEqual(len(range(0, data_count, groups)), group_size, (data_count, group_size))

    def test_any_single_loss_is_rebuilt(self):
        for size in (0, 1, PAYLOAD, PAYLOAD + 1, 3 * PAYLOAD + 17, 5 * PAYLOAD, 10 * PAYLOAD, 12345):
            f = frame(size, seed=size)
            packets = packetize(1, f, False, 0.0)
            for lost in range(len(packets)):
                self.assertEqual(reassemble(packets[:lost] + packets[lost + 1:]), f, f"{size} bytes, packet {lost}")

    def test_duplicates_and_any_order(self):
        f = frame(23456)
        packets = packetize(1, f, False, 0.0) * 2
        random.Random(5).shuffle(packets)
        self.assertEqual(reassemble(packets), f)

    def test_nothing_arrived(self):
        self.assertIsNone(reassemble([]))

    def test_largest_frame(self):
        f = bytes(0xFFFF * PAYLOAD)  # the packet count is a u16
        packets = packetize(1, f, True, 0.0)
        self.assertEqual(HEADER.unpack_from(packets[-1])[3:7], (0xFFFF // 5 - 1, 0xFFFF, 0xFFFF // 5, len(f)))
        self.assertEqual(reassemble(packets), f)


if __name__ == "__main__":
    unittest.main(verbosity=2)
