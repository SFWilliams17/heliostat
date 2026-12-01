#!/usr/bin/env python3
"""Tests for the datagram packetizer and its Reed-Solomon error correction. Run: python3 test_datagram_fec.py
Needs aioquic only because datagram_transport.py imports it; the tests do not open a network connection."""
import itertools
import random
import unittest

from datagram_transport import (BLOCK_DATA, COEF, HEADER, KIND_DATA, KIND_PARITY, MAX_BLOCK_DATA, MAX_DATAGRAM,
                                MAX_PARITY_ROWS, PAYLOAD, _invert, frame_packets, gf_mul, packetize, parity_rows,
                                reassemble, split)


def frame(size, seed=1):
    return random.Random(seed).randbytes(size)


def shape(packets):
    """(data packets, blocks, parity rows) from a frame's first packet."""
    h = HEADER.unpack_from(packets[0])
    return h[4], h[5], h[8]


def block_of(packet):
    """The block a packet belongs to: data i and parity row * blocks + block both give index % blocks."""
    h = HEADER.unpack_from(packet)
    return h[3] % h[5]


def gf_mul_slow(a, b):
    """GF(256) product by shifts, independent of the tables under test."""
    out = 0
    while b:
        if b & 1:
            out ^= a
        a <<= 1
        if a & 0x100:
            a ^= 0x11D
        b >>= 1
    return out


