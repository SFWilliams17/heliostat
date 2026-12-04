#!/usr/bin/env python3
"""Tests for the datagram packetizer and its XOR error correction. Run: python3 test_datagram_fec.py
Needs aioquic only because datagram_transport.py imports it; the tests do not open a network connection."""
import random
import struct
import unittest

from datagram_transport import (GROUP_SIZE, HEADER, KEY_GROUP_SIZE, KIND_DATA, KIND_LOST, KIND_PARITY, PAYLOAD,
                                DatagramSession, packetize, parity_group, reassemble)


def frame(size, seed=1):
    return random.Random(seed).randbytes(size)


def counts(packets):
    """(data packets, parity packets) of one frame."""
    data = sum(1 for p in packets if p[0] == KIND_DATA)
    return data, len(packets) - data


def chance_rebuilt(packets, loss):
    """The chance that a frame sent as these packets is rebuilt when each packet is lost independently with
    probability loss: every group (its data packets and its parity) may lose at most one packet."""
    data_count, groups = HEADER.unpack_from(packets[0])[4:6]
    chance = 1.0
    for g in range(groups):
        n = len(range(g, data_count, groups)) + 1
        chance *= (1 - loss) ** n + n * loss * (1 - loss) ** (n - 1)
    return chance


class FecTest(unittest.TestCase):
    def test_sizes_fit_chrome(self):
        for p in packetize(1, frame(25000), True, 0.0):
            self.assertLessEqual(len(p), 1211)  # Chrome's datagrams.maxDatagramSize over the tailnet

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

    def test_key_frames_get_more_parity(self):
        f = frame(90000)   # 90 data packets: a key frame at about 1 Mbit/s
        self.assertEqual(counts(packetize(1, f, True, 0.0)), (90, -(-90 // KEY_GROUP_SIZE)))
        self.assertEqual(counts(packetize(2, f, False, 0.0)), (90, -(-90 // GROUP_SIZE)))
        self.assertEqual(counts(packetize(3, f, True, 0.0, group_size=GROUP_SIZE)), (90, 18))
        self.assertLess(KEY_GROUP_SIZE, GROUP_SIZE)

    def test_key_frame_loss_at_3_percent(self):
        # docs/baseline.md: at 3% loss one parity per five lost about one 90-packet key frame in five; one per two
        # loses about one in nine.
        f = frame(90000)
        old = 1 - chance_rebuilt(packetize(1, f, True, 0.0, group_size=GROUP_SIZE), 0.03)
        new = 1 - chance_rebuilt(packetize(1, f, True, 0.0), 0.03)
        self.assertAlmostEqual(old, 0.20, delta=0.01)
        self.assertLess(new, 0.12)
        self.assertLess(new, 0.6 * old)

    def test_key_frame_survives_a_long_burst(self):
        # With one group per two data packets, any run of consecutive data losses up to the group count (45 here)
        # hits each group at most once.
        f = frame(90000)
        packets = packetize(1, f, True, 0.0)
        groups = HEADER.unpack_from(packets[0])[5]
        burst = set(range(20, 20 + groups))
        kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] in burst)]
        self.assertEqual(reassemble(kept), f)

    def test_key_frame_random_loss_rebuilt(self):
        rng = random.Random(5)
        ok = 0
        trials = 150
        for n in range(trials):
            f = frame(60000 + n * 7, seed=n)
            kept = [p for p in packetize(n, f, True, 0.0) if rng.random() > 0.03]
            ok += reassemble(kept) == f
        # Expected about 0.92 for 60 data packets in 30 groups (one per five: about 0.86).
        self.assertGreater(ok / trials, 0.86)

    def test_random_loss_recovery_rate(self):
        rng = random.Random(3)
        ok = total = 0
        for n in range(300):
            f = frame(rng.randint(800, 40000), seed=n)
            kept = [p for p in packetize(n, f, False, 0.0) if rng.random() > 0.03]  # 3% loss
            total += 1
            ok += reassemble(kept) == f if kept else 0
        self.assertGreater(ok / total, 0.9)


class FakeH3:
    def __init__(self):
        self.sent = []

    def send_datagram(self, stream_id, data):
        self.sent.append(data)


class FakeProtocol:
    def __init__(self):
        self.h3 = FakeH3()
        self.packets = []           # datagrams in each QUIC packet, as aioquic would fill them: all pending at once
        self.done = 0

    def transmit(self):
        if len(self.h3.sent) > self.done:
            self.packets.append(self.h3.sent[self.done:])
            self.done = len(self.h3.sent)

    def close(self):
        pass


class FakeOwner:
    def __init__(self):
        self.lost = []

    def handle(self, message):
        pass

    def heard(self):
        pass

    def on_datagram_lost(self, frame_id):
        self.lost.append(frame_id)

    def detach_datagrams(self, session):
        pass


class SessionTest(unittest.TestCase):
    def test_counts_packets_and_losses_by_kind(self):
        owner = FakeOwner()
        session = DatagramSession(FakeProtocol(), 0, owner)
        session.send_frame(1, frame(10000), True, 0.0)     # 10 data, 5 parity
        session.send_frame(2, frame(2500), False, 0.0)     # 3 data, 1 parity
        session.send_frame(3, frame(2500), False, 0.0)
        self.assertEqual((session.data_packets, session.parity_packets), (16, 7))
        self.assertEqual(len(session.protocol.h3.sent), 23)
        for frame_id in (1, 3, 3, 99):   # the second report of 3 and an unknown frame are not counted
            session.on_datagram(struct.pack("<BI", KIND_LOST, frame_id))
        self.assertEqual((session.lost_key, session.lost_delta), (1, 1))
        self.assertEqual(owner.lost, [1, 3, 3, 99])   # the sender still hears every report

    def test_parity_group(self):
        self.assertEqual(parity_group(True), KEY_GROUP_SIZE)
        self.assertEqual(parity_group(False), GROUP_SIZE)

    def test_a_frame_never_shares_a_quic_packet_with_its_parity(self):
        # A repeat of an unchanged picture is a few dozen bytes; with its parity it fits in one 1200-byte QUIC
        # packet, and aioquic puts every pending datagram in the packet it is building. One loss then took the data
        # and its parity. Each datagram is transmitted on its own.
        session = DatagramSession(FakeProtocol(), 0, FakeOwner())
        session.send_frame(1, frame(60), False, 0.0)
        session.send_frame(2, frame(2080), False, 0.0)    # its last data packet is 80 bytes
        session.send_frame(3, frame(30000), True, 0.0)
        self.assertTrue(all(len(p) == 1 for p in session.protocol.packets))
        self.assertEqual(session.small_last, 2)

    def test_remembers_a_bounded_number_of_frames(self):
        session = DatagramSession(FakeProtocol(), 0, FakeOwner())
        for frame_id in range(1, 10001):
            session.send_frame(frame_id, b"x", False, 0.0)
        self.assertLessEqual(len(session.sent_frames), 4096)


if __name__ == "__main__":
    unittest.main(verbosity=2)
