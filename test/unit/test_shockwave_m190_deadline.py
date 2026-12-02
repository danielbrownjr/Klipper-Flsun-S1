"""M190 deadline tests with inert hardware and real Klipper command paths."""

import io
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import reactor
from klippy import configfile, gcode
from klippy.extras import heater_bed, heaters, virtual_sdcard


class Fixture:
    def __init__(self, loop, timeout=2.5):
        self.printer = printer = Mock()
        printer.get_start_args.return_value = {}
        printer.is_shutdown.return_value = False
        printer.command_error = gcode.CommandError
        printer.config_error = ValueError
        printer.get_reactor.return_value = loop
        self.dispatch = dispatch = gcode.GCodeDispatch(printer)
        self.manager = manager = heaters.PrinterHeaters.__new__(heaters.PrinterHeaters)
        manager.printer, manager.has_started, manager.heaters = printer, False, {}
        for name in ('heater_bed', 'heater_bed_2', 'extruder'):
            heater = heaters.Heater.__new__(heaters.Heater)
            heater.printer, heater.lock = printer, threading.Lock()
            heater.min_temp, heater.max_temp = 0., 140.
            heater.max_power, heater.smooth_time = 1., 1.
            heater.smoothed_temp, heater.last_pwm_value, heater.target_temp = 25., 0., 0.
            heater.control = heaters.ControlPID(heater, Mock(getfloat=lambda *a: 50.))
            manager.heaters[name] = heater
        self.inner, self.outer, self.nozzle = manager.heaters.values()
        self.nozzle.target_temp = 55.
        self.toolhead = Mock()
        printer.lookup_object.side_effect = {'gcode': dispatch, 'heaters': manager,
                                             'toolhead': self.toolhead}.__getitem__
        self.bed = bed = heater_bed.PrinterHeaterBed.__new__(heater_bed.PrinterHeaterBed)
        bed.printer, bed.heater = printer, self.inner
        bed.m190_wait_timeout, bed.m190_wait_active = timeout, False
        dispatch.register_command('M190', bed.cmd_M190)
        dispatch._handle_ready()

    def run(self, words):
        self.dispatch.run_script_from_command('M190 ' + words)

    def targets(self):
        return tuple(heater.target_temp for heater in self.manager.heaters.values())


