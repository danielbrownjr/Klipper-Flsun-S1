"""Cold-only FLSUN inhibit tests with inert transport and heaters."""

import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

import reactor
from klippy import configfile, gcode
from klippy.extras import flsun_thermal_shutdown, gcode_button, heaters


def setup(loop=None, enabled=True, pin='PD3'):
    printer = Mock()
    printer.get_start_args.return_value = {}
    printer.get_state_message.return_value = ('shutdown', 'shutdown')
    printer.command_error = gcode.CommandError
    printer.config_error = configfile.error
    if loop is not None:
        printer.get_reactor.return_value = loop
    dispatch = gcode.GCodeDispatch(printer)
    printer.lookup_object.return_value = dispatch
    cfg = configfile.ConfigFileReader().build_fileconfig(
        '[flsun_thermal_shutdown]\nphase1_inhibit: %s\n'
        '[gcode_button power_loss]\npin: %s\npress_gcode: _FLSUN_POWER_LOSS\n'
        '[gcode_macro CANCEL_PRINT]\nrename_existing: CANCEL_PRINT_BASE\n'
        'gcode: _FLSUN_CANCEL_PRINT {rawparams}\n'
        % (enabled, pin), 'inert.cfg')
    config = configfile.ConfigWrapper(printer, cfg, {}, 'flsun_thermal_shutdown')
    service = flsun_thermal_shutdown.FLSUNThermalShutdown(config)
    return printer, dispatch, config, service


