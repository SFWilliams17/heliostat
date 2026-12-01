#!/usr/bin/env python3
"""Tests for audio_stream.py: the datagram layout, and the capture pipeline's packets, restart and cleanup.
Needs PyGObject (python3-gi), as the sender does. The pipeline tests swap the PulseAudio source for a test tone, so
they need GStreamer's Opus plugin but no sound server."""
import os
import struct
import threading
import time
import unittest

import audio_stream
from audio_stream import AUDIO, REDUNDANCY_BACK, pack, unpack

Gst, GLib = audio_stream.Gst, audio_stream.GLib
Gst.init(None)

TONE_HZ = 440
TONE = ("audiotestsrc is-live=true wave=sine freq=%d volume=0.5 samplesperbuffer=480 "
        "! audio/x-raw,rate=48000,channels=2 "
        "! opusenc frame-size=10 audio-type=restricted-lowdelay bitrate={bitrate} "
        "! appsink name=asink emit-signals=true sync=false max-buffers=10 drop=true" % TONE_HZ)
HAVE_OPUS = Gst.ElementFactory.find("opusenc") is not None and Gst.ElementFactory.find("opusdec") is not None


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

    def test_header_is_what_the_page_reads(self):
        # datagram.js reads the sequence number at byte 1, the timestamp at 5, the length at 13, the earlier
        # packet's timestamp at 15 and the Opus data from 23.
        data = pack(0x01020304, 1234.5, b"abc", (99.25, b"de"))
        self.assertEqual(AUDIO.size, 23)
        self.assertEqual(data[0], audio_stream.KIND_AUDIO)
        self.assertEqual(struct.unpack_from("<I", data, 1)[0], 0x01020304)
        self.assertEqual(struct.unpack_from("<d", data, 5)[0], 1234.5)
        self.assertEqual(struct.unpack_from("<H", data, 13)[0], 3)
        self.assertEqual(struct.unpack_from("<d", data, 15)[0], 99.25)
        self.assertEqual(data[23:], b"abcde")

    def test_sequence_numbers_up_to_the_u32_limit(self):
        self.assertEqual(unpack(pack(0xFFFFFFFF, 1.0, b"last", (0.5, b"prev")))[0][0], 0xFFFFFFFF)
        self.assertEqual(unpack(pack(0, 2.0, b"wrapped")), [(0, 2.0, b"wrapped")])

    def test_cut_short_data_does_not_read_past_the_end(self):
        data = pack(9, 1.0, b"nine-nine", (0.5, b"seven"))
        cut = data[:AUDIO.size + 4]                      # the datagram says 9 bytes, 4 arrived
        self.assertEqual(unpack(cut), [(9, 1.0, b"nine")])
        with self.assertRaises(struct.error):
            unpack(data[:AUDIO.size - 1])

    def test_any_two_losses_in_a_row_are_covered(self):
        packets = {seq: (seq * 10000.0, b"opus%d" % seq) for seq in range(1, 41)}
        datagrams = {seq: pack(seq, ts, payload, packets.get(seq - REDUNDANCY_BACK))
                     for seq, (ts, payload) in packets.items()}
        for first in range(1, 38):
            got = {}
            for seq, data in datagrams.items():
                if seq in (first, first + 1):
                    continue                                # lost
                for s, ts, payload in unpack(data):
                    got.setdefault(s, (ts, payload))
            self.assertEqual(got, packets, f"lost {first} and {first + 1}")

    def test_three_losses_in_a_row_cost_one_packet(self):
        packets = {seq: (seq * 10000.0, b"opus%d" % seq) for seq in range(1, 21)}
        got = {}
        for seq, (ts, payload) in packets.items():
            if seq in (8, 9, 10):
                continue
            for s, t, p in unpack(pack(seq, ts, payload, packets.get(seq - REDUNDANCY_BACK))):
                got.setdefault(s, (t, p))
        self.assertEqual(sorted(set(packets) - set(got)), [8])


def decode(payloads):
    """Opus packets to mono float samples, through GStreamer's decoder."""
    pipe = Gst.parse_launch(
        "appsrc name=src format=time caps=audio/x-opus,channel-mapping-family=(int)0,channels=(int)2,rate=(int)48000 "
        "! opusdec ! audioconvert ! audio/x-raw,format=F32LE,channels=1,rate=48000 ! appsink name=out sync=false")
    src, out = pipe.get_by_name("src"), pipe.get_by_name("out")
    pipe.set_state(Gst.State.PLAYING)
    for i, payload in enumerate(payloads):
        buffer = Gst.Buffer.new_wrapped(payload)
        buffer.pts, buffer.duration = i * 10 * Gst.MSECOND, 10 * Gst.MSECOND
        src.emit("push-buffer", buffer)
    src.emit("end-of-stream")
    samples = []
    while True:
        sample = out.emit("try-pull-sample", 2 * Gst.SECOND)
        if sample is None:
            break
        buffer = sample.get_buffer()
        samples.extend(struct.unpack(f"<{buffer.get_size() // 4}f", buffer.extract_dup(0, buffer.get_size())))
    pipe.set_state(Gst.State.NULL)
    return samples


def open_files():
    return len(os.listdir("/proc/self/fd"))


