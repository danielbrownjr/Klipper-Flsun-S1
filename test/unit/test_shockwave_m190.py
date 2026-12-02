"""Pinned dispatcher tests with inert heaters and wait failpoints."""

from contextlib import nullcontext
import unittest
from unittest.mock import Mock

from klippy import gcode
from klippy.extras import heater_bed


class Heater:
    def __init__(self, target):
        self.target = target
        self.fail_off = False
        self.min_temp, self.max_temp = 0., 100.

    def set_temp(self, value):
        if value == 0 and self.fail_off:
            raise OSError("target setter failure")
        self.target = value

    def get_status(self, eventtime):
        return {"target": self.target}


class WaitTests(unittest.TestCase):
    def setUp(self):
        self.inner, self.outer, self.nozzle = [Heater(x) for x in (30, 40, 50)]
        self.heaters = Mock()
        self.heaters.heaters = {"heater_bed": self.inner,
                                "heater_bed_2": self.outer, "extruder": self.nozzle}
        self.heaters.lookup_heater.side_effect = self.heaters.heaters.__getitem__
        self.order = []
        self.heaters._wait_for_temperature.side_effect = self.wait
        self.heaters.set_temperature.side_effect = self.set_target
        self.printer = Mock()
        self.printer.get_start_args.return_value = {}
        self.printer.get_reactor.return_value.mutex.return_value = nullcontext()
        self.printer.get_reactor.return_value.monotonic.return_value = 2.
        self.printer.is_shutdown.return_value = False
        self.printer.config_error = ValueError
        self.printer.lookup_object.return_value = self.heaters
        self.dispatch = gcode.GCodeDispatch(self.printer)
        bed = heater_bed.PrinterHeaterBed.__new__(heater_bed.PrinterHeaterBed)
        bed.heater, bed.printer = self.inner, self.printer
        bed.m190_wait_timeout, bed.m190_wait_active = 900., False
        self.dispatch.register_command("M190", bed.cmd_M190)
        self.dispatch.register_command("SET_HEATER_TEMPERATURE", self.set_outer)
        self.printer.lookup_object.side_effect = {"gcode": self.dispatch,
                                                  "heaters": self.heaters}.__getitem__
        self.dispatch._handle_ready()
        self.wait_hook = lambda _: None

    def wait(self, heater, guard, deadline):
        if guard(2.):
            self.order.append(("wait", heater))
            self.wait_hook(heater)

    def set_target(self, heater, value, wait):
        self.order.append(("set", heater))
        heater.set_temp(value)
        if wait:
            self.wait_hook(heater)

    def set_outer(self, command):
        self.set_target(self.outer, command.get_float("TARGET"), command.get_int("WAIT"))

    def command(self, args="S60"):
        self.dispatch.run_script_from_command("M190 " + args)

    def targets(self):
        return self.inner.target, self.outer.target, self.nozzle.target

    def test_both_set_once_before_wait(self):
        self.command()
        self.assertEqual(self.order, [("set", self.inner), ("set", self.outer),
                                      ("wait", self.inner), ("wait", self.outer)])
        self.assertEqual(self.targets(), (60, 60, 50))

    def test_asymmetric_and_signed_zero(self):
        self.command("S70 B1")
        self.assertEqual(self.targets(), (30, 70, 50))
        self.command("S-0 B0")
        self.assertEqual(self.targets(), (0, 70, 50))
        self.command("S+0")
        self.assertEqual(self.targets(), (0, 0, 50))

    def test_first_and_second_wait_errors_clear_every_target(self):
        for fail_at in (self.inner, self.outer):
            with self.subTest(fail_at=fail_at):
                self.nozzle.target = 50
                def fail(heater):
                    if heater is fail_at:
                        raise gcode.CommandError("sensor fault")
                self.wait_hook = fail
                with self.assertRaisesRegex(gcode.CommandError, "sensor fault"):
                    self.command()
                self.assertEqual(self.targets(), (0, 0, 0))

    def test_cancel_during_wait_never_rearms(self):
        def cancel(_):
            self.inner.set_temp(0)
            self.outer.set_temp(0)
        self.wait_hook = cancel
        with self.assertRaisesRegex(gcode.CommandError, "target changed"):
            self.command()
        self.assertEqual(self.targets(), (0, 0, 0))
        self.assertNotIn(("wait", self.outer), self.order)

    def test_shutdown_before_start_and_during_wait(self):
        self.printer.is_shutdown.return_value = True
        with self.assertRaises(gcode.CommandError):
            self.command()
        self.assertEqual(self.order, [])
        self.printer.is_shutdown.return_value = False
        self.printer.config_error = ValueError
        def shutdown(_):
            self.printer.is_shutdown.return_value = True
        self.wait_hook = shutdown
        with self.assertRaises(gcode.CommandError):
            self.command()
        self.assertEqual(self.targets(), (0, 0, 0))

    def test_failed_target_clear_does_not_skip_later_heaters(self):
        self.inner.fail_off = True
        def fail(_):
            raise gcode.CommandError("sensor fault")
        self.wait_hook = fail
        with self.assertRaisesRegex(gcode.CommandError, "sensor fault"):
            self.command()
        self.assertEqual(self.targets(), (60, 0, 0))
        self.printer.invoke_shutdown.assert_called_once()

    def test_shutdown_while_staging_prevents_second_activation(self):
        def stage(heater, value, wait):
            self.set_target(heater, value, wait)
            if heater is self.inner:
                self.printer.is_shutdown.return_value = True
        self.heaters.set_temperature.side_effect = stage
        with self.assertRaisesRegex(gcode.CommandError, "interrupted"):
            self.command()
        self.assertNotIn(("set", self.outer), self.order)
        self.assertEqual(self.targets(), (0, 0, 0))

    def test_second_positive_setter_failure_clears_already_staged_inner(self):
        def stage(heater, value, wait):
            if heater is self.outer:
                raise gcode.CommandError("rejected target")
            self.set_target(heater, value, wait)
        self.heaters.set_temperature.side_effect = stage
        with self.assertRaisesRegex(gcode.CommandError, "rejected target"):
            self.command()
        self.assertEqual(self.targets(), (0, 0, 0))

    def test_out_of_range_secondary_is_rejected_before_any_write(self):
        self.outer.max_temp = 55.
        with self.assertRaisesRegex(gcode.CommandError, "out of range"):
            self.command()
        self.assertEqual(self.targets(), (30, 40, 50))
        self.assertEqual(self.order, [])

    def test_missing_secondary_is_a_command_error_without_side_effects(self):
        self.heaters.lookup_heater.side_effect = ValueError("missing")
        with self.assertRaisesRegex(gcode.CommandError, "secondary"):
            self.command()
        self.assertEqual(self.targets(), (30, 40, 50))
        self.assertEqual(self.order, [])
        self.printer.invoke_shutdown.assert_not_called()


