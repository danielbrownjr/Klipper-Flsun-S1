"""Drive failure and cancellation boundaries with an inert storage adapter."""

import threading
import time
import unittest
from unittest.mock import patch

from klippy.recovery_handoff import AsyncCheckpointWriter, PowerLossHandoff


VALUES = (10., 20., 30.)


class HandoffTests(unittest.TestCase):
    def setUp(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.saved = []
        self.off_calls = 0
        self.error = None

        def store(episode, values, claim):
            self.started.set()
            if not self.release.wait(2):
                raise RuntimeError("fixture timed out")
            if self.error:
                raise self.error
            if claim():
                self.saved.append((episode, values))

        self.writer = AsyncCheckpointWriter(store)
        self.handoff = PowerLossHandoff(self.writer)
        self.addCleanup(self.writer.close, .5)
        self.addCleanup(self.release.set)

    def off(self):
        self.off_calls += 1

    def signal(self, episode, values=VALUES):
        return self.handoff.signal(episode, True, lambda: values, self.off)

    def wait_result(self, expected):
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            if self.writer.status() == expected:
                return
            time.sleep(.001)
        self.assertEqual(self.writer.status(), expected)

    def test_blocked_worker_retains_only_latest_for_retry(self):
        self.assertEqual(self.signal(1), "accepted")
        self.assertEqual(self.off_calls, 1)
        self.assertTrue(self.started.wait(2))
        self.assertEqual(self.signal(1), "stale")
        self.assertEqual(self.signal(2), "busy")
        self.assertEqual(self.signal(3), "busy")
        self.release.set()
        self.wait_result((1, "stored"))
        self.assertEqual(self.handoff.retry(), "accepted")
        self.wait_result((3, "stored"))
        self.assertEqual(self.saved, [(1, VALUES), (3, VALUES)])
        self.assertEqual(self.writer.submit(3, VALUES), "stale")

    def test_cancel_before_commit_fences_work_and_pending_retry(self):
        self.signal(1)
        self.assertTrue(self.started.wait(2))
        self.assertEqual(self.signal(2), "busy")
        self.assertEqual(self.handoff.cancel(self.off), "cancelled")
        self.release.set()
        self.wait_result((1, "cancelled"))
        self.assertEqual(self.handoff.retry(), "idle")
        self.assertEqual(self.saved, [])
        self.assertEqual(self.signal(3), "cancelled")

    def test_cancel_after_claim_reports_too_late(self):
        claimed = threading.Event()
        def store(episode, values, claim):
            if claim():
                claimed.set()
                self.release.wait(2)
        writer = AsyncCheckpointWriter(store)
        self.addCleanup(writer.close, .5)
        writer.submit(1, VALUES)
        self.assertTrue(claimed.wait(2))
        self.assertEqual(writer.cancel(), "too late")
        self.assertEqual(writer.close(0), "busy")
        self.release.set()
        self.assertEqual(writer.close(.5), "closed")
        self.assertEqual(writer.status(), (1, "stored"))
        self.assertEqual(writer.submit(2, VALUES), "closed")

    def test_worker_base_exception_sets_terminal_status(self):
        self.error = SystemExit("fixture")
        self.signal(1)
        self.release.set()
        self.wait_result((1, "failed"))
        self.assertEqual(self.signal(2), "accepted")
        self.wait_result((2, "failed"))

    def test_constructor_and_start_failure_do_not_wedge(self):
        with patch("threading.Thread", side_effect=RuntimeError("constructor")):
            with self.assertRaises(RuntimeError):
                self.signal(1)
        self.assertEqual(self.writer.status(), (1, "start failed"))
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("start")):
            with self.assertRaises(RuntimeError):
                self.signal(2)
        self.assertEqual(self.writer.status(), (2, "start failed"))
        self.release.set()
        self.assertEqual(self.signal(3), "accepted")
        self.wait_result((3, "stored"))

    def test_explicit_disable_and_unknown_policy(self):
        for enabled in (False, None):
            if enabled is False:
                self.assertEqual(self.handoff.signal(1, enabled, self.fail, self.off),
                                 "disabled")
            else:
                with self.assertRaises(ValueError):
                    self.handoff.signal(1, enabled, self.fail, self.off)
        self.assertEqual(self.off_calls, 1)

    def test_preoff_capture_and_invalid_or_failed_snapshot(self):
        previous = list(VALUES)
        def off():
            previous[:] = [0., 0., 0.]
        self.handoff.signal(1, True, lambda: tuple(previous), off)
        self.assertEqual(previous, [0., 0., 0.])
        self.release.set()
        self.wait_result((1, "stored"))
        self.assertEqual(self.saved, [(1, VALUES)])
        with self.assertRaises(ValueError):
            self.signal(2, [1., 2., 3.])
        def missing():
            raise KeyError("unavailable")
        with self.assertRaises(KeyError):
            self.handoff.signal(3, True, missing, self.off)
        self.assertEqual(self.off_calls, 2)
        self.assertEqual(self.writer.status(), (1, "stored"))

    def test_off_failure_never_admits_write(self):
        def off():
            raise OSError("target failure")
        with self.assertRaises(OSError):
            self.handoff.signal(1, True, lambda: VALUES, off)
        self.assertIsNone(self.writer.status())
