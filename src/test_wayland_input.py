#!/usr/bin/env python3
"""Tests for wayland_input.py's checks on what it is asked to inject, with the compositor replaced by a recorder.
Needs xkbcommon, as the sender does. test_wayland_input_live.py runs the same class against a real compositor."""
import unittest

try:
    from xkbcommon import xkb

    import wayland_input
    from wayland_input import (AXIS_HORIZONTAL, AXIS_VERTICAL, BTN_LEFT, BTN_RIGHT, MAX_NOTCHES, MAX_STEP,
                               NOTCH_VALUE, WaylandInput)
except ImportError:
    xkb = None

NAN, INF = float("nan"), float("inf")
KEY_A, KEY_S, KEY_LEFTSHIFT, KEY_CAPSLOCK = 30, 31, 42, 58


class Recorder:
    """Stands in for a virtual pointer or keyboard: notes every request, and refuses what the real protocol would
    (pywayland raises OverflowError for a number that does not fit a u32)."""

    def __init__(self, sent):
        self.sent = sent

    def __getattr__(self, request):
        def call(*args):
            for arg in args[:-1] if request == "axis_discrete" else args:      # its last argument is signed
                if isinstance(arg, int) and not 0 <= arg <= 0xFFFFFFFF:
                    raise OverflowError(f"{arg} does not fit 'uint32_t'")
                if isinstance(arg, float) and arg != arg:
                    raise ValueError("cannot convert float NaN to integer")
            self.sent.append((request,) + args)
        return call


class Display:
    def __init__(self, sent):
        self.sent = sent
        self.disconnected = False

    def flush(self):
        pass

    def roundtrip(self):
        self.sent.append(("roundtrip",))

    def disconnect(self):
        self.sent.append(("disconnect",))
        self.disconnected = True


def make(width=1920, height=1080):
    """A WaylandInput with no compositor behind it, and the list its requests land in."""
    sent = []
    w = WaylandInput.__new__(WaylandInput)
    w.width, w.height = width, height
    w.display = Display(sent)
    w.pointer, w.keyboard = Recorder(sent), Recorder(sent)
    keymap = xkb.Context().keymap_new_from_names(layout="us")
    w.xkb_state = keymap.state_new()
    w.min_keycode, w.max_keycode = keymap.min_keycode(), keymap.max_keycode()
    w.pressed_keys, w.pressed_buttons = set(), set()
    w.scroll_rest, w.scroll_last = [0.0, 0.0], [0.0, 0.0]
    return w, sent


def keys(sent):
    return [(request[2], request[3]) for request in sent if request[0] == "key"]


def buttons(sent):
    return [(request[2], request[3]) for request in sent if request[0] == "button"]


def clicks(sent, axis):
    """Wheel clicks sent on one axis, each +1 or -1."""
    return [request[4] for request in sent if request[0] == "axis_discrete" and request[2] == axis]


@unittest.skipUnless(xkb, "needs xkbcommon")
class KeyTest(unittest.TestCase):
    def test_press_and_release_reach_the_keyboard_once(self):
        w, sent = make()
        w.key(KEY_A, True)
        w.key(KEY_A, True)          # browser auto-repeat
        w.key(KEY_A, False)
        w.key(KEY_A, False)         # a duplicate
        self.assertEqual(keys(sent), [(KEY_A, 1), (KEY_A, 0)])

    def test_key_codes_outside_the_keymap_are_not_sent_or_held(self):
        w, sent = make()
        for code in (-1, 0, w.max_keycode - 7, 100000, 2 ** 32, 2 ** 40, 30.5, "30", None, NAN):
            w.key(code, True)
            w.key(code, False)
        self.assertEqual(sent, [])
        self.assertEqual(w.pressed_keys, set())

    def test_every_key_in_the_keymap_is_accepted(self):
        w, sent = make()
        for code in (1, 127, w.max_keycode - 8):
            w.key(code, True)
            w.key(code, False)
        self.assertEqual(len(keys(sent)), 6)

    def test_a_bad_key_code_does_not_stop_release_all(self):
        # Before the check, key(2**40) raised after noting the key as held; release_all then raised on it and left
        # every other key and button down.
        w, sent = make()
        w.key(KEY_A, True)
        w.button(BTN_LEFT, True)
        for code in (-1, 2 ** 40):
            w.key(code, True)
        w.release_all()
        self.assertEqual(keys(sent), [(KEY_A, 1), (KEY_A, 0)])
        self.assertEqual(buttons(sent), [(BTN_LEFT, 1), (BTN_LEFT, 0)])
        self.assertEqual((w.pressed_keys, w.pressed_buttons), (set(), set()))

    def test_modifiers_follow_the_keys_and_clear_on_release_all(self):
        w, sent = make()
        w.key(KEY_LEFTSHIFT, True)
        w.key(KEY_A, True)
        shift = [request for request in sent if request[0] == "modifiers"][-1]
        self.assertNotEqual(shift[1], 0)                    # depressed
        w.release_all()
        cleared = [request for request in sent if request[0] == "modifiers"][-1]
        self.assertEqual(cleared[1:4], (0, 0, 0))
        self.assertEqual(sorted(keys(sent)[2:]), [(KEY_A, 0), (KEY_LEFTSHIFT, 0)])

    def test_caps_lock_stays_locked_after_release(self):
        w, sent = make()
        w.key(KEY_CAPSLOCK, True)
        w.key(KEY_CAPSLOCK, False)
        last = [request for request in sent if request[0] == "modifiers"][-1]
        self.assertEqual(last[1], 0)                        # nothing held
        self.assertNotEqual(last[3], 0)                     # locked