class RealWaitTests(unittest.TestCase):
    def test_out_of_band_clear_stops_next_gcode_from_rearming(self):
        import threading
        from klippy.extras import heaters as module

        printer = Mock()
        printer.get_start_args.return_value = {}
        printer.is_shutdown.return_value = False
        clock = printer.get_reactor.return_value
        clock.monotonic.return_value = 10.
        dispatch = gcode.GCodeDispatch(printer)
        controller = module.PrinterHeaters.__new__(module.PrinterHeaters)
        controller.printer = printer
        controller.has_started = False
        controller.heaters = {}
        for name in ("heater_bed", "heater_bed_2", "extruder"):
            heater = module.Heater.__new__(module.Heater)
            heater.printer = printer
            heater.lock = threading.Lock()
            heater.min_temp, heater.max_temp = 0., 140.
            heater.max_power, heater.smooth_time = 1., 1.
            heater.smoothed_temp, heater.last_pwm_value, heater.target_temp = 25., 0., 0.
            pid_config = Mock()
            pid_config.getfloat.return_value = 50.
            heater.control = module.ControlPID(heater, pid_config)
            controller.heaters[name] = heater
        printer.lookup_object.side_effect = {"gcode": dispatch, "heaters": controller,
                                              "toolhead": Mock()}.__getitem__
        bed = heater_bed.PrinterHeaterBed.__new__(heater_bed.PrinterHeaterBed)
        bed.printer, bed.heater = printer, controller.heaters["heater_bed"]
        bed.m190_wait_timeout, bed.m190_wait_active = 900., False
        dispatch.register_command("M190", bed.cmd_M190)
        rearm = Mock()
        dispatch.register_command("REARM", rearm)
        dispatch._handle_ready()
        def out_of_band(_):
            controller.turn_off_all_heaters()
            return 11.
        clock.pause.side_effect = out_of_band
        with self.assertRaisesRegex(gcode.CommandError, "target changed"):
            dispatch.run_script_from_command("M190 S60\nREARM")
        clock.pause.assert_called_once()
        rearm.assert_not_called()
        self.assertTrue(all(h.target_temp == 0. for h in controller.heaters.values()))
