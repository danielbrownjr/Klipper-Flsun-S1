# Support for a heated bed
#
# Copyright (C) 2018-2019  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import math


class PrinterHeaterBed:
    def __init__(self, config):
        self.printer = config.get_printer()
        pheaters = self.printer.load_object(config, 'heaters')
        self.heater = pheaters.setup_heater(config, 'B')
        self.get_status = self.heater.get_status
        self.stats = self.heater.stats
        # Register commands
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command("M140", self.cmd_M140)
        gcode.register_command("M190", self.cmd_M190)
    def cmd_M140(self, gcmd, wait=False):
        # Set Bed Temperature
        temp = gcmd.get_float('S', 0.)
        # Start FLSUN Changes
        hotbed = gcmd.get_float('B', -1)
        # End FLSUN Changes
        pheaters = self.printer.lookup_object('heaters')
        # Start FLSUN Changes
        #pheaters.set_temperature(self.heater, temp, wait)
        gcode = self.printer.lookup_object('gcode')
        if hotbed == 0 or hotbed == -1:
            pheaters.set_temperature(self.heater, temp, False)
        if hotbed == 1 or hotbed == -1:
            gcode.run_script_from_command("SET_HEATER_TEMPERATURE HEATER=heater_bed_2 TARGET=%f WAIT=0" % temp)
        
        if wait:
            if hotbed == 0 or hotbed == -1:
                pheaters.set_temperature(self.heater, temp, True)
            if hotbed == 1 or hotbed == -1:
                gcode.run_script_from_command("SET_HEATER_TEMPERATURE HEATER=heater_bed_2 TARGET=%f WAIT=1" % temp)
        # End FLSUN Changes
    def cmd_M190(self, gcmd):
        target = gcmd.get_float('S', 0.)
        zone = gcmd.get_float('B', -1.)
        if not math.isfinite(target) or target < 0. or zone not in (-1., 0., 1.):
            raise gcmd.error('Invalid M190 target or bed selector')
        if self.printer.is_shutdown():
            raise gcmd.error('Cannot start M190 during shutdown')
        heaters = self.printer.lookup_object('heaters')
        selected = []
        if zone != 1.:
            selected.append(self.heater)
        if zone != 0.:
            try:
                selected.append(heaters.lookup_heater('heater_bed_2'))
            except self.printer.config_error as exc:
                raise gcmd.error('M190 secondary bed heater is unavailable') from exc
        for heater in selected:
            if target and not heater.min_temp <= target <= heater.max_temp:
                raise gcmd.error('M190 target out of range for a selected heater')

        try:
            for heater in selected:
                if self.printer.is_shutdown():
                    raise gcmd.error('M190 interrupted by shutdown')
                heaters.set_temperature(heater, target, False)
            if not target:
                return

            reactor = self.printer.get_reactor()

            def unchanged(eventtime):
                return all(heater.get_status(eventtime)['target'] == target
                           for heater in selected)

            for heater in selected:
                if self.printer.is_shutdown():
                    raise gcmd.error('M190 interrupted by shutdown')
                if not unchanged(reactor.monotonic()):
                    raise gcmd.error('M190 target changed during wait')
                heaters._wait_for_temperature(heater, unchanged)
                if not unchanged(reactor.monotonic()):
                    raise gcmd.error('M190 target changed during wait')
            if self.printer.is_shutdown():
                raise gcmd.error('M190 interrupted by shutdown')
        except Exception:
            self._clear_failed_wait(heaters)
            raise

    def _clear_failed_wait(self, heaters):
        failed = False
        for heater in tuple(heaters.heaters.values()):
            try:
                heater.set_temp(0.)
            except Exception:
                failed = True
                logging.exception('Unable to clear heater target after M190 error')
        if failed:
            try:
                self.printer.invoke_shutdown('Unable to clear heater target after M190 error')
            except Exception:
                logging.exception('Unable to dispatch shutdown after M190 error')


def load_config(config):
    return PrinterHeaterBed(config)
