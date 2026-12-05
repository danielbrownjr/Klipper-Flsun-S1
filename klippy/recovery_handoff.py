"""Research-only episode handoff. No runtime registration or hardware I/O."""

import logging
import math
import threading


class CommitFence:
    """Linearize permission immediately before an adapter's irreversible step.

    A successful claim is irrevocable. The adapter must put all preparation
    before claim(), and must never commit if claim() returns False.
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._state = "ready"

    def claim(self):
        with self._lock:
            if self._state != "ready":
                return False
            self._state = "claimed"
            return True

    def cancel(self):
        with self._lock:
            if self._state == "claimed":
                return "too late"
            self._state = "cancelled"
            return "cancelled"

    def status(self):
        with self._lock:
            return self._state


class AsyncCheckpointWriter:
    """Allow one worker. The injected storage adapter owns commit fencing."""

    def __init__(self, write_checkpoint):
        self._write = write_checkpoint
        self._lock = threading.Lock()
        self._status = self._worker = self._fence = None
        self._closed = False

    def status(self):
        with self._lock:
            return self._status

    def cancel(self):
        with self._lock:
            return self._fence.cancel() if self._fence is not None else "idle"

    def submit(self, episode, targets):
        if (type(episode) is not int or episode < 0 or type(targets) is not tuple
                or len(targets) != 3 or any(type(value) is not float
                or not math.isfinite(value) for value in targets)):
            raise ValueError("invalid recovery snapshot")
        with self._lock:
            if self._closed:
                return "closed"
            previous = self._status
            if previous is not None:
                if episode <= previous[0]:
                    return "stale"
                if previous[1] == "writing":
                    return "busy"
            self._status = (episode, "writing")
            self._worker = None
            self._fence = CommitFence()
            try:
                worker = threading.Thread(target=self._run,
                                          args=(episode, targets, self._fence),
                                          daemon=True)
                worker.start()
            except BaseException:
                self._status = (episode, "start failed")
                self._fence = None
                raise
            self._worker = worker
        return "accepted"

    def _run(self, episode, targets, fence):
        result = "failed"
        try:
            self._write(episode, targets, fence.claim)
            result = {"claimed": "stored", "cancelled": "cancelled",
                      "ready": "unfenced"}[fence.status()]
        except BaseException:
            logging.exception("Recovery worker failed")
        finally:
            with self._lock:
                self._status = (episode, result)

    def close(self, timeout):
        """Fence unclaimed work and join for at most timeout, off the reactor."""
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or timeout < 0:
            raise ValueError("invalid close timeout")
        with self._lock:
            self._closed = True
            fence = self._fence
            worker = self._worker
        if fence is not None:
            fence.cancel()
        if worker is None:
            return "closed"
        worker.join(timeout)
        return "busy" if worker.is_alive() else "closed"


class PowerLossHandoff:
    """Single-reactor owner with one latest snapshot awaiting explicit retry."""

    def __init__(self, writer):
        self._writer = writer
        self._last_episode = None
        self._cancelled = False
        self._pending = None

    def cancel(self, off):
        self._cancelled = True
        self._pending = None
        try:
            off()
        finally:
            outcome = self._writer.cancel()
        return outcome

    def retry(self):
        if self._pending is None:
            return "idle"
        outcome = self._writer.submit(*self._pending)
        if outcome != "busy":
            self._pending = None
        return outcome

    def signal(self, episode, enabled, read_targets, off):
        if enabled is False:
            return "disabled"
        if enabled is not True or type(episode) is not int or episode < 0:
            off()
            raise ValueError("recovery policy or episode is unavailable")
        if self._cancelled or (self._last_episode is not None and episode <= self._last_episode):
            off()
            return "cancelled" if self._cancelled else "stale"
        self._last_episode = episode
        try:
            # A trusted runtime adapter may only read three in-memory floats.
            targets = read_targets()
        finally:
            off()
        if (type(targets) is not tuple or len(targets) != 3
                or any(type(t) is not float or not math.isfinite(t) for t in targets)):
            raise ValueError("invalid pre-off targets")
        self._pending = (episode, targets)
        return self.retry()