@unittest.skipUnless(HAVE_OPUS, "needs GStreamer's Opus plugin")
class AudioStreamTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pipeline, cls.restart_seconds = audio_stream.PIPELINE, audio_stream.RESTART_SECONDS
        audio_stream.PIPELINE, audio_stream.RESTART_SECONDS = TONE, 0.2
        cls.loop = GLib.MainLoop()               # bus messages and the restart timer run here, as in the sender
        threading.Thread(target=cls.loop.run, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        audio_stream.PIPELINE, audio_stream.RESTART_SECONDS = cls.pipeline, cls.restart_seconds
        cls.loop.quit()

    def stream(self):
        got = []
        stream = audio_stream.AudioStream(lambda seq, ts, payload: got.append((seq, ts, payload)))
        self.addCleanup(stream.stop)
        return stream, got

    def wait_for(self, condition, seconds=5.0):
        deadline = time.monotonic() + seconds
        while not condition() and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(condition(), "timed out")

    def test_packets_are_numbered_from_one_ten_ms_apart(self):
        stream, got = self.stream()
        stream.start()
        self.wait_for(lambda: len(got) >= 50)
        stream.stop()
        self.assertEqual([g[0] for g in got[:50]], list(range(1, 51)))
        steps = [got[i + 1][1] - got[i][1] for i in range(5, 49)]
        self.assertTrue(all(abs(step - 10000) < 1 for step in steps), steps)
        self.assertEqual(stream.packets, len(got))

    def test_packets_decode_to_the_sound_captured_with_two_in_a_row_lost(self):
        stream, got = self.stream()
        stream.start()
        self.wait_for(lambda: len(got) >= 100)
        stream.stop()
        sent = {seq: (ts, payload) for seq, ts, payload in got[:100]}
        received = {}
        for seq, (ts, payload) in sent.items():
            if seq % 10 in (4, 5):                          # two datagrams in a row lost, ten times over
                continue
            for s, t, p in unpack(pack(seq, ts, payload, sent.get(seq - REDUNDANCY_BACK))):
                received.setdefault(s, p)
        self.assertEqual(sorted(received), list(range(1, 101)))
        samples = decode([received[seq] for seq in sorted(received)])
        self.assertGreater(len(samples), 48000 * 0.9)
        body = samples[4800:-4800]
        crossings = sum(1 for a, b in zip(body, body[1:]) if a < 0 <= b)
        self.assertAlmostEqual(crossings / (len(body) / 48000), TONE_HZ, delta=5)
        self.assertGreater(max(body), 0.3)

    def test_an_error_starts_the_pipeline_again_and_numbers_carry_on(self):
        stream, got = self.stream()
        stream.start()
        self.wait_for(lambda: len(got) >= 10)
        # What the sound server going away looks like: the source posts an error and no more buffers come.
        stream.pipe.set_state(Gst.State.PAUSED)
        failure = GLib.Error.new_literal(Gst.ResourceError.quark(), "Disconnected", Gst.ResourceError.READ)
        for _ in range(3):                                  # one failure posts several errors
            stream.bus.post(Gst.Message.new_error(stream.sink, failure, "test"))
        before = len(got)
        self.wait_for(lambda: len(got) >= before + 20)
        self.assertEqual(stream.restarts, 1)
        seqs = [g[0] for g in got]
        self.assertEqual(seqs, list(range(1, len(seqs) + 1)))
        times = [g[1] for g in got]
        self.assertTrue(all(b > a for a, b in zip(times, times[1:])), "timestamps went back at the restart")

    def test_no_restart_after_stop(self):
        stream, got = self.stream()
        stream.start()
        self.wait_for(lambda: len(got) >= 5)
        failure = GLib.Error.new_literal(Gst.ResourceError.quark(), "Disconnected", Gst.ResourceError.READ)
        audio_stream.RESTART_SECONDS = 0.4
        self.addCleanup(setattr, audio_stream, "RESTART_SECONDS", 0.2)
        stream.bus.post(Gst.Message.new_error(stream.sink, failure, "test"))
        self.wait_for(lambda: stream.restart_timer is not None, 2.0)
        stream.stop()
        count = len(got)
        time.sleep(0.8)
        self.assertEqual(stream.restarts, 0)
        self.assertEqual(len(got), count)
        stream.stop()                                       # a second stop is harmless

    def test_sequence_number_wraps_to_fit_the_packet(self):
        stream, got = self.stream()
        stream.seq = 0xFFFFFFFD
        stream.start()
        self.wait_for(lambda: len(got) >= 5)
        stream.stop()
        self.assertEqual([g[0] for g in got[:5]], [0xFFFFFFFE, 0xFFFFFFFF, 0, 1, 2])
        for seq, ts, payload in got[:5]:
            pack(seq, ts, payload)                          # struct.error here would end sound for good

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "counts open files through /proc")
    def test_stopped_streams_leave_no_open_files(self):
        def cycle():
            stream = audio_stream.AudioStream(lambda *_: None)
            stream.start()
            time.sleep(0.05)
            stream.stop()
        for _ in range(3):
            cycle()
        time.sleep(0.2)
        before = open_files()
        for _ in range(20):
            cycle()
        time.sleep(0.2)
        self.assertLessEqual(open_files(), before + 2)


if __name__ == "__main__":
    unittest.main()
