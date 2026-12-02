"""Offline regressions for the scorer; no desktop, capture or encoder required."""
import pathlib
import shutil
import tempfile
import unittest
from unittest.mock import patch

import numpy as np

import quality as q


class QualityTest(unittest.TestCase):
    def test_psnr_high_contrast_and_identical_pixels(self):
        for a, b, expected in ((16, 235, 1.32), (235, 16, 1.32), (0, 255, 0), (235, 235, 99)):
            value = q.mse(np.array([a], dtype=np.uint8), np.array([b], dtype=np.uint8))
            self.assertEqual(value, (a - b) ** 2)
            self.assertEqual(q.psnr(value), expected)

    def test_truncated_reference_is_not_a_complete_loop(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = pathlib.Path(tmp) / "short.y4m"
            path.write_bytes(b"YUV4MPEG2 W1920 H1080 F60:1 Ip A1:1 C420mpeg2\nFRAME\n")
            with self.assertRaisesRegex(ValueError, "240 complete reference frames"):
                q.Reference(path)

    def test_report_windows_are_not_run_percentiles(self):
        reports = [{"encoded": {"count": 1, "avg": 20, "p95": 20}},
                   {"encoded": {"count": 3, "avg": 4, "p95": 9}}]
        got = q.timings(reports)
        self.assertEqual(got["capture_to_encoded_avg_ms"], 8)
        self.assertEqual(got["capture_to_encoded_worst_window_p95_ms"], 20)
        self.assertIsNone(got["capture_to_handoff_avg_ms"])

    @unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "needs ffmpeg and ffprobe")
    def test_rotated_repeated_and_incomplete_loops(self):
        # Small real Y4M recordings, with production marker geometry and one frame per scene.
        w, h = 384, 40
        header = f"YUV4MPEG2 W{w} H{h} F60:1 Ip A1:1 C420mpeg2\n".encode()
        size = w * h * 3 // 2
        frames = []
        for n in range(3):
            frame = np.full(size, 128, dtype=np.uint8)
            y = frame[:w * h].reshape(h, w)
            y.fill(16)
            for i in range(11):
                if i == 10 or n & (1 << i):
                    y[:32, i * 32:(i + 1) * 32] = 235
            frames.append(frame)

        class Reference:
            count = len(frames)
            frame = staticmethod(frames.__getitem__)

        distorted = [frame.copy() for frame in frames]
        distorted[1][32 * w:w * h] = 235
        with tempfile.TemporaryDirectory() as tmp, patch.multiple(q, W=w, H=h, FRAME=size, PART=1), \
                patch.object(q.shutil, "which", return_value=None):  # exercise the optional-VMAF path
            work = pathlib.Path(tmp)

            def score(ids):
                path = work / "recording.y4m"
                path.write_bytes(header + b"".join(b"FRAME\n" + distorted[i].tobytes() for i in ids))
                return q.score(path, Reference(), work)

            one, two = score([0, 1, 2, 0, 0]), score([2, 0, 1, 1, 1, 1])
            for key in ("all", *q.PARTS):
                self.assertEqual(one[key], two[key])
            self.assertEqual(one["all"]["frames"], 3)
            self.assertLess(one["testsrc2"]["ssim_y"], one["grain"]["ssim_y"])
            self.assertEqual((two["matched"], two["repeats"], two["missing_frame_ids"]), (6, 3, []))
            self.assertFalse(two["vmaf_available"])
            missing = score([2, 0, 2])
            self.assertEqual(missing["missing_frame_ids"], [1])
            self.assertIsNone(missing["all"])


if __name__ == "__main__":
    unittest.main()
