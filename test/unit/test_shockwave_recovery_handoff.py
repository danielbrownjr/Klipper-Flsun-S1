"""Test research handoff with an inert latch and truthful worker failpoints."""

import threading
import time
import unittest

from klippy.recovery_handoff import AsyncCheckpointWriter, PowerLossHandoff


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.addCleanup(self.release.set)
        self.saved = []
        self.off_calls = 0

        def store(episode, data):
            self.saved.append((episode, data))
            self.started.set()
            if not self.release.wait(2):
                raise RuntimeError("fixture timed out")
            if data == b"fail":
                raise OSError("storage")

        self.writer = AsyncCheckpointWriter(store)
        self.handoff = PowerLossHandoff(self.writer)

    def off(self):
        self.off_calls += 1

    def wait_result(self, expected):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.writer.status() == expected:
                return
            time.sleep(.001)
        self.assertEqual(self.writer.status(), expected)

    def test_blocked_writer_does_not_hold_signal_or_admit_second_job(self):
        def capture():
            self.assertEqual(self.off_calls, 0)
            return b"original"
        self.assertEqual(self.handoff.signal(1, True, capture, self.off), "accepted")
        self.assertEqual(self.off_calls, 1)
        self.assertTrue(self.started.wait(2))
        self.assertEqual(self.handoff.signal(1, True, lambda: self.fail(), self.off), "stale")
        self.assertEqual(self.handoff.signal(2, True, lambda: b"other", self.off), "busy")
        self.release.set()
        self.wait_result((1, "stored"))
        self.assertEqual(self.saved, [(1, b"original")])

    def test_storage_failure_and_cancellation_cannot_reenable(self):
        self.handoff.signal(1, True, lambda: b"fail", self.off)
        self.handoff.cancel(self.off)
        self.release.set()
        self.wait_result((1, "failed"))
        self.assertEqual(self.handoff.signal(2, True, lambda: self.fail(), self.off), "cancelled")
        self.assertEqual(self.off_calls, 3)

    def test_disabled_and_partial_initialization(self):
        self.assertEqual(self.handoff.signal(1, False, lambda: self.fail(), self.off), "disabled")
        self.assertEqual(self.off_calls, 0)
        def missing():
            raise KeyError("unavailable")
        with self.assertRaises(KeyError):
            self.handoff.signal(2, True, missing, self.off)
        self.assertEqual(self.off_calls, 1)
        self.assertIsNone(self.writer.status())
        with self.assertRaises(ValueError):
            self.handoff.signal(3, True, lambda: bytearray(b"mutable"), self.off)
        self.assertEqual(self.off_calls, 2)

    def test_off_failure_never_admits_checkpoint(self):
        def off_failure():
            raise OSError("target failure")
        with self.assertRaises(OSError):
            self.handoff.signal(1, True, lambda: b"pending", off_failure)
        self.assertIsNone(self.writer.status())
