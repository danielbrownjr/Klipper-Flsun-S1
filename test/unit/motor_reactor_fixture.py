"""Exercise real Klipper timer and debounce ordering inside a test subprocess."""

import sys
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch


def main():
    sys.path.insert(0, sys.argv[1])
    import reactor
    from extras import buttons, gcode_button

    for scenario in ("boot", "released", "short", "long"):
        with patch.object(reactor.chelper, "get_ffi",
                          return_value=(None, SimpleNamespace(get_monotonic=time.monotonic))):
            loop = reactor.SelectReactor()
        try:
            gpio = Mock()
            pins = Mock()
            pins.lookup_pin.return_value = {"chip": gpio, "chip_name": "mcu", "pin": "testpin",
                                            "invert": False, "pullup": False}
            gcode, macros = Mock(), Mock()
            printer = Mock()
            printer.in_shutdown_state = False
            printer.get_reactor.return_value = loop
            printer.lookup_object.side_effect = {"pins": pins, "gcode": gcode}.get
            config = Mock()
            config.get_printer.return_value = printer
            config.get_name.return_value = "gcode_button motor_a"
            config.get.side_effect = lambda name, default=None: "testpin" if name == "pin" else default
            config.getfloat.return_value = 0.
            registry = buttons.PrinterButtons(config)
            printer.load_object.side_effect = lambda _, name: {"buttons": registry, "gcode_macro": macros}.get(name)
            device = gcode_button.GCodeButton(config)
            host = registry.mcu_buttons["mcu"]
            host.oid, host.ack_cmd = 1, Mock()
            stamp = loop.monotonic() - 2
            steps = ([(b"\x01\x00", 0.)] if scenario == "boot" else
                     [(b"\x01", 0.), (b"\x00", .9), (b"\x01\x00", 1.)]
                     if scenario == "released" else
                     [(b"\x01", 0.), (b"\x00", .1 if scenario == "short" else .5)])
            sequence = 0
            for index, (packet, delay) in enumerate(steps):
                def receive(now, packet=packet, delay=delay, sequence=sequence):
                    host.handle_buttons_state({"ack_count": sequence, "state": packet,
                                               "#receive_time": stamp + delay})
                loop.register_callback(receive, loop.monotonic() + .03 * index)
                sequence += len(packet)
            loop.register_callback(lambda _: loop.end(), loop.monotonic() + .15)
            loop.run()
            assert gcode.run_script_from_command.call_count == (scenario == "short"), scenario
            assert printer.invoke_shutdown.call_count == (scenario == "long"), scenario
            if scenario == "boot":
                assert device.pressed_time == 0 and device.last_state == 0
            elif scenario == "released":
                assert abs(device.triggered_time - .9) < .001
        finally:
            loop.finalize()


if __name__ == "__main__":
    main()