@unittest.skipUnless(xkb, "needs xkbcommon")
class ReleaseTest(unittest.TestCase):
    def test_release_all_goes_on_after_a_failure(self):
        w, sent = make()
        for code in (KEY_A, KEY_S, KEY_LEFTSHIFT):
            w.key(code, True)
        w.button(BTN_LEFT, True)
        w.button(BTN_RIGHT, True)
        real = w.keyboard.key

        def failing(time, code, state):
            if code == KEY_S:
                raise RuntimeError("compositor said no")
            real(time, code, state)

        w.keyboard.key = failing
        del sent[:]
        with self.assertRaises(RuntimeError):
            w.release_all()
        self.assertEqual(sorted(keys(sent)), [(KEY_A, 0), (KEY_LEFTSHIFT, 0)])
        self.assertEqual(sorted(buttons(sent)), [(BTN_LEFT, 0), (BTN_RIGHT, 0)])
        self.assertEqual((w.pressed_keys, w.pressed_buttons), (set(), set()))

    def test_close_disconnects_even_when_a_release_fails(self):
        w, _sent = make()
        w.key(KEY_A, True)

        def failing(*_args):
            raise RuntimeError("broken pipe")

        w.keyboard.key = failing
        w.close()
        self.assertTrue(w.display.disconnected)

    def test_close_releases_then_disconnects(self):
        w, sent = make()
        w.key(KEY_A, True)
        w.button(BTN_LEFT, True)
        w.close()
        self.assertEqual(keys(sent)[-1], (KEY_A, 0))
        self.assertEqual(buttons(sent)[-1], (BTN_LEFT, 0))
        # The compositor is waited for between the last release and the disconnect; without that it drops what it
        # has not read yet, and the last release with it (test_wayland_input_live.py shows this on Hyprland).
        self.assertEqual([request[0] for request in sent[-3:]], ["frame", "roundtrip", "disconnect"])


@unittest.skipUnless(xkb, "needs xkbcommon")
class PointerTest(unittest.TestCase):
    def test_buttons_outside_the_mouse_range_are_not_sent_or_held(self):
        w, sent = make()
        for code in (-1, 0, 30, 0x10F, 0x118, 99999, 2 ** 40, "272", None, 272.5):
            w.button(code, True)
            w.button(code, False)
        self.assertEqual(sent, [])
        self.assertEqual(w.pressed_buttons, set())

    def test_a_button_is_pressed_and_released_once(self):
        w, sent = make()
        w.button(BTN_LEFT, False)       # release with no press: the press went to an earlier session
        w.button(BTN_LEFT, True)
        w.button(BTN_LEFT, True)        # a replayed press
        w.button(BTN_LEFT, False)
        w.button(BTN_LEFT, False)
        self.assertEqual(buttons(sent), [(BTN_LEFT, 1), (BTN_LEFT, 0)])

    def test_absolute_position_is_clamped_to_the_picture(self):
        w, sent = make(1280, 720)
        for x, y in ((-5, -5), (640.9, 360.2), (5000, 5000), (1e300, -1e300), (2 ** 80, 0)):
            w.move_to(x, y)
        moves = [request[2:] for request in sent if request[0] == "motion_absolute"]
        self.assertEqual(moves, [(0, 0, 1280, 720), (640, 360, 1280, 720), (1279, 719, 1280, 720),
                                 (1279, 0, 1280, 720), (1279, 0, 1280, 720)])

    def test_positions_that_are_not_numbers_are_dropped(self):
        w, sent = make()
        for x, y in ((NAN, 1), (1, NAN), (INF, 1), (1, -INF), ("a", 1), (None, 1), ([], 1), ({}, 1)):
            w.move_to(x, y)
            w.move_by(x, y)
            w.scroll(x if x is not None else "b", y)
        self.assertEqual(sent, [])

    def test_relative_motion_is_bounded(self):
        w, sent = make()
        w.move_by(1e12, -1e12)
        w.move_by(3, -4.5)
        self.assertEqual([request[2:] for request in sent if request[0] == "motion"],
                         [(MAX_STEP, -MAX_STEP), (3.0, -4.5)])


