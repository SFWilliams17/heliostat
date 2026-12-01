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

    def test_key_held_through_loss_duplicates_and_reordering_ends_released(self):
        # Every datagram the page made, delivered in a shuffled order with some lost and some twice: each key event
        # is applied once, in order, so no key is left down and none is pressed twice.
        import random
        for seed in range(50):
            rng = random.Random(seed)
            rx, applied = receiver()
            page = Page()
            sent = []
            for code in (30, 31, 32, 33):
                sent.append(page.send({"type": "key", "code": code, "down": True}))
                sent.append(page.send({"type": "key", "code": code, "down": False}))
            delivered = [d for d in sent[:-1] if rng.random() > 0.4] * 2
            rng.shuffle(delivered)
            for datagram in delivered + [sent[-1]]:     # the page resends its last datagram until acknowledged
                rx.receive(datagram)
            self.assertEqual([(a["code"], a["down"]) for a in applied],
                             [(code, down) for code in (30, 31, 32, 33) for down in (True, False)], f"seed {seed}")

    def test_click_that_did_not_fit_a_datagram_still_lands_where_it_was_made(self):
        # datagram.js sends the oldest unacknowledged events that fit in one datagram, with the newest pointer state.
        # After a stall there are more events than fit: the pointer state of a later moment arrives before the click.
        rx, applied = receiver()
        page = Page()
        for code in range(30, 40):
            page.send({"type": "key", "code": code, "down": True})
            page.send({"type": "key", "code": code, "down": False})
        page.send({"type": "pointer", "x": 100, "y": 100})
        page.send({"type": "button", "button": 0x110, "down": True})
        page.send({"type": "pointer", "x": 900, "y": 900})
        whole = page.datagram()
        page.ack(rx.receive({"p": whole["p"], "d": whole["d"][:9]}))       # all that fit; the click is not in it
        self.assertEqual((applied[-1]["type"], applied[-1]["x"]), ("pointer", 900))
        del applied[:]
        page.ack(rx.receive(page.datagram()))
        tail = [(a["type"], a.get("x")) for a in applied if a["type"] != "key"]
        self.assertEqual(tail, [("pointer", 100), ("button", None), ("pointer", 900)])
        del applied[:]
        rx.receive(whole)                                                   # a late duplicate changes nothing
        self.assertEqual(applied, [])

    def test_key_events_do_not_move_the_pointer_back(self):
        rx, applied = receiver()
        page = Page()
        page.send({"type": "pointer", "x": 100, "y": 100})
        page.send({"type": "key", "code": 30, "down": True})
        late = page.datagram()
        rx.receive({"p": page.send({"type": "pointer", "x": 900, "y": 900})["p"], "d": []})
        rx.receive(late)
        self.assertEqual([(a["type"], a.get("x")) for a in applied], [("pointer", 900), ("key", None)])

    def test_click_is_not_moved_back_over_relative_motion(self):
        # The pointer was locked and moved after the absolute position the click remembers: going back to that
        # position and then to the "latest" absolute one would throw the relative motion away.
        rx, applied = receiver()
        page = Page()
        page.send({"type": "pointer", "x": 100, "y": 100})
        page.send({"type": "button", "button": 0x110, "down": True})
        click = page.datagram()
        page.send({"type": "pointer", "x": 200, "y": 200})
        rx.receive({"p": page.send({"type": "move", "dx": 5, "dy": 5})["p"], "d": []})
        del applied[:]
        rx.receive(click)
        self.assertEqual([a["type"] for a in applied], ["button"])


NAN, INF = float("nan"), float("inf")
HUGE = 10 ** 400           # json.loads turns a long run of digits into an integer this size
KEY = {"type": "key", "code": 30, "down": True}


