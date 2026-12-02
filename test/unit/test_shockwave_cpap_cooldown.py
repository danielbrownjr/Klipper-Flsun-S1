"""CPAP cooldown ownership through the real dispatcher with inert outputs."""

import configparser
from contextlib import nullcontext
from pathlib import Path
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import reactor
from klippy import gcode
from klippy.extras import fan, gcode_macro, output_pin


class Fixture:
    def __init__(self, loop):
        printer = Mock()
        printer.get_start_args.return_value = {}
        printer.get_reactor.return_value = loop
        self.dispatch = gcode.GCodeDispatch(printer)
        cfg = Mock()
        cfg.get_printer.return_value = printer
        macro_engine = gcode_macro.PrinterGCodeMacro(cfg)
        printer.lookup_object.side_effect = {
            'gcode': self.dispatch, 'gcode_macro': macro_engine}.__getitem__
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
        cfg.get_name.return_value = 'gcode_macro M106'
        cfg.get.side_effect = lambda key, default=None: self.sections.get(
            'gcode_macro M106', key, fallback=default)
        cfg.get_prefix_options.return_value = []
        gcode_macro.GCodeMacro(cfg).handle_connect()
        self.dispatch._handle_ready()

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

    def test_start_hooks_invalidate_without_an_extra_pwm_request(self):
        for name in ('_START_PRINT', '_START_PRINT_RESUME'):
            with self.subTest(name=name):
                self.arm()
                first = self.f.macro_body(name).strip().splitlines()[0]
                self.assertEqual(first, '_FLSUN_CANCEL_FAN_COOLDOWN')
                self.f.run(first)
                self.assertIsNone(self.f.primary.cooldown)
        self.assertEqual(self.f.writes, [128/255., 128/255.])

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
        old = self.arm()
        self.f.primary._cancel_cooldown()  # Registered shutdown hook.
        self.f.dispatch._handle_shutdown()
        self.f.primary._expire_cooldown(old)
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
        trace = []
        original = f.primary._expire_cooldown
        def expiry(owner):
            trace.append(('waiting', f.dispatch.get_mutex().test()))
            original(owner)
            trace.append(('done', f.primary.cooldown))
        f.primary._expire_cooldown = expiry
        try:
            f.run('_FLSUN_FAN_COOLDOWN')
            now = loop.monotonic()
            # Keep the production duration fixed. Shorten only the fixture's
            # old deadline to force the contested order during a host test.
            f.primary.cooldown = (object(), now + .07)
            loop.update_timer(f.primary.cooldown_timer, now + .07)
            def nested_cancel(_):
                with f.dispatch.get_mutex():
                    loop.pause(loop.monotonic() + .12)
                    assert trace == [('waiting', True)], trace
                    f.dispatch.run_script_from_command('_FLSUN_FAN_COOLDOWN')
                    f.dispatch.run_script_from_command('_FLSUN_FAN_COOLDOWN')
            loop.register_callback(nested_cancel, now + .02)
            loop.register_callback(lambda _: loop.end(), now + .22)
            loop.run()
            self.assertEqual(trace, [('waiting', True), ('done', f.primary.cooldown)])
            self.assertIsNotNone(f.primary.cooldown)
            self.assertEqual(f.writes, [128/255.] * 3)
        finally:
            loop.finalize()
