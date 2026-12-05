"""Inert SW-015 checks through the real command, reactor and caller paths."""

import io
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import reactor
from klippy import configfile, gcode
from klippy.extras import (gcode_macro, heater_bed, heaters, pid_calibrate,
                           temperature_combined, temperature_fan, temperature_host,
                           temperature_probe, temperature_sensor, temperature_wait,
                           virtual_sdcard, z_thermal_adjust)
from klippy.kinematics import extruder


MACROS = (Path(__file__).resolve().parents[2]
          / 'config/FLSUN S1/Configurations/macros.cfg')


class Fixture:
    def __init__(self, limit=.15):
        with patch.object(reactor.chelper, 'get_ffi',
                          return_value=(None, SimpleNamespace(get_monotonic=time.monotonic))):
            self.loop = reactor.SelectReactor()
        self.start = self.loop.monotonic()
        self.printer = printer = Mock()
        printer.get_start_args.return_value = {}
        printer.get_reactor.return_value = self.loop
        printer.is_shutdown.return_value = False
        printer.get_state_message.return_value = ('fixture shutdown', 'shutdown')
        printer.command_error = gcode.CommandError
        printer.config_error = configfile.error
        self.trace, self.errors, self.replies = [], [], []
        self.dispatch = gcode.GCodeDispatch(printer)
        self.dispatch.register_output_handler(self.replies.append)
        self.toolhead = Mock()
        self.nozzle = extruder.PrinterExtruder.__new__(extruder.PrinterExtruder)
        self.aux = extruder.PrinterExtruder.__new__(extruder.PrinterExtruder)
        self.nozzle.name, self.aux.name = 'extruder', 'extruder1'
        self.nozzle.printer = self.aux.printer = printer
        self.toolhead.get_extruder.return_value = self.nozzle
        self.clock = SimpleNamespace(estimated_print_time=lambda eventtime: eventtime)
        self.sensor = temperature_sensor.PrinterSensorGeneric.__new__(
            temperature_sensor.PrinterSensorGeneric)
        self.sensor.sensor = object()
        self.sensor.last_temp = 0.
        self.sensor.measured_min, self.sensor.measured_max = 1000., 0.
        self.objects = {'toolhead': self.toolhead, 'gcode': self.dispatch, 'mcu': self.clock,
                        'extruder': self.nozzle, 'extruder1': self.aux,
                        'temperature_sensor chamber': self.sensor}
        printer.lookup_object.side_effect = lambda name, default=None: self.objects.get(name, default)
        printer.load_object.side_effect = lambda config, name: self.objects[name]
        cfg = self.config('[heaters]\nheater_wait_timeout: %s\nsensor_wait_timeout: %s\n'
                          % (limit, limit), 'heaters')
        self.manager = heaters.PrinterHeaters(cfg)
        self.objects['heaters'] = self.manager
        self.objects['gcode_macro'] = gcode_macro.PrinterGCodeMacro(cfg)
        for name in ('extruder', 'extruder1', 'heater_bed', 'heater_bed_2', 'drying_box'):
            heater = self.make_heater(name)
            self.manager.heaters[name] = heater
            self.manager.available_sensors.append(name)
            self.dispatch.register_mux_command('SET_HEATER_TEMPERATURE', 'HEATER', name,
                                               heater.cmd_SET_HEATER_TEMPERATURE)
        self.manager.available_sensors.append('temperature_sensor chamber')
        self.nozzle.heater, self.aux.heater, self.inner, self.outer, self.other = (
            self.manager.heaters.values())
        self.other.set_temp(45.)
        self.bed = heater_bed.PrinterHeaterBed.__new__(heater_bed.PrinterHeaterBed)
        self.bed.printer, self.bed.heater = printer, self.inner
        self.bed.m190_wait_timeout, self.bed.m190_wait_active = 1., False
        commands = {'M109': self.nozzle.cmd_M109, 'M104': self.nozzle.cmd_M104,
                    'M190': self.bed.cmd_M190, 'M140': self.bed.cmd_M140}
        for name, handler in commands.items():
            self.dispatch.register_command(name, handler)
        self.inert_commands('_RELAY_ON', 'MARK', 'CANCEL_PRINT', 'SD_ERROR')
        self.dispatch._handle_ready()

    def config(self, text, name):
        parsed = configfile.ConfigFileReader().build_fileconfig(text, 'inert.cfg')
        return configfile.ConfigWrapper(self.printer, parsed, {}, name)

    def make_heater(self, name):
        h = heaters.Heater.__new__(heaters.Heater)
        h.printer, h.name, h.short_name = self.printer, name, name
        h.lock, h.sensor = threading.Lock(), object()
        h.min_temp, h.max_temp, h.max_power, h.smooth_time = 0., 260., 1., 1.
        h.last_temp = h.target_temp = h.smoothed_temp = h.last_pwm_value = 0.
        h.last_temp_time, h.inv_smooth_time = self.start - 1., 1000.
        h.min_extrude_temp, h.verify_mainthread_time = 170., -999.
        h.next_pwm_time, h.pwm_delay, h.mcu_pwm = 0., .3, Mock()
        if hasattr(self, 'clock'):
            h.mcu_pwm.get_mcu.return_value = self.clock
        h.control = heaters.ControlPID(h, Mock(getfloat=lambda *args: 50.))
        return h

    def inert_commands(self, *names):
        for name in names:
            self.dispatch.register_command(name, lambda cmd, name=name: self.trace.append(name))

    def load_macro(self, name):
        cfg = self.config(MACROS.read_text(), 'gcode_macro ' + name)
        macro = gcode_macro.GCodeMacro(cfg)
        if macro.rename_existing:
            macro.handle_connect()
        self.objects['gcode_macro ' + name] = macro
        self.dispatch._handle_ready()
        return macro

    def at(self, delay, callback):
        self.loop.register_callback(lambda _: callback(), self.start + delay)

    def sample(self, heater, value):
        heater.temperature_callback(self.loop.monotonic(), value)

    def start_script(self, script):
        def run():
            try:
                self.dispatch.run_script(script)
            except gcode.CommandError as exc:
                self.errors.append(str(exc))
                self.trace.append('error')
            else:
                self.trace.append('returned')
        self.at(0, run)

    def start_sd(self, command, *, default_hook=False):
        sd = virtual_sdcard.VirtualSD.__new__(virtual_sdcard.VirtualSD)
        sd.reactor, sd.gcode = self.loop, self.dispatch
        sd.current_file = io.StringIO(command + '\nMARK\n')
        sd.file_position, sd.cmd_from_sd, sd.must_pause_work = 0, False, False
        sd.print_stats = Mock()
        sd.print_stats.note_error.side_effect = self.errors.append
        script = virtual_sdcard.DEFAULT_ERROR_GCODE if default_hook else 'SD_ERROR'
        cfg = self.config('[virtual_sdcard]\n', 'virtual_sdcard')
        sd.on_error_gcode = self.objects['gcode_macro'].load_template(
            cfg, 'on_error_gcode', script)
        sd.work_timer = self.loop.register_timer(sd.work_handler, self.loop.NOW)
        return sd

    def run(self, stop=.28):
        self.at(stop, self.loop.end)
        self.loop.run()


