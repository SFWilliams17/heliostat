#!/usr/bin/env python3
"""Tests for portal_capture.py against a stand-in for the D-Bus connection: a portal that answers, one that
refuses, one that never answers, and one whose call fails. Needs PyGObject; skipped where it is missing.
"""
import os
import threading
import time
import unittest

try:
    from gi.repository import GLib

    import portal_capture
except (ImportError, ValueError):
    portal_capture = None


class FakeBus:
    """Answers each portal request with `answer` (a response code and results), or not at all when it is None."""

    def __init__(self, answer=(0, {}), call_error=None):
        self.answer, self.call_error = answer, call_error
        self.subscribed, self.unsubscribed, self.calls = [], [], []
        self.handler = None

    def signal_subscribe(self, _sender, _iface, _signal, path, _arg0, _flags, handler):
        self.handler = handler
        self.subscribed.append(path)
        return len(self.subscribed)

    def signal_unsubscribe(self, sub):
        self.unsubscribed.append(sub)

    def call_sync(self, _name, path, iface, method, _args, _reply, _flags, _timeout, _cancel):
        self.calls.append((path, iface, method))
        if iface == portal_capture.SCREENCAST:
            if self.call_error:
                raise self.call_error
            if self.answer is not None:
                code, results = self.answer
                params = GLib.Variant("(ua{sv})", (code, results))
                source = GLib.idle_source_new()     # the answer comes as a signal, on the caller's own context
                source.set_callback(lambda *_: self.handler(None, None, path, None, "Response", params) and False)
                source.attach(GLib.MainContext.get_thread_default())


def capture_on(bus):
    capture = portal_capture.PortalCapture.__new__(portal_capture.PortalCapture)
    capture.bus, capture.sender, capture.session, capture.fd = bus, "1_42", None, None
    return capture


def build(token):
    return GLib.Variant("(a{sv})", ({"handle_token": GLib.Variant("s", token)},))


@unittest.skipIf(portal_capture is None, "PyGObject is not installed here")
class PortalRequestTest(unittest.TestCase):
    def test_answer(self):
        bus = FakeBus((0, {"session_handle": GLib.Variant("s", "/session/1")}))
        results = capture_on(bus)._request("CreateSession", build, timeout_s=5)
        self.assertEqual(results["session_handle"], "/session/1")
        self.assertEqual(bus.unsubscribed, [1])

    def test_refused(self):
        bus = FakeBus((1, {}))
        with self.assertRaisesRegex(portal_capture.PortalError, "code 1"):
            capture_on(bus)._request("Start", build, timeout_s=5)
        self.assertEqual(bus.unsubscribed, [1])

    def test_no_answer_gives_up_after_the_time_limit(self):
        bus = FakeBus(None)
        outcome = {}

        def run():
            started = time.monotonic()
            try:
                capture_on(bus)._request("Start", build, timeout_s=0.3)
            except portal_capture.PortalError as error:
                outcome["error"] = str(error)
            outcome["seconds"] = time.monotonic() - started

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "the request is still waiting long after its time limit")
        self.assertIn("no answer", outcome["error"])
        self.assertLess(outcome["seconds"], 2)
        self.assertEqual(bus.unsubscribed, [1])
        self.assertEqual(bus.calls[-1][1:], ("org.freedesktop.portal.Request", "Close"),
                         "the unanswered request is withdrawn")

    def test_failed_call_still_unsubscribes(self):
        bus = FakeBus(call_error=RuntimeError("no such service"))
        with self.assertRaises(RuntimeError):
            capture_on(bus)._request("CreateSession", build, timeout_s=5)
        self.assertEqual(bus.unsubscribed, [1])

    def test_stop_closes_the_session_and_the_descriptor(self):
        bus = FakeBus()
        capture = capture_on(bus)
        capture.session = "/session/1"
        capture.fd, other = os.pipe()
        self.addCleanup(os.close, other)
        fd = capture.fd
        capture.stop()
        self.assertEqual(bus.calls, [("/session/1", "org.freedesktop.portal.Session", "Close")])
        with self.assertRaises(OSError):
            os.fstat(fd)
        capture.stop()      # a second stop has nothing left to do
        self.assertEqual(len(bus.calls), 1)


if __name__ == "__main__":
    unittest.main()
