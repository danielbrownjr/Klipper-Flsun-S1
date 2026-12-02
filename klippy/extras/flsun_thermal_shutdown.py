# FLSUN heater shutdown sequencing for cancellation and power loss.
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import math


class FLSUNThermalShutdown:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.phase1_inhibit = config.getboolean('phase1_inhibit', False) is True
        self.phase1_generation = object()
        self.phase1_reason = None
        self.phase1_shutdown_call_failed = False
        # Both entry-point files declare this module. Reject an incomplete
        # configuration rather than silently dispatching an unknown command.
        for section, option, expected in (
                ('gcode_button power_loss', 'press_gcode', '_FLSUN_POWER_LOSS'),
                ('gcode_macro CANCEL_PRINT', 'gcode',
                 '_FLSUN_CANCEL_PRINT {rawparams}'),
                ('gcode_macro CANCEL_PRINT', 'rename_existing', 'CANCEL_PRINT_BASE')):
            value = config.getsection(section).get(option, '', note_valid=False)
            if value.strip() != expected:
                raise self.printer.config_error(
                    'Incomplete FLSUN thermal shutdown configuration: %s %s'
                    % (section, option))
        self.printer.register_event_handler('klippy:connect', self._check_commands)
        self.gcode.register_command('_FLSUN_POWER_LOSS', self.cmd_power_loss)
        self.gcode.register_command('_FLSUN_CANCEL_PRINT', self.cmd_cancel)

    def _check_commands(self):
        # During connect, the dispatcher has not switched to its ready map.
        # Continuations have no rename_existing and are registered at load.
        for name in ('_FLSUN_POWER_LOSS_AFTER_OFF',
                     '_FLSUN_CANCEL_PRINT_AFTER_OFF',
                     '_SAVE_POWER_LOSS_PARAMS', '_CLEAR_POWER_LOSS_PARAMS'):
            if name not in self.gcode.ready_gcode_handlers:
                raise self.printer.config_error(
                    'Incomplete FLSUN thermal shutdown configuration: missing %s' % name)

    def request_phase1_stop(self, generation, reason):
        # Trusted reactor-thread callers only. No G-code, RPC or rearm path.
        if (not self.phase1_inhibit or generation is not self.phase1_generation
                or reason not in ('cancel', 'power loss')):
            raise self.printer.command_error('Invalid FLSUN Phase 1 stop request')
        if self.phase1_reason is not None:
            if reason == 'power loss':
                self.phase1_reason = reason
            return
        self.phase1_reason = reason
        # An ordered heater-specific off is unproven. Use existing coarse
        # shutdown without first taking the G-code mutex or reading heaters.
        # This records the attempt only; there is no output acknowledgement.
        try:
            self.printer.invoke_shutdown('FLSUN Phase 1 stop: ' + reason)
        except Exception:
            # Keep the inhibit even if dispatch (including its diagnostics)
            # fails. Do not report delivery or retry from this callback.
            self.phase1_shutdown_call_failed = True

    def get_status(self, eventtime):
        return {'phase1_inhibited': self.phase1_inhibit,
                'phase1_reason': self.phase1_reason,
                'phase1_shutdown_attempted': self.phase1_reason is not None,
                'phase1_shutdown_call_failed': self.phase1_shutdown_call_failed}

    def phase1_loss_event(self, eventtime, state):
        if state:
            self.request_phase1_stop(self.phase1_generation, 'power loss')

    def _off(self):
        self.printer.lookup_object('heaters').turn_off_all_heaters()

    def _fail_closed(self, message):
        # A failed capture, macro render or command must not leave the
        # interrupted print able to issue more heater commands.
        try:
            self._off()
        except Exception:
            logging.exception('FLSUN heater target clear failed')
        self.printer.invoke_shutdown(message)

    def cmd_power_loss(self, gcmd):
        if self.phase1_inhibit:
            raise gcmd.error('FLSUN Phase 1 power loss requires the PD3 input')
        try:
            now = self.printer.get_reactor().monotonic()
            sensor = self.printer.lookup_object(
                'filament_switch_sensor power_loss')
            if not sensor.get_status(now)['enabled']:
                # Preserve the existing explicit power-loss sensor policy.
                return
            printing = (self.printer.lookup_object('print_stats')
                        .get_status(now)['state'] == 'printing')
            targets = {}
            if printing:
                heaters = self.printer.lookup_object('heaters')
                for param, name in (('NOZZLE_TEMP', 'extruder'),
                                    ('BED_TEMP', 'heater_bed'),
                                    ('BED_TEMP_OUT', 'heater_bed_2')):
                    targets[param] = heaters.lookup_heater(name).get_status(
                        now)['target']
            # Capture only in-memory targets above. No template rendering,
            # serialization, logging of recovery data or storage before off.
            self._off()
            if not all(math.isfinite(value) for value in targets.values()):
                raise gcmd.error('Invalid FLSUN recovery heater target')
            script = '_FLSUN_POWER_LOSS_AFTER_OFF PRINTING=%d' % printing
            for name, value in targets.items():
                script += ' %s=%r' % (name, value)
            self.gcode.run_script_from_command(script)
        except Exception:
            self._fail_closed('FLSUN power-loss sequence failed')
            raise

    def _print_inactive(self):
        # A cancelled SD print can have no active worker but still be paused.
        # Only suppress shutdown when every status is known and inactive.
        now = self.printer.get_reactor().monotonic()
        sd = self.printer.lookup_object('virtual_sdcard')
        paused = self.printer.lookup_object('pause_resume').get_status(now)
        stats = self.printer.lookup_object('print_stats').get_status(now)
        return (sd.is_active() is False and paused['is_paused'] is False
                and stats['state'] in ('standby', 'complete', 'cancelled', 'error'))

    def cmd_cancel(self, gcmd):
        try:
            self._off()
        except Exception:
            self._fail_closed('FLSUN cancel heater target clear failed')
            raise
        try:
            if 'CANCEL_PRINT_BASE' not in self.gcode.ready_gcode_handlers:
                raise gcmd.error('FLSUN cancel base command missing')
            self.gcode.run_script_from_command(
                '_FLSUN_CANCEL_PRINT_AFTER_OFF '
                + gcmd.get_raw_command_parameters())
        except self.gcode.error:
            try:
                self._off()
                if not self._print_inactive():
                    self.printer.invoke_shutdown('FLSUN cancel sequence failed')
            except Exception:
                self._fail_closed('FLSUN cancel safety state unavailable')
            raise
        except Exception:
            self._fail_closed('FLSUN cancel sequence failed')
            raise


def load_config(config):
    return FLSUNThermalShutdown(config)
