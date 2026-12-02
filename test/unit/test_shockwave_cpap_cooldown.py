"""CPAP cooldown ownership through the real dispatcher with inert outputs."""

import configparser
from contextlib import nullcontext
from io import StringIO
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import reactor
from klippy import gcode
from klippy.extras import fan, gcode_macro, output_pin, virtual_sdcard


class Fixture:
    def __init__(self, loop):
        printer = Mock()
        printer.get_start_args.return_value = {}
        printer.get_reactor.return_value = loop
        self.dispatch = gcode.GCodeDispatch(printer)
        cfg = Mock()
        cfg.get_printer.return_value = printer
        macro_engine = gcode_macro.PrinterGCodeMacro(cfg)
        self.printer = printer
        self.objects = {'gcode': self.dispatch, 'gcode_macro': macro_engine}
        printer.lookup_object.side_effect = self.objects.get
        printer.load_object.return_value = macro_engine
        with patch.object(fan, 'Fan') as fake:
            self.primary = fan.PrinterFan(cfg)
        self.output = fake.return_value
        self.writes = []
        self.output.set_speed_from_command.side_effect = self.writes.append
        self.chamber = Mock()
        self.dispatch.register_command('SET_FAN_SPEED', self.chamber)
        self.sections = configparser.RawConfigParser(strict=False)
        path = Path(__file__).resolve().parents[2] / (
            'config/FLSUN S1/Configurations/macros.cfg')
        self.sections.read(path)
        self.load_macro('M106')
        self.dispatch._handle_ready()

    def load_macro(self, name):
        cfg = Mock()
        section = 'gcode_macro ' + name
        cfg.get_printer.return_value = self.printer
        cfg.get_name.return_value = section
        cfg.get.side_effect = lambda key, default=None: self.sections.get(
            section, key, fallback=default)
        cfg.get_prefix_options.return_value = []
        macro = gcode_macro.GCodeMacro(cfg)
        if macro.rename_existing is not None:
            macro.handle_connect()

    def load_start_macros(self):
        self.objects['configfile'] = Mock()
        self.objects['configfile'].get_status.return_value = {'settings': {
            'tmc5160 extruder': {'run_current': 1.},
            'printer': {'max_velocity': 300., 'max_accel': 3000.,
                        'square_corner_velocity': 5.,
                        'minimum_cruise_ratio': .5},
        }}
        for cmd in ('_RELAY_ON', '_CLEAR_POWER_LOSS_PARAMS', 'SET_TMC_CURRENT',
                    'SET_VELOCITY_LIMIT', 'CLEAR_PAUSE', '_SCREEN_LED_ON', 'M114'):
            self.dispatch.register_command(cmd, Mock())
        for name in ('_START_PRINT', '_START_PRINT_RESUME'):
            self.load_macro(name)

    def emit(self, event):
        for registration in self.printer.register_event_handler.call_args_list:
            registered_event, handler = registration.args
            if registered_event == event:
                handler()

    def run(self, cmd):
        self.dispatch.run_script(cmd)

    def macro_body(self, name):
        return self.sections.get('gcode_macro ' + name, 'gcode')


