"""Acceptance controls for SW-015 exact-tree review findings R1 through R6."""

import io
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from klippy.extras import (bme280, output_pin, temperature_combined,
                           temperature_host, temperature_probe, temperature_sensor,
                           temperature_wait)
from klippy.toolhead import ToolHead
import test_sw015_temperature_wait as support


class BMP388Registers:
    """Inert Bosch STATUS and data registers with channel-specific read clears."""

    def __init__(self):
        self.status = 0
        self.temp = 0x032000
        self.pressure = 0x010203
        self.reads = []
        self.faults = {}

    def i2c_read(self, registers, length):
        address, = registers
        key = (address, length)
        self.reads.append(key)
        if key in self.faults:
            fault = self.faults.pop(key)
            if isinstance(fault, Exception):
                raise fault
            response = fault
        elif address == 0x03:
            response = bytes((self.status,))
        else:
            assert 0x04 <= address and address + length <= 0x0a, key
            frame = self.pressure.to_bytes(3, 'little') + self.temp.to_bytes(3, 'little')
            response = frame[address - 0x04:address - 0x04 + length]
        if 0x04 <= address < 0x07 and response:
            self.status &= ~0x20
        if address <= 0x09 and address + len(response) > 0x07:
            self.status &= ~0x40
        return {'response': response}


