#!/usr/bin/env python3
"""Unit tests for key_frames.py. Run: python3 test_key_frames.py"""
import unittest

from key_frames import ASK_AGAIN_SECONDS, MIN_GAP_SECONDS, KeyFrames


class KeyFramesTest(unittest.TestCase):
    def test_first_request_goes_through(self):
        keys = KeyFrames()
        self.assertTrue(keys.want(0.0))

    def test_a_loss_cured_by_a_key_frame_on_its_way_asks_nothing(self):
        keys = KeyFrames()
        keys.on_sent(10, True, 1.0)
        self.assertFalse(keys.want(1.1, lost_id=9))     # frame 9 lost; key frame 10 already sent
        self.assertTrue(keys.want(1.5, lost_id=11))     # a loss after the key frame needs another

    def test_the_same_loss_asked_twice_is_one_request(self):
        keys = KeyFrames()
        self.assertTrue(keys.want(0.0, lost_id=5))      # by datagram
        self.assertFalse(keys.want(0.01, lost_id=5))    # and over the WebSocket
        self.assertFalse(keys.want(0.02))               # flow control after a skip
        self.assertTrue(keys.want(ASK_AGAIN_SECONDS + 0.1))   # the encoder never sent one: ask again

    def test_too_soon_after_a_key_frame_is_kept_not_lost(self):
        keys = KeyFrames()
        keys.on_sent(1, True, 0.0, send_s=0.5)          # a key frame that takes 0.5 s on this link
        self.assertFalse(keys.want(0.1, lost_id=2))
        self.assertFalse(keys.due(0.3))
        self.assertTrue(keys.due(0.51))                 # granted once the first has had time to arrive
        self.assertFalse(keys.due(0.6))                 # once

    def test_a_key_frame_the_encoder_made_itself_clears_a_kept_request(self):
        keys = KeyFrames()
        keys.on_sent(1, True, 0.0)
        self.assertFalse(keys.want(MIN_GAP_SECONDS / 2, lost_id=2))
        keys.on_sent(3, True, MIN_GAP_SECONDS)          # a restart's key frame
        self.assertFalse(keys.due(1.0))

    def test_a_key_frame_skipped_does_not_block_the_next_request(self):
        keys = KeyFrames()
        self.assertTrue(keys.want(0.0))
        keys.on_skipped(True)                      # the key frame asked for was left out by flow control
        self.assertTrue(keys.want(0.1))            # not "already on its way"

    def test_the_gap_after_a_key_frame_is_at_most_a_second(self):
        keys = KeyFrames()
        keys.on_sent(1, True, 0.0, send_s=30.0)   # a big key frame at a link rate a stall made tiny
        self.assertFalse(keys.want(0.5))
        self.assertTrue(keys.due(1.05))


if __name__ == "__main__":
    unittest.main(verbosity=2)
