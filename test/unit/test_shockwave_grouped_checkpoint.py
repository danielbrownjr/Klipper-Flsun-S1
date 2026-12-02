"""Test grouped writes, recovery compatibility and transactional fault semantics."""

import os
import hashlib
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from klippy import atomic_file, recovery_checkpoint


def record(generation):
    return dict(generation=generation, job="example.gcode", offset=20, targets=[1, 2, 3])


class CheckpointTests(unittest.TestCase):
    def setUp(self):
        scratch = TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.path = Path(scratch.name) / "recovery.json"
        self.store = recovery_checkpoint.CheckpointStore(self.path)

    def test_restart_and_previous_generation_with_mutable_caller(self):
        first = record(1)
        self.store.commit(first)
        first["targets"][0] = 100
        self.store.commit(record(2))
        self.store.commit(record(3))
        self.assertEqual(recovery_checkpoint.CheckpointStore(self.path).read(),
                         (record(3), record(2)))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)

    def test_before_replace_failure_keeps_group(self):
        self.store.commit(record(1))
        with patch.object(os, "replace", side_effect=OSError("injected")):
            with self.assertRaises(OSError):
                self.store.commit(record(2))
        self.assertEqual(self.store.read(), (record(1), None))
        self.assertEqual(recovery_checkpoint.CheckpointStore(self.path).read(),
                         (record(1), None))

    def test_directory_sync_failure_reconciles_visible_data(self):
        self.store.commit(record(1))
        sync = os.fsync

        def fail_dir(fd):
            if os.path.isdir(f"/proc/self/fd/{fd}"):
                raise OSError("injected")
            sync(fd)

        with patch.object(os, "fsync", side_effect=fail_dir), self.assertRaises(
                atomic_file.DurabilityUncertain):
            self.store.commit(record(2))
        self.assertEqual(self.store.read(), (record(2), record(1)))
        self.assertEqual(recovery_checkpoint.CheckpointStore(self.path).read(),
                         self.store.read())

    def test_bad_state_and_link_refused_legacy_file_untouched(self):
        legacy = self.path.with_suffix(".cfg")
        legacy.write_text("[Variables]\nwas_interrupted = True\n")
        self.path.write_bytes(b"truncated")
        with self.assertRaises(ValueError):
            recovery_checkpoint.CheckpointStore(self.path)
        self.path.unlink()
        self.path.symlink_to(legacy)
        with self.assertRaises(OSError):
            recovery_checkpoint.CheckpointStore(self.path)
        self.assertIn("was_interrupted", legacy.read_text())

    def test_stale_generation_and_reentry_are_rejected(self):
        self.store.commit(record(2))
        with self.assertRaises(ValueError):
            self.store.commit(record(1))
        write = atomic_file.replace_text
        def reenter(*args):
            with self.assertRaisesRegex(RuntimeError, "busy"):
                self.store.commit(record(4))
            write(*args)
        with patch.object(atomic_file, "replace_text", side_effect=reenter):
            self.store.commit(record(3))
        self.assertEqual(self.store.read(), (record(3), record(2)))

    def test_malformed_job_and_targets_rejected(self):
        for bad in (dict(record(1), job="../victim"), dict(record(1), targets=[1, 2, float("inf")])):
            with self.assertRaises(ValueError):
                self.store.commit(bad)
        self.assertFalse(self.path.exists())

    def test_disk_mode_preserved_and_reads_do_not_expose_cache(self):
        self.store.commit(record(1))
        self.path.chmod(0o640)
        current, _ = self.store.read()
        current["targets"].clear()
        self.store.commit(record(2))
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(self.store.read(), (record(2), record(1)))

    def test_excessive_file_rejected_on_reopen(self):
        self.path.write_bytes(b"x" * (recovery_checkpoint.MAX_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "byte limit"):
            recovery_checkpoint.CheckpointStore(self.path)

    def test_legacy_import_namespace(self):
        root = Path(__file__).resolve().parents[2]
        subprocess.run([sys.executable, "-c", "import recovery_checkpoint"],
                       cwd=root / "klippy", timeout=5, check=True)

    def test_nonregular_descriptor_is_closed_on_every_attempt(self):
        self.path.mkdir()
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            with self.assertRaises(OSError):
                recovery_checkpoint.CheckpointStore(self.path)
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_checksum_schema_and_order_are_independent_gates(self):
        self.store.commit(record(1))
        original = self.path.read_bytes()
        checksum, raw = original.split(b"\n", 1)
        stale_digest = checksum + b"\n" + raw.replace(b"example", b"another")
        with self.assertRaisesRegex(ValueError, "checksum"):
            recovery_checkpoint._decode(stale_digest)

        def checked(payload):
            return hashlib.sha256(payload).hexdigest().encode() + b"\n" + payload

        bad_payloads = [
            (raw.replace(b'"version":1', b'"version":2'), "version"),
            (raw.replace(b'"previous":null', b'"previous":null,"extra":0'), "envelope"),
            (raw.replace(b'"previous":null', b'"previous":' +
                         recovery_checkpoint._canonical(record(2))), "order"),
            (raw.replace(b'"generation":1', b'"generation":1,"generation":1'), "duplicate"),
            (raw.replace(b'"offset":20', b'"offset":true'), "counter"),
        ]
        for payload, expected in bad_payloads:
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, expected):
                recovery_checkpoint._decode(checked(payload))