class DeadlineTests(unittest.TestCase):
    def setUp(self):
        self.clock = Mock()
        self.now = 10.
        self.clock.monotonic.side_effect = lambda: self.now
        self.on_wake = lambda: None
        self.clock.pause.side_effect = self.pause
        self.f = Fixture(self.clock)

    def pause(self, waketime):
        self.now = waketime
        self.on_wake()
        return self.now

    def test_unreachable_heat_and_passive_cooling_both_fail_closed(self):
        for target in (100, 5):
            with self.subTest(target=target):
                start = self.now
                self.f.nozzle.target_temp = 55.
                with self.assertRaisesRegex(gcode.CommandError, 'timed out'):
                    self.f.run(f'S{target}')
                self.assertEqual(self.now - start, 2.5)
                self.assertEqual(self.f.targets(), (0., 0., 0.))
        self.f.printer.invoke_shutdown.assert_not_called()

    def test_initially_above_target_still_waits_and_reachable_cooling_returns(self):
        self.f.inner.smoothed_temp = 35.
        self.on_wake = lambda: setattr(self.f.inner, 'smoothed_temp', 30.)
        self.f.run('S30 B0')
        self.clock.pause.assert_called_once_with(11.)
        self.assertEqual(self.f.targets(), (30., 0., 55.))

    def test_both_zones_can_settle_at_different_times_under_one_budget(self):
        def converge():
            self.f.inner.smoothed_temp = 60.
            if self.now == 12.:
                self.f.outer.smoothed_temp = 60.
        self.on_wake = converge
        self.f.run('S60')
        self.assertEqual(self.now, 12.)
        self.assertEqual(self.f.targets(), (60., 60., 55.))

    def test_second_zone_does_not_get_a_new_budget(self):
        self.on_wake = lambda: setattr(self.f.inner, 'smoothed_temp', 60.)
        with self.assertRaisesRegex(gcode.CommandError, 'timed out'):
            self.f.run('S60')
        self.assertEqual(self.now, 12.5)
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_no_s_and_signed_zero_do_not_wait(self):
        self.f.inner.target_temp = self.f.outer.target_temp = 60.
        self.f.run('S-0 B1')
        self.assertEqual(self.f.targets(), (60., 0., 55.))
        self.f.run('S+0')
        self.assertEqual(self.f.targets(), (0., 0., 55.))
        self.f.inner.target_temp = self.f.outer.target_temp = 60.
        self.f.run('')
        self.assertEqual(self.f.targets(), (0., 0., 55.))
        self.clock.pause.assert_not_called()

    def test_explicit_zero_with_stray_word_turns_off_selected_zones(self):
        cases = (
            ('S0 T0', (0., 0., 55.)),
            ('S-0.00 B0 T0', (0., 60., 55.)),
            ('S+.0 B+01.0 T0', (60., 0., 55.)),
            ('S0 T0 ; S60 B1', (0., 0., 55.)),
            ('S0T0B-1', (0., 0., 55.)),
        )
        for words, expected in cases:
            with self.subTest(words=words):
                self.f.inner.target_temp = self.f.outer.target_temp = 60.
                self.f.run(words)
                self.assertEqual(self.f.targets(), expected)
        self.clock.pause.assert_not_called()

    def test_off_relaxation_rejects_ambiguous_or_invalid_input(self):
        cases = ('T0', 'S T0', 'SNAN T0', 'SINF T0', 'S0E4 T0',
                 'S0 E-1 T0', 'S0.0.0 T0', 'S1 S0 T0', 'S0 S-0',
                 'S0 B0 B1 T0', 'S0 B2 T0', 'S0 B T0', 'S0 BNAN T0',
                 'S0 B0E1 T0', 'S0 SBAD T0', 'S0 T0 BB0', 'S0 M104',
                 'S0 B1.' + '0' * 30 + '1 T0',
                 'S60 T0', 'S-' + '0.' + '0' * 400 + '1 T0')
        for words in cases:
            with self.subTest(words=words):
                self.f.inner.target_temp = self.f.outer.target_temp = 60.
                with self.assertRaises(gcode.CommandError):
                    self.f.run(words)
                self.assertEqual(self.f.targets(), (60., 60., 55.))
        self.clock.pause.assert_not_called()

    def test_timeout_reports_elapsed_limit_and_only_selected_cached_zones(self):
        self.f.outer.smoothed_temp = 27.
        with self.assertRaisesRegex(
                gcode.CommandError,
                r'after 2.500 s \(limit 2.500 s\); outer temperature 27.00 C, target 60.00 C') as err:
            self.f.run('S60 B1')
        self.assertNotIn('inner', str(err.exception))
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_timeout_diagnostic_failure_cannot_skip_cleanup(self):
        with patch.object(self.f.bed, '_m190_timeout_details',
                          side_effect=OSError('injected diagnostic failure')):
            with self.assertRaisesRegex(gcode.CommandError,
                                        'limit 2.500 s.*zone readings unavailable'):
                self.f.run('S60')
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_malformed_or_out_of_range_requests_do_not_change_targets(self):
        for words in ('SNAN', 'SINF', 'S1E999', 'S', 'S-1', 'S141',
                      'S60 B', 'S60 BNAN', 'S60 B2', 'S60 T0'):
            with self.subTest(words=words):
                with self.assertRaises(gcode.CommandError):
                    self.f.run(words)
                self.assertEqual(self.f.targets(), (0., 0., 55.))
        self.clock.pause.assert_not_called()

    def test_changed_target_at_deadline_cannot_report_success(self):
        def settle_and_clear():
            if self.now == 12.5:
                self.f.inner.smoothed_temp = 60.
                self.f.inner.set_temp(0.)
        self.on_wake = settle_and_clear
        with self.assertRaisesRegex(gcode.CommandError, 'target changed'):
            self.f.run('S60 B0')
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_changed_target_during_final_busy_check_cannot_report_success(self):
        def clear_and_report_settled(_):
            self.f.inner.set_temp(45.)
            return False
        self.f.inner.check_busy = clear_and_report_settled
        with self.assertRaisesRegex(gcode.CommandError, 'target changed'):
            self.f.run('S60 B0')
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_settling_at_deadline_is_expired(self):
        def settle():
            if self.now == 12.5:
                self.f.inner.smoothed_temp = 60.
        self.on_wake = settle
        with self.assertRaisesRegex(gcode.CommandError, 'timed out'):
            self.f.run('S60 B0')
        self.assertEqual(self.f.targets(), (0., 0., 0.))

    def test_reentrant_positive_rejected_but_zero_can_cancel(self):
        def interrupt():
            with self.assertRaisesRegex(gcode.CommandError, 'another M190'):
                self.f.run('S80 B1')
            self.assertEqual(self.f.targets(), (60., 0., 55.))
            self.f.run('S-0')
        self.on_wake = interrupt
        with self.assertRaisesRegex(gcode.CommandError, 'target changed'):
            self.f.run('S60 B0')
        self.assertEqual(self.f.targets(), (0., 0., 0.))
        self.f.inner.smoothed_temp = 60.
        self.f.run('S60 B0')
        self.assertEqual(self.f.targets(), (60., 0., 0.))

    def test_failed_off_still_clears_other_heaters_and_requests_shutdown(self):
        original = self.f.inner.set_temp
        def fail_off(target):
            if target == 0.:
                raise OSError('injected inner target clear failure')
            original(target)
        self.f.inner.set_temp = fail_off
        with self.assertLogs(level='ERROR'):
            with self.assertRaisesRegex(gcode.CommandError, 'timed out'):
                self.f.run('S60')
        self.assertEqual(self.f.targets(), (60., 0., 0.))
        self.f.printer.invoke_shutdown.assert_called_once()