class FecTest(unittest.TestCase):
    def test_sizes_fit(self):
        for size in (25000, 300000):
            for key in (False, True):
                for p in packetize(1, frame(size), key, 0.0):
                    self.assertLessEqual(len(p), MAX_DATAGRAM)   # what aioquic can send (datagram_transport.py)

    def test_no_loss(self):
        f = frame(12345)
        self.assertEqual(reassemble(packetize(7, f, False, 0.0)), f)

    def test_small_frame(self):
        f = frame(40)
        packets = packetize(1, f, False, 0.0)
        self.assertEqual([len(p) - HEADER.size for p in packets], [20] * 4)  # two halves, two parity of a half each
        self.assertEqual(reassemble(packets[2:]), f)  # both data packets lost, rebuilt from the parity
        self.assertEqual(reassemble(packets[1:3]), f)

    def test_split(self):
        # (frame bytes, data packets, bytes in each but the last, bytes in the last)
        for length, want in ((0, (1, 0, 0)), (1, (1, 1, 1)), (2, (2, 1, 1)), (3, (2, 2, 1)), (999, (2, 500, 499)),
                             (1000, (2, 500, 500)), (1001, (2, 501, 500)), (2000, (2, 1000, 1000)),
                             (2001, (3, 667, 667)), (5000, (5, 1000, 1000)), (24001, (25, 961, 937))):
            self.assertEqual(split(length), want, length)
        # Every length the u16 packet count allows: at most PAYLOAD a packet, as few packets as that allows (two
        # from 2 bytes up), and a last packet of 1 to size bytes. Checked for every length up to 1 MB, and around
        # each multiple of PAYLOAD beyond.
        lengths = itertools.chain(range(1_000_001), *(range(n * PAYLOAD - 3, n * PAYLOAD + 4)
                                                      for n in range(1000, 0xFFFF + 1)))
        for length in lengths:
            count, size, last = split(length)
            if length > 0xFFFF * PAYLOAD:
                continue
            self.assertEqual(count, max(-(-length // PAYLOAD), min(length, 2), 1), length)
            self.assertTrue(size <= PAYLOAD and (count - 1) * size + last == length, length)
            self.assertTrue((1 if length else 0) <= last <= size, length)

    def test_field(self):
        for a in range(256):
            for b in range(256):
                self.assertEqual(gf_mul(a, b), gf_mul_slow(a, b), (a, b))

    def test_coefficients_first_row_and_column_are_ones(self):
        # Row 0 is then a plain XOR, and column 0 needs no multiply in any row.
        self.assertEqual(COEF[0], [1] * MAX_BLOCK_DATA)
        self.assertEqual([row[0] for row in COEF], [1] * MAX_PARITY_ROWS)

    def test_every_square_piece_of_the_coefficients_is_invertible(self):
        # What makes any k of a block's packets enough. Cauchy matrices have it by construction; checked here for
        # every entry, every 2 x 2 piece of the part in use (up to 7 rows and 24 columns), and random larger pieces.
        def det_nonzero(rows, cols):
            m = [[COEF[r][c] for c in cols] for r in rows]
            inverse = _invert(m)
            product = [[0] * len(m) for _ in m]
            for i in range(len(m)):
                for j in range(len(m)):
                    for x in range(len(m)):
                        product[i][j] ^= gf_mul(m[i][x], inverse[x][j])
            return product == [[int(i == j) for j in range(len(m))] for i in range(len(m))]
        self.assertTrue(all(all(row) for row in COEF))
        for rows in itertools.combinations(range(7), 2):
            for cols in itertools.combinations(range(BLOCK_DATA), 2):
                self.assertTrue(det_nonzero(rows, cols), (rows, cols))
        rng = random.Random(9)
        for _ in range(3000):
            n = rng.randint(3, 7)
            rows, cols = sorted(rng.sample(range(7), n)), sorted(rng.sample(range(BLOCK_DATA), n))
            self.assertTrue(det_nonzero(rows, cols), (rows, cols))

    def test_parity_is_the_reed_solomon_sum_of_its_block(self):
        for size in (0, 1, 999, PAYLOAD, 3 * PAYLOAD + 17, 12345, 30000, 61000):
            f = frame(size, seed=size)
            packets = packetize(1, f, False, 0.0)
            data_count, blocks, rows = shape(packets)
            data = [p[HEADER.size:] for p in packets if p[0] == KIND_DATA]
            parity = [p[HEADER.size:] for p in packets if p[0] == KIND_PARITY]
            self.assertEqual(len(parity), blocks * rows)
            for r in range(rows):
                for b in range(blocks):
                    want = bytearray(max(len(chunk) for chunk in data[b::blocks]))   # the longest in the block
                    for j, chunk in enumerate(data[b::blocks]):
                        for x, byte in enumerate(chunk):
                            want[x] ^= gf_mul_slow(COEF[r][j], byte)
                    self.assertEqual(parity[r * blocks + b], bytes(want), f"{size} bytes, row {r}, block {b}")

    def test_parity_rows(self):
        # A fifth of the block plus one, and one more for a key frame.
        self.assertEqual([parity_rows(k, False) for k in (1, 5, 6, 17, 20, 24)], [2, 2, 3, 5, 5, 6])
        self.assertEqual([parity_rows(k, True) for k in (1, 5, 6, 17, 20, 24)], [3, 3, 4, 6, 6, 7])

    def test_sizes_at_the_edges(self):
        # (frame bytes, data packets, blocks, parity rows)
        for size, data_count, blocks, rows in (
                (0, 1, 1, 2), (1, 1, 1, 2), (2, 2, 1, 2), (PAYLOAD, 2, 1, 2), (PAYLOAD + 1, 2, 1, 2),
                (2 * PAYLOAD + 1, 3, 1, 2), (5 * PAYLOAD, 5, 1, 2),
                (5 * PAYLOAD + 1, 6, 1, 3), (24 * PAYLOAD, 24, 1, 6), (24 * PAYLOAD + 1, 25, 2, 4),
                (48 * PAYLOAD + 1, 49, 3, 5), (100 * PAYLOAD, 100, 5, 5), (230 * PAYLOAD, 230, 10, 6)):
            f = frame(size)
            packets = packetize(1, f, False, 0.0)
            self.assertEqual([p[0] for p in packets], [KIND_DATA] * data_count + [KIND_PARITY] * (blocks * rows),
                             size)
            self.assertEqual(shape(packets), (data_count, blocks, rows), size)
            self.assertEqual(HEADER.unpack_from(packets[0])[6], size)
            self.assertEqual(reassemble(packets), f)

    def test_packet_layout(self):
        f = frame(PAYLOAD * 2 + 300)    # cut evenly: 767, 767 and 766 bytes; parity as long as the longest
        packets = packetize(0xFFFFFFFF, f, True, 1234567.5)
        self.assertEqual([len(p) - HEADER.size for p in packets], [767, 767, 766] + [767] * 3)
        for i, p in enumerate(packets[:3]):
            self.assertEqual(HEADER.unpack_from(p), (KIND_DATA, 1, 0xFFFFFFFF, i, 3, 1, len(f), 1234567.5, 3))
            self.assertEqual(p[HEADER.size:], f[i * 767:(i + 1) * 767])
        for r, p in enumerate(packets[3:]):
            self.assertEqual(HEADER.unpack_from(p), (KIND_PARITY, 1, 0xFFFFFFFF, r, 3, 1, len(f), 1234567.5, 3))
        self.assertEqual(HEADER.size, 25)
        self.assertEqual(HEADER.unpack_from(packetize(1, f, False, 0.0)[0])[1], 0)

    def test_a_block_of_only_the_last_packet_has_parity_as_short_as_it(self):
        f = frame(PAYLOAD * 2 + 300)
        packets = packetize(1, f, False, 0.0, block_data=1, rows=2)    # three blocks of one packet each
        self.assertEqual(shape(packets), (3, 3, 2))
        self.assertEqual([len(p) - HEADER.size for p in packets[3:]], [767, 767, 766] * 2)
        self.assertEqual(reassemble(packets[3:]), f)                     # every data packet lost

    def test_interleaving(self):
        # Data packet i is in block i % blocks, parity packet p in block p % blocks: packets in a row are in
        # different blocks, in the data and in the parity.
        packets = packetize(1, frame(100 * PAYLOAD), False, 0.0)
        data_count, blocks, rows = shape(packets)
        self.assertEqual(blocks, 5)
        self.assertEqual([block_of(p) for p in packets], [i % 5 for i in range(100)] + [p % 5 for p in range(25)])

    def test_key_frames_get_one_more_parity_row(self):
        for size in (500, 17000, 230000):
            normal, key = packetize(1, frame(size), False, 0.0), packetize(1, frame(size), True, 0.0)
            self.assertEqual(shape(key)[2], shape(normal)[2] + 1)

    def test_any_losses_up_to_the_parity_rows_of_a_block_are_rebuilt(self):
        # Every combination for one-block frames small enough to try them all.
        for size in (0, 1, PAYLOAD + 1, 3 * PAYLOAD + 17, 5 * PAYLOAD, 7 * PAYLOAD):
            f = frame(size, seed=size)
            packets = packetize(1, f, False, 0.0)
            rows = shape(packets)[2]
            for lost in itertools.combinations(range(len(packets)), rows):
                kept = [p for i, p in enumerate(packets) if i not in lost]
                self.assertEqual(reassemble(kept), f, f"{size} bytes, packets {lost} lost")

    def test_random_losses_up_to_the_parity_rows_in_every_block(self):
        rng = random.Random(4)
        for size in (17000, 23456, 33000, 49000, 100000, 230000):
            f = frame(size, seed=size)
            for key in (False, True):
                packets = packetize(1, f, key, 0.0)
                data_count, blocks, rows = shape(packets)
                for _ in range(4):
                    lost = set()
                    for b in range(blocks):
                        lost |= set(rng.sample([i for i, p in enumerate(packets) if block_of(p) == b], rows))
                    kept = [p for i, p in enumerate(packets) if i not in lost]
                    self.assertEqual(reassemble(kept), f, (size, key, sorted(lost)))
                    # One more in any block is one too many.
                    b = rng.randrange(blocks)
                    extra = next(i for i, p in enumerate(packets) if i not in lost and block_of(p) == b)
                    self.assertIsNone(reassemble([p for i, p in enumerate(packets) if i not in lost and i != extra]))

    def test_every_burst_up_to_the_spread_is_rebuilt(self):
        # A burst of up to max(rows, blocks * (rows - 1)) packets in a row leaves no block more than rows short,
        # wherever it falls: in the data, in the parity, or across the two.
        for size in (17000, 33000, 60000, 100000, 230000):
            f = frame(size, seed=size)
            packets = packetize(1, f, False, 0.0)
            data_count, blocks, rows = shape(packets)
            burst = max(rows, blocks * (rows - 1))
            for start in range(len(packets) - burst + 1):
                kept = packets[:start] + packets[start + burst:]
                self.assertEqual(reassemble(kept), f, f"{size} bytes, {burst} lost from {start}")

    def test_last_packet_rebuilt_to_right_length(self):
        for size in (PAYLOAD * 3 + 17, PAYLOAD * 30 + 1):
            f = frame(size)
            packets = packetize(1, f, False, 0.0)
            data_count = shape(packets)[0]
            kept = [p for p in packets if not (p[0] == KIND_DATA and HEADER.unpack_from(p)[3] == data_count - 1)]
            self.assertEqual(reassemble(kept), f)

    def test_random_loss_recovery_rate(self):
        # At 3% random loss: the XOR code this replaced lost 3.7% of 17 kB frames; this should lose next to none.
        rng = random.Random(3)
        ok = total = 0
        for n in range(300):
            f = frame(rng.randint(800, 40000), seed=n)
            kept = [p for p in packetize(n, f, False, 0.0) if rng.random() > 0.03]
            total += 1
            ok += reassemble(kept) == f if kept else 0
        self.assertGreaterEqual(ok / total, 0.995)

    def test_duplicates_and_any_order(self):
        f = frame(53456)
        packets = packetize(1, f, False, 0.0) * 2
        random.Random(5).shuffle(packets)
        self.assertEqual(reassemble(packets), f)

    def test_nothing_arrived(self):
        self.assertIsNone(reassemble([]))

    def test_data_first_then_parity(self):
        f = frame(30000)
        data, parity = frame_packets(1, f, False, 0.0)
        self.assertEqual(data + parity, packetize(1, f, False, 0.0))
        self.assertEqual({p[0] for p in data}, {KIND_DATA})
        self.assertEqual({p[0] for p in parity}, {KIND_PARITY})

    def test_a_layout_that_does_not_fit_is_refused(self):
        for block_data, rows in ((MAX_BLOCK_DATA + 1, 2), (24, 0), (24, MAX_PARITY_ROWS + 1)):
            with self.assertRaises(ValueError):
                packetize(1, frame(65 * PAYLOAD), False, 0.0, block_data, rows)

    def test_largest_frame(self):
        f = bytes(0xFFFF * PAYLOAD)  # the packet count is a u16
        packets = packetize(1, f, True, 0.0)
        data_count, blocks, rows = shape(packets)
        self.assertEqual((data_count, blocks, rows), (0xFFFF, 2731, 7))
        self.assertEqual(HEADER.unpack_from(packets[-1])[3], blocks * rows - 1)
        self.assertEqual(reassemble(packets), f)


if __name__ == "__main__":
    unittest.main(verbosity=2)
