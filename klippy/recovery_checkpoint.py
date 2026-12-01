"""Bounded single-writer recovery checkpoint storage, with no resume hook."""

import hashlib
import json
import math
import os
import stat
import threading

from . import atomic_file


MAX_BYTES = 4096
VERSION = 1


def _canonical(value):
    return json.dumps(value, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).encode("ascii")


def _unique_pairs(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate checkpoint key")
    return result


def _validate(record):
    if (type(record) is not dict or set(record) !=
            {"generation", "job", "offset", "targets"}):
        raise ValueError("invalid checkpoint fields")
    for key in ("generation", "offset"):
        if type(record[key]) is not int or not 0 <= record[key] < 2**63:
            raise ValueError("invalid checkpoint counter")
    job = record["job"]
    if (not isinstance(job, str) or not 0 < len(job) <= 255
            or job in (".", "..") or any(c in job for c in "/\\\0\r\n")):
        raise ValueError("job must be a basename")
    targets = record["targets"]
    if type(targets) is not list or len(targets) != 3:
        raise ValueError("invalid target array")
    for value in targets:
        if (type(value) not in (int, float)
                or not 0 <= value <= 1e6 or not math.isfinite(value)):
            raise ValueError("invalid descriptive target")


def _encode(current, previous):
    data = {"version": VERSION, "current": current, "previous": previous}
    payload = _canonical(data)
    envelope = hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload
    if len(envelope) > MAX_BYTES:
        raise ValueError("checkpoint exceeds byte limit")
    return envelope


def _decode(blob):
    if len(blob) > MAX_BYTES:
        raise ValueError("checkpoint exceeds byte limit")
    digest, newline, payload = blob.partition(b"\n")
    if not newline or hashlib.sha256(payload).hexdigest().encode() != digest:
        raise ValueError("checkpoint checksum mismatch")
    try:
        data = json.loads(payload, object_pairs_hook=_unique_pairs)
    except RecursionError as exc:
        raise ValueError("checkpoint nesting limit exceeded") from exc
    if (type(data) is not dict or set(data) != {"version", "current", "previous"}
            or type(data["version"]) is not int or data["version"] != VERSION):
        raise ValueError("invalid checkpoint version or envelope")
    current, previous = data["current"], data["previous"]
    _validate(current)
    if previous is not None:
        _validate(previous)
        if previous["generation"] >= current["generation"]:
            raise ValueError("invalid checkpoint order")
    return current, previous


class CheckpointStore:
    """Store two generations in a dedicated file. Never read or rewrite legacy state."""

    def __init__(self, filename):
        self.filename = filename
        self._lock = threading.Lock()
        self._data = None
        try:
            fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        except FileNotFoundError:
            return
        with os.fdopen(fd, "rb") as source:
            if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                raise OSError("checkpoint must be a regular file")
            self._data = source.read(MAX_BYTES + 1)
            _decode(self._data)

    def read(self):
        return (None, None) if self._data is None else _decode(self._data)

    def commit(self, record):
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("checkpoint writer busy")
        try:
            _validate(record)
            previous, _ = self.read()
            if previous is not None and record["generation"] <= previous["generation"]:
                raise ValueError("checkpoint generation must increase")
            immutable = _encode(record, previous)
            _decode(immutable)
            try:
                atomic_file.replace_text(self.filename,
                                         lambda stream: stream.write(immutable.decode("ascii")))
            except atomic_file.DurabilityUncertain:
                self._data = immutable
                raise
            self._data = immutable
        finally:
            self._lock.release()
