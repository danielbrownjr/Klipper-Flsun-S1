"""Exercise the FLSUN bed macro through Klipper's real parser and handlers.
All heater operations are in-memory substitutes; no MCU or printer is used.
"""
import configparser
import pathlib
import unittest
from contextlib import nullcontext
from unittest.mock import Mock

from klippy import gcode
from klippy.extras import gcode_macro, heater_bed


class BedShutdownTests(unittest.TestCase):
    def setUp(self):
        self.targets = [60., 65.]
        self.printer = Mock()
        self.printer.get_start_args.return_value = {}
        self.printer.get_reactor.return_value.mutex.return_value = nullcontext()
        self.printer.command_error = gcode.CommandError
        self.printer.config_error = ValueError
        self.dispatch = gcode.GCodeDispatch(self.printer)
        self.bed = heater_bed.PrinterHeaterBed.__new__(
            heater_bed.PrinterHeaterBed)
        self.bed.printer = self.printer
        self.bed.heater = object()
        heaters = Mock()
        heaters.set_temperature.side_effect = self.set_inner
        config = Mock()
        config.get_printer.return_value = self.printer
        macro_engine = gcode_macro.PrinterGCodeMacro(config)
        objects = {'gcode': self.dispatch, 'gcode_macro': macro_engine,
                   'heaters': heaters}
        self.printer.lookup_object.side_effect = objects.__getitem__
        self.printer.load_object.return_value = macro_engine
        self.dispatch.register_command('M140', self.bed.cmd_M140)
        self.dispatch.register_command('M190', self.bed.cmd_M190)
        self.dispatch.register_command('SET_HEATER_TEMPERATURE', self.set_outer)
        path = (pathlib.Path(__file__).resolve().parents[2]
                / 'config/FLSUN S1/Configurations/macros.cfg')
        sections = configparser.RawConfigParser()
        sections.read(path)
        section = 'gcode_macro M140'
        config.get_name.return_value = section
        config.get.side_effect = lambda key, default=None: sections.get(
            section, key, fallback=default)
        config.get_prefix_options.return_value = ['variable_inner_bed_only']
        self.macro = gcode_macro.GCodeMacro(config)
        self.macro.handle_connect()
        self.dispatch._handle_ready()
        self.macro.variables['inner_bed_only'] = 1

    def set_inner(self, heater, target, wait):
        self.assertIs(heater, self.bed.heater)
        self.targets[0] = target

    def set_outer(self, command):
        self.assertEqual(command.get('HEATER'), 'heater_bed_2')
        self.targets[1] = command.get_float('TARGET')

    def run_command(self, command):
        self.dispatch.run_script_from_command(command)

    def test_implicit_off_clears_both_zones(self):
        for mode in (0, 1):
            for zero in ('0', '-0', '+0.0'):
                with self.subTest(mode=mode, zero=zero):
                    self.targets[:] = [60., 65.]
                    self.macro.variables['inner_bed_only'] = mode
                    self.run_command('M140 S' + zero)
                    self.assertEqual(self.targets, [0., 0.])

    def test_positive_target_preserves_adaptive_selection(self):
        self.run_command('M140 S55')
        self.assertEqual(self.targets, [55., 65.])
        self.macro.variables['inner_bed_only'] = 0
        self.run_command('M140 S50')
        self.assertEqual(self.targets, [50., 50.])

    def test_explicit_zone_and_both_zones(self):
        self.run_command('M140 S0 B1')
        self.assertEqual(self.targets, [60., 0.])
        self.targets[:] = [60., 65.]
        self.run_command('M140 S0 B0')
        self.assertEqual(self.targets, [0., 65.])
        self.run_command('M140 S0 B-1')
        self.assertEqual(self.targets, [0., 0.])

    def test_compact_and_numbered_commands(self):
        for command in ('M140S0', 'N12 M140 S0*32'):
            self.targets[:] = [60., 65.]
            self.run_command(command)
            self.assertEqual(self.targets, [0., 0.])

    def test_missing_temperature_keeps_legacy_noop(self):
        self.run_command('M140 B1')
        self.assertEqual(self.targets, [60., 65.])

    def test_invalid_parsed_zone_is_rejected(self):
        for zone in ('1.5', '-2', '3'):
            with self.subTest(zone=zone), self.assertRaises(gcode.CommandError):
                self.run_command('M140 S0 B' + zone)
        self.assertEqual(self.targets, [60., 65.])

    def test_zero_with_extra_words_clears_both_zones(self):
        for mode in (0, 1):
            self.macro.variables['inner_bed_only'] = mode
            for extra in ('T0', 'R0', 'H0', 'P0', 'BNAN', 'BINF'):
                with self.subTest(mode=mode, extra=extra):
                    self.targets[:] = [60., 65.]
                    self.run_command('M140 S0 ' + extra)
                    self.assertEqual(self.targets, [0., 0.])

    def test_zero_with_valid_explicit_zone_and_extra_word(self):
        self.run_command('M140 S0 B1 T0')
        self.assertEqual(self.targets, [60., 0.])

    def test_nonzero_unknown_words_and_empty_s_are_rejected(self):
        for command in ('M140 S60 T0', 'M140 S60 BNAN', 'M140 S',
                        'M140 SNAN', 'M140 B1 T0'):
            with self.subTest(command=command), self.assertRaises(gcode.CommandError):
                self.run_command(command)
            self.assertEqual(self.targets, [60., 65.])

    def test_invalid_parsed_temperature_is_rejected(self):
        for temperature in ('NAN', 'INF', '-INF', 'WRONG', '1E309'):
            with self.subTest(temperature=temperature), self.assertRaises(
                    gcode.CommandError):
                self.run_command('M140 S' + temperature)
        self.assertEqual(self.targets, [60., 65.])


    def test_m190_sets_both_before_waiting_sequentially(self):
        events = []
        def inner(heater, target, wait):
            self.set_inner(heater, target, wait)
            events.append(("inner", target, wait))
        def outer(command):
            self.set_outer(command)
            events.append(("outer", command.get_float("TARGET"),
                           bool(command.get_int("WAIT"))))
        self.printer.lookup_object("heaters").set_temperature.side_effect = inner
        self.dispatch.register_command("SET_HEATER_TEMPERATURE", None)
        self.dispatch.register_command("SET_HEATER_TEMPERATURE", outer)
        self.run_command("M190 S52")
        self.assertEqual(events, [
            ("inner", 52., False), ("outer", 52., False),
            ("inner", 52., True), ("outer", 52., True),
        ])
        events.clear()
        self.run_command("M190 S54 B1")
        self.assertEqual(self.targets, [52., 54.])
        self.assertEqual(events, [("outer", 54., False), ("outer", 54., True)])

    def test_m190_error_in_first_wait_leaves_both_targets_set(self):
        def inject(heater, target, wait):
            if wait:
                raise self.dispatch.error("injected first wait error")
            self.set_inner(heater, target, wait)
        self.printer.lookup_object("heaters").set_temperature.side_effect = inject
        with self.assertRaisesRegex(self.dispatch.error, "injected first wait"):
            self.run_command("M190 S52")
        self.assertEqual(self.targets, [52., 52.])


if __name__ == '__main__':
    unittest.main()
