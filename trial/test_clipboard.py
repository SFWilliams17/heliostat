#!/usr/bin/env python3
"""Tests for clipboard.py: what the host does with the page's clipboard messages and with copies on the desktop.

No Wayland here: `Desktop` stands in for HostClipboard and the compositor behind it, and decides what is announced
back the way HostClipboard does (pick_text_type with its marker).
"""
import unittest

from clipboard import MARKER_PREFIX, TEXT_TYPES, ClipboardSession, page_text_to_bytes, pick_text_type


class Desktop:
    def __init__(self, max_bytes=100):
        self.max_bytes = max_bytes
        self.available = True
        self.error = None
        self.marker = MARKER_PREFIX + "test"
        self.sessions = []
        self.types, self.data = (), b""
        self.sets = 0

    def attach(self, session):
        self.sessions.append(session)

    def detach(self, session):
        self.sessions.remove(session)

    def set_text(self, data, done):
        """A viewer's text becomes the selection; the compositor announces every selection to every client."""
        self.sets += 1
        self.types, self.data = (self.marker,) + TEXT_TYPES, data
        self.announce()
        done(True)

    def app_copies(self, data, types=("text/plain;charset=utf-8", "text/plain")):
        self.types, self.data = tuple(types), data
        self.announce()

    def announce(self):
        if pick_text_type(self.types, self.marker) is None:
            return
        for session in list(self.sessions):
            if len(self.data) > self.max_bytes:
                session.on_host_too_big(len(self.data))
            else:
                session.on_host_copy(self.data, 1000.0, 0.5)


def viewer(desktop=None):
    desktop = desktop or Desktop()
    sent = []
    session = ClipboardSession(sent.append, desktop)
    session.start()
    hello = sent.pop(0)
    return session, desktop, sent, hello