class ConfigTests(unittest.TestCase):
    def make_bed(self, value):
        printer = Mock()
        text = '[heater_bed]\n'
        if value is not None:
            text += f'm190_wait_timeout: {value}\n'
        parser = configfile.ConfigFileReader().build_fileconfig(text, 'test.cfg')
        config = configfile.ConfigWrapper(printer, parser, {}, 'heater_bed')
        return heater_bed.PrinterHeaterBed(config)

    def test_default_and_finite_values(self):
        for value, expected in ((None, 900.), ('0.25', .25), ('3600', 3600.)):
            with self.subTest(value=value):
                self.assertEqual(self.make_bed(value).m190_wait_timeout, expected)

    def test_invalid_timeout_configuration(self):
        for value in ('0', '-1', 'nan', 'inf', '-inf', '3601', 'bad'):
            with self.subTest(value=value):
                with self.assertRaises(configfile.error):
                    self.make_bed(value)


class VirtualSDDeadlineTests(unittest.TestCase):
    def test_real_reactor_deadline_stops_sd_file_and_releases_queued_cancel(self):
        with patch.object(reactor.chelper, 'get_ffi',
                          return_value=(None, SimpleNamespace(get_monotonic=time.monotonic))):
            loop = reactor.SelectReactor()
        fixture = Fixture(loop, timeout=.2)
        trace = []
        ordinary_cancel = Mock(side_effect=lambda _: trace.append('cancel entered'))
        later_line = Mock()
        def error_off(_):
            trace.append('SD error macro')
            self.assertEqual(fixture.targets(), (0., 0., 0.))
            fixture.manager.turn_off_all_heaters()
        error_macro = Mock(side_effect=error_off)
        fixture.dispatch.register_command('CANCEL_PRINT', ordinary_cancel)
        fixture.dispatch.register_command('LATER_LINE', later_line)
        fixture.dispatch.register_command('TURN_OFF_HEATERS', error_macro)

        sd = virtual_sdcard.VirtualSD.__new__(virtual_sdcard.VirtualSD)
        sd.reactor, sd.gcode = loop, fixture.dispatch
        sd.current_file = io.StringIO('M190 S5\nLATER_LINE\n')
        sd.file_position, sd.cmd_from_sd, sd.must_pause_work = 0, False, False
        sd.print_stats = Mock()
        sd.on_error_gcode = Mock()
        sd.on_error_gcode.render.return_value = virtual_sdcard.DEFAULT_ERROR_GCODE
        sd.work_timer = loop.register_timer(sd.work_handler, loop.NOW)

        def enqueue_cancel(_):
            self.assertTrue(fixture.dispatch.get_mutex().test())
            trace.append('cancel queued')
            fixture.dispatch.run_script('CANCEL_PRINT')

        def rescue_old_wait(_):
            if sd.cmd_from_sd and fixture.dispatch.get_mutex().test():
                trace.append('watchdog cleared target')
                fixture.manager.turn_off_all_heaters()

        start = loop.monotonic()
        loop.register_callback(enqueue_cancel, start + .05)
        loop.register_callback(rescue_old_wait, start + .5)
        loop.register_callback(lambda _: loop.end(), start + 1.3)
        try:
            loop.run()
            self.assertNotIn('watchdog cleared target', trace)
            ordinary_cancel.assert_called_once()
            later_line.assert_not_called()
            error_macro.assert_called_once()
            self.assertEqual(trace[0], 'cancel queued')
            self.assertEqual(set(trace[1:]), {'cancel entered', 'SD error macro'})
            sd.print_stats.note_error.assert_called_once()
            self.assertRegex(sd.print_stats.note_error.call_args.args[0],
                             r'M190 bed wait timed out after .*limit 0.200 s')
            self.assertEqual(sd.file_position, 0)
            self.assertEqual(fixture.targets(), (0., 0., 0.))
            self.assertIsNone(sd.work_timer)
        finally:
            sd.current_file.close()
            loop.finalize()
