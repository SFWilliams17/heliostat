#!/usr/bin/env python3
"""DatagramSession's own queues: sound and input acknowledgements go ahead of video, and video is fed to aioquic
only VIDEO_PENDING packets at a time. A stand-in protocol, no network (test_datagram_session.py has the real one)."""
import collections
import types
import unittest
from unittest import mock

try:
    import datagram_transport as dt
except ImportError:  # no aioquic here
    dt = None


class FakeProtocol:
    """send_datagram appends to aioquic's queue; transmit tops up from the sessions, then sends `per_transmit`."""

    def __init__(self, per_transmit=0):
        cc = types.SimpleNamespace(max_burst=0, bytes_in_flight=0, congestion_window=0)
        self._quic = types.SimpleNamespace(_datagrams_pending=collections.deque(),
                                           _loss=types.SimpleNamespace(_cc=cc, _rtt_smoothed=0, _rtt_latest=0))
        self.h3 = mock.Mock()
        self.h3.send_datagram.side_effect = lambda _stream, packet: self._quic._datagrams_pending.append(packet)
        self.sessions = {}
        self.sent = []
        self.per_transmit = per_transmit

    def transmit(self):
        for session in self.sessions.values():
            session.fill()
        pending = self._quic._datagrams_pending
        for _ in range(min(self.per_transmit, len(pending))):
            self.sent.append(pending.popleft())


@unittest.skipIf(dt is None, "aioquic is not installed here")
class QueueTest(unittest.TestCase):
    def session(self, per_transmit=0):
        protocol = FakeProtocol(per_transmit)
        session = dt.DatagramSession(protocol, 0, mock.Mock())
        protocol.sessions[0] = session
        return protocol, session

    def test_a_key_frame_waits_here_and_sound_goes_ahead_of_it(self):
        protocol, session = self.session()
        self.assertTrue(session.send_frame(1, bytes(300_000), True, 0.0))
        pending = protocol._quic._datagrams_pending
        self.assertEqual(len(pending), dt.VIDEO_PENDING, "only this much video is handed to aioquic")
        self.assertGreater(len(session.video), 200)
        session.send_packet(b"\x09sound")
        self.assertEqual(pending[dt.VIDEO_PENDING], b"\x09sound", "behind at most VIDEO_PENDING video packets")
        self.assertEqual(session.stats()["pending"], len(pending) + len(session.video))

    def test_every_packet_goes_out_in_order_as_aioquic_sends(self):
        protocol, session = self.session(per_transmit=16)
        session.send_frame(1, bytes(100_000), True, 0.0)
        expected = [p for part in dt.frame_packets(1, bytes(100_000), True, 0.0) for p in part]
        for _ in range(100):
            protocol.transmit()      # aioquic's pacing timer
        self.assertEqual(protocol.sent, expected)
        self.assertEqual((len(session.video), session.sent_packets), (0, len(expected)))
        self.assertEqual(protocol._quic._loss._cc.max_burst, dt.VIDEO_PENDING)

    def test_an_ended_session_drops_what_waits(self):
        protocol, session = self.session()
        session.send_frame(1, bytes(300_000), True, 0.0)
        session.end()
        self.assertEqual(len(session.video), 0)
        self.assertFalse(session.send_frame(2, bytes(1000), False, 0.0))
        session.owner.on_datagram_done.assert_called_with(2)


if __name__ == "__main__":
    unittest.main()