class ClipboardTest(unittest.TestCase):
    def test_hello_gives_the_limit(self):
        _, _, sent, hello = viewer()
        self.assertEqual(hello, {"type": "clipboard", "hello": True, "max": 100, "available": True, "error": None})
        self.assertEqual(sent, [])

    def test_page_copy_reaches_the_desktop(self):
        session, desktop, sent, _ = viewer()
        session.on_message({"type": "clipboard", "id": 7, "text": "grüße ✓ 日本\r\nline two"})
        self.assertEqual(desktop.data, "grüße ✓ 日本\nline two".encode())
        self.assertEqual([m["ack"] for m in sent], [7])
        self.assertNotIn("error", sent[0])

    def test_no_echo_of_the_pages_own_copy(self):
        session, desktop, sent, _ = viewer()
        session.on_message({"type": "clipboard", "id": 1, "text": "from the PC"})
        self.assertEqual(desktop.sets, 1)
        self.assertEqual([m for m in sent if "text" in m], [])

    def test_desktop_copy_reaches_the_page(self):
        _, desktop, sent, _ = viewer()
        desktop.app_copies("naïve café ☕ 東京".encode())
        self.assertEqual(sent, [{"type": "clipboard", "text": "naïve café ☕ 東京", "at": 1000.0, "readMs": 0.5}])

    def test_another_senders_copy_is_a_copy(self):
        _, desktop, sent, _ = viewer()
        desktop.app_copies(b"from a second sender", (MARKER_PREFIX + "other",) + TEXT_TYPES)
        self.assertEqual([m.get("text") for m in sent], ["from a second sender"])

    def test_a_round_each_way_does_not_loop(self):
        session, desktop, sent, _ = viewer()
        desktop.app_copies(b"one")
        session.on_message({"type": "clipboard", "id": 1, "text": "two"})
        desktop.app_copies(b"three")
        self.assertEqual([m.get("text") for m in sent if "text" in m], ["one", "three"])
        self.assertEqual(desktop.sets, 1)

    def test_too_big_from_the_page_is_refused(self):
        session, desktop, sent, _ = viewer()
        session.on_message({"type": "clipboard", "id": 3, "text": "x" * 101})
        self.assertEqual(desktop.sets, 0)
        self.assertEqual((sent[0]["ack"], sent[0]["error"], sent[0]["bytes"]), (3, "toobig", 101))

    def test_the_limit_counts_bytes_not_characters(self):
        session, desktop, sent, _ = viewer()
        session.on_message({"type": "clipboard", "id": 1, "text": "日" * 34})   # 102 bytes of UTF-8
        session.on_message({"type": "clipboard", "id": 2, "text": "日" * 33 + "x"})  # exactly 100
        self.assertEqual([m.get("error") for m in sent], ["toobig", None])
        self.assertEqual(desktop.sets, 1)

    def test_too_big_from_the_desktop_is_not_sent(self):
        _, desktop, sent, _ = viewer()
        desktop.app_copies(b"y" * 101)
        self.assertEqual(sent, [{"type": "clipboard", "toobig": 101}])

    def test_bad_messages_are_ignored(self):
        session, desktop, sent, _ = viewer()
        for message in ({}, {"text": "no id"}, {"id": 1}, {"id": 1, "text": 5}, {"id": "1", "text": "a"},
                        {"id": True, "text": "a"}, {"id": 1, "text": None}, {"id": 1, "text": ["a"]}):
            session.on_message({"type": "clipboard", **message})
        self.assertEqual((desktop.sets, sent), (0, []))

    def test_empty_text_does_not_clear_the_desktop(self):
        session, desktop, sent, _ = viewer()
        session.on_message({"type": "clipboard", "id": 1, "text": ""})
        self.assertEqual((desktop.sets, sent[0]["error"]), (0, "empty"))

    def test_a_copy_that_is_not_text_is_left_alone(self):
        _, desktop, sent, _ = viewer()
        desktop.app_copies(b"\x89PNG", ("image/png",))
        self.assertEqual(sent, [])

    def test_bytes_that_are_not_utf8_do_not_break_it(self):
        _, desktop, sent, _ = viewer()
        desktop.app_copies(b"caf\xe9")
        self.assertEqual(sent[0]["text"], "caf�")

    def test_half_a_character_from_the_page_does_not_break_it(self):
        session, desktop, _, _ = viewer()
        session.on_message({"type": "clipboard", "id": 1, "text": "a\ud83db"})   # a lone surrogate
        self.assertEqual(desktop.data, b"a?b")

    def test_desktop_clipboard_unavailable(self):
        desktop = Desktop()
        desktop.available, desktop.error = False, "compositor does not offer ext_data_control_manager_v1"
        session, _, sent, hello = viewer(desktop)
        self.assertFalse(hello["available"])
        self.assertIn("ext_data_control", hello["error"])
        session.on_message({"type": "clipboard", "id": 1, "text": "a"})
        self.assertEqual((desktop.sets, sent[0]["error"]), (0, "unavailable"))

    def test_clock_question_is_answered(self):
        session, _, sent, _ = viewer()
        session.on_message({"type": "clipboard", "clock": 12.5})
        self.assertEqual(sent[0]["clock"], 12.5)
        self.assertIsInstance(sent[0]["host"], float)

    def test_a_viewer_that_left_gets_nothing(self):
        session, desktop, sent, _ = viewer()
        session.stop()
        desktop.app_copies(b"after")
        self.assertEqual(sent, [])

    def test_every_viewer_gets_a_desktop_copy(self):
        desktop = Desktop()
        _, _, first, _ = viewer(desktop)
        _, _, second, _ = viewer(desktop)
        desktop.app_copies(b"both")
        self.assertEqual((first[0]["text"], second[0]["text"]), ("both", "both"))


class TextTypeTest(unittest.TestCase):
    def test_prefers_utf8(self):
        self.assertEqual(pick_text_type(["STRING", "text/plain", "text/plain;charset=utf-8"]), "text/plain;charset=utf-8")
        self.assertEqual(pick_text_type(["text/html", "TEXT", "UTF8_STRING"]), "UTF8_STRING")

    def test_any_spelling_of_the_charset(self):
        self.assertEqual(pick_text_type(["text/plain;charset=UTF-8"]), "text/plain;charset=UTF-8")

    def test_nothing_readable(self):
        self.assertIsNone(pick_text_type(["image/png", "text/html"]))
        self.assertIsNone(pick_text_type([]))

    def test_our_own_selection_is_not_read(self):
        self.assertIsNone(pick_text_type(["m", "text/plain"], "m"))
        self.assertEqual(pick_text_type(["other", "text/plain"], "m"), "text/plain")

    def test_line_ends(self):
        self.assertEqual(page_text_to_bytes("a\r\nb\nc\rd"), b"a\nb\nc\rd")


if __name__ == "__main__":
    unittest.main()
