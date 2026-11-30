#!/usr/bin/env python3
"""Tests for input_datagrams.py: input over datagrams survives loss, duplicates and reordering."""
import unittest

from input_datagrams import InputReceiver


class Page:
    """The page's side, as datagram.js builds it: pointer state plus unacknowledged events."""

    def __init__(self):
        self.d, self.seq = [], 0
        self.a, self.x, self.y, self.pr = 0, 0, 0, False
        self.r, self.rx, self.ry = 0, 0.0, 0.0

    def state(self):
        return {"a": self.a, "x": self.x, "y": self.y, "pr": self.pr, "r": self.r, "rx": self.rx, "ry": self.ry}

    def send(self, m):
        if m["type"] == "pointer":
            self.a, self.x, self.y, self.pr = self.a + 1, m["x"], m["y"], bool(m.get("probe"))
        elif m["type"] == "move":
            self.r, self.rx, self.ry = self.r + 1, self.rx + m["dx"], self.ry + m["dy"]
        else:
            self.seq += 1
            self.d.append({"s": self.seq, "m": m, "p": self.state()})
        return self.datagram()

    def datagram(self):
        return {"p": self.state(), "d": list(self.d)}

    def ack(self, applied):
        self.d = [e for e in self.d if e["s"] > applied[0]]


def receiver():
    applied = []
    return InputReceiver(applied.append), applied


class InputDatagramTest(unittest.TestCase):
    def test_in_order(self):
        rx, applied = receiver()
        page = Page()
        for m in [{"type": "pointer", "x": 10, "y": 20}, {"type": "button", "button": 0x110, "down": True},
                  {"type": "button", "button": 0x110, "down": False}]:
            page.ack(rx.receive(page.send(m)))
        self.assertEqual([a["type"] for a in applied], ["pointer", "button", "button"])
        self.assertEqual(page.d, [])

    def test_lost_key_comes_with_the_next_datagram(self):
        rx, applied = receiver()
        page = Page()
        page.send({"type": "key", "code": 30, "down": True})          # lost
        rx.receive(page.send({"type": "key", "code": 30, "down": False}))
        self.assertEqual([(a["code"], a["down"]) for a in applied], [(30, True), (30, False)])

    def test_duplicates_and_reordering_apply_once(self):
        rx, applied = receiver()
        page = Page()
        first = page.send({"type": "key", "code": 31, "down": True})
        second = page.send({"type": "key", "code": 31, "down": False})
        rx.receive(second)
        rx.receive(first)       # late
        rx.receive(second)      # resent
        self.assertEqual(len(applied), 2)

    def test_old_pointer_position_never_wins(self):
        rx, applied = receiver()
        page = Page()
        old = page.send({"type": "pointer", "x": 1, "y": 1})
        new = page.send({"type": "pointer", "x": 2, "y": 2})
        rx.receive(new)
        rx.receive(old)
        self.assertEqual([(a["x"], a["y"]) for a in applied], [(2, 2)])

    def test_relative_motion_survives_loss(self):
        rx, applied = receiver()
        page = Page()
        page.send({"type": "move", "dx": 3, "dy": 1})                  # lost
        page.send({"type": "move", "dx": 2, "dy": 0})                  # lost
        rx.receive(page.send({"type": "move", "dx": -1, "dy": 4}))
        self.assertEqual(sum(a["dx"] for a in applied), 4)
        self.assertEqual(sum(a["dy"] for a in applied), 5)

    def test_click_lands_where_the_pointer_was(self):
        rx, applied = receiver()
        page = Page()
        page.send({"type": "pointer", "x": 100, "y": 100})            # lost
        page.send({"type": "button", "button": 0x110, "down": True})  # lost
        rx.receive(page.send({"type": "pointer", "x": 500, "y": 500}))
        self.assertEqual([(a["type"], a.get("x")) for a in applied],
                         [("pointer", 100), ("button", None), ("pointer", 500)])

    def test_gap_waits_for_the_missing_event(self):
        rx, applied = receiver()
        rx.receive({"d": [{"s": 2, "m": {"type": "key", "code": 1, "down": True}}]})
        self.assertEqual(applied, [])

    def test_probe_flag_passes_through(self):
        rx, applied = receiver()
        page = Page()
        rx.receive(page.send({"type": "pointer", "x": 1400, "y": 700, "probe": True}))
        self.assertTrue(applied[0]["probe"])


if __name__ == "__main__":
    unittest.main()
