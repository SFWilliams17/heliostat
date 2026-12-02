#!/usr/bin/env python3
"""The host's packets through the page's own code, and the page's datagrams through the host's.

Runs test_datagram_js.mjs under node. That file loads datagram.js unchanged, feeds it the packets packetize() makes
here (some left out, as loss would), and writes down every datagram the page sends back. Those are then given to
DatagramSession.on_datagram. So the two sides are checked against each other, not each against its own tests.
Needs node on the PATH (skipped without it). Run: python3 test_datagram_crosscheck.py
"""
import json
import os
import pathlib
import random
import shutil
import subprocess
import tempfile
import types
import unittest

try:
    import datagram_transport as dt
except ImportError as error:
    raise unittest.SkipTest(f"needs aioquic: {error}")

try:
    import audio_stream
except (ImportError, ValueError):  # no PyGObject or GStreamer here: the audio datagram is left out
    audio_stream = None

HERE = pathlib.Path(__file__).parent
NODE = shutil.which("node") or shutil.which("nodejs")


class Protocol:
    """Collects what a DatagramSession sends. Like the real one (_Protocol.transmit), transmit takes what the
    sessions have waiting."""

    def __init__(self):
        self.h3 = self
        self._quic = types.SimpleNamespace()   # no _datagrams_pending: a session hands over everything
        self.sessions = {}
        self.sent = []

    def send_datagram(self, _stream_id, data):
        self.sent.append(data)

    def transmit(self):
        for session in self.sessions.values():
            session.fill()


class Owner:
    def __init__(self):
        self.acks, self.lost, self.done, self.input = [], [], [], []

    def on_datagram_ack(self, frame_id):
        self.acks.append(frame_id)

    def on_datagram_lost(self, frame_id):
        self.lost.append(frame_id)

    def on_datagram_done(self, frame_id):
        self.done.append(frame_id)

    def handle(self, message):
        self.input.append(message)

    def detach_datagrams(self, _session):
        pass


def vectors():
    """Frames of every shape with the packets to leave out, as test_datagram_js.mjs reads them."""
    rng = random.Random(11)
    frames = []

    def add(size, drop=(), whole=True, key=False):
        frame_id = 4_000_000_000 + len(frames)   # past 2**31: the id is unsigned on both sides
        frame = rng.randbytes(size)
        timestamp = 1_700_000_000_000_000.0 + len(frames) * 8333.25
        packets = dt.packetize(frame_id, frame, key, timestamp)
        frames.append({"id": frame_id, "key": key, "timestamp": timestamp, "frame": frame.hex(),
                       "packets": [p.hex() for p in packets], "drop": list(drop), "whole": whole})

    add(4000, key=True)
    for size in (0, 1, dt.PAYLOAD - 1, dt.PAYLOAD, dt.PAYLOAD + 1, 5 * dt.PAYLOAD, 5 * dt.PAYLOAD + 1, 23456, 65000):
        add(size)
    add(1, drop=[0])                        # the only data packet lost
    add(1, drop=[0, 1])                     # and the first parity packet: rebuilt from the second
    # 2 to 1000 bytes go as two halves with two parity packets of a half each
    add(40, drop=[0, 1])                    # both halves lost, rebuilt from the parity
    add(701, drop=[1, 2])                   # the shorter half and a parity packet
    add(701, drop=[0, 1, 3], whole=False)   # three of four: one too many
    add(dt.PAYLOAD * 3 + 17, drop=[3])      # the last, short packet lost
    add(dt.PAYLOAD * 3 + 17, drop=[0, 3])   # the first packet and the shorter last one, from the two parity packets
    add(dt.PAYLOAD * 10, drop=[9])          # the last packet lost when it is a full one
    # 24 data packets, one block, 6 parity rows (packets 24 to 29)
    add(23456, drop=[10, 11, 12, 13, 14, 15])           # a burst of six
    add(23456, drop=[0, 5, 23, 24, 27, 29])             # data and parity, six in all
    add(23456, drop=list(range(24, 30)))                # every parity packet lost
    add(23456, drop=[1, 2, 3, 4, 5, 6, 7], whole=False)  # seven: one too many
    # 30 data packets in 2 blocks of 15, 4 parity rows: block 0 is data 0, 2, ..., 28 and parity 30, 32, 34, 36
    add(30000, drop=[0, 2, 4, 6, 1, 3, 5, 7])           # four in each block
    add(30000, drop=[0, 2, 4, 6, 8], whole=False)       # five in block 0
    add(30000, drop=[0, 30, 32, 34, 36], whole=False)   # one data packet of block 0 and all its parity
    add(30000, drop=[0, 31, 33, 35, 37])                # one of block 0, all of block 1's parity
    # 230 data packets in 10 blocks of 23, 7 parity rows (a key frame the size of a real one)
    add(230000, key=True, drop=list(range(100, 170)))   # a burst of 70: seven from each block
    add(230000, key=True, drop=list(range(100, 171)), whole=False)
    add(7777, key=True)
    return frames


