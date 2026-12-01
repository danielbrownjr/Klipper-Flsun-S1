# FLSUN heater shutdown sequencing for cancellation and power loss.
# This file may be distributed under the terms of the GNU GPLv3 license.
import logging
import math


class FLSUNThermalShutdown:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.gcode = self.printer.lookup_object('gcode')
        self.gcode.register_command('_FLSUN_POWER_LOSS', self.cmd_power_loss)
        self.gcode.register_command('_FLSUN_CANCEL_PRINT', self.cmd_cancel)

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

    def cmd_cancel(self, gcmd):
        try:
            self._off()
            self.gcode.run_script_from_command(
                '_FLSUN_CANCEL_PRINT_AFTER_OFF '
                + gcmd.get_raw_command_parameters())
        except Exception:
            self._fail_closed('FLSUN cancel sequence failed')
            raise


def load_config(config):
    return FLSUNThermalShutdown(config)
