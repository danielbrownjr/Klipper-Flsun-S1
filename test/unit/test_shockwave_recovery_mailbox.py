"""Single-reactor recovery protocol model. No runtime integration."""

from dataclasses import dataclass
import unittest


@dataclass
class RecoveryMailbox:
    pending: tuple | None = None
    stopped: bool = False
    result: str = "idle"

    def signal(self, stop, capture):
        if self.stopped:
            return
        self.stopped = True
        self.result = "inhibited"
        # Runtime still needs an independent emergency path if stop raises.
        stop()
        self.pending = tuple(capture())
        self.result = "queued"

    def take(self):
        """Hand off one snapshot to a separate synthetic writer."""
        snapshot, self.pending = self.pending, None
        if snapshot is not None:
            self.result = "writing"
        return snapshot

    def complete(self, succeeded):
        if self.result != "writing":
            raise ValueError("no checkpoint outstanding")
        self.result = "stored" if succeeded else "storage failed"


class MailboxTests(unittest.TestCase):
    def test_stop_precedes_capture_and_deferred_storage(self):
        model = RecoveryMailbox()
        events = []
        model.signal(lambda: events.append("stop"), lambda: (len(events), 65))
        model.signal(lambda: self.fail("duplicate stop"), lambda: ())
        self.assertEqual(model.take(), (1, 65))
        self.assertIsNone(model.take())
        model.complete(False)
        self.assertTrue(model.stopped)
        self.assertEqual(model.result, "storage failed")

    def test_partial_initialization_never_queues_checkpoint(self):
        model = RecoveryMailbox()
        def incomplete():
            raise KeyError("unavailable")
        with self.assertRaises(KeyError):
            model.signal(lambda: None, incomplete)
        self.assertIsNone(model.take())
        self.assertTrue(model.stopped)

    def test_delayed_completion_cannot_clear_latch(self):
        model = RecoveryMailbox()
        model.signal(lambda: None, lambda: (65,))
        model.take()
        model.complete(True)
        self.assertTrue(model.stopped)
        with self.assertRaises(ValueError):
            model.complete(False)
