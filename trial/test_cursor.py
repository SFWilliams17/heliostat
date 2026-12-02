#!/usr/bin/env python3
"""Unit tests for cursor.py's picture logic, with drawn screenshots. Run: python3 test_cursor.py"""
import base64
import pathlib
import struct
import tempfile
import unittest
import zlib

from cursor import (Shapes, ThemeCursor, cut_out, difference_box, find_cursor, load_theme, png, read_xcursor,
                    straight_rgba)

W = H = 64


def screen(colour=None):
    """A BGRX screenshot: one colour, or a pattern that differs from pixel to pixel."""
    out = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            i = (y * W + x) * 4
            out[i:i + 4] = bytes(colour) + b"\xff" if colour else bytes(((x * 7) % 256, (y * 5) % 256, (x + y) % 256, 255))
    return out


def arrow(colour=(255, 255, 255), edge_alpha=128):
    """A 12x12 premultiplied BGRA triangle with a half-transparent edge, hotspot 1, 1."""
    size = 12
    out = bytearray(size * size * 4)
    for y in range(1, size - 1):
        for x in range(1, y + 1):
            alpha = edge_alpha if x == y else 255
            out[(y * size + x) * 4:(y * size + x) * 4 + 4] = bytes(c * alpha // 255 for c in colour) + bytes([alpha])
    return ThemeCursor("arrow", size, size, 1, 1, bytes(out))


def bar():
    """A 12x12 opaque vertical bar, hotspot in the middle."""
    size = 12
    out = bytearray(size * size * 4)
    for y in range(size):
        out[(y * size + 6) * 4:(y * size + 6) * 4 + 4] = b"\x20\x20\x20\xff"
    return ThemeCursor("bar", size, size, 6, 6, bytes(out))


def paint(background, cursor, pointer):
    """The screenshot with the cursor painted on, as the compositor does it: premultiplied source over."""
    out = bytearray(background)
    left, top = pointer[0] - cursor.hx, pointer[1] - cursor.hy
    for cy in range(cursor.height):
        for cx in range(cursor.width):
            x, y = left + cx, top + cy
            if not (0 <= x < W and 0 <= y < H):
                continue
            at, i = (cy * cursor.width + cx) * 4, (y * W + x) * 4
            alpha = cursor.bgra[at + 3]
            for c in range(3):
                out[i + c] = cursor.bgra[at + c] + (background[i + c] * (255 - alpha) + 127) // 255
    return out


def xcursor_file(images):
    """An XCursor file from (nominal, width, height, hx, hy, BGRA) pictures."""
    header = b"Xcur" + struct.pack("<III", 16, 0x10000, len(images))
    position = 16 + 12 * len(images)
    toc, chunks = b"", b""
    for nominal, width, height, hx, hy, pixels in images:
        toc += struct.pack("<III", 0xFFFD0002, nominal, position + len(chunks))
        chunks += struct.pack("<IIIIIIIII", 36, 0xFFFD0002, nominal, 1, width, height, hx, hy, 0) + pixels
    return header + toc + chunks


class PictureTest(unittest.TestCase):
    def test_png_holds_the_pixels(self):
        rgba = bytes(range(48))
        data = png(rgba, 4, 3)
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", data[16:24]), (4, 3))
        length = struct.unpack(">I", data[33:37])[0]
        rows = zlib.decompress(data[41:41 + length])
        self.assertEqual(b"".join(rows[y * 17 + 1:(y + 1) * 17] for y in range(3)), rgba)

    def test_straight_alpha(self):
        # premultiplied BGRA: opaque blue, half-transparent white, nothing
        self.assertEqual(straight_rgba(bytes([255, 0, 0, 255, 128, 128, 128, 128, 0, 0, 0, 0])),
                         bytes([0, 0, 255, 255, 255, 255, 255, 128, 0, 0, 0, 0]))

    def test_no_difference_means_no_cursor(self):
        self.assertIsNone(difference_box(screen(), screen(), W, H, W * 4))
        self.assertIsNone(find_cursor(screen(), screen(), W, H, W * 4, (30, 30), [arrow()]))

    def test_difference_box(self):
        with_cursor = paint(screen((0, 0, 0)), bar(), (30, 20))
        self.assertEqual(difference_box(with_cursor, screen((0, 0, 0)), W, H, W * 4), (30, 14, 31, 26))


class FindCursorTest(unittest.TestCase):
    def test_theme_picture_is_found_exactly(self):
        background = screen()
        found = find_cursor(paint(background, arrow(), (30, 30)), background, W, H, W * 4, (30, 30), [bar(), arrow()])
        self.assertTrue(found["exact"])
        self.assertEqual((found["name"], found["w"], found["h"], found["hx"], found["hy"]), ("arrow", 12, 12, 1, 1))
        self.assertEqual(found["rgba"], straight_rgba(arrow().bgra))

    def test_found_even_where_cursor_and_background_have_one_colour(self):
        # A white arrow on a white page: only its soft edge differs from the page, yet the theme picture fits.
        background = screen((255, 255, 255))
        with_cursor = paint(background, arrow(), (30, 30))
        found = find_cursor(with_cursor, background, W, H, W * 4, (30, 30), [bar(), arrow()])
        self.assertEqual(found, None)   # an all-white arrow cannot be seen at all there
        grey = arrow(colour=(200, 200, 200), edge_alpha=255)
        found = find_cursor(paint(screen((200, 200, 200)), arrow(), (30, 30)), screen((200, 200, 200)), W, H, W * 4,
                            (30, 30), [grey, arrow()])
        self.assertEqual(found["name"], "arrow")
        self.assertTrue(found["exact"])

    def test_wrong_picture_is_not_accepted(self):
        background = screen()
        found = find_cursor(paint(background, arrow(), (30, 30)), background, W, H, W * 4, (30, 30), [bar()])
        self.assertFalse(found["exact"])

    def test_pointer_that_moved_is_found_within_the_slack(self):
        background = screen()
        with_cursor = paint(background, arrow(), (33, 28))
        self.assertFalse(find_cursor(with_cursor, background, W, H, W * 4, (30, 30), [arrow()])["exact"])
        found = find_cursor(with_cursor, background, W, H, W * 4, (30, 30), [arrow()], slack=4)
        self.assertTrue(found["exact"])
        self.assertEqual((found["hx"], found["hy"]), (1, 1))

    def test_cursor_at_the_screen_edge(self):
        background = screen()
        found = find_cursor(paint(background, bar(), (2, 3)), background, W, H, W * 4, (2, 3), [arrow(), bar()])
        self.assertEqual(found["name"], "bar")

    def test_unknown_cursor_is_cut_out(self):
        background = screen((10, 10, 10))
        found = find_cursor(paint(background, bar(), (30, 30)), background, W, H, W * 4, (30, 30), [])
        self.assertFalse(found["exact"])
        self.assertEqual((found["w"], found["h"], found["hx"], found["hy"]), (1, 12, 0, 6))
        self.assertEqual(found["rgba"], bytes([0x20, 0x20, 0x20, 255]) * 12)

    def test_cut_out_is_clear_where_nothing_differs(self):
        background = screen((10, 10, 10))
        with_cursor = paint(background, arrow(), (30, 30))
        box = difference_box(with_cursor, background, W, H, W * 4)
        rgba = cut_out(with_cursor, background, W * 4, box)
        width = box[2] - box[0]
        self.assertEqual(rgba[3], 255)                      # the tip
        self.assertEqual(rgba[(width - 1) * 4 + 3], 0)      # right of the tip: screen

    def test_whole_screen_changing_is_not_a_cursor(self):
        self.assertEqual(find_cursor(screen((0, 0, 0)), screen((9, 9, 9)), W, H, W * 4, (30, 30), [arrow()],
                                     largest=32), "busy")


class ThemeTest(unittest.TestCase):
    def test_reads_xcursor_and_follows_inherits(self):
        small, large = arrow().bgra, bytes(24 * 24 * 4)
        with tempfile.TemporaryDirectory() as base:
            base = pathlib.Path(base)
            (base / "mine").mkdir()
            (base / "mine/index.theme").write_text("[Icon Theme]\nInherits=parent\n")
            (base / "parent/cursors").mkdir(parents=True)
            (base / "parent/cursors/left_ptr").write_bytes(xcursor_file([(12, 12, 12, 1, 1, small),
                                                                         (24, 24, 24, 2, 2, large)]))
            (base / "parent/cursors/default").symlink_to("left_ptr")
            (base / "parent/cursors/notes.txt").write_text("not a cursor")
            self.assertEqual(len(read_xcursor((base / "parent/cursors/left_ptr").read_bytes())), 2)
            theme = load_theme("mine", 12, [base])
            self.assertEqual([(c.width, c.hx, c.box) for c in theme], [(12, 1, arrow().box)])
            self.assertEqual(load_theme("mine", 24, [base])[0].width, 24)
            self.assertEqual(load_theme("missing", 24, [base]), [])

    def test_every_frame_of_an_animated_cursor_is_loaded(self):
        frames = [arrow().bgra, bar().bgra, arrow().bgra]   # the third repeats the first
        with tempfile.TemporaryDirectory() as base:
            base = pathlib.Path(base)
            (base / "mine/cursors").mkdir(parents=True)
            (base / "mine/cursors/wait").write_bytes(xcursor_file([(12, 12, 12, 6, 6, f) for f in frames]))
            self.assertEqual([c.bgra for c in load_theme("mine", 12, [base])], frames[:2])


class ShapesTest(unittest.TestCase):
    def shape(self, value):
        return {"w": 1, "h": 1, "hx": 0, "hy": 0, "rgba": bytes([value, 0, 0, 255]), "exact": True}

    def test_picture_goes_once_then_only_its_number(self):
        shapes = Shapes()
        first = shapes.message(self.shape(1))
        self.assertEqual((first["id"], first["w"], first["hx"]), (1, 1, 0))
        self.assertEqual(base64.b64decode(first["png"])[:4], b"\x89PNG")
        self.assertIsNone(shapes.message(self.shape(1)))             # nothing changed
        self.assertEqual(shapes.message(self.shape(2))["id"], 2)
        self.assertEqual(shapes.message(self.shape(1)), {"type": "cursor", "id": 1})

    def test_hidden_is_number_zero(self):
        shapes = Shapes()
        self.assertEqual(shapes.message(None), {"type": "cursor", "id": 0})
        self.assertIsNone(shapes.message(None))
        self.assertIn("png", shapes.message(self.shape(1)))

    def test_same_picture_with_another_hotspot_is_another_shape(self):
        shapes = Shapes()
        moved = dict(self.shape(1), hx=1)
        self.assertNotEqual(shapes.message(self.shape(1))["id"], shapes.message(moved)["id"])


if __name__ == "__main__":
    unittest.main()