@unittest.skipUnless(xkb, "needs xkbcommon")
class ScrollTest(unittest.TestCase):
    def test_one_wheel_click_is_one_discrete_step_in_its_direction(self):
        w, sent = make()
        w.scroll(0, 100)
        self.assertEqual([request[0] for request in sent], ["axis_source", "axis_discrete", "frame"])
        self.assertEqual(sent[1][2:], (AXIS_VERTICAL, NOTCH_VALUE, 1))
        del sent[:]
        w.scroll(0, -100)
        w.scroll(100, 0)
        w.scroll(-100, 0)
        self.assertEqual([request[2:] for request in sent if request[0] == "axis_discrete"],
                         [(AXIS_VERTICAL, -NOTCH_VALUE, -1), (AXIS_HORIZONTAL, NOTCH_VALUE, 1),
                          (AXIS_HORIZONTAL, -NOTCH_VALUE, -1)])

    def test_every_click_of_a_fast_wheel_is_sent(self):
        w, sent = make()
        for _ in range(10):
            w.scroll(0, 100)
        for _ in range(10):
            w.scroll(0, -100)
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [1] * 10 + [-1] * 10)

    def test_several_clicks_in_one_message_go_as_separate_steps(self):
        w, sent = make()
        w.scroll(0, 400)                # a page, in input.js's pixels
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [1, 1, 1, 1])
        self.assertEqual([request[0] for request in sent], ["axis_source", "axis_discrete", "frame"] * 4)

    def test_small_steps_add_up_to_clicks(self):
        w, sent = make()
        for _ in range(40):             # a touchpad: 200 pixels in steps of 5
            w.scroll(0, 5)
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [1, 1])
        del sent[:]
        for _ in range(100):
            w.scroll(-2.5, 0)
        self.assertEqual(clicks(sent, AXIS_HORIZONTAL), [-1, -1, -1])   # at 50, 150 and 250 pixels
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [])

    def test_a_wheel_that_reports_about_half_a_click_still_turns_at_once(self):
        w, sent = make()
        w.scroll(0, 53)
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [1])
        for _ in range(99):
            w.scroll(0, 53)
        self.assertEqual(len(clicks(sent, AXIS_VERTICAL)), 53)      # 5300 pixels

    def test_scrolling_one_way_never_clicks_the_other_way(self):
        import random
        rng = random.Random(1)
        w, sent = make()
        total = 0.0
        for _ in range(2000):
            amount = rng.choice([0.5, 3, 17, 49.9, 50, 53, 100, 120, 250])
            total += amount
            w.scroll(0, -amount)
        got = clicks(sent, AXIS_VERTICAL)
        self.assertEqual(set(got), {-1})
        self.assertAlmostEqual(len(got), total / 100, delta=1)

    def test_turning_round_drops_what_was_left_over(self):
        w, sent = make()
        w.scroll(0, 40)                 # not a click yet
        w.scroll(0, -40)                # and back: nothing either way
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [])
        w.scroll(0, -20)                # 60 up in all
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [-1])

    def test_one_message_cannot_turn_the_wheel_without_limit(self):
        w, sent = make()
        w.scroll(1e12, -1e300)
        self.assertEqual(clicks(sent, AXIS_VERTICAL), [-1] * MAX_NOTCHES)
        self.assertEqual(clicks(sent, AXIS_HORIZONTAL), [1] * MAX_NOTCHES)

    def test_scroll_with_nothing_to_scroll_sends_nothing(self):
        w, sent = make()
        w.scroll(0, 0)
        w.scroll(None, None)
        w.scroll(0, 3)
        self.assertEqual(sent, [])


if __name__ == "__main__":
    unittest.main()
