#!/usr/bin/env python3
"""Runs test_audio_page.mjs, the tests of audio.js and audio-worklet.js under node, with the Python suite."""
import pathlib
import shutil
import subprocess
import unittest


@unittest.skipUnless(shutil.which("node"), "needs node")
class AudioPageTest(unittest.TestCase):
    def test_node_suite(self):
        script = pathlib.Path(__file__).with_suffix(".mjs")
        done = subprocess.run(["node", "--test", str(script)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stdout[-6000:] + done.stderr[-2000:])


if __name__ == "__main__":
    unittest.main()