class HostileInputTest(unittest.TestCase):
    """What a datagram can hold is up to whoever sent it. None of it may raise anything but ValueError, move a
    counter out of the acknowledgement's range, or reach the host's keyboard and mouse unchecked."""

    def assert_acknowledgeable(self, rx):
        import struct
        struct.pack("<BIII", 7, rx.discrete, rx.abs_seq, rx.rel_seq)        # datagram_transport.py's INPUT_ACK

    def test_payloads_that_are_not_objects_are_refused(self):
        rx, applied = receiver()
        for payload in ([], [1, 2], "text", 7, 1.5, None, True, NAN):
            with self.assertRaises(ValueError, msg=repr(payload)):
                rx.receive(payload)
        for payload in ({"d": "text"}, {"d": {"s": 1}}, {"d": 7}, {"d": [7]}, {"d": [None]}, {"d": [[]]},
                        {"d": [{"m": KEY}]}, {"d": [{"s": "1", "m": KEY}]}, {"d": [{"s": 1.0, "m": KEY}]},
                        {"d": [{"s": NAN, "m": KEY}]}, {"d": [{"s": INF, "m": KEY}]}, {"d": [{"s": True, "m": KEY}]},
                        {"d": [{"s": -1, "m": KEY}]}, {"d": [{"s": 2 ** 32, "m": KEY}]}, {"d": [{"s": HUGE, "m": KEY}]}):
            with self.assertRaises(ValueError, msg=repr(payload)[:60]):
                rx.receive(payload)
        self.assertEqual(applied, [])
        self.assertEqual((rx.discrete, rx.abs_seq, rx.rel_seq), (0, 0, 0))

    def test_empty_payloads_are_fine(self):
        rx, applied = receiver()
        for payload in ({}, {"d": None, "p": None}, {"d": [], "p": {}}, {"p": 0, "d": 0}):
            self.assertEqual(rx.receive(payload), (0, 0, 0))
        self.assertEqual(applied, [])

    def test_bad_messages_are_left_out_and_do_not_hold_up_the_rest(self):
        bad = [None, 7, "key", [], {}, {"type": "key"}, {"type": "key", "code": "30", "down": True},
               {"type": "key", "code": 30, "down": "false"}, {"type": "key", "code": 30, "down": 1},
               {"type": "key", "code": -1, "down": True}, {"type": "key", "code": 30.5, "down": True},
               {"type": "key", "code": NAN, "down": True}, {"type": "key", "code": INF, "down": True},
               {"type": "key", "code": HUGE, "down": True}, {"type": "key", "code": 2 ** 32, "down": True},
               {"type": "key", "code": True, "down": True}, {"type": "key", "code": [30], "down": True},
               {"type": "button", "button": None, "down": True}, {"type": "button", "button": -272, "down": True},
               {"type": "button", "down": True}, {"type": "button", "button": 0x110},
               {"type": "pointer", "x": NAN, "y": 1}, {"type": "pointer", "x": 1, "y": INF},
               {"type": "pointer", "x": "1", "y": 1}, {"type": "pointer", "x": 1}, {"type": "pointer", "x": HUGE, "y": 1},
               {"type": "move", "dx": NAN, "dy": 0}, {"type": "move", "dx": 0, "dy": -INF},
               {"type": "move", "dx": {}, "dy": 0}, {"type": "wheel", "dx": 0, "dy": INF},
               {"type": "wheel", "dx": "0", "dy": 1}, {"type": "wheel", "dx": HUGE, "dy": 1},
               {"type": ["key"]}, {"type": None}, {"type": "keyframe"}, {"type": "ack", "id": 5},
               {"type": "ping", "t": 1}, {"type": "audioprobe"}, {"type": "no such thing"}]
        rx, applied = receiver()
        events = [{"s": 1, "m": {"type": "key", "code": 30, "down": True}}]
        events += [{"s": i + 2, "m": m} for i, m in enumerate(bad)]
        events += [{"s": len(bad) + 2, "m": {"type": "key", "code": 30, "down": False}}]
        self.assertEqual(rx.receive({"d": events}), (len(bad) + 2, 0, 0))
        self.assertEqual(applied, [{"type": "key", "code": 30, "down": True}, {"type": "key", "code": 30, "down": False}])
        self.assertEqual(rx.rejected, len(bad))

    def test_good_messages_come_out_with_only_their_own_fields(self):
        rx, applied = receiver()
        rx.receive({"d": [
            {"s": 1, "m": {"type": "key", "code": 30.0, "down": True, "extra": {"deep": [1]}}},
            {"s": 2, "m": {"type": "button", "button": 0x110, "down": False, "x": NAN}},
            {"s": 3, "m": {"type": "wheel", "dy": 120}},
            {"s": 4, "m": {"type": "move", "dx": -3.5, "dy": 2}},
            {"s": 5, "m": {"type": "pointer", "x": 10, "y": 20, "probe": 1, "type2": "x"}},
            {"s": 6, "m": {"type": "release", "code": 30}}]})
        self.assertEqual(applied, [
            {"type": "key", "code": 30, "down": True}, {"type": "button", "button": 0x110, "down": False},
            {"type": "wheel", "dx": 0, "dy": 120}, {"type": "move", "dx": -3.5, "dy": 2},
            {"type": "pointer", "x": 10, "y": 20, "probe": True}, {"type": "release"}])
        self.assertIs(type(applied[0]["code"]), int)

    def test_bad_pointer_states_are_left_out_and_counters_stay_in_range(self):
        good = {"a": 1, "x": 5, "y": 6, "r": 1, "rx": 2.0, "ry": 3.0}
        for change in ({"a": 2 ** 32}, {"a": 2 ** 60}, {"a": HUGE}, {"a": -1}, {"a": 2.0}, {"a": NAN}, {"a": INF},
                       {"a": "9"}, {"a": True}, {"a": None}, {"a": [9]}, {"r": 2 ** 32}, {"r": INF}, {"r": "9"},
                       {"a": 9, "x": NAN}, {"a": 9, "y": INF}, {"a": 9, "x": "5"}, {"a": 9, "x": None},
                       {"a": 9, "x": HUGE}, {"r": 9, "rx": NAN}, {"r": 9, "ry": -INF}, {"r": 9, "rx": "2"},
                       {"r": 9, "rx": HUGE}, {"r": 9, "ry": []}):
            rx, applied = receiver()
            rx.receive({"p": good})
            del applied[:]
            rx.receive({"p": dict(good, **change)})                                   # as the latest state
            rx.receive({"d": [{"s": 1, "m": KEY, "p": dict(good, **change)}]})        # and as an event's
            self.assert_acknowledgeable(rx)
            self.assertEqual((rx.abs_seq, rx.rel_seq, applied), (1, 1, [KEY]), change)
            self.assertEqual(rx.rejected, 2, change)
        rx, applied = receiver()
        rx.receive({"p": good})
        for p in (7, "p", [1], True, dict(good, r=9, rx=NAN), dict(good, r=9, ry=INF)):
            rx.receive({"p": p})
        del applied[:]
        # Not poisoned: the next real motion is still measured from the last good totals.
        rx.receive({"p": {"a": 1, "x": 5, "y": 6, "r": 2, "rx": 4.0, "ry": 3.0}})
        self.assertEqual(applied, [{"type": "move", "dx": 2.0, "dy": 0.0}])

    def test_counters_can_reach_the_top_of_the_acknowledgement(self):
        rx, applied = receiver()
        top = 2 ** 32 - 1
        self.assertEqual(rx.receive({"p": {"a": top, "x": 1, "y": 2, "r": top, "rx": 1, "ry": 1}}), (0, top, top))
        self.assert_acknowledgeable(rx)

    def test_event_that_fails_when_applied_is_not_tried_again(self):
        applied = []

        def apply(message):
            if message.get("code") == 13:
                raise RuntimeError("compositor refused")
            applied.append(message)

        rx = InputReceiver(apply)
        page = Page()
        page.send({"type": "key", "code": 30, "down": True})
        page.send({"type": "key", "code": 13, "down": True})
        datagram = page.send({"type": "key", "code": 30, "down": False})
        with self.assertRaises(RuntimeError):
            rx.receive(datagram)
        self.assertEqual(rx.receive(datagram)[0], 3)        # the page's resend: the release behind it gets through
        self.assertEqual([(a["code"], a["down"]) for a in applied], [(30, True), (30, False)])

    def test_json_from_the_wire(self):
        import json
        rx, applied = receiver()
        for text in ('{"d":[{"s":1,"m":{"type":"move","dx":Infinity,"dy":0}}]}',
                     '{"d":[{"s":2,"m":{"type":"key","code":NaN,"down":true}}]}',
                     '{"d":[{"s":3,"m":{"type":"key","code":1' + "0" * 400 + ',"down":true}}]}',
                     '{"p":{"a":1e999,"x":1,"y":1}}', '{"p":{"a":1,"x":-Infinity,"y":1}}'):
            rx.receive(json.loads(text))
        self.assertEqual(applied, [])
        self.assertEqual((rx.discrete, rx.abs_seq, rx.rejected), (3, 0, 5))
        for text in ("[]", "null", "3", '"p"', '{"d":[{"s":1e999}]}', '{"d":[{"s":NaN}]}'):
            with self.assertRaises(ValueError):
                rx.receive(json.loads(text))


if __name__ == "__main__":
    unittest.main()