class CooldownTests(unittest.TestCase):
    def setUp(self):
        self.loop = Mock(NEVER=float('inf'))
        self.loop.mutex.return_value = nullcontext()
        self.loop.monotonic.return_value = 10.
        self.f = Fixture(self.loop)

    def arm(self):
        self.f.run('_FLSUN_FAN_COOLDOWN')
        self.assertEqual(self.f.primary.cooldown[1], 70.)
        return self.f.primary.cooldown

    def test_new_primary_demand_and_explicit_off_invalidate(self):
        for command, speed in (('M106 S220', 220/255.), ('M106 S0', 0.),
                               ('M107', 0.), ('M106', 0.)):
            with self.subTest(command=command):
                old = self.arm()
                self.f.run(command)
                self.assertIsNone(self.f.primary.cooldown)
                self.assertEqual(self.f.writes[-1], speed)
                writes = list(self.f.writes)
                self.f.primary._expire_cooldown(old)
                self.assertEqual(self.f.writes, writes)

    def test_chamber_demand_does_not_invalidate_and_expiry_is_once(self):
        owner = self.arm()
        self.f.run('M106 P3 S220')
        self.assertEqual(self.f.writes, [128/255.])
        self.assertIs(self.f.primary.cooldown, owner)
        self.assertEqual(self.f.chamber.call_args.args[0].get_float('SPEED'),
                         220/255.)
        self.f.primary._expire_cooldown(owner)
        self.assertIs(self.f.primary.cooldown, owner)
        self.loop.monotonic.return_value = 70.
        self.f.primary._expire_cooldown(owner)
        self.f.primary._expire_cooldown(owner)
        self.assertEqual(self.f.writes, [128/255., 0.])

    def test_normal_start_requests_primary_off_and_fences_old_expiry(self):
        self.f.load_start_macros()
        self.arm()
        self.f.primary._cooldown_due(70.)
        pending_expiry = self.loop.register_callback.call_args.args[0]

        self.f.run('_START_PRINT')
        self.assertIsNone(self.f.primary.cooldown)
        self.assertEqual(self.f.writes, [128/255., 0.])

        self.f.run('M106 S220')
        self.loop.monotonic.return_value = 70.
        pending_expiry(70.)
        self.assertEqual(self.f.writes, [128/255., 0., 220/255.])
        self.f.chamber.assert_not_called()

    def test_recovery_start_invalidates_without_requesting_primary_off(self):
        self.f.load_start_macros()
        owner = self.arm()
        self.f.run('_START_PRINT_RESUME')

        self.assertIsNone(self.f.primary.cooldown)
        self.loop.monotonic.return_value = 70.
        self.f.primary._expire_cooldown(owner)
        self.assertEqual(self.f.writes, [128/255.])
        self.f.chamber.assert_not_called()

    def test_power_loss_restart_at_zero_offset_preserves_restored_fan(self):
        self.f.load_start_macros()
        sd = virtual_sdcard.VirtualSD.__new__(virtual_sdcard.VirtualSD)
        sd.gcode = self.f.dispatch
        sd.sdcard_dirname = '/unused'
        sd.get_file_list = Mock(return_value=[('job.gcode', 0)])
        sd.print_stats = Mock()
        sd.do_resume = Mock()
        self.f.dispatch.register_command('POWER_LOSS_RESTART_PRINT',
                                         sd.cmd_POWER_LOSS_RESTART_PRINT)

        # RESUME_PRINT_AFTER_PLR restores the primary request before restart.
        self.f.run('M106 S180')
        with (StringIO() as job, patch.object(virtual_sdcard, 'io') as file_io,
              patch.object(self.f.dispatch, 'run_script_from_command',
                           wraps=sd.gcode.run_script_from_command) as run_script):
            file_io.open.return_value = job
            self.f.run('POWER_LOSS_RESTART_PRINT FILENAME=job.gcode FILEPOSITION=0')
        run_script.assert_any_call('_START_PRINT_RESUME')
        sd.do_resume.assert_called_once_with()
        self.assertEqual(self.f.writes, [180/255.])
        self.f.chamber.assert_not_called()

    def test_nested_end_and_cancel_rearm_same_policy(self):
        end, cancel = (self.f.macro_body(n) for n in
                       ('_END_PRINT', '_FLSUN_CANCEL_PRINT_AFTER_OFF'))
        self.assertIn('_FLSUN_FAN_COOLDOWN', end)
        self.assertIn('_FLSUN_FAN_COOLDOWN', cancel)
        self.assertFalse(self.f.sections.has_section('delayed_gcode WAIT_COOLING'))
        old = self.arm()
        self.loop.monotonic.return_value = 20.
        self.f.run('_FLSUN_FAN_COOLDOWN')
        fresh = self.f.primary.cooldown
        self.assertEqual(fresh[1], 80.)
        self.loop.monotonic.return_value = 70.
        self.f.primary._expire_cooldown(old)
        self.assertIs(self.f.primary.cooldown, fresh)
        self.loop.monotonic.return_value = 80.
        self.f.primary._expire_cooldown(fresh)
        self.assertEqual(self.f.writes, [128/255., 128/255., 0.])

    def test_shutdown_disarms_pending_callback(self):
        self.arm()
        self.f.primary._cooldown_due(70.)
        pending_expiry = self.loop.register_callback.call_args.args[0]
        self.f.emit('klippy:shutdown')

        self.assertIsNone(self.f.primary.cooldown)
        self.assertFalse(self.f.dispatch.is_printer_ready)
        self.loop.update_timer.assert_called_with(self.f.primary.cooldown_timer,
                                                  self.loop.NEVER)
        self.loop.monotonic.return_value = 70.
        pending_expiry(70.)
        self.assertEqual(self.f.writes, [128/255.])

    def test_expiry_requires_ready_dispatcher_even_if_still_armed(self):
        owner = self.arm()
        self.f.primary._cooldown_due(70.)
        pending_expiry = self.loop.register_callback.call_args.args[0]
        # Isolate the readiness guard from the fan's separate shutdown hook.
        self.f.dispatch._handle_shutdown()
        self.loop.monotonic.return_value = 70.
        pending_expiry(70.)

        self.assertIs(self.f.primary.cooldown, owner)
        self.assertEqual(self.f.writes, [128/255.])

    def test_async_stop_does_not_purge_existing_request_queue(self):
        # A separate FAN_STOP limitation, deliberately unchanged by SW-016.
        mcu, config, printer = Mock(), Mock(), Mock()
        mcu.min_schedule_time.return_value = .01
        config.get_printer.return_value = printer
        applied = Mock(return_value=None)
        queue = output_pin.GCodeRequestQueue(config, mcu, applied)
        queue._queue_request(5., .8)
        queue.send_async_request(0., print_time=4.)
        self.assertEqual(queue.rqueue, [(5., .8)])
        queue._flush_notification(6., 6.)
        self.assertEqual(applied.call_args_list[0].args, (4., 0.))
        self.assertEqual(applied.call_args_list[1].args, (5., .8))


