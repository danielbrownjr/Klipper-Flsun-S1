"""Offline tests of shutdown sequencing through Klipper's real dispatcher.
Heater targets, power-loss status, persistence, UI, and motion are inert fakes.
"""
import ast
import configparser
import pathlib
import unittest
from contextlib import nullcontext
from unittest.mock import Mock

from klippy import gcode
from klippy.extras import flsun_thermal_shutdown, gcode_macro, heaters


class ShutdownTests(unittest.TestCase):
    def setUp(self):
        self.events = []
        self.saved = {}
        self.printer = Mock()
        self.printer.get_start_args.return_value = {}
        self.printer.command_error = gcode.CommandError
        self.printer.config_error = ValueError
        reactor = self.printer.get_reactor.return_value
        reactor.monotonic.return_value = 12.
        reactor.mutex.return_value = nullcontext()
        self.dispatch = gcode.GCodeDispatch(self.printer)
        self.objects = {'gcode': self.dispatch}
        self.printer.lookup_object.side_effect = self.lookup
        self.printer.load_object.side_effect = lambda config, name: self.objects[name]
        config = Mock()
        config.get_printer.return_value = self.printer
        self.objects['gcode_macro'] = gcode_macro.PrinterGCodeMacro(config)
        self.heaters = heaters.PrinterHeaters.__new__(heaters.PrinterHeaters)
        self.heaters.printer = self.printer
        self.heaters.heaters = {}
        self.targets = {'extruder': 210., 'heater_bed': 60.,
                        'heater_bed_2': 65., 'drying_box': 0.}
        for name in self.targets:
            heater = Mock()
            heater.get_status.side_effect = lambda now, name=name: {
                'target': self.targets[name]}
            heater.set_temp.side_effect = lambda target, name=name: self.set_target(name, target)
            self.heaters.heaters[name] = heater
            self.objects['heater_generic ' + name if name in (
                'heater_bed_2', 'drying_box') else name] = heater
        self.objects['heaters'] = self.heaters
        self.status('filament_switch_sensor power_loss', enabled=True)
        self.status('print_stats', state='printing', print_duration=123.,
                    filament_used=10.)
        self.status('virtual_sdcard', file_path='test.gcode', file_position=42)
        self.status('gcode_move', absolute_extrude=True,
                    gcode_position=gcode.Coord(1., 2., 3., 4.),
                    speed_factor=1., extrude_factor=1.)
        self.status('fan', speed=.5)
        self.status('fan_generic chamber_fan', speed=.2)
        self.status('toolhead', max_velocity=100., max_accel=1000.,
                    minimum_cruise_ratio=.5, square_corner_velocity=5.,
                    axis_maximum=gcode.Coord(100., 100., 300., 0.),
                    position=gcode.Coord(1., 2., 3., 4.))
        self.status('configfile', settings={'neopixel chamber_led': True})
        self.status('gcode_macro RESUME', m600_state=0)
        self.dispatch.register_command('TURN_OFF_HEATERS',
                                       self.heaters.cmd_TURN_OFF_HEATERS)
        self.dispatch.register_command('SAVE_VARIABLE', self.save)
        self.dispatch.register_command('CANCEL_PRINT',
                                       lambda command: self.events.append('cancel_base'))
        for name in ('_SCREEN_LED_ON', 'FAN_STOP', 'SET_FAN_SPEED',
                     '_NEOPIXELS_OFF', '_CHAMBER_LED_OFF', 'RESPOND', 'M400',
                     'SET_STEPPER_ENABLE', 'STEPPER_STOP', '_SHUTDOWN', 'G4',
                     'M106', 'UPDATE_DELAYED_GCODE', 'G90', 'G1', 'G28'):
            self.dispatch.register_command(name, self.record(name))
        self.shutdown = flsun_thermal_shutdown.FLSUNThermalShutdown(config)
        root = pathlib.Path(__file__).resolve().parents[2] / 'config/FLSUN S1'
        self.sections = configparser.RawConfigParser()
        self.sections.read(root / 'Configurations/macros.cfg')
        self.macros = {}
        for name in ('CANCEL_PRINT', '_FLSUN_CANCEL_PRINT_AFTER_OFF',
                     '_FLSUN_POWER_LOSS_AFTER_OFF', '_SAVE_POWER_LOSS_PARAMS',
                     '_CLEAR_POWER_LOSS_PARAMS'):
            section = 'gcode_macro ' + name
            cfg = Mock()
            cfg.get_printer.return_value = self.printer
            cfg.get_name.return_value = section
            cfg.get.side_effect = lambda key, default=None, section=section: self.sections.get(
                section, key, fallback=default)
            cfg.get_prefix_options.return_value = []
            macro = gcode_macro.GCodeMacro(cfg)
            self.macros[name] = macro
            if macro.rename_existing is not None:
                macro.handle_connect()
        printer_config = configparser.RawConfigParser()
        printer_config.read(root / 'printer.cfg')
        self.assertTrue(printer_config.has_section('flsun_thermal_shutdown'))
        self.button_template = gcode_macro.TemplateWrapper(
            self.printer, self.objects['gcode_macro'].env, 'power_loss:press_gcode',
            printer_config.get('gcode_button power_loss', 'press_gcode'))
        self.dispatch._handle_ready()

    def lookup(self, name, *default):
        if default:
            return self.objects.get(name, default[0])
        return self.objects[name]

    def status(self, name, **values):
        obj = Mock()
        obj.get_status.return_value = values
        self.objects[name] = obj

    def set_target(self, name, target):
        self.events.append(('target', name, target))
        self.targets[name] = target

    def record(self, name):
        def command(gcmd):
            self.events.append(name)
        return command

    def save(self, command):
        self.events.append('save')
        self.saved[command.get('VARIABLE')] = ast.literal_eval(command.get('VALUE'))

    def assert_off(self):
        self.assertTrue(all(value == 0. for value in self.targets.values()))

    def press(self):
        self.dispatch.run_script(self.button_template.render())

    def fail_save(self, command):
        self.assert_off()
        raise gcode.CommandError('injected storage failure')

    def test_power_loss_preserves_preoff_targets(self):
        self.press()
        self.assert_off()
        self.assertEqual(self.saved['nozzle_temp'], 210.)
        self.assertEqual(self.saved['bed_temp'], 60.)
        self.assertEqual(self.saved['bed_temp_out'], 65.)
        self.assertEqual(self.saved['file_position'], 42)
        self.assertTrue(self.saved['was_interrupted'])
        self.assertEqual(self.events[:4], [('target', name, 0.) for name in self.targets])
        self.assertIn('_SHUTDOWN', self.events)
        self.printer.invoke_shutdown.assert_not_called()

    def test_power_loss_save_error_stays_off_and_aborts(self):
        self.dispatch.register_command('SAVE_VARIABLE', None)
        self.dispatch.register_command('SAVE_VARIABLE', self.fail_save)
        with self.assertRaises(gcode.CommandError):
            self.press()
        self.assert_off()
        self.assertNotIn('STEPPER_STOP', self.events)
        self.printer.invoke_shutdown.assert_called()

    def test_capture_failure_clears_heaters(self):
        self.objects['extruder'].get_status.side_effect = RuntimeError('capture failed')
        with self.assertRaises(RuntimeError):
            self.press()
        self.assert_off()
        self.assertNotIn('save', self.events)
        self.printer.invoke_shutdown.assert_called()

    def test_template_render_failure_clears_heaters(self):
        self.objects['configfile'].get_status.side_effect = RuntimeError('status failed')
        with self.assertRaises(gcode.CommandError):
            self.press()
        self.assert_off()
        self.printer.invoke_shutdown.assert_called()

    def test_idle_power_loss_no_recovery_save(self):
        self.objects['print_stats'].get_status.return_value['state'] = 'standby'
        self.press()
        self.assert_off()
        self.assertNotIn('save', self.events)
        self.assertIn('_SHUTDOWN', self.events)

    def test_explicitly_disabled_sensor_preserves_noop(self):
        self.objects['filament_switch_sensor power_loss'].get_status.return_value['enabled'] = False
        self.press()
        self.assertEqual(self.events, [])

    def test_cancel_starts_off_before_clear_and_base(self):
        self.dispatch.run_script_from_command('CANCEL_PRINT X=4 Y=5 Z=10')
        self.assert_off()
        self.assertEqual(self.events[:4], [('target', name, 0.) for name in self.targets])
        self.assertIn('cancel_base', self.events)
        self.assertFalse(self.saved['was_interrupted'])
        self.printer.invoke_shutdown.assert_not_called()

    def test_cancel_clear_failure_keeps_off_and_aborts(self):
        self.dispatch.register_command('SAVE_VARIABLE', None)
        self.dispatch.register_command('SAVE_VARIABLE', self.fail_save)
        with self.assertRaises(gcode.CommandError):
            self.dispatch.run_script_from_command('CANCEL_PRINT')
        self.assert_off()
        self.printer.invoke_shutdown.assert_called()

    def test_cancel_render_failure_keeps_off_and_aborts(self):
        self.objects['toolhead'].get_status.side_effect = RuntimeError('status failed')
        with self.assertRaises(gcode.CommandError):
            self.dispatch.run_script_from_command('CANCEL_PRINT')
        self.assert_off()
        self.printer.invoke_shutdown.assert_called()

    def test_non_power_loss_save_uses_live_targets(self):
        self.dispatch.run_script_from_command('_SAVE_POWER_LOSS_PARAMS')
        self.assertEqual(self.saved['nozzle_temp'], 210.)
        self.assertEqual(self.saved['bed_temp_out'], 65.)
        self.assertEqual(self.targets['extruder'], 210.)


if __name__ == '__main__':
    unittest.main()