@unittest.skipUnless(NODE, "needs node")
class CrossCheckTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.frames = vectors()
        cls.audio = []
        if audio_stream:
            for seq, earlier in ((1, None), (2, None), (3, (10000.0, b"first")), (70000, (5.5, bytes(range(200))))):
                packet = audio_stream.pack(seq, seq * 10000.0, b"opus" * seq if seq < 9 else bytes(120), earlier)
                cls.audio.append({"packet": packet.hex(),
                                  "packets": [[s, t, p.hex()] for s, t, p in audio_stream.unpack(packet)]})
        with tempfile.TemporaryDirectory() as folder:
            vectors_file, results_file = pathlib.Path(folder, "vectors.json"), pathlib.Path(folder, "results.json")
            vectors_file.write_text(json.dumps({
                "frames": cls.frames, "audio": cls.audio,
                "inputAck": dt.INPUT_ACK.pack(dt.KIND_INPUT_ACK, 2, 1, 1).hex()}))
            cls.node = subprocess.run(
                [NODE, "--test", str(HERE / "test_datagram_js.mjs")], capture_output=True, text=True, timeout=120,
                env={**os.environ, "HELIOSTAT_VECTORS": str(vectors_file), "HELIOSTAT_RESULTS": str(results_file)})
            cls.sent = ([bytes.fromhex(d) for d in json.loads(results_file.read_text())["sent"]]
                        if results_file.exists() else None)

    def test_page_rebuilds_the_hosts_packets(self):
        """Every node test passes, among them the one that reads this file's packets."""
        self.assertEqual(self.node.returncode, 0, self.node.stdout + self.node.stderr)
        self.assertIsNotNone(self.sent, "the node test that reads the host's packets did not run")

    def test_python_reassembly_agrees(self):
        for f in self.frames:
            kept = [bytes.fromhex(p) for i, p in enumerate(f["packets"]) if i not in f["drop"]]
            self.assertEqual(dt.reassemble(kept), bytes.fromhex(f["frame"]) if f["whole"] else None, f["id"])

    def test_host_reads_what_the_page_sent(self):
        self.assertIsNotNone(self.sent, self.node.stdout + self.node.stderr)
        owner, protocol = Owner(), Protocol()
        session = dt.DatagramSession(protocol, 0, owner)
        protocol.sessions[0] = session
        for datagram in self.sent:
            session.on_datagram(datagram)
        whole = [f["id"] for f in self.frames if f["whole"]]
        self.assertEqual(owner.acks, whole)
        self.assertEqual(owner.lost, [f["id"] for f in self.frames if not f["whole"]])
        self.assertTrue(owner.done)
        self.assertEqual(owner.done, sorted(owner.done))
        self.assertEqual(owner.done[-1], self.frames[-1]["id"])
        # Input: four events sent and resent by the page, each applied once, in order.
        self.assertEqual([m["type"] for m in owner.input], ["key", "pointer", "move", "button"])
        key, pointer, move, button = owner.input
        self.assertEqual((key["code"], key["down"], pointer["x"], pointer["y"], move["dx"], move["dy"],
                          button["button"], button["down"]), (30, True, 640, 360, 3, -2, 272, True))
        self.assertGreater(session.input_datagrams, 4)
        # The answer the page was given in the node test is the one the host really sends.
        self.assertEqual(protocol.sent[-1].hex(), dt.INPUT_ACK.pack(dt.KIND_INPUT_ACK, 2, 1, 1).hex())


if __name__ == "__main__":
    unittest.main(verbosity=2)