class ReviewRegressions(unittest.TestCase):
    def fixture(self, limit=.15):
        f = support.Fixture(limit)
        self.addCleanup(f.loop.finalize)
        return f

    def test_r1_lock_release_after_deadline_cannot_admit_a_target(self):
        f = self.fixture(.08)
        heater = f.nozzle.heater
        held, lookahead = threading.Event(), threading.Event()
        writes = Mock(wraps=heater._set_target_locked)
        heater._set_target_locked = writes

        def hold():
            held.set()
            if lookahead.wait(1.):
                time.sleep(.13)

        heater.control.temperature_update = lambda *_: hold()
        f.toolhead.register_lookahead_callback.side_effect = lambda _: lookahead.set()
        thread = threading.Thread(target=lambda: f.sample(heater, 23.), daemon=True)
        thread.start()
        try:
            self.assertTrue(held.wait(1.))
            f.start_script('M109 S90\nMARK')
            f.run(.31)
        finally:
            lookahead.set()
            thread.join(1.)
            self.assertFalse(thread.is_alive())
        self.assertIn('timed out', f.errors[0])
        self.assertEqual(f.trace, ['error'])
        writes.assert_not_called()

    def test_r1_real_lock_rechecks_shutdown_and_inhibit_without_writing(self):
        for inhibit in (False, True):
            with self.subTest(inhibit=inhibit):
                f = self.fixture()
                heater = f.nozzle.heater
                held, lookahead = threading.Event(), threading.Event()
                writes = Mock(wraps=heater._set_target_locked)
                heater._set_target_locked = writes

                def hold():
                    with heater.lock:
                        held.set()
                        if lookahead.wait(1.):
                            if inhibit:
                                heater.phase1_inhibit = True
                            else:
                                f.printer.is_shutdown.return_value = True

                thread = threading.Thread(target=hold, daemon=True)
                thread.start()
                try:
                    self.assertTrue(held.wait(1.))
                    f.toolhead.register_lookahead_callback.side_effect = lambda _: lookahead.set()
                    f.start_script('M109 S90\nMARK')
                    f.run(.23)
                finally:
                    lookahead.set()
                    thread.join(1.)
                    self.assertFalse(thread.is_alive())
                self.assertIn('inhibit' if inhibit else 'shutdown', f.errors[0])
                self.assertEqual(f.trace, ['error'])
                writes.assert_not_called()

    def producer(self, f):
        chip = bme280.BME280.__new__(bme280.BME280)
        chip.reactor, chip.mcu = f.loop, f.clock
        chip.temp = chip.pressure = 0.
        chip.min_temp, chip.max_temp = -20., 100.
        chip.printer = f.printer
        chip.setup_callback(f.sensor.temperature_callback)
        f.sensor.sensor = chip
        return chip

    def bmp388(self, f):
        chip = self.producer(f)
        chip.chip_type = 'BMP388'
        chip.chip_registers = bme280.BMP388_REGS
        chip.bmp388_temp_valid = False
        chip.t_fine = 0.
        chip.dig = dict.fromkeys((f'P{i}' for i in range(1, 12)), 0.)
        chip.dig.update(T1=0., T2=1. / 8192, T3=0., P1=.25, P5=90000., P6=100.)
        chip.i2c = BMP388Registers()
        return chip, chip.i2c

    def test_r2_bmp388_first_and_missing_conversions_do_not_renew_evidence(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        chip._sample_bmp388(f.start)
        self.assertIsNone(f.sensor.get_wait_sample())
        registers.status = 0x40
        chip._sample_bmp388(f.start)
        sample = f.sensor.get_wait_sample()
        self.assertEqual(temperature_wait.fresh_value(sample, f.loop.monotonic()), 25.)
        f.dispatch.run_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=25')
        for _ in range(2):
            chip._sample_bmp388(f.start)
            self.assertEqual(f.sensor.get_temp(f.start), (25., 0.))
            self.assertIsNone(f.sensor.get_wait_sample())
        self.assertEqual(registers.reads, [(0x03, 1), (0x03, 1), (0x07, 3),
                                          (0x03, 1), (0x03, 1)])
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=25\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('timed out', f.errors[0])

    def test_n1_bmp388_commands_do_not_admit_pressure_or_temperature(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        for status in (0, 0x10):
            registers.status = status
            chip._sample_bmp388(f.start)
            self.assertIsNone(f.sensor.get_wait_sample())
        self.assertEqual(registers.reads, [(0x03, 1), (0x03, 1)])
        self.assertEqual(chip.get_status(f.start), {'temperature': 0., 'pressure': 0.})

    def test_n1_bmp388_pressure_only_cannot_certify_initial_temperature(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        registers.status = 0x20
        chip._sample_bmp388(f.start)
        self.assertIsNone(f.sensor.get_wait_sample())
        self.assertEqual(chip.get_status(f.start), {'temperature': 0., 'pressure': 0.})
        self.assertEqual(registers.reads, [(0x03, 1)])
        self.assertEqual(registers.status, 0x20)

    def test_n1_bmp388_both_ready_reads_one_paired_burst_without_command_ready(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        for command in (0x00, 0x10):
            with self.subTest(command=command):
                registers.status = 0x60 | command
                registers.reads.clear()
                chip._sample_bmp388(f.start)
                self.assertEqual(registers.reads, [(0x03, 1), (0x04, 6)])
                self.assertEqual(registers.status, command)
                self.assertEqual(f.sensor.get_wait_sample()[1], 25.)
                self.assertAlmostEqual(chip.pressure, 1090.1275)

    def test_n1_bmp388_pressure_only_uses_valid_compensation_without_renewal(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        registers.status = 0x40
        chip._sample_bmp388(f.start)
        self.assertIsNotNone(f.sensor.get_wait_sample())
        self.assertEqual(registers.status, 0)
        registers.temp = 0x064000
        registers.status = 0x20
        registers.reads.clear()
        chip._sample_bmp388(f.start)
        self.assertEqual(registers.reads, [(0x03, 1), (0x04, 3)])
        self.assertEqual(registers.status, 0)
        self.assertAlmostEqual(chip.pressure, 1090.1275)
        self.assertEqual(f.sensor.get_temp(f.start), (25., 0.))
        self.assertIsNone(f.sensor.get_wait_sample())
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=25\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])

    def test_n1_bmp388_invalid_lengths_and_transport_errors_withdraw_origin(self):
        for status, register, failure in (
                (0x60, (0x03, 1), b''), (0x60, (0x03, 1), b'\x60\x00'),
                (0x40, (0x07, 3), b'\x00\x01'), (0x60, (0x04, 6), b'\x00' * 5),
                (0x60, (0x04, 6), OSError('inert I2C failure'))):
            with self.subTest(status=status, register=register, failure=failure):
                f = self.fixture()
                chip, registers = self.bmp388(f)
                registers.status = 0x60
                chip._sample_bmp388(f.start)
                before = chip.get_status(f.start)
                callback = Mock(wraps=chip._callback)
                chip.setup_callback(callback)
                registers.status = status
                registers.faults[register] = failure
                with self.assertRaises(OSError):
                    chip._sample_bmp388(f.start)
                self.assertIsNone(f.sensor.get_wait_sample())
                self.assertEqual(chip.get_status(f.start), before)
                callback.assert_not_called()
                registers.status = 0x20
                registers.reads.clear()
                chip._sample_bmp388(f.start)
                self.assertEqual(registers.reads, [(0x03, 1)])
                self.assertEqual(chip.get_status(f.start), before)
                callback.assert_called_once()

    def test_n1_bmp388_out_of_range_requests_shutdown_without_provenance(self):
        f = self.fixture()
        chip, registers = self.bmp388(f)
        chip.max_temp = 24.
        registers.status = 0x60
        chip._sample_bmp388(f.start)
        f.printer.invoke_shutdown.assert_called_once()
        self.assertEqual(f.sensor.get_temp(f.start), (25., 0.))
        self.assertIsNone(f.sensor.get_wait_sample())
        self.assertEqual(chip.pressure, 0.)

    def test_r2_bme680_invalid_temperature_preserves_cache_and_revokes_origin(self):
        f = self.fixture()
        chip = self.producer(f)
        chip.os_temp = chip.os_pres = 1
        chip.last_gas_time = f.loop.monotonic()
        chip.max_sample_time = 0.
        chip.write_register = Mock()
        chip._compensate_temp = Mock(return_value=27.)
        chip._compensate_pressure_bme680 = Mock(return_value=100000.)
        chip._compensate_humidity_bme680 = Mock(return_value=45.)
        chip.read_register = Mock(side_effect=(
            [bme280.EAS_NEW_DATA], [0, 0, 0, 0x80, 0, 0, 0, 0],
            [bme280.EAS_NEW_DATA], [0, 0, 0, 1, 0, 0, 0, 0],
            [bme280.EAS_NEW_DATA], [0, 0, 0, 0x80, 0, 0, 0, 0],
        ))
        with patch.object(f.loop, 'pause', side_effect=lambda when: when):
            chip._sample_bme680(f.start)
            self.assertIsNone(f.sensor.get_wait_sample())
            chip._sample_bme680(f.start)
            self.assertEqual(f.sensor.get_wait_sample()[1], 27.)
            chip._sample_bme680(f.start)
        self.assertEqual(f.sensor.get_temp(f.start)[0], 27.)
        self.assertIsNone(f.sensor.get_wait_sample())
        chip._compensate_temp.assert_called_once()

    def generic(self, timestamp, temp):
        obj = temperature_sensor.PrinterSensorGeneric.__new__(
            temperature_sensor.PrinterSensorGeneric)
        obj.sensor = object()
        obj.last_temp, obj.measured_min, obj.measured_max = 0., 1000., 0.
        obj.temperature_callback(timestamp, temp)
        return obj

    def combined(self, f, *sensors):
        obj = temperature_combined.PrinterSensorCombined.__new__(
            temperature_combined.PrinterSensorCombined)
        obj.printer, obj.sensors = f.printer, sensors
        obj.apply_mode, obj.max_deviation, obj.last_temp = max, 100., 0.
        obj.update_temp(f.start)
        return obj

    def test_r3_future_constituent_remains_invalid_through_nested_aggregation(self):
        f = self.fixture()
        prior = self.generic(f.start - 1., 25.)
        future = self.generic(f.start + 30., 45.)
        inner = self.combined(f, prior, future)
        outer = self.combined(f, prior, inner)
        self.assertEqual(outer.last_temp, 45.)
        f.sensor.sensor = outer
        f.sensor.temperature_callback(f.start, outer.last_temp)
        f.start_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=44\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('timed out', f.errors[0])

    def test_r3_valid_combined_sample_is_revoked_on_constituent_invalidation(self):
        f = self.fixture()
        first = self.generic(f.start - 2., 24.)
        second = self.generic(f.start - 1., 45.)
        combined = self.combined(f, first, self.combined(f, second))
        f.sensor.sensor = combined
        f.sensor.temperature_callback(f.start, combined.last_temp)
        f.dispatch.run_script('TEMPERATURE_WAIT SENSOR="temperature_sensor chamber" MINIMUM=44')
        self.assertIsNone(temperature_wait.fresh_value(combined.get_wait_sample(), f.start + 6.))
        second.temperature_callback(f.start, float('nan'))
        self.assertIsNone(combined.get_wait_sample())
        self.assertIsNone(f.sensor.get_wait_sample())
        self.assertEqual(combined.last_temp, 45.)

    def test_r3_raw_probe_precision_and_builtin_heater_wrapper_use_matched_values(self):
        f = self.fixture()
        probe = temperature_probe.TemperatureProbe.__new__(temperature_probe.TemperatureProbe)
        probe.sensor, probe.in_calibration = object(), False
        probe.cal_helper, probe.total_expansion = None, 0.
        f.nozzle.extruder_stepper = None
        probe.last_measurement, probe.total_expansion = (0., 1000., 0.), 0.
        probe.last_temp_read_time, probe.inv_smooth_time = 0., 1.
        probe._temp_callback(f.start, 25.125)
        f.sample(f.nozzle.heater, 24.)
        combined = self.combined(f, probe, f.nozzle)
        self.assertEqual(combined.last_temp, 25.125)
        self.assertEqual(temperature_wait.fresh_value(combined.get_wait_sample(), f.loop.monotonic()),
                         25.125)

    def test_pinned_drybox_mirror_stays_ineligible_for_wait_completion(self):
        f = self.fixture()
        text = (support.MACROS.parents[1] / 'printer.cfg').read_text()
        cfg = f.config(text, 'temperature_sensor _drying_box_temp')
        combined_cfg = f.config(text, 'heater_generic drying_box')
        with patch('builtins.open', return_value=io.StringIO('45000')) as opened:
            host = temperature_host.Temperature_HOST(cfg)
        self.addCleanup(opened.return_value.close)
        feeder = self.generic(f.start, 0.)
        feeder.sensor = host
        host.setup_callback(feeder.temperature_callback)
        f.objects['temperature_sensor _drying_box_temp'] = feeder
        combined = temperature_combined.PrinterSensorCombined(combined_cfg)
        combined._handle_connect()
        f.other.sensor = combined
        combined.setup_minmax(0., 80.)
        combined.setup_callback(f.other.temperature_callback)
        f.manager.available_sensors.append('heater_generic drying_box')
        f.objects['heater_generic drying_box'] = f.other
        for _ in range(3):
            host._sample_pi_temperature(f.loop.monotonic())
            combined._temperature_update_event(f.loop.monotonic())
            self.assertEqual(feeder.get_temp(f.start)[0], 45.)
            self.assertEqual(combined.last_temp, 45.)
            self.assertIsNone(f.other.get_wait_sample())
        f.start_script('TEMPERATURE_WAIT SENSOR="heater_generic drying_box" MINIMUM=44\nMARK')
        f.run()
        self.assertEqual(f.trace, ['error'])
        self.assertIn('timed out', f.errors[0])
        self.assertEqual(f.other.target_temp, 45.)

    def relay_fixture(self, limit):
        f = self.fixture(limit)
        pending = SimpleNamespace(timing_callbacks=[])
        f.toolhead.lookahead = SimpleNamespace(get_last=lambda: pending)
        f.toolhead.register_lookahead_callback = (
            lambda cb: ToolHead.register_lookahead_callback(f.toolhead, cb))
        output = output_pin.PrinterOutputPin.__new__(output_pin.PrinterOutputPin)
        output.scale, output.is_pwm, output.last_value = 1., False, 0.
        relay = []
        output.mcu_pin = SimpleNamespace(set_digital=lambda pt, value: relay.append(value))
        queue = output_pin.GCodeRequestQueue.__new__(output_pin.GCodeRequestQueue)
        queue.toolhead, queue.mcu, queue.rqueue, queue.next_min_flush_time = (
            f.toolhead, SimpleNamespace(min_schedule_time=lambda: 0.), [], 0.)
        queue.motion_queuing, queue.callback = Mock(), output._set_pin
        output.gcrq = queue
        f.dispatch.register_command('_RELAY_ON', None)
        f.load_macro('_RELAY_ON')
        f.dispatch.register_mux_command('SET_PIN', 'PIN', '_relay', output.cmd_SET_PIN)
        f.dispatch._handle_ready()
        def admit():
            callbacks = pending.timing_callbacks[:]
            pending.timing_callbacks.clear()
            for callback in callbacks:
                callback(f.loop.monotonic())
        def flush():
            queue._flush_notification(f.loop.monotonic(), f.loop.monotonic())
        return f, queue, relay, admit, flush

    def test_r4_failed_wait_cannot_late_admit_its_relay_but_unrelated_request_can(self):
        f, queue, relay, admit, flush = self.relay_fixture(.08)
        f.start_script('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=95 WAIT=1\nMARK')
        admitted = []
        def late():
            self.assertEqual(f.trace, ['error'])
            admit()
            admitted.append(tuple(queue.rqueue))
            flush()
            f.dispatch.run_script('_RELAY_ON')
            admit()
            flush()
        f.at(.14, late)
        f.run(.24)
        self.assertEqual(admitted, [()])
        self.assertEqual(relay, [1.])

    def test_r4_already_admitted_output_retains_its_flush_semantics(self):
        f, queue, relay, admit, flush = self.relay_fixture(.08)
        f.start_script('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=95 WAIT=1')
        f.at(.025, admit)
        f.at(.13, flush)
        f.run(.24)
        self.assertEqual(f.trace, ['error'])
        self.assertEqual(relay, [1.])

    def test_r4_early_error_revokes_relay_even_before_the_deadline(self):
        f, queue, relay, admit, flush = self.relay_fixture(1.)
        f.nozzle.heater.wait_ready = Mock(side_effect=f.printer.command_error('inert failure'))
        f.start_script('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=95 WAIT=1')
        f.at(.025, admit)
        f.at(.04, flush)
        f.run(.12)
        self.assertEqual(f.trace, ['error'])
        self.assertIn('inert failure', f.errors[0])
        self.assertFalse(queue.rqueue or relay)

    def test_r4_pending_relay_rejects_shutdown_before_wait_resumes(self):
        f, queue, relay, admit, flush = self.relay_fixture(.15)
        f.start_script('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=95 WAIT=1\nMARK')
        f.at(.015, lambda: setattr(f.printer.is_shutdown, 'return_value', True))
        f.at(.025, admit)
        f.at(.04, flush)
        f.run(.22)
        self.assertFalse(queue.rqueue or relay)
        self.assertEqual(f.trace, ['error'])
        self.assertIn('shutdown', f.errors[0])

    def test_r4_pending_relay_rejects_a_new_same_value_target_owner(self):
        f, queue, relay, admit, flush = self.relay_fixture(.13)
        f.start_script('SET_HEATER_TEMPERATURE HEATER=extruder TARGET=95 WAIT=1\nMARK')

        def replace_target():
            heater = f.nozzle.heater
            self.assertEqual(heater.target_temp, 95.)
            heater.set_temp(95.)

        f.at(.015, replace_target)
        f.at(.025, admit)
        f.at(.04, flush)
        f.run(.22)
        self.assertFalse(queue.rqueue or relay)
        self.assertEqual(f.trace, ['error'])
        self.assertEqual(f.nozzle.heater.target_temp, 95.)

    def test_r5_adaptive_start_range_error_clears_only_owned_preheat(self):
        setup = support.MatchedWorkflowTests()
        self.addCleanup(setup.doCleanups)
        f = setup.fixture(adaptive=True)
        f.outer.set_temp(52.)
        f.sample(f.nozzle.heater, 140.)
        f.load_macro('_START_GCODE')
        f.start_script('_START_GCODE X_MIN=0 X_MAX=0 Y_MIN=0 Y_MAX=0 HOTEND_TEMP=999')
        f.run()
        self.assertIn('out of range', f.errors[0])
        self.assertNotIn('G92', f.trace)
        self.assertEqual((f.nozzle.heater.target_temp, f.inner.target_temp, f.outer.target_temp,
                          f.other.target_temp), (0., 0., 52., 45.))

    def test_r5_plr_expiry_before_wait_write_clears_prior_nozzle_and_beds(self):
        setup = support.MatchedWorkflowTests()
        self.addCleanup(setup.doCleanups)
        f = setup.fixture()
        f.load_macro('RESUME_PRINT_AFTER_PLR')
        prior = []
        def delay(_):
            prior.append(f.nozzle.heater.target_temp)
            if len(prior) == 4:
                f.loop.pause(f.loop.monotonic() + .20)
        f.toolhead.register_lookahead_callback.side_effect = delay
        f.start_script('RESUME_PRINT_AFTER_PLR')
        f.run(.47)
        self.assertEqual(prior[-1], 95.)
        self.assertIn('timed out', f.errors[0])
        self.assertNotIn('POWER_LOSS_RESTART_PRINT', f.trace)
        self.assertEqual((f.nozzle.heater.target_temp, f.inner.target_temp, f.outer.target_temp,
                          f.other.target_temp), (0., 0., 0., 45.))

    def probe(self, f):
        probe = temperature_probe.TemperatureProbe.__new__(temperature_probe.TemperatureProbe)
        probe.printer, probe.gcode, probe.name = f.printer, f.dispatch, 'temperature_probe fixture'
        probe.cal_helper, probe.in_calibration = Mock(), False
        probe.last_measurement = 25., 25., 25.
        probe.cal_extruder_temp, probe.cal_bed_temp, probe.cal_pos, probe.cal_extruder_z = (
            75., 60., None, 45.)
        probe._check_homed = Mock()
        probe._get_probe = Mock(return_value=Mock(get_status=lambda _: {
            'name': 'probe_eddy_current fixture'}))
        probe._get_speeds = Mock(return_value=(1., 1., 1.))
        f.toolhead.get_position.return_value = [0., 0., 0., 0.]
        f.dispatch.register_command('TEMPERATURE_PROBE_CALIBRATE',
                                    probe.cmd_TEMPERATURE_PROBE_CALIBRATE)
        f.dispatch._handle_ready()
        return probe

    def test_r6_probe_timeout_preserves_unissued_bed_and_newer_same_value_nozzle(self):
        f = self.fixture()
        probe = self.probe(f)
        f.inner.set_temp(60.)
        with patch.object(temperature_probe.manual_probe, 'verify_no_manual_probe'):
            f.start_script('TEMPERATURE_PROBE_CALIBRATE TARGET=50\nMARK')
            f.at(.03, lambda: f.nozzle.heater.set_temp(75.))
            f.run()
        self.assertEqual(f.trace, ['_RELAY_ON', 'error'])
        self.assertIn('timed out', f.errors[0])
        self.assertEqual((f.inner.target_temp, f.nozzle.heater.target_temp), (60., 75.))
        probe.cal_helper.finish_calibration.assert_called_once_with(False)
        self.assertFalse(probe.in_calibration)

    def test_r6_probe_shutdown_preserves_original_error_and_finalizes(self):
        f = self.fixture()
        probe = self.probe(f)
        f.inner.set_temp(60.)
        def shutdown():
            f.printer.is_shutdown.return_value = True
            f.dispatch._handle_shutdown()
        with patch.object(temperature_probe.manual_probe, 'verify_no_manual_probe'):
            f.start_script('TEMPERATURE_PROBE_CALIBRATE TARGET=50\nMARK')
            f.at(.03, shutdown)
            f.run()
        self.assertIn('interrupted by shutdown', f.errors[0])
        self.assertNotIn('MARK', f.trace)
        self.assertEqual((f.inner.target_temp, f.nozzle.heater.target_temp), (60., 0.))
        probe.cal_helper.finish_calibration.assert_called_once_with(False)
        self.assertFalse(probe.in_calibration)

    def test_r6_probe_failed_owned_clear_still_finishes_and_retains_wait_error(self):
        f = self.fixture()
        probe = self.probe(f)
        f.nozzle.heater.clear_wait_target = Mock(side_effect=RuntimeError('inert clear failure'))
        f.inner.set_temp(60.)
        with (patch.object(temperature_probe.manual_probe, 'verify_no_manual_probe'),
              self.assertLogs(level='ERROR')):
            f.start_script('TEMPERATURE_PROBE_CALIBRATE TARGET=50\nMARK')
            f.run()
        self.assertIn('timed out', f.errors[0])
        self.assertEqual(f.inner.target_temp, 60.)
        f.printer.invoke_shutdown.assert_called_once()
        probe.cal_helper.finish_calibration.assert_called_once_with(False)

    def test_r6_normal_probe_completion_retains_existing_neutralization(self):
        f = self.fixture()
        probe = self.probe(f)
        probe.in_calibration = True
        probe.sample_count = 3
        f.nozzle.heater.set_temp(75.)
        f.inner.set_temp(60.)
        with patch.object(temperature_probe.manual_probe, 'verify_no_manual_probe'):
            probe.cmd_TEMPERATURE_PROBE_COMPLETE(None)
        self.assertEqual((f.inner.target_temp, f.nozzle.heater.target_temp), (0., 0.))
        probe.cal_helper.finish_calibration.assert_called_once_with(True)
