# Code to implement asynchronous logging from a background thread
#
# Copyright (C) 2016-2019  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import datetime, logging, logging.handlers, os, queue, re, stat, sys, threading, time

MAX_LOG_BYTES = 32 * 1024 * 1024
LOG_BACKUPS = 5
TRUNCATED = b" [truncated]\n"
ARCHIVE_SUFFIX = re.compile(r"(\d{4}-\d{2}-\d{2})(?:\.(\d{8,}))?")

# Class to forward all messages through a queue to a background thread
class QueueHandler(logging.Handler):
    def __init__(self, queue):
        logging.Handler.__init__(self)
        self.queue = queue
    def emit(self, record):
        try:
            self.format(record)
            record.msg = record.message
            record.args = None
            record.exc_info = None
            self.queue.put_nowait(record)
        except Exception:
            self.handleError(record)

# Class to poll a queue in a background thread and log each message
class QueueListener(logging.handlers.TimedRotatingFileHandler):
    def __init__(self, filename):
        logging.handlers.TimedRotatingFileHandler.__init__(
            self, filename, when='midnight', backupCount=LOG_BACKUPS)
        self.bg_queue = queue.Queue()
        self.bg_thread = threading.Thread(target=self._bg_thread)
        self.rollover_info = {}
        self.retention_pending = True
        self.header_pending = memoryview(b'')
        self.bg_thread.start()
    def _bg_thread(self):
        while 1:
            record = self.bg_queue.get(True)
            if record is None:
                break
            self.handle(record)
    def stop(self):
        self.bg_queue.put_nowait(None)
        self.bg_thread.join()
        self.close()
    def set_rollover_info(self, name, info):
        if info is None:
            self.rollover_info.pop(name, None)
            return
        self.rollover_info[name] = info
    def clear_rollover_info(self):
        self.rollover_info.clear()
    def _open(self):
        # Binary append makes accounting independent of locale and newlines.
        return open(self.baseFilename, 'ab', buffering=0)
    def computeRollover(self, currentTime):
        tomorrow = datetime.date.fromtimestamp(currentTime)
        tomorrow += datetime.timedelta(days=1)
        return int(datetime.datetime.combine(tomorrow, datetime.time())
                   .timestamp())
    def _archives(self):
        directory, basename = os.path.split(self.baseFilename)
        prefix = basename + '.'
        with os.scandir(directory) as entries:
            for entry in entries:
                if not entry.name.startswith(prefix):
                    continue
                match = ARCHIVE_SUFFIX.fullmatch(entry.name[len(prefix):])
                if match is None:
                    continue
                try:
                    metadata = entry.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                if stat.S_ISREG(metadata.st_mode):
                    day, sequence = match.groups()
                    yield (day, int(sequence or 0), entry.path,
                           metadata.st_size)
    def getFilesToDelete(self):
        # Oversized archives predate bounded logging. Retain them for
        # explicit operator archival, outside the managed-file budget.
        managed = sorted(item for item in self._archives()
                         if item[3] <= MAX_LOG_BYTES)
        return [item[2] for item in managed[:-self.backupCount]]
    def _prune_archives(self):
        # Retry at the next rollover, not before every subsequent record.
        self.retention_pending = False
        failures = []
        try:
            paths = self.getFilesToDelete()
        except OSError as exc:
            paths = []
            failures.append(str(exc))
        for path in paths:
            try:
                os.remove(path)
            except FileNotFoundError:
                pass
            except OSError as exc:
                failures.append(str(exc))
        if failures:
            # Never log through this handler or let a broken stderr prevent
            # the record write. One diagnostic per maintenance attempt.
            try:
                sys.stderr.write(
                    "Klipper log retention incomplete (%d failure(s)); "
                    "archive size budget may be exceeded: %s\n"
                    % (len(failures), failures[0]))
            except Exception:
                pass
    def _archive_name(self, now):
        # Use rollover date (not content date), monotonically ordered even
        # when the clock moves backwards.
        day = time.strftime("%Y-%m-%d", time.localtime(now))
        day, sequence = max(
            [(day, 0)] + [(item[0], item[1]) for item in self._archives()])
        while True:
            sequence += 1
            path = "%s.%s.%08d" % (self.baseFilename, day, sequence)
            if not os.path.lexists(path):
                return path
    def _bounded_data(self, data, limit):
        if len(data) > limit:
            if limit <= len(TRUNCATED):
                return TRUNCATED[:max(0, limit)]
            prefix = data[:limit - len(TRUNCATED)]
            data = prefix.decode('utf-8', errors='ignore').encode('utf-8')
            data += TRUNCATED
        return data
    def _write(self, data, limit):
        remaining = memoryview(self._bounded_data(data, limit))
        while remaining:
            written = self.stream.write(remaining)
            if not written:
                raise OSError("Unable to write Klipper log")
            remaining = remaining[written:]
    def _write_pending_header(self):
        # Keep the unwritten suffix across a failed open or partial write.
        if not self.header_pending:
            return
        while self.header_pending:
            written = self.stream.write(self.header_pending)
            if not written:
                raise OSError("Unable to write Klipper log header")
            self.header_pending = self.header_pending[written:]
        self.header_pending = memoryview(b'')
    def emit(self, record):
        try:
            if self.retention_pending:
                self._prune_archives()
            if self.stream is None:
                self.stream = self._open()
            self._write_pending_header()
            data = (self.format(record) + self.terminator).encode(
                'utf-8', errors='backslashreplace')
            size = os.fstat(self.stream.fileno()).st_size
            if (int(time.time()) >= self.rolloverAt
                    or (size and size + len(data) > MAX_LOG_BYTES)):
                self.doRollover()
                size = os.fstat(self.stream.fileno()).st_size
            self._write(data, MAX_LOG_BYTES - size)
        except Exception:
            self.handleError(record)
    def doRollover(self):
        with self.lock:
            now = int(time.time())
            if self.stream is not None:
                self.stream.close()
                self.stream = None
            if os.path.exists(self.baseFilename):
                self.rotate(self.baseFilename, self._archive_name(now))
            self.rolloverAt = self.computeRollover(now)
            self.retention_pending = True
            info = self.rollover_info.copy()
            lines = ["=============== Log rollover at %s ==============="
                     % (time.asctime(time.localtime(now)),)]
            lines.extend(info[name] for name in sorted(info))
            header = ('\n'.join(lines) + self.terminator).encode(
                'utf-8', errors='backslashreplace')
            # Write directly to avoid recursively rotating oversized context.
            self.header_pending = memoryview(
                self._bounded_data(header, MAX_LOG_BYTES // 4))
            # Best-effort cleanup can free space or an inode before reopen.
            self._prune_archives()
            self.stream = self._open()
            self._write_pending_header()

MainQueueHandler = None

def setup_bg_logging(filename, debuglevel):
    global MainQueueHandler
    ql = QueueListener(filename)
    MainQueueHandler = QueueHandler(ql.bg_queue)
    root = logging.getLogger()
    root.addHandler(MainQueueHandler)
    root.setLevel(debuglevel)
    return ql

def clear_bg_logging():
    global MainQueueHandler
    if MainQueueHandler is not None:
        root = logging.getLogger()
        root.removeHandler(MainQueueHandler)
        root.setLevel(logging.WARNING)
        MainQueueHandler = None