class Phase1Tests(unittest.TestCase):
    def test_startup_release_and_new_generation_never_arm(self):
        printer, _, _, first = setup()
        self.assertTrue(first.get_status(0.)['phase1_inhibited'])
        first.phase1_loss_event(1., 0)
        printer.invoke_shutdown.assert_not_called()
        _, _, _, second = setup()
        with self.assertRaisesRegex(gcode.CommandError, 'Invalid'):
            second.request_phase1_stop(first.phase1_generation, 'cancel')
        self.assertTrue(second.get_status(0.)['phase1_inhibited'])

    def test_duplicate_stop_and_loss_escalation(self):
        printer, _, _, service = setup()
        service.request_phase1_stop(service.phase1_generation, 'cancel')
        service.phase1_loss_event(1., 1)
        service.phase1_loss_event(2., 1)
        service.phase1_loss_event(3., 0)
        printer.invoke_shutdown.assert_called_once_with('FLSUN Phase 1 stop: cancel')
        self.assertEqual(service.get_status(0.)['phase1_reason'], 'power loss')

    def test_failed_shutdown_dispatch_is_reported_and_does_not_unlatch(self):
        printer, _, _, service = setup()
        printer.invoke_shutdown.side_effect = OSError('injected logging or transport error')
        service.phase1_loss_event(0., 1)
        service.phase1_loss_event(1., 0)
        status = service.get_status(0.)
        self.assertTrue(status['phase1_inhibited'])
        self.assertTrue(status['phase1_shutdown_attempted'])
        self.assertTrue(status['phase1_shutdown_call_failed'])

    def test_single_dedicated_pd3_registration_bypasses_script_and_recovery_toggle(self):
        printer, dispatch, config, service = setup()
        buttons, macros = Mock(), Mock()
        printer.load_object.side_effect = lambda cfg, name: {
            'buttons': buttons, 'gcode_macro': macros,
            'flsun_thermal_shutdown': service}[name]
        device = gcode_button.GCodeButton(config.getsection('gcode_button power_loss'))
        buttons.register_debounce_button.assert_called_once()
        self.assertEqual(buttons.register_debounce_button.call_args.args[0], 'PD3')
        with patch.object(dispatch, 'run_script') as script:
            device.button_callback(0., 1)
        script.assert_not_called()
        printer.invoke_shutdown.assert_called_once_with('FLSUN Phase 1 stop: power loss')

    def test_opt_in_rejects_alternate_loss_pin_before_registering(self):
        printer, _, config, _ = setup(pin='PD4')
        with self.assertRaisesRegex(configfile.error, 'dedicated PD3'):
            gcode_button.GCodeButton(config.getsection('gcode_button power_loss'))
        printer.load_object.assert_not_called()

    def test_default_has_no_phase1_ingress(self):
        printer, _, _, service = setup(enabled=False)
        with self.assertRaises(gcode.CommandError):
            service.request_phase1_stop(service.phase1_generation, 'cancel')
        printer.invoke_shutdown.assert_not_called()

    def test_managed_heater_fences_setters_and_pwm_with_stale_positive_state(self):
        printer, _, _, service = setup()
        heater = heaters.Heater.__new__(heaters.Heater)
        heater.printer, heater.lock = printer, threading.Lock()
        heater.phase1_inhibit = service.phase1_inhibit
        heater.min_temp, heater.max_temp = 0., 140.
        heater.target_temp, heater.last_pwm_value = 60., .5
        heater.verify_mainthread_time, heater.next_pwm_time = 100., 100.
        heater.pwm_delay, heater.mcu_pwm = .1, Mock()
        for setter in (heater.set_temp, heater.alter_target):
            with self.assertRaisesRegex(gcode.CommandError, 'inhibit'):
                setter(70.)
        heater.set_pwm(1., .8)
        heater.mcu_pwm.set_pwm.assert_called_once_with(1.1, 0.)
        heater.set_temp(0.)
        heater.alter_target(0.)
        self.assertEqual(heater.target_temp, 0.)

    def test_stop_attempt_does_not_depend_on_inventory_or_target_setters(self):
        printer, _, _, service = setup()
        printer.lookup_object.side_effect = RuntimeError('incomplete heater inventory')
        service.request_phase1_stop(service.phase1_generation, 'cancel')
        printer.invoke_shutdown.assert_called_once()
        self.assertTrue(service.get_status(0.)['phase1_inhibited'])

    def test_preexisting_synchronous_stall_delays_loss_delivery(self):
        with patch.object(reactor.chelper, 'get_ffi',
                          return_value=(None, SimpleNamespace(get_monotonic=time.monotonic))):
            loop = reactor.SelectReactor()
        printer, _, _, service = setup(loop)
        trace = []
        def stall(_):
            trace.append('stall entry')
            time.sleep(.04)  # Deliberately block this inert reactor callback.
            trace.append('stall exit')
        printer.invoke_shutdown.side_effect = lambda _: trace.append('stop')
        now = loop.monotonic()
        loop.register_callback(stall, now)
        loop.register_callback(lambda t: service.phase1_loss_event(t, 1), now + .01)
        loop.register_callback(lambda _: loop.end(), now + .1)
        try:
            loop.run()
            self.assertEqual(trace, ['stall entry', 'stall exit', 'stop'])
        finally:
            loop.finalize()

    def test_reactor_loss_arrives_while_ordinary_cancel_is_waiting_on_mutex(self):
        with patch.object(reactor.chelper, 'get_ffi',
                          return_value=(None, SimpleNamespace(get_monotonic=time.monotonic))):
            loop = reactor.SelectReactor()
        printer, dispatch, _, service = setup(loop)
        trace = []
        def shutdown(_):
            trace.append(('off', dispatch.get_mutex().test()))
            dispatch._handle_shutdown()
        printer.invoke_shutdown.side_effect = shutdown
        dispatch.register_command('HOLD', lambda _: loop.pause(loop.monotonic() + .15))
        cancel, later = Mock(), Mock()
        dispatch.register_command('CANCEL_PRINT', cancel)
        dispatch.register_command('LATER', later)
        dispatch._handle_ready()
        def run(command, outcome):
            try:
                dispatch.run_script(command)
            except gcode.CommandError:
                trace.append(outcome)
        now = loop.monotonic()
        loop.register_callback(lambda _: run('HOLD\nLATER', 'job rejected'), now)
        loop.register_callback(lambda _: run('CANCEL_PRINT', 'cancel rejected'), now + .03)
        loop.register_callback(lambda t: service.phase1_loss_event(t, 1), now + .06)
        loop.register_callback(lambda _: loop.end(), now + .25)
        try:
            loop.run()
            self.assertEqual(trace[0], ('off', True))
            self.assertCountEqual(trace[1:], ['job rejected', 'cancel rejected'])
            cancel.assert_not_called()
            later.assert_not_called()
        finally:
            loop.finalize()