class ReactorCooldownTests(unittest.TestCase):
    def test_old_expiry_queued_on_mutex_cannot_erase_nested_rearm(self):
        with patch.object(reactor.chelper, 'get_ffi', return_value=(
                None, SimpleNamespace(get_monotonic=time.monotonic))):
            loop = reactor.SelectReactor()
        f = Fixture(loop)
        waiting = loop.completion()
        attempts = []
        owners = []
        timed_writes = []
        f.output.set_speed_from_command.side_effect = (
            lambda speed: timed_writes.append((speed, loop.monotonic())))
        expire = f.primary._expire_cooldown

        def observe_expiry(owner):
            contended = f.dispatch.get_mutex().test()
            attempts.append((owner, contended))
            if contended:
                waiting.complete(True)
            expire(owner)

        def arm_with_short_deadline():
            f.dispatch.run_script_from_command('_FLSUN_FAN_COOLDOWN')
            # Exercise the real timer with short deadlines only in this fixture.
            owner = (f.primary.cooldown[0], loop.monotonic() + .06)
            f.primary.cooldown = owner
            loop.update_timer(f.primary.cooldown_timer, owner[1])
            return owner

        def hold_and_rearm(_):
            with f.dispatch.get_mutex():
                old = arm_with_short_deadline()
                # Wait until the old expiry is actually contending for the mutex.
                self.assertTrue(waiting.wait(loop.monotonic() + 1.))
                f.dispatch.run_script_from_command('_FLSUN_FAN_COOLDOWN')
                fresh = arm_with_short_deadline()
                owners.extend((old, fresh))
                loop.register_callback(lambda _: loop.end(), fresh[1] + .08)

        f.primary._expire_cooldown = observe_expiry
        try:
            loop.register_callback(hold_and_rearm)
            loop.register_callback(lambda _: loop.end(), loop.monotonic() + 2.)
            loop.run()
            self.assertEqual([speed for speed, _ in timed_writes],
                             [128/255.] * 3 + [0.],
                             'latest cooldown must expire exactly once')
            old, fresh = owners
            self.assertGreaterEqual(timed_writes[-1][1], fresh[1])
            self.assertEqual(attempts, [(old, True), (fresh, False)])
            self.assertIsNone(f.primary.cooldown)
        finally:
            loop.finalize()
