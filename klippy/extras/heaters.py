# Tracking of PWM controlled heaters and their temperature control
#
# Copyright (C) 2016-2025  Kevin O'Connor <kevin@koconnor.net>
#
# This file may be distributed under the terms of the GNU GPLv3 license.
import os, logging, threading, math
from greenlet import getcurrent
from . import temperature_wait

######################################################################
# Heater
######################################################################

KELVIN_TO_CELSIUS = -273.15
MAX_HEAT_TIME = 3.0
AMBIENT_TEMP = 25.
PID_PARAM_BASE = 255.
MAX_MAINTHREAD_TIME = 5.0
QUELL_STALE_TIME = 7.0

class Heater:
    phase1_inhibit = False
    target_generation = 0
    wait_sample = None

    def __init__(self, config, sensor):
        self.printer = config.get_printer()
        self.name = config.get_name()
        self.short_name = short_name = self.name.split()[-1]
        # Phase 1 has no rearm path, including after a process restart.
        self.phase1_inhibit = config.getsection(
            'flsun_thermal_shutdown').getboolean(
                'phase1_inhibit', False, note_valid=False) is True
        # Setup sensor
        self.sensor = sensor
        self.min_temp = config.getfloat('min_temp', minval=KELVIN_TO_CELSIUS)
        self.max_temp = config.getfloat('max_temp', above=self.min_temp)
        self.sensor.setup_minmax(self.min_temp, self.max_temp)
        self.sensor.setup_callback(self.temperature_callback)
        self.pwm_delay = self.sensor.get_report_time_delta()
        # Setup temperature checks
        self.min_extrude_temp = config.getfloat(
            'min_extrude_temp', 170.,
            minval=self.min_temp, maxval=self.max_temp)
        is_fileoutput = (self.printer.get_start_args().get('debugoutput')
                         is not None)
        self.can_extrude = self.min_extrude_temp <= 0. or is_fileoutput
        self.max_power = config.getfloat('max_power', 1., above=0., maxval=1.)
        self.smooth_time = config.getfloat('smooth_time', 1., above=0.)
        self.inv_smooth_time = 1. / self.smooth_time
        self.verify_mainthread_time = -999.
        self.lock = threading.Lock()
        self.last_temp = self.smoothed_temp = self.target_temp = 0.
        self.last_temp_time = 0.
        # pwm caching
        self.next_pwm_time = 0.
        self.last_pwm_value = 0.
        # Setup control algorithm sub-class
        algos = {'watermark': ControlBangBang, 'pid': ControlPID}
        algo = config.getchoice('control', algos)
        self.control = algo(self, config)
        # Setup output heater pin
        heater_pin = config.get('heater_pin')
        ppins = self.printer.lookup_object('pins')
        self.mcu_pwm = ppins.setup_pin('pwm', heater_pin)
        pwm_cycle_time = config.getfloat('pwm_cycle_time', 0.100, above=0.,
                                         maxval=self.pwm_delay)
        self.mcu_pwm.setup_cycle_time(pwm_cycle_time)
        self.mcu_pwm.setup_max_duration(MAX_HEAT_TIME)
        # Load additional modules
        self.printer.load_object(config, "verify_heater %s" % (short_name,))
        self.printer.load_object(config, "pid_calibrate")
        gcode = self.printer.lookup_object("gcode")
        gcode.register_mux_command("SET_HEATER_TEMPERATURE", "HEATER",
                                   short_name, self.cmd_SET_HEATER_TEMPERATURE,
                                   desc=self.cmd_SET_HEATER_TEMPERATURE_help)
        self.printer.register_event_handler("klippy:shutdown",
                                            self._handle_shutdown)
    def set_pwm(self, read_time, value):
        if self.phase1_inhibit:
            value = 0.
        invalid_target = not math.isfinite(self.target_temp)
        if invalid_target or self.target_temp <= 0. or read_time > self.verify_mainthread_time:
            value = 0.
        if ((not invalid_target or not self.last_pwm_value)
            and (read_time < self.next_pwm_time or not self.last_pwm_value)
            and abs(value - self.last_pwm_value) < 0.05):
            # No significant change in value - can suppress update
            return
        pwm_time = read_time + self.pwm_delay
        self.next_pwm_time = (pwm_time + MAX_HEAT_TIME
                              - (3. * self.pwm_delay + 0.001))
        self.last_pwm_value = value
        self.mcu_pwm.set_pwm(pwm_time, value)
        #logging.debug("%s: pwm=%.3f@%.3f (from %.3f@%.3f [%.3f])",
        #              self.name, value, pwm_time,
        #              self.last_temp, self.last_temp_time, self.target_temp)
    def temperature_callback(self, read_time, temp):
        with self.lock:
            time_diff = read_time - self.last_temp_time
            self.last_temp = temp
            self.last_temp_time = read_time
            self.control.temperature_update(read_time, temp, self.target_temp)
            temp_diff = temp - self.smoothed_temp
            adj_time = min(time_diff * self.inv_smooth_time, 1.)
            self.smoothed_temp += temp_diff * adj_time
            self.can_extrude = (self.smoothed_temp >= self.min_extrude_temp)
            self.wait_sample = temperature_wait.make_sample(
                self.sensor, read_time, self.smoothed_temp)
        #logging.debug("temp: %.3f %f = %f", read_time, temp)
    def _handle_shutdown(self):
        self.verify_mainthread_time = -999.
    # External commands
    def get_name(self):
        return self.name
    def get_pwm_delay(self):
        return self.pwm_delay
    def get_max_power(self):
        return self.max_power
    def get_smooth_time(self):
        return self.smooth_time
    def check_finite_target(self, target):
        if not math.isfinite(target):
            raise self.printer.command_error("Requested heater target must be finite")
    def _check_phase1_target(self, target):
        if self.phase1_inhibit and target:
            raise self.printer.command_error('FLSUN Phase 1 heat inhibit is active')

    def check_target(self, degrees):
        self.check_finite_target(degrees)
        self._check_phase1_target(degrees)
        if degrees and (degrees < self.min_temp or degrees > self.max_temp):
            raise self.printer.command_error(
                "Requested temperature (%.1f) out of range (%.1f:%.1f)"
                % (degrees, self.min_temp, self.max_temp))

    def _set_target_locked(self, degrees):
        self.target_temp = degrees
        self.target_generation += 1
        return self.target_generation

    def set_temp(self, degrees):
        self.check_target(degrees)
        with self.lock:
            return self._set_target_locked(degrees)

    def set_wait_target(self, degrees, wait, expected):
        with self.lock:
            self._check_wait_owner(wait, expected)
            self.check_target(degrees)
            wait.check()
            return self._set_target_locked(degrees)

    def clear_wait_target(self, generation):
        with self.lock:
            if self.target_generation == generation:
                self._set_target_locked(0.)

    def get_wait_sample(self):
        with self.lock:
            return temperature_wait.current_sample(self.sensor, self.wait_sample)

    def wait_ready(self, wait, generation, eventtime, clock):
        with self.lock:
            self._check_wait_owner(wait, generation)
            sample = temperature_wait.current_sample(self.sensor, self.wait_sample)
            temperature = temperature_wait.fresh_value(sample, clock(eventtime))
            if temperature is not None:
                wait.last_temperature = temperature
                if not self.control.check_busy(eventtime, temperature, self.target_temp):
                    return sample
            return None

    def _check_wait_owner(self, wait, generation):
        if self.target_generation != generation:
            raise wait.error("target ownership changed")

    def confirm_wait(self, wait, generation, sample, clock):
        with self.lock:
            self._check_wait_owner(wait, generation)
            eventtime = wait.check()
            current = temperature_wait.current_sample(self.sensor, self.wait_sample)
            return (current is sample
                    and temperature_wait.fresh_value(sample, clock(eventtime)) is not None)

    def get_temp(self, eventtime):
        est_print_time = self.mcu_pwm.get_mcu().estimated_print_time(eventtime)
        quell_time = est_print_time - QUELL_STALE_TIME
        with self.lock:
            if self.last_temp_time < quell_time:
                return 0., self.target_temp
            return self.smoothed_temp, self.target_temp
    def check_busy(self, eventtime):
        with self.lock:
            return self.control.check_busy(
                eventtime, self.smoothed_temp, self.target_temp)
    def set_control(self, control):
        with self.lock:
            old_control = self.control
            self.control = control
            self._set_target_locked(0.)
        return old_control

    def alter_target(self, target_temp):
        with self.lock:
            self.alter_target_locked(target_temp)

    def alter_target_locked(self, target_temp):
        # Autotune calls from temperature_callback while holding this lock.
        self.check_finite_target(target_temp)
        self._check_phase1_target(target_temp)
        if target_temp:
            target_temp = max(self.min_temp, min(self.max_temp, target_temp))
        self._set_target_locked(target_temp)
    def stats(self, eventtime):
        est_print_time = self.mcu_pwm.get_mcu().estimated_print_time(eventtime)
        if not self.printer.is_shutdown():
            self.verify_mainthread_time = est_print_time + MAX_MAINTHREAD_TIME
        with self.lock:
            target_temp = self.target_temp
            last_temp = self.last_temp
            last_pwm_value = self.last_pwm_value
        is_active = target_temp or last_temp > 50.
        return is_active, '%s: target=%.0f temp=%.1f pwm=%.3f' % (
            self.short_name, target_temp, last_temp, last_pwm_value)
    def get_status(self, eventtime):
        with self.lock:
            target_temp = self.target_temp
            smoothed_temp = self.smoothed_temp
            last_pwm_value = self.last_pwm_value
        return {'temperature': round(smoothed_temp, 2), 'target': target_temp,
                'power': last_pwm_value}
    cmd_SET_HEATER_TEMPERATURE_help = "Sets a heater temperature"
    def cmd_SET_HEATER_TEMPERATURE(self, gcmd):
        temp = gcmd.get_float('TARGET', 0.)
        self.check_target(temp)
        wait = gcmd.get_float('WAIT', 0) == 1
        pheaters = self.printer.lookup_object('heaters')
        before_set = None
        if "extruder" in self.short_name and temp > 0.5:
            gcode = self.printer.lookup_object('gcode')

            def before_set(guard=None):
                if guard is None:
                    gcode.run_script_from_command("_RELAY_ON")
                else:
                    gcode.run_relay_script("_RELAY_ON", guard)
        if wait:
            pheaters.set_wait_temperature(gcmd, self, temp, before_set)
            return
        if before_set is not None:
            before_set()
        pheaters.set_temperature(self, temp, False)


