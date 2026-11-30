# Host-only regression tests for the asynchronous Klipper file logger.
import contextlib
import errno
import io
import logging
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest import mock

from klippy import queuelogger


class QueueListenerTest(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enter_tempdir())
        self.path = self.directory / 'klippy.log'
        self.limit = 512
        self.addCleanup(mock.patch.stopall)
        mock.patch.object(queuelogger, 'MAX_LOG_BYTES', self.limit,
                          create=True).start()
        self.now = int(time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1)))
        mock.patch.object(queuelogger.time, 'time',
                          side_effect=lambda: self.now).start()
        self.listener = None
        self.addCleanup(self.stop)

    def enter_tempdir(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        return directory.name

    def start(self):
        self.listener = queuelogger.QueueListener(self.path)
        self.handler = queuelogger.QueueHandler(self.listener.bg_queue)

    def stop(self):
        if self.listener is not None:
            self.listener.stop()
            self.listener.close()
            self.listener = None

    def record(self, text):
        return logging.LogRecord('test', logging.INFO, __file__, 0, text,
                                 (), None)

    def emit(self, text):
        self.listener.handle(self.record(text))

    def archives(self):
        return sorted(self.directory.glob('klippy.log.*'))

    def test_rolls_at_encoded_byte_boundary(self):
        self.start()
        self.emit('é' * 255 + 'x')
        self.assertEqual(self.path.stat().st_size, self.limit)
        self.emit('after boundary')
        names = self.archives()
        self.assertEqual(len(names), 1)
        self.assertEqual(names[0].read_text(encoding='utf-8'),
                         'é' * 255 + 'x\n')
        self.assertIn(b'after boundary\n', self.path.read_bytes())

    def test_oversized_utf8_and_rollover_header(self):
        self.start()
        self.listener.set_rollover_info('config', '設定' * 300)
        self.emit('initial')
        self.emit('🙂' * 600)
        data = self.path.read_bytes()
        data.decode('utf-8')
        self.assertLessEqual(len(data), self.limit)
        self.assertLessEqual(len(data.splitlines(keepends=True)[0]), 128)
        self.assertEqual(data.count(b'[truncated]'), 2)
        self.assertIn(b'Log rollover', data)
        self.assertEqual(len(self.archives()), 1)

    def test_midnight_forced_and_collision(self):
        self.start()
        self.emit('before midnight')
        first_deadline = self.listener.rolloverAt
        self.now = first_deadline
        self.emit('after midnight')
        symlink = self.directory / ('klippy.log.'
                                   + time.strftime('%Y-%m-%d',
                                                   time.localtime(self.now))
                                   + '.00000002')
        symlink.symlink_to('absent')
        self.listener.doRollover()
        self.emit('after forced')
        archives = [p for p in self.archives() if not p.is_symlink()]
        self.assertEqual(len(archives), 2)
        self.assertTrue(archives[1].name.endswith('.00000003'))
        self.assertIn(b'before midnight', archives[0].read_bytes())
        self.assertIn(b'after midnight', archives[1].read_bytes())
        self.assertTrue(symlink.is_symlink())
        self.assertGreater(self.listener.rolloverAt, self.now)

    def test_restart_retains_latest_and_protects_legacy_evidence(self):
        oversized = self.directory / 'klippy.log.2020-01-01'
        oversized.write_bytes(b'x' * (self.limit + 1))
        self.path.write_bytes(b'a' * (self.limit + 2))
        small_legacy = self.directory / 'klippy.log.2020-01-02'
        small_legacy.write_bytes(b'old')
        unrelated = self.directory / 'klippy.log.not-an-archive'
        unrelated.write_bytes(b'keep')
        self.start()
        for index in range(5):
            self.emit('%02d' % index + 'x' * 400)
        self.stop()
        self.start()
        for index in range(5, 10):
            self.emit('%02d' % index + 'x' * 400)
        managed = [p for p in self.archives() if p != unrelated
                   and p.stat().st_size <= self.limit]
        self.assertEqual(len(managed), 5)
        for index, path in enumerate(managed, start=4):
            self.assertIn(('%02d' % index).encode() + b'x' * 25,
                          path.read_bytes())
        self.assertIn(b'09' + b'x' * 25, self.path.read_bytes())
        self.assertLessEqual(sum(p.stat().st_size for p in managed
                                 + [self.path]), self.limit * 6)
        self.assertEqual(oversized.read_bytes(), b'x' * (self.limit + 1))
        self.assertFalse(small_legacy.exists())
        self.assertEqual(unrelated.read_bytes(), b'keep')
        self.assertIn(b'a' * (self.limit + 2),
                      [p.read_bytes() for p in self.archives()])

    def test_restart_prunes_excess_small_archives_before_writing(self):
        for index in range(1, 8):
            (self.directory / ('klippy.log.2020-01-%02d' % index)
             ).write_bytes(b'old')
        self.start()
        self.emit('new')
        self.assertEqual([p.name for p in self.archives()],
                         ['klippy.log.2020-01-%02d' % i
                          for i in range(3, 8)])

    def test_recovers_after_open_failure_during_rollover(self):
        self.start()
        self.emit('archived')
        with contextlib.redirect_stderr(io.StringIO()) as stderr:
            with mock.patch.object(self.listener, '_open', side_effect=
                                   OSError(errno.ENOSPC, 'open failed')):
                self.emit('x' * self.limit)
        self.assertIn('open failed', stderr.getvalue())
        self.assertFalse(self.path.exists())
        self.emit('reopened')
        self.assertEqual(len(self.archives()), 1)
        self.assertEqual(self.archives()[0].read_bytes(), b'archived\n')
        self.assertEqual(self.path.read_bytes(), b'reopened\n')

    def test_production_budget_with_sparse_archives(self):
        limit = 32 * 1024 * 1024
        for index in range(1, 6):
            path = self.directory / ('klippy.log.2020-01-%02d' % index)
            with path.open('wb') as stream:
                stream.truncate(limit)
        with self.path.open('wb') as stream:
            stream.truncate(limit)
        with mock.patch.object(queuelogger, 'MAX_LOG_BYTES', limit):
            self.start()
            self.emit('new')
            files = self.archives() + [self.path]
            self.assertEqual(len(files), 6)
            self.assertLessEqual(max(p.stat().st_size for p in files), limit)
            self.assertLessEqual(sum(p.stat().st_size for p in files),
                                 192 * 1024 * 1024)
            self.assertIn(b'new\n', self.path.read_bytes())

    def test_short_writes_are_completed(self):
        self.start()
        stream = self.listener.stream
        wrapped = mock.Mock(wraps=stream)
        wrapped.write.side_effect = lambda data: stream.write(data[:3])
        with mock.patch.object(self.listener, 'stream', wrapped):
            self.emit('é' * 10)
        self.assertGreater(wrapped.write.call_count, 1)
        self.assertEqual(self.path.read_text(encoding='utf-8'), 'é' * 10 + '\n')

    def test_writer_errors_preserve_logs_and_allow_recovery(self):
        self.start()
        self.emit('original')
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with mock.patch.object(self.listener, 'rotate', side_effect=
                                   OSError(errno.EACCES, 'rename denied')):
                self.emit('x' * self.limit)
            self.assertEqual(self.path.read_bytes(), b'original\n')
            with mock.patch.object(self.listener, '_write', side_effect=
                                   OSError(errno.ENOSPC, 'disk full')):
                self.emit('cannot write')
        self.assertIn('rename denied', stderr.getvalue())
        self.assertIn('disk full', stderr.getvalue())
        self.emit('recovered')
        self.assertEqual(self.path.read_bytes(), b'original\nrecovered\n')

    def test_producer_progress_and_shutdown(self):
        self.start()
        entered = threading.Event()
        release = threading.Event()
        produced = threading.Event()
        write = self.listener._write

        def blocked_write(*args):
            entered.set()
            if not release.wait(5):
                raise TimeoutError('Test did not release writer')
            return write(*args)

        def produce():
            self.handler.handle(self.record('second'))
            produced.set()

        with mock.patch.object(self.listener, '_write', blocked_write):
            worker = None
            try:
                self.handler.handle(self.record('first'))
                self.assertTrue(entered.wait(2))
                worker = threading.Thread(target=produce)
                worker.start()
                self.assertTrue(produced.wait(2))
            finally:
                release.set()
                if worker is not None:
                    worker.join(5)
            listener = self.listener
            self.stop()
        self.assertFalse(listener.bg_thread.is_alive())
        self.assertIsNone(listener.stream)
        self.assertEqual(self.path.read_bytes(), b'first\nsecond\n')


if __name__ == '__main__':
    unittest.main()
