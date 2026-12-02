"""Regression tests for nonfinite target rejection with an inert PWM sink."""

import threading
import unittest
from unittest.mock import Mock

from klippy import gcode
from klippy.extras import heaters


class FiniteTargetsTests(unittest.TestCase):
    def setUp(self):
        self.sink = Mock()
        self.printer = Mock()
        self.printer.command_error = gcode.CommandError
        self.printer.get_start_args.return_value = {}
        self.heater = heater = heaters.Heater.__new__(heaters.Heater)
        heater.printer, heater.mcu_pwm = self.printer, self.sink
        heater.lock = threading.Lock()
        heater.min_temp, heater.max_temp = 5., 250.
        heater.target_temp = 0.
        heater.last_pwm_value, heater.next_pwm_time = 0., 0.
        heater.verify_mainthread_time, heater.pwm_delay = 100., .1
        heater.max_power, heater.smooth_time = 1., 1.
        heater.short_name = "extruder"
        cfg = Mock()
        cfg.getfloat.return_value = 40.
        heater.control = heaters.ControlPID(heater, cfg)
        self.dispatch = gcode.GCodeDispatch(self.printer)
        controller = heaters.PrinterHeaters.__new__(heaters.PrinterHeaters)
        controller.printer = self.printer
        self.toolhead = Mock()
        objects = {"gcode": self.dispatch, "heaters": controller, "toolhead": self.toolhead}
        self.printer.lookup_object.side_effect = objects.__getitem__
        self.relay = Mock()
        self.dispatch.register_command("_RELAY_ON", self.relay)
        self.dispatch.register_mux_command("SET_HEATER_TEMPERATURE", "HEATER", "extruder",
                                           heater.cmd_SET_HEATER_TEMPERATURE)
        self.dispatch._handle_ready()

    def test_inhibited_extruder_rejects_positive_before_relay_or_lookahead(self):
        self.heater.phase1_inhibit = True
        with self.assertRaisesRegex(gcode.CommandError, 'inhibit'):
            self.dispatch.run_script_from_command(
                'SET_HEATER_TEMPERATURE HEATER=extruder TARGET=200')
        self.assertEqual(self.heater.target_temp, 0.)
        self.relay.assert_not_called()
        self.toolhead.register_lookahead_callback.assert_not_called()
        self.sink.set_pwm.assert_not_called()

    def test_inhibited_extruder_accepts_zero_and_signed_zero(self):
        self.heater.phase1_inhibit = True
        for value in ('0', '+0', '-0.0'):
            with self.subTest(value=value):
                self.dispatch.run_script_from_command(
                    f'SET_HEATER_TEMPERATURE HEATER=extruder TARGET={value}')
                self.assertEqual(self.heater.target_temp, 0.)
        self.relay.assert_not_called()
        self.assertEqual(self.toolhead.register_lookahead_callback.call_count, 3)
        self.sink.set_pwm.assert_not_called()

    def test_default_disabled_allows_positive_target_and_relay(self):
        self.assertFalse(self.heater.phase1_inhibit)
        self.dispatch.run_script_from_command(
            'SET_HEATER_TEMPERATURE HEATER=extruder TARGET=200')
        self.relay.assert_called_once()
        self.assertEqual(self.heater.target_temp, 200.)

    def test_finite_validation_precedes_inhibit_and_side_effects(self):
        self.heater.phase1_inhibit = True
        for value in ('nan', 'inf', '-inf'):
            with self.subTest(value=value):
                with self.assertRaisesRegex(gcode.CommandError, 'finite'):
                    self.dispatch.run_script_from_command(
                        f'SET_HEATER_TEMPERATURE HEATER=extruder TARGET={value}')
        self.assertEqual(self.heater.target_temp, 0.)
        self.relay.assert_not_called()
        self.toolhead.register_lookahead_callback.assert_not_called()

    def test_extended_input_rejects_before_relay_or_pwm_side_effects(self):
        for value in (float("nan"), float("inf"), float("-inf")):
            with self.subTest(value=value):
                with self.assertRaisesRegex(gcode.CommandError, "finite"):
                    self.dispatch.run_script_from_command(
                        f"SET_HEATER_TEMPERATURE HEATER=extruder TARGET={value}")
                self.assertEqual(self.heater.target_temp, 0.)
                self.heater.control.temperature_update(1., 25., self.heater.target_temp)
        self.relay.assert_not_called()
        self.toolhead.register_lookahead_callback.assert_not_called()
        self.sink.set_pwm.assert_not_called()

    def test_direct_and_autotune_target_routes_keep_previous_finite_value(self):
        self.heater.set_temp(50.)
        for setter in (self.heater.set_temp, self.heater.alter_target):
            for bad in (float("nan"), float("inf"), float("-inf")):
                with self.subTest(setter=setter.__name__, bad=bad):
                    with self.assertRaisesRegex(gcode.CommandError, "finite"):
                        setter(bad)
                    self.assertEqual(self.heater.target_temp, 50.)
        self.heater.set_temp(-0.)
        self.assertEqual(self.heater.target_temp, 0.)
        with self.assertRaises(gcode.CommandError):
            self.heater.set_temp(251.)
        self.heater.alter_target(251.)
        self.assertEqual(self.heater.target_temp, 250.)

    def test_nonfinite_stored_state_cannot_request_positive_pwm(self):
        self.heater.target_temp = float("nan")
        self.heater.last_pwm_value = .5
        self.heater.control.temperature_update(1., 25., self.heater.target_temp)
        self.sink.set_pwm.assert_called_once_with(1.1, 0.)

    def test_invalid_target_forces_off_even_below_pwm_cache_threshold(self):
        self.heater.target_temp = float("inf")
        self.heater.last_pwm_value = .01
        self.heater.next_pwm_time = 4.
        self.heater.set_pwm(1., 1.)
        self.sink.set_pwm.assert_called_once_with(1.1, 0.)

    def test_calibration_rejects_nonfinite_before_swapping_control(self):
        from klippy.extras import pid_calibrate
        original = self.heater.control
        self.printer.lookup_object("heaters").heaters = {"extruder": self.heater}
        calibrator = pid_calibrate.PIDCalibrate.__new__(pid_calibrate.PIDCalibrate)
        calibrator.printer = self.printer
        self.dispatch.register_command("PID_CALIBRATE", calibrator.cmd_PID_CALIBRATE)
        with self.assertRaisesRegex(gcode.CommandError, "finite"):
            self.dispatch.run_script_from_command(
                f"PID_CALIBRATE HEATER=extruder TARGET={float('nan')}")
        self.assertIs(self.heater.control, original)
        self.toolhead.get_last_move_time.assert_not_called()

    def test_rejected_target_leaves_verifier_with_finite_off_state(self):
        from klippy.extras import verify_heater
        with self.assertRaises(gcode.CommandError):
            self.heater.set_temp(float("nan"))
        verifier = verify_heater.HeaterCheck.__new__(verify_heater.HeaterCheck)
        self.heater.last_temp_time, self.heater.smoothed_temp = 1., 25.
        self.sink.get_mcu.return_value.estimated_print_time.return_value = 1.
        verifier.heater = self.heater
        verifier.hysteresis, verifier.approaching_target, verifier.error = 5., False, 0.
        self.assertEqual(verifier.check_event(1.), 2.)
        self.assertEqual(verifier.last_target, 0.)