######################################################################
# Bang-bang control algo
######################################################################

class ControlBangBang:
    def __init__(self, heater, config):
        self.heater = heater
        self.heater_max_power = heater.get_max_power()
        self.max_delta = config.getfloat('max_delta', 2.0, above=0.)
        self.heating = False
    def temperature_update(self, read_time, temp, target_temp):
        if self.heating and temp >= target_temp+self.max_delta:
            self.heating = False
        elif not self.heating and temp <= target_temp-self.max_delta:
            self.heating = True
        if self.heating:
            self.heater.set_pwm(read_time, self.heater_max_power)
        else:
            self.heater.set_pwm(read_time, 0.)
    def check_busy(self, eventtime, smoothed_temp, target_temp):
        return smoothed_temp < target_temp-self.max_delta


######################################################################
# Proportional Integral Derivative (PID) control algo
######################################################################

# Start FLSUN Changes
#PID_SETTLE_DELTA = 1.
PID_SETTLE_DELTA = 3.
# End FLSUN Changes
PID_SETTLE_SLOPE = .1

class ControlPID:
    def __init__(self, heater, config):
        self.heater = heater
        self.heater_max_power = heater.get_max_power()
        self.Kp = config.getfloat('pid_Kp') / PID_PARAM_BASE
        self.Ki = config.getfloat('pid_Ki') / PID_PARAM_BASE
        self.Kd = config.getfloat('pid_Kd') / PID_PARAM_BASE
        self.min_deriv_time = heater.get_smooth_time()
        self.temp_integ_max = 0.
        if self.Ki:
            self.temp_integ_max = self.heater_max_power / self.Ki
        self.prev_temp = AMBIENT_TEMP
        self.prev_temp_time = 0.
        self.prev_temp_deriv = 0.
        self.prev_temp_integ = 0.
    def temperature_update(self, read_time, temp, target_temp):
        time_diff = read_time - self.prev_temp_time
        # Calculate change of temperature
        temp_diff = temp - self.prev_temp
        if time_diff >= self.min_deriv_time:
            temp_deriv = temp_diff / time_diff
        else:
            temp_deriv = (self.prev_temp_deriv * (self.min_deriv_time-time_diff)
                          + temp_diff) / self.min_deriv_time
        # Calculate accumulated temperature "error"
        temp_err = target_temp - temp
        temp_integ = self.prev_temp_integ + temp_err * time_diff
        temp_integ = max(0., min(self.temp_integ_max, temp_integ))
        # Calculate output
        co = self.Kp*temp_err + self.Ki*temp_integ - self.Kd*temp_deriv
        #logging.debug("pid: %f@%.3f -> diff=%f deriv=%f err=%f integ=%f co=%d",
        #    temp, read_time, temp_diff, temp_deriv, temp_err, temp_integ, co)
        bounded_co = max(0., min(self.heater_max_power, co))
        self.heater.set_pwm(read_time, bounded_co)
        # Store state for next measurement
        self.prev_temp = temp
        self.prev_temp_time = read_time
        self.prev_temp_deriv = temp_deriv
        if co == bounded_co:
            self.prev_temp_integ = temp_integ
    def check_busy(self, eventtime, smoothed_temp, target_temp):
        temp_diff = target_temp - smoothed_temp
        # Start FLSUN Changes
        #return (abs(temp_diff) > PID_SETTLE_DELTA
        #        or abs(self.prev_temp_deriv) > PID_SETTLE_SLOPE)
        return (abs(temp_diff) > PID_SETTLE_DELTA)
        # End FLSUN Changes


