# Support for a heated bed
#
# Copyright (C) 2018-2019  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.

import logging
import math
import re


M190_WAIT_TIMEOUT = 900.
M190_MAX_WAIT_TIMEOUT = 3600.
M190_ZERO = re.compile(r"[+-]?(?:0+(?:\.0*)?|\.0+)")
M190_SELECTOR = re.compile(r"[+-]?(?:0*[01](?:\.0*)?|\.0+)")


class PrinterHeaterBed:
    def __init__(self, config):
        self.printer = config.get_printer()
        self.m190_wait_timeout = config.getfloat(
            'm190_wait_timeout', M190_WAIT_TIMEOUT, above=0.,
            maxval=M190_MAX_WAIT_TIMEOUT)
        if not math.isfinite(self.m190_wait_timeout):
            raise config.error('m190_wait_timeout must be finite')
        self.m190_wait_active = False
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
        params = gcmd.get_command_parameters()
        extra = set(params) - {'M', 'N', '*', 'S', 'B'}
        if extra and 'S' not in params:
            raise gcmd.error('Unexpected M190 parameter')
        target = gcmd.get_float('S', 0.)
        zone = gcmd.get_float('B', -1.)
        if not math.isfinite(target) or target < 0. or zone not in (-1., 0., 1.):
            raise gcmd.error('Invalid M190 target or bed selector')
        if target or 'S' not in params:
            if extra:
                raise gcmd.error('Unexpected M190 parameter')
        else:
            # The dispatcher collapses duplicate parsed words. Reuse its lexer
            # on the original line so an ambiguous S or B cannot select off.
            dispatch = self.printer.lookup_object('gcode')
            line = gcmd.get_commandline().split(';', 1)[0].strip().upper()
            words = dispatch.args_r.split(line)[1::2]
            if (not M190_ZERO.fullmatch(params['S'])
                    or any(words.count(word) > 1 for word in ('M', 'N', '*', 'S', 'B'))
                    or ('B' in params and not M190_SELECTOR.fullmatch(params['B']))
                    or any(len(word) != 1 or word == 'E' for word in extra)):
                raise gcmd.error('Ambiguous M190 zero target or bed selector')
        if self.printer.is_shutdown():
            raise gcmd.error('Cannot start M190 during shutdown')
        if target and self.m190_wait_active:
            raise gcmd.error('Cannot start another M190 during a bed wait')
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

        reactor = self.printer.get_reactor()
        started = reactor.monotonic() if target else None
        deadline = started + self.m190_wait_timeout if target else None

        def check_deadline(eventtime):
            if self.printer.is_shutdown():
                raise gcmd.error('M190 interrupted by shutdown')
            if eventtime >= deadline:
                message = 'M190 bed wait timed out after %.3f s (limit %.3f s)' % (
                    eventtime - started, self.m190_wait_timeout)
                try:
                    message += self._m190_timeout_details(selected, zone)
                except Exception:
                    message += '; zone readings unavailable'
                raise gcmd.error(message)

        def check_wait(eventtime):
            if any(heater.get_status(eventtime)['target'] != target
                   for heater in selected):
                raise gcmd.error('M190 target changed during wait')
            check_deadline(eventtime)
            return True

        if target:
            self.m190_wait_active = True
        try:
            for heater in selected:
                if self.printer.is_shutdown():
                    raise gcmd.error('M190 interrupted by shutdown')
                if target:
                    check_deadline(reactor.monotonic())
                heaters.set_temperature(heater, target, False)
            if not target:
                return

            for heater in selected:
                check_wait(reactor.monotonic())
                heaters._wait_for_temperature(heater, check_wait, deadline)
                check_wait(reactor.monotonic())
        except Exception:
            self._clear_failed_wait(heaters)
            raise
        finally:
            if target:
                self.m190_wait_active = False

    def _m190_timeout_details(self, selected, zone):
        # Use cached values only. Do not query hardware or take a heater lock
        # for a diagnostic on the failed-wait cleanup path.
        labels = ('outer',) if zone == 1. else (
            ('inner',) if zone == 0. else ('inner', 'outer'))
        parts = []
        for label, heater in zip(labels, selected):
            values = []
            for field, attr in (('temperature', 'smoothed_temp'),
                                ('target', 'target_temp')):
                val = getattr(heater, attr, None)
                reading = '%.2f C' % val if (
                    isinstance(val, (int, float)) and math.isfinite(val)
                ) else 'unavailable'
                values.append('%s %s' % (field, reading))
            parts.append('%s %s' % (label, ', '.join(values)))
        return '; ' + '; '.join(parts)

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
