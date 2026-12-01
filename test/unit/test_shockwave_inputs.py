"""Replay pinned downstream interfaces against inert event and position fixtures."""

import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from klippy import pins
from klippy.extras import buttons, gcode_button

# Mirror the legacy host's top-level import while retaining the test namespace.
with patch.dict(sys.modules, {"pins": pins}):
    from klippy.extras import probe


class MotorInputTests(unittest.TestCase):
    def test_packet_batch_turns_two_edges_into_zero_duration_notice(self):
        device = gcode_button.GCodeButton.__new__(gcode_button.GCodeButton)
        device.name = "motor_a"
        device.gcode = Mock()
        device.printer = SimpleNamespace(in_shutdown_state=False, invoke_shutdown=Mock())
        device.press_template = device.release_template = Mock()
        deferred = []
        host = buttons.MCU_buttons.__new__(buttons.MCU_buttons)
        host.__dict__.update(oid=1, ack_count=0, last_button=0, invert=0,
                             ack_cmd=Mock(), callbacks=[(1, 0, device.button_callback)],
                             reactor=SimpleNamespace(register_async_callback=deferred.append))
        host.handle_buttons_state({"ack_count": 0, "state": b"\x01\x00",
                                  "#receive_time": 100.0})
        for callback in deferred:
            callback(102.0)
        self.assertEqual(device.triggered_time, 0.0)
        device.gcode.run_script_from_command.assert_called_once()
        self.assertIn("calibrate", device.gcode.run_script_from_command.call_args.args[0])
        device.printer.invoke_shutdown.assert_not_called()

        device.button_callback(110.0, 1)
        device.button_callback(110.5, 0)
        device.printer.invoke_shutdown.assert_called_once()


class ProbeOffsetTests(unittest.TestCase):
    def test_cancelled_manual_reference_stages_nothing(self):
        instance = probe.ProbeCommandHelper.__new__(probe.ProbeCommandHelper)
        instance.printer = Mock()
        instance.probe_calibrate_finalize(None)
        instance.printer.lookup_object.assert_not_called()

    def test_manual_reference_and_runtime_origin_stage_different_calibrations(self):
        instance = probe.ProbeCommandHelper.__new__(probe.ProbeCommandHelper)
        instance.name = "probe"
        instance.probe_calibrate_z = 1.25
        objects = {"gcode": Mock(), "configfile": Mock(), "gcode_move": Mock()}
        objects["gcode_move"].get_status.return_value = {
            "homing_origin": SimpleNamespace(z=0.125)}
        instance.printer = SimpleNamespace(lookup_object=objects.__getitem__)
        instance.probe = SimpleNamespace(get_offsets=lambda: (0, 0, 0.5))
        instance.probe_calibrate_finalize((0, 0, 1.0))
        objects["configfile"].set.assert_called_once_with("probe", "z_offset", "0.250")
        objects["configfile"].set.reset_mock()
        instance.cmd_Z_OFFSET_APPLY_PROBE(Mock())
        objects["configfile"].set.assert_called_once_with("probe", "z_offset", "0.375")