######################################################################
# Sensor and heater lookup
######################################################################

class PrinterHeaters:
    _wait_cleanup_scopes = None

    def __init__(self, config):
        self.printer = config.get_printer()
        self.heater_wait_timeout = temperature_wait.read_timeout(config, 'heater_wait_timeout')
        self.sensor_wait_timeout = temperature_wait.read_timeout(config, 'sensor_wait_timeout')
        self._wait_cleanup_scopes = {}
        self.sensor_factories = {}
        self.heaters = {}
        self.gcode_id_to_sensor = {}
        self.available_heaters = []
        self.available_sensors = []
        self.available_monitors = []
        self.has_started = self.have_load_sensors = False
        self.printer.register_event_handler("klippy:ready", self._handle_ready)
        self.printer.register_event_handler("gcode:request_restart",
                                            self.turn_off_all_heaters)
        # Register commands
        gcode = self.printer.lookup_object('gcode')
        gcode.register_command("TURN_OFF_HEATERS", self.cmd_TURN_OFF_HEATERS,
                               desc=self.cmd_TURN_OFF_HEATERS_help)
        gcode.register_command("M105", self.cmd_M105, when_not_ready=True)
        gcode.register_command("TEMPERATURE_WAIT", self.cmd_TEMPERATURE_WAIT,
                               desc=self.cmd_TEMPERATURE_WAIT_help)
    def load_config(self, config):
        self.have_load_sensors = True
        # Load default temperature sensors
        pconfig = self.printer.lookup_object('configfile')
        dir_name = os.path.dirname(__file__)
        filename = os.path.join(dir_name, 'temperature_sensors.cfg')
        try:
            dconfig = pconfig.read_config(filename)
        except Exception:
            logging.exception("Unable to load temperature_sensors.cfg")
            raise config.error("Cannot load config '%s'" % (filename,))
        for c in dconfig.get_prefix_sections(''):
            self.printer.load_object(dconfig, c.get_name())
    def add_sensor_factory(self, sensor_type, sensor_factory):
        self.sensor_factories[sensor_type] = sensor_factory
    def setup_heater(self, config, gcode_id=None):
        heater_name = config.get_name().split()[-1]
        if heater_name in self.heaters:
            raise config.error("Heater %s already registered" % (heater_name,))
        # Setup sensor
        sensor = self.setup_sensor(config)
        # Create heater
        self.heaters[heater_name] = heater = Heater(config, sensor)
        self.register_sensor(config, heater, gcode_id)
        self.available_heaters.append(config.get_name())
        return heater
    def get_all_heaters(self):
        return self.available_heaters
    def lookup_heater(self, heater_name):
        if heater_name not in self.heaters:
            raise self.printer.config_error(
                "Unknown heater '%s'" % (heater_name,))
        return self.heaters[heater_name]
    def setup_sensor(self, config):
        if not self.have_load_sensors:
            self.load_config(config)
        sensor_type = config.get('sensor_type')
        if sensor_type not in self.sensor_factories:
            raise self.printer.config_error(
                "Unknown temperature sensor '%s'" % (sensor_type,))
        return self.sensor_factories[sensor_type](config)
    def register_sensor(self, config, psensor, gcode_id=None):
        self.available_sensors.append(config.get_name())
        if gcode_id is None:
            gcode_id = config.get('gcode_id', None)
            if gcode_id is None:
                return
        if gcode_id in self.gcode_id_to_sensor:
            raise self.printer.config_error(
                "G-Code sensor id %s already registered" % (gcode_id,))
        self.gcode_id_to_sensor[gcode_id] = psensor
    def register_monitor(self, config):
        self.available_monitors.append(config.get_name())
    def get_status(self, eventtime):
        return {'available_heaters': self.available_heaters,
                'available_sensors': self.available_sensors,
                'available_monitors': self.available_monitors}
    def turn_off_all_heaters(self, print_time=0.):
        for heater in self.heaters.values():
            heater.set_temp(0.)
    cmd_TURN_OFF_HEATERS_help = "Turn off all heaters"
    def cmd_TURN_OFF_HEATERS(self, gcmd):
        self.turn_off_all_heaters()
    # G-Code M105 temperature reporting
    def _handle_ready(self):
        self.has_started = True
    def _get_temp(self, eventtime):
        # Tn:XXX /YYY B:XXX /YYY
        out = []
        if self.has_started:
            for gcode_id, sensor in sorted(self.gcode_id_to_sensor.items()):
                cur, target = sensor.get_temp(eventtime)
                out.append("%s:%.1f /%.1f" % (gcode_id, cur, target))
        if not out:
            return "T:0"
        return " ".join(out)
    def cmd_M105(self, gcmd):
        # Get Extruder Temperature
        reactor = self.printer.get_reactor()
        msg = self._get_temp(reactor.monotonic())
        did_ack = gcmd.ack(msg)
        if not did_ack:
            gcmd.respond_raw(msg)
    def _wait_for_temperature(self, heater, continue_wait=None, deadline=None):
        # Helper to wait on heater.check_busy() and report M105 temperatures
        if self.printer.get_start_args().get('debugoutput') is not None:
            return
        toolhead = self.printer.lookup_object("toolhead")
        gcode = self.printer.lookup_object("gcode")
        reactor = self.printer.get_reactor()
        eventtime = reactor.monotonic()
        while (not self.printer.is_shutdown()
               and (continue_wait is None or continue_wait(eventtime))
               and heater.check_busy(eventtime)):
            print_time = toolhead.get_last_move_time()
            gcode.respond_raw(self._get_temp(eventtime))
            waketime = eventtime + 1.
            if deadline is not None:
                waketime = min(waketime, deadline)
            eventtime = reactor.pause(waketime)
    def _record_wait_target(self, heater, generation):
        if self._wait_cleanup_scopes:
            for names, owned in self._wait_cleanup_scopes.get(getcurrent(), ()):
                if heater.short_name in names:
                    owned[heater] = generation

    def set_temperature(self, heater, temp, wait=False):
        toolhead = self.printer.lookup_object('toolhead')
        toolhead.register_lookahead_callback((lambda pt: None))
        self._record_wait_target(heater, heater.set_temp(temp))
        if wait and temp:
            self._wait_for_temperature(heater)

    def _clear_wait_targets(self, owned):
        failed = False
        for heater, generation in owned.items():
            try:
                heater.clear_wait_target(generation)
            except Exception:
                failed = True
                logging.exception("Unable to clear an owned temperature wait target")
        if failed:
            try:
                self.printer.invoke_shutdown("Unable to clear temperature wait target")
            except Exception:
                logging.exception("Unable to dispatch temperature wait shutdown")

    def run_with_wait_cleanup(self, names, run, context):
        # A nested script shares its command greenlet. Other reactor callbacks
        # do not acquire this workflow's ownership.
        task = getcurrent()
        scopes = self._wait_cleanup_scopes.setdefault(task, [])
        owned = {}
        scopes.append((names, owned))
        try:
            run(context)
        except self.printer.command_error as exc:
            if getattr(exc, 'temperature_wait_failed', False):
                self._clear_wait_targets(owned)
            raise
        finally:
            scopes.pop()
            if not scopes:
                del self._wait_cleanup_scopes[task]

    def set_wait_temperature(self, gcmd, heater, temp, before_set=None):
        heater.check_target(temp)
        if not temp or self.printer.get_start_args().get('debugoutput') is not None:
            if before_set is not None:
                before_set()
            self.set_temperature(heater, temp)
            return
        wait = temperature_wait.TemperatureWait(
            self.printer, gcmd, "%s target %.2f C" % (heater.short_name, temp),
            self.heater_wait_timeout)
        expected = heater.target_generation
        generation = None

        def allow_relay():
            return (not heater.phase1_inhibit and heater.target_generation == expected
                    and wait.allows_effect())

        try:
            wait.check()
            clock = self.printer.lookup_object('mcu').estimated_print_time
            if before_set is not None:
                before_set(allow_relay)
            wait.check()
            toolhead = self.printer.lookup_object('toolhead')
            toolhead.register_lookahead_callback(lambda pt: None)
            generation = heater.set_wait_target(temp, wait, expected)
            expected = generation
            self._record_wait_target(heater, generation)
            wait.run(lambda now: heater.wait_ready(wait, generation, now, clock),
                     lambda now: gcmd.respond_raw(self._get_temp(now)),
                     lambda sample: heater.confirm_wait(wait, generation, sample, clock))
        except Exception:
            wait.failed = True
            if generation is not None:
                self._clear_wait_targets({heater: generation})
            raise

    cmd_TEMPERATURE_WAIT_help = "Wait for a temperature on a sensor"
    def cmd_TEMPERATURE_WAIT(self, gcmd):
        sensor_name = gcmd.get('SENSOR')
        if sensor_name not in self.available_sensors:
            raise gcmd.error("Unknown sensor '%s'" % (sensor_name,))
        min_temp = gcmd.get_float('MINIMUM', float('-inf'))
        max_temp = gcmd.get_float('MAXIMUM', float('inf'), above=min_temp)
        if min_temp == float('-inf') and max_temp == float('inf'):
            raise gcmd.error(
                "Error on 'TEMPERATURE_WAIT': missing MINIMUM or MAXIMUM.")
        if math.isnan(min_temp) or math.isnan(max_temp) or not min_temp < max_temp:
            raise gcmd.error("TEMPERATURE_WAIT requires ordered temperature bounds")
        if self.printer.get_start_args().get('debugoutput') is not None:
            return
        wait = temperature_wait.TemperatureWait(
            self.printer, gcmd, sensor_name, self.sensor_wait_timeout)
        wait.check()
        sensor = self.heaters.get(sensor_name)
        if sensor is None:
            sensor = self.printer.lookup_object(sensor_name)
        sample = getattr(sensor, 'get_wait_sample', None)
        if sample is None:
            raise wait.error("has no sample freshness support")
        clock = self.printer.lookup_object('mcu').estimated_print_time

        def in_range(eventtime):
            value = temperature_wait.fresh_value(sample(), clock(wait.check()))
            if value is None:
                return False
            wait.last_temperature = value
            return min_temp <= value <= max_temp

        wait.run(in_range, lambda now: gcmd.respond_raw(self._get_temp(now)))

def load_config(config):
    return PrinterHeaters(config)
