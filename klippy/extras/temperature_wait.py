# Command-scoped temperature wait deadlines and sample freshness.
# This file may be distributed under the terms of the GNU GPLv3 license.
from dataclasses import dataclass
import logging
import math

DEFAULT_TIMEOUT = 900.
MAX_TIMEOUT = 3600.
MAX_SAMPLE_AGE = 7.


def read_timeout(config, option):
    timeout = config.getfloat(option, DEFAULT_TIMEOUT, above=0., maxval=MAX_TIMEOUT)
    if not math.isfinite(timeout):
        raise config.error("%s must be finite" % (option,))
    return timeout


@dataclass(frozen=True, eq=False)
class MeasurementWindow:
    """Origins of the exact observations used for one aggregate value."""
    oldest: float
    newest: float
    inputs: tuple

    def is_current(self):
        try:
            return all(read() == sample for read, sample in self.inputs)
        except Exception:
            return False


def measurement_window(samples):
    oldest, newest, inputs = [], [], {}
    for read, sample in samples:
        origin = sample[0]
        first, last = origin_times(origin)
        if not math.isfinite(first) or not math.isfinite(last) or first > last:
            return None
        oldest.append(first)
        newest.append(last)
        sources = origin.inputs if isinstance(origin, MeasurementWindow) else ((read, sample),)
        for source, pair in sources:
            if source in inputs and inputs[source] != pair:
                return None
            inputs[source] = pair
    if inputs:
        return MeasurementWindow(min(oldest), max(newest), tuple(inputs.items()))
    return None


def origin_times(origin):
    if isinstance(origin, MeasurementWindow):
        return origin.oldest, origin.newest
    return origin, origin


def make_sample(sensor, read_time, value):
    # The callback clock is synchronized print time. A derived source may
    # supply an older origin but cannot turn an unknown origin into a sample.
    source_time = getattr(sensor, 'get_wait_source_time', None)
    if source_time is not None:
        read_time = source_time()
    if read_time is not None and math.isfinite(value):
        first, last = origin_times(read_time)
        if math.isfinite(first) and math.isfinite(last):
            return read_time, value
    return None


def current_sample(sensor, sample):
    if sample is None:
        return None
    source_time = getattr(sensor, 'get_wait_source_time', None)
    if source_time is None or sample[0] == source_time():
        return sample
    return None


def fresh_value(sample, print_time):
    if sample is None or not math.isfinite(sample[1]):
        return None
    origin, value = sample
    first, last = origin_times(origin)
    if (last <= print_time and 0. <= print_time - first <= MAX_SAMPLE_AGE
            and (not isinstance(origin, MeasurementWindow) or origin.is_current())):
        return value
    return None


class TemperatureWait:
    def __init__(self, printer, gcmd, subject, timeout):
        self.printer = printer
        self.gcmd = gcmd
        self.subject = subject
        self.reactor = printer.get_reactor()
        self.started = self.reactor.monotonic()
        self.deadline = self.started + timeout
        self.timeout = timeout
        self.last_temperature = None
        self.failed = False

    def error(self, reason):
        elapsed = self.reactor.monotonic() - self.started
        message = "%s %s %s after %.3f s (limit %.3f s)" % (
            self.gcmd.get_command(), self.subject, reason, elapsed, self.timeout)
        if self.last_temperature is not None:
            message += ", last fresh reading %.2f C" % (self.last_temperature,)
        error = self.gcmd.error(message)
        error.temperature_wait_failed = True
        return error

    def allows_effect(self):
        return (not self.failed and not self.printer.is_shutdown()
                and self.reactor.monotonic() < self.deadline)

    def check(self):
        if self.printer.is_shutdown():
            raise self.error("interrupted by shutdown")
        eventtime = self.reactor.monotonic()
        if eventtime >= self.deadline:
            raise self.error("timed out")
        return eventtime

    def run(self, observe, report, confirm=None):
        toolhead = self.printer.lookup_object('toolhead')
        while True:
            eventtime = self.check()
            try:
                complete = observe(eventtime)
            except self.printer.command_error as exc:
                exc.temperature_wait_failed = True
                raise
            except Exception:
                logging.exception("Unable to read temperature wait sample")
                raise self.error("sample unavailable") from None
            eventtime = self.check()
            if complete and (confirm is None or confirm(complete)):
                self.check()
                return
            waketime = min(eventtime + 1., self.deadline)
            try:
                toolhead.get_last_move_time()
                report(self.check())
            except self.printer.command_error as exc:
                exc.temperature_wait_failed = True
                raise
            self.check()
            self.reactor.pause(waketime)
