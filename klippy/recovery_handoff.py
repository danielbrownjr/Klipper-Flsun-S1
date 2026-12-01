"""Research-only power-loss handoff. No Klipper registration or hardware I/O."""

import threading


MAX_SNAPSHOT_BYTES = 4096


class AsyncCheckpointWriter:
    """One in-flight job. Caller supplies a storage-only writer."""

    def __init__(self, write_checkpoint):
        self._write = write_checkpoint
        self._lock = threading.Lock()
        self._status = None

    def status(self):
        with self._lock:
            return self._status

    def submit(self, episode, snapshot):
        if (type(episode) is not int or episode < 0 or type(snapshot) is not bytes
                or not 0 < len(snapshot) <= MAX_SNAPSHOT_BYTES):
            raise ValueError("invalid recovery snapshot")
        with self._lock:
            previous = self._status
            if previous is not None:
                if episode <= previous[0]:
                    return "stale"
                if previous[1] == "writing":
                    return "busy"
            self._status = (episode, "writing")
        worker = threading.Thread(target=self._run, args=(episode, snapshot), daemon=True)
        try:
            worker.start()
        except Exception:
            with self._lock:
                self._status = (episode, "start failed")
            raise
        return "accepted"

    def _run(self, episode, snapshot):
        result = "stored"
        try:
            self._write(episode, snapshot)
        except Exception:
            result = "failed"
        with self._lock:
            self._status = (episode, result)


class PowerLossHandoff:
    """Owned by one reactor. Episode IDs come from a future trusted event source."""

    def __init__(self, writer):
        self._writer = writer
        self._last_episode = None
        self._cancelled = False

    def cancel(self, off):
        self._cancelled = True
        off()

    def signal(self, episode, enabled, snapshot, off):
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
            # Only a bounded in-memory snapshot is permitted in this callback.
            data = snapshot()
        finally:
            off()
        return self._writer.submit(episode, data)