class TemperatureWaitTests(unittest.TestCase):
    def fixture(self, limit=.15):
        f = Fixture(limit)
        self.addCleanup(f.loop.finalize)
        return f

    def test_config_budget_defaults_and_bounded_options(self):
        f = self.fixture()
        for key in ('heater_wait_timeout', 'sensor_wait_timeout'):
            cfg = f.config('[printer]\n', 'heaters')
            self.assertEqual(temperature_wait.read_timeout(cfg, key), 900.)
            for value in ('0', '-1', 'nan', 'inf', '-inf', '3601'):
                with self.subTest(key=key, value=value), self.assertRaises(configfile.error):
                    temperature_wait.read_timeout(
                        f.config('[heaters]\n%s: %s' % (key, value), 'heaters'), key)
            self.assertEqual(temperature_wait.read_timeout(
                f.config('[heaters]\n%s: 3600' % key, 'heaters'), key), 3600.)

    def test_unreachable_heat_cool_and_range_stop_real_virtual_sd_and_release_cancel(self):
        commands = ('M109 S110', 'SET_HEATER_TEMPERATURE HEATER=extruder TARGET=5 WAIT=1',
                    'TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=40 MAXIMUM=50')
        for command in commands:
            with self.subTest(command=command):
                f = self.fixture()
                f.sample(f.nozzle.heater, 25.)
                f.sensor.temperature_callback(f.start, 25.)
                sd = f.start_sd(command)

                def cancel():
                    self.assertTrue(f.dispatch.mutex.test())
                    f.trace.append('queued')
                    f.dispatch.run_script('CANCEL_PRINT')
                f.at(.02, cancel)
                f.run()
                self.assertEqual(f.trace[-3:], ['queued', 'CANCEL_PRINT', 'SD_ERROR'])
                self.assertNotIn('MARK', f.trace)
                self.assertIn('timed out', f.errors[0])
                self.assertEqual(sd.file_position, 0)
                self.assertIsNone(sd.work_timer)
                self.assertEqual((f.nozzle.heater.target_temp, f.other.target_temp), (0., 45.))

    def test_default_virtual_sd_hook_retains_print_wide_clear_policy(self):
        f = self.fixture()
        sd = f.start_sd('TEMPERATURE_WAIT SENSOR=extruder MAXIMUM=1', default_hook=True)
        f.run()
        self.assertNotIn('MARK', f.trace)
        self.assertEqual(sd.file_position, 0)
        self.assertIn('timed out', f.errors[0])
        self.assertEqual(f.other.target_temp, 0.)

    def test_reachable_extruder_selection_and_fresh_zero_sensor(self):
        f = self.fixture()
        f.sample(f.aux.heater, 75.)
        f.sensor.temperature_callback(f.start, 0.)
        f.start_script('N123 M109T1S75*0\n'
                       'TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" '
                       'MINIMUM=-inf MAXIMUM=0\nMARK')
        f.run()
        self.assertEqual(f.trace, ['MARK', 'returned'])
        self.assertEqual((f.nozzle.heater.target_temp, f.aux.heater.target_temp), (0., 75.))

    def test_reachable_passive_cooling_on_later_fresh_sample(self):
        f = self.fixture(limit=1.16)
        f.sample(f.nozzle.heater, 25.)
        f.start_script('M109 S15\nMARK')
        f.at(.90, lambda: f.sample(f.nozzle.heater, 15.))
        f.run(1.13)
        self.assertEqual(f.trace, ['MARK', 'returned'])
        self.assertEqual(f.nozzle.heater.target_temp, 15.)

    def test_no_first_sample_or_stale_in_range_is_not_success(self):
        for source in (None, -8.):
            with self.subTest(source=source):
                f = self.fixture()
                if source is not None:
                    f.sensor.temperature_callback(f.start + source, 21.)
                f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" '
                               'MINIMUM=20 MAXIMUM=22\nMARK')
                f.run()
                self.assertEqual(f.trace, ['error'])
                self.assertIn('timed out', f.errors[0])
                self.assertEqual(f.other.target_temp, 45.)

    def test_no_first_or_stale_heater_zero_cannot_authorize_waits(self):
        f = self.fixture()
        f.nozzle.heater.smoothed_temp = 24.
        f.nozzle.heater.wait_sample = (f.start - 8., 24.)
        f.start_script('M109 S24\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertEqual(f.nozzle.heater.target_temp, 0.)

    def test_expiry_wins_when_sample_becomes_fresh_during_a_delayed_observer(self):
        f = self.fixture()
        original = f.sensor.get_wait_sample

        def late_sample():
            f.loop.pause(f.start + .18)
            f.sensor.temperature_callback(f.loop.monotonic(), 0.)
            return original()
        f.sensor.get_wait_sample = late_sample
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MAXIMUM=0\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('timed out', f.errors[0])

    def test_invalid_sensor_bounds_and_unknown_selectors_do_not_change_targets(self):
        f = self.fixture()
        for words in ('SENSOR=missing MINIMUM=1', 'SENSOR=extruder MINIMUM=nan',
                      'SENSOR=extruder MAXIMUM=nan', 'SENSOR=extruder',
                      'SENSOR=extruder MINIMUM=50 MAXIMUM=20',
                      'SENSOR=extruder MINIMUM=20 MAXIMUM=20'):
            with self.subTest(words=words), self.assertRaises(gcode.CommandError):
                f.dispatch.run_script('TEMPERATURE_WAIT ' + words)
        self.assertEqual(f.other.target_temp, 45.)

    def test_unsupported_adapter_refuses_to_use_unqualified_cached_value(self):
        f = self.fixture()
        f.objects['unqualified'] = SimpleNamespace(get_temp=lambda _: (0., 0.))
        f.manager.available_sensors.append('unqualified')
        with self.assertRaisesRegex(gcode.CommandError, 'no sample freshness'):
            f.dispatch.run_script('TEMPERATURE_WAIT SENSOR=unqualified MAXIMUM=0')
        self.assertEqual(f.other.target_temp, 45.)

    def test_same_target_other_owner_is_never_cleared_or_used_as_success(self):
        for limit, reason in ((.15, 'timed out'), (1.16, 'target ownership changed')):
            with self.subTest(limit=limit):
                f = self.fixture(limit)
                f.start_script('M109 S80\nMARK')

                def change():
                    f.nozzle.heater.set_temp(80.)
                    f.sample(f.nozzle.heater, 80.)
                f.at(.02, change)
                f.run(limit + .10)
                self.assertEqual(f.trace, ['error'])
                self.assertIn(reason, f.errors[0])
                self.assertEqual(f.nozzle.heater.target_temp, 80.)

    def test_final_target_generation_change_wins_even_if_controller_reports_ready(self):
        f = self.fixture()
        h = f.nozzle.heater
        f.sample(h, 70.)

        def change(*args):
            # The control callback is executing under the real heater lock.
            h.alter_target_locked(70.)
            return False
        h.control.check_busy = change
        f.start_script('M109 S70\nMARK')
        f.run()
        self.assertIn('target ownership changed', f.errors[0])
        self.assertEqual(h.target_temp, 70.)
        self.assertEqual(f.trace, ['error'])

    def test_autotune_target_update_under_nonrecursive_heater_lock(self):
        f = self.fixture()
        h = f.nozzle.heater
        old = h.control
        autotune = pid_calibrate.ControlAutoTune(h, 75.)
        base = h.set_temp(45.)
        self.assertIs(h.set_control(autotune), old)
        next_generation = h.set_temp(75.)
        f.sample(h, 65.)
        self.assertEqual((h.target_generation, h.target_temp), (next_generation + 1, 75.))
        self.assertIs(h.set_control(old), autotune)
        self.assertGreater(h.target_generation, base)
        self.assertEqual(h.target_temp, 0.)

    def test_shutdown_while_waiting_aborts_successor_and_clears_own_target(self):
        f = self.fixture()
        f.start_script('M109 S100\nMARK')
        f.at(.02, lambda: setattr(f.printer.is_shutdown, 'return_value', True))
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('interrupted by shutdown', f.errors[0])
        self.assertEqual((f.nozzle.heater.target_temp, f.other.target_temp), (0., 45.))

    def test_failed_owned_cleanup_requests_shutdown_and_preserves_wait_error(self):
        f = self.fixture()
        f.nozzle.heater.clear_wait_target = Mock(side_effect=OSError('inert clear failure'))
        f.start_script('M109 S100\nMARK')
        with self.assertLogs(level='ERROR'):
            f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('timed out', f.errors[0])
        f.printer.invoke_shutdown.assert_called_once()

    def test_validation_precedes_relay_and_shutdown_or_deadline_after_relay_blocks_write(self):
        command = 'SET_HEATER_TEMPERATURE HEATER=extruder TARGET=%s WAIT=1'
        f = self.fixture()
        with self.assertRaisesRegex(gcode.CommandError, 'out of range'):
            f.dispatch.run_script(command % '400')
        self.assertNotIn('_RELAY_ON', f.trace)
        for stop_by_shutdown in (True, False):
            f = self.fixture()
            f.dispatch.register_command('_RELAY_ON', None)

            def relay(_):
                f.trace.append('relay')
                if stop_by_shutdown:
                    f.printer.is_shutdown.return_value = True
                else:
                    f.loop.pause(f.start + .18)
            f.dispatch.register_command('_RELAY_ON', relay)
            f.dispatch._handle_ready()
            f.nozzle.heater.set_temp(44.)
            f.start_script(command % '90')
            f.run()
            self.assertEqual(f.trace, ['relay', 'error'])
            self.assertEqual(f.nozzle.heater.target_temp, 44.)
            self.assertIn('shutdown' if stop_by_shutdown else 'timed out', f.errors[0])

    def test_lookahead_uses_the_same_deadline_before_target_write(self):
        f = self.fixture()
        f.toolhead.register_lookahead_callback.side_effect = lambda _: f.loop.pause(f.start + .18)
        f.nozzle.heater.set_temp(44.)
        f.start_script('M109 S90\nMARK')
        f.run()
        self.assertEqual((f.trace, f.nozzle.heater.target_temp), (['error'], 44.))
        self.assertIn('timed out', f.errors[0])

    def test_zero_nonwaiting_and_debug_output_keep_direct_setter(self):
        f = self.fixture()
        f.dispatch.run_script('M109 S-0\nSET_HEATER_TEMPERATURE HEATER=extruder '
                              'TARGET=85 WAIT=2\nM104 S90')
        self.assertEqual((f.trace, f.nozzle.heater.target_temp), (['_RELAY_ON'], 90.))
        f.printer.get_start_args.return_value = {'debugoutput': 'inert'}
        f.dispatch.run_script('M109 S60\nTEMPERATURE_WAIT SENSOR=extruder MINIMUM=200')
        self.assertEqual(f.nozzle.heater.target_temp, 60.)

    def test_buffered_ack_keeps_processing_independent_following_command(self):
        f = self.fixture()

        def buffered():
            with f.dispatch.get_mutex():
                f.dispatch._process_commands(['M109 S110', 'MARK'])
        f.at(0, buffered)
        f.run()
        self.assertEqual(f.trace, ['MARK'])
        self.assertTrue(any('timed out' in line for line in f.replies))
        self.assertEqual(f.replies.count('ok'), 2)

    def test_recent_nonfinite_sample_cannot_satisfy_an_open_range(self):
        f = self.fixture()
        f.sensor.get_wait_sample = lambda: (f.start, float('inf'))
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=5\nMARK')
        f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertNotIn('MARK', f.trace)

    def test_terminal_sample_failure_is_a_marked_command_error(self):
        f = self.fixture()
        f.sensor.get_wait_sample = Mock(side_effect=OSError('inert sensor failure'))
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MAXIMUM=5\nMARK')
        with self.assertLogs(level='ERROR'):
            f.run()
        self.assertIn('sample unavailable', f.errors[0])
        self.assertEqual((f.trace, f.other.target_temp), (['error'], 45.))


class FreshnessAdaptersTests(unittest.TestCase):
    def setUp(self):
        self.f = Fixture()
        self.addCleanup(self.f.loop.finalize)

    def test_generic_fan_probe_and_z_callbacks_attach_their_actual_sample_time(self):
        assignments = ((temperature_fan.TemperatureFan, 'temperature_callback'),
                       (temperature_probe.TemperatureProbe, '_temp_callback'),
                       (z_thermal_adjust.ZThermalAdjuster, 'temperature_callback'))
        for cls, callback in assignments:
            with self.subTest(adapter=cls.__name__):
                adapter = cls.__new__(cls)
                adapter.sensor = object()
                adapter.control = Mock()
                adapter.lock = threading.Lock()
                adapter.last_temp_time = adapter.last_temp_read_time = 0.
                adapter.measured_min = adapter.measured_max = adapter.smoothed_temp = 0.
                adapter.last_measurement = 0., 1000., 0.
                adapter.inv_smooth_time = 1.
                adapter.in_calibration = False
                self.assertIsNone(adapter.get_wait_sample())
                getattr(adapter, callback)(23., 0.)
                self.assertEqual(adapter.get_wait_sample(), (23., 0.))
                self.assertEqual(temperature_wait.fresh_value(adapter.get_wait_sample(), 24.), 0.)
                self.assertIsNone(temperature_wait.fresh_value(adapter.get_wait_sample(), 31.))
        self.f.sensor.temperature_callback(21., 42.)
        self.assertEqual(self.f.sensor.get_wait_sample(), (21., 42.))
        self.f.sensor.temperature_callback(22., float('nan'))
        self.assertIsNone(self.f.sensor.get_wait_sample())

    def test_host_kernel_read_has_a_timestamp_and_a_failed_read_revokes_it(self):
        cfg = self.f.config('[temperature_sensor host]\n', 'temperature_sensor host')
        with patch('builtins.open', return_value=io.StringIO('24000')) as source:
            host = temperature_host.Temperature_HOST(cfg)
        self.f.sensor.sensor = host
        host.setup_callback(self.f.sensor.temperature_callback)
        host._sample_pi_temperature(self.f.start)
        self.assertEqual(self.f.sensor.get_wait_sample(), (host.get_wait_source_time(), 24.))
        self.assertGreaterEqual(host.get_wait_source_time(), self.f.start)
        source.return_value.close()
        with self.assertLogs(level='ERROR'):
            host._sample_pi_temperature(self.f.start)
        self.assertIsNone(self.f.sensor.get_wait_sample())

    def test_userspace_mirror_updates_control_reading_without_a_freshness_claim(self):
        cfg = self.f.config('[temperature_sensor _drying_box_temp]\n'
                            'sensor_path: /dev/shm/drying_box_temp\n',
                            'temperature_sensor _drying_box_temp')
        with patch('builtins.open', return_value=io.StringIO('27000')):
            host = temperature_host.Temperature_HOST(cfg)
        self.f.sensor.sensor = host
        host.setup_callback(self.f.sensor.temperature_callback)
        host._sample_pi_temperature(self.f.start)
        self.assertEqual(self.f.sensor.get_temp(self.f.start)[0], 27.)
        self.assertIsNone(self.f.sensor.get_wait_sample())

    def test_combined_uses_oldest_matching_input_and_never_restamps_it(self):
        f = self.f
        f.sensor.temperature_callback(4., 21.)
        f.sample(f.nozzle.heater, 25.)
        combined = temperature_combined.PrinterSensorCombined.__new__(
            temperature_combined.PrinterSensorCombined)
        combined.printer, combined.sensors = f.printer, [f.sensor, f.nozzle.heater]
        combined.apply_mode, combined.max_deviation = min, 10.
        combined.last_temp = 0.
        combined.update_temp(12.)
        origin, value = combined.get_wait_sample()
        self.assertEqual((origin.oldest, value), (4., 21.))
        self.assertGreater(origin.newest, origin.oldest)
        self.assertIsNone(temperature_wait.fresh_value(
            temperature_wait.make_sample(combined, 12., 21.), 12.))
        f.sensor.sensor = SimpleNamespace(get_wait_source_time=lambda: None)
        combined.update_temp(13.)
        self.assertEqual(combined.last_temp, 21.)
        self.assertIsNone(temperature_wait.make_sample(combined, 13., 21.))
        f.sensor.get_wait_sample = Mock(side_effect=OSError('inert provenance failure'))
        combined.update_temp(13.1)
        self.assertEqual(combined.last_temp, 21.)
        self.assertIsNone(combined.get_wait_sample())

    def test_combined_held_nonzero_after_real_zero_is_not_a_fresh_sample(self):
        f = self.f
        f.sensor.temperature_callback(4., 0.)
        combined = temperature_combined.PrinterSensorCombined.__new__(
            temperature_combined.PrinterSensorCombined)
        combined.printer, combined.sensors = f.printer, [f.sensor]
        combined.apply_mode, combined.max_deviation = min, 10.
        combined.last_temp = 27.
        combined.update_temp(4.1)
        self.assertEqual(combined.last_temp, 27.)
        self.assertIsNone(combined.get_wait_sample())


class MatchedWorkflowTests(unittest.TestCase):
    def fixture(self, *, adaptive=False):
        f = Fixture()
        self.addCleanup(f.loop.finalize)
        f.inert_commands('G21', 'G90', 'M82', 'G28', 'M204', 'G1', 'G92', 'G91', 'M400',
                         'SET_STEPPER_ENABLE', 'SET_GCODE_OFFSET', 'BED_MESH_CLEAR',
                         'BED_MESH_PROFILE', 'BED_MESH_CALIBRATE', '_SCREEN_LED_ON',
                         'RESPOND', 'M106', 'DELTA_CALIBRATE', 'SAVE_VARIABLE', 'SAVE_CONFIG',
                         'POWER_LOSS_RESTART_PRINT', 'RESUME', '_CLEAR_POWER_LOSS_PARAMS')
        f.objects.update({
            'configfile': Mock(get_status=lambda _: {'settings': {
                'neopixel chamber_led': False, 'fan': {'max_power': 1.}}}),
            'bed_mesh': Mock(get_status=lambda _: {'profile_name': 'default'}),
            'print_stats': Mock(get_status=lambda _: {'state': 'paused'}),
            'save_variables': Mock(get_status=lambda _: {'variables': {
                'adaptive_bed_mesh': int(adaptive), 'adaptive_bed_heating': int(adaptive),
                'full_bed_mesh': 0, 'was_interrupted': True, 'sd_filename': 'fixture.gcode',
                'file_position': 0, 'absolute_extrude': True, 'e_pos': 0,
                'x_pos': 0, 'y_pos': 0, 'z_pos': 0, 'print_duration': 0,
                'filament_used': 0, 'nozzle_temp': 95, 'bed_temp': 60, 'bed_temp_out': 60,
                'chamber_fan_speed': 0, 'max_velocity': 200, 'max_accel': 1000,
                'minimum_cruise_ratio': .5, 'square_corner_velocity': 5,
                'speed_factor': 1, 'extrude_factor': 1, 'fan_speed': 0}}),
        })
        f.load_macro('M140')
        f.sample(f.inner, 60.)
        f.sample(f.outer, 60.)
        return f

    def test_matched_start_cleans_only_the_adaptive_zone_written_by_its_macro(self):
        f = self.fixture(adaptive=True)
        f.outer.set_temp(50.)
        f.load_macro('_START_GCODE')
        f.start_script('_START_GCODE X_MIN=0 X_MAX=0 Y_MIN=0 Y_MAX=0')
        f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertNotIn('BED_MESH_CALIBRATE', f.trace)
        self.assertEqual((f.inner.target_temp, f.outer.target_temp, f.other.target_temp),
                         (0., 50., 45.))
        self.assertEqual(f.manager._wait_cleanup_scopes, {})

    def test_matched_plr_and_bed_calibration_abort_at_wait_and_cleanup_owned_beds(self):
        for macro, successor in (('RESUME_PRINT_AFTER_PLR', 'POWER_LOSS_RESTART_PRINT'),
                                 ('CALIBRATION_BED', 'DELTA_CALIBRATE'),
                                 ('_CALIBRATION_BED_LEVELING_2', 'BED_MESH_CALIBRATE')):
            with self.subTest(macro=macro):
                f = self.fixture()
                f.load_macro(macro)
                f.start_script(macro)
                f.run()
                self.assertIn('timed out', f.errors[0])
                self.assertNotIn(successor, f.trace)
                self.assertEqual((f.inner.target_temp, f.outer.target_temp, f.other.target_temp),
                                 (0., 0., 45.))

    def test_matched_resume_failure_preserves_unowned_bed_and_suppresses_resume(self):
        f = self.fixture()
        f.inner.set_temp(55.)
        macro = f.load_macro('RESUME')
        macro.variables.update(nozzle_temp=95.)
        f.start_script('RESUME')
        f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertNotIn('RESUME', f.trace)
        self.assertNotIn('_CLEAR_POWER_LOSS_PARAMS', f.trace)
        self.assertEqual((f.inner.target_temp, f.nozzle.heater.target_temp), (55., 0.))

    def test_workflow_cannot_clear_same_value_bed_target_written_by_other_greenlet(self):
        f = self.fixture()
        f.load_macro('RESUME_PRINT_AFTER_PLR')
        f.start_script('RESUME_PRINT_AFTER_PLR')
        f.at(.03, lambda: f.manager.set_temperature(f.outer, 60.))
        f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertEqual((f.inner.target_temp, f.outer.target_temp), (0., 60.))

    def test_probe_calibration_existing_finalizer_owns_heat_cleanup(self):
        f = self.fixture()
        probe = temperature_probe.TemperatureProbe.__new__(temperature_probe.TemperatureProbe)
        probe.printer, probe.gcode = f.printer, f.dispatch
        probe.name = 'temperature_probe fixture'
        probe.cal_helper = Mock()
        probe.in_calibration = False
        probe.last_measurement = 25., 25., 25.
        probe.cal_extruder_temp, probe.cal_bed_temp = 75., 60.
        probe.cal_pos = None
        probe.cal_extruder_z = 45.
        probe._check_homed = Mock()
        probe._get_probe = Mock(return_value=Mock(get_status=lambda _: {
            'name': 'probe_eddy_current fixture'}))
        probe._get_speeds = Mock(return_value=(1., 1., 1.))
        f.toolhead.get_position.return_value = [0., 0., 0., 0.]
        f.inner.set_temp(60.)
        f.dispatch.register_command('TEMPERATURE_PROBE_CALIBRATE',
                                    probe.cmd_TEMPERATURE_PROBE_CALIBRATE)
        f.dispatch._handle_ready()
        with patch.object(temperature_probe.manual_probe, 'verify_no_manual_probe'):
            f.start_script('TEMPERATURE_PROBE_CALIBRATE TARGET=50\nMARK')
            f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertFalse(probe.in_calibration)
        probe.cal_helper.finish_calibration.assert_called_once_with(False)
        self.assertNotIn('MARK', f.trace)
        self.assertEqual((f.nozzle.heater.target_temp, f.inner.target_temp), (0., 60.))
