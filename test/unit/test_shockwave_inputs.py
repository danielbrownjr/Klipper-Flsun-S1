"""Replay pinned downstream interfaces against inert event and position fixtures."""

from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from klippy import pins

# Some Klipper modules use legacy top-level imports. Restore only that alias.
had_pins = "pins" in sys.modules
sys.modules.setdefault("pins", pins)
try:
    from klippy.extras import probe
finally:
    if not had_pins:
        del sys.modules["pins"]


class MotorInputTests(unittest.TestCase):
    def test_motor_packets_through_production_debounce_chain(self):
        root = Path(__file__).resolve().parents[2]
        fixture = Path(__file__).with_name("motor_reactor_fixture.py")
        subprocess.run([sys.executable, str(fixture), str(root / "klippy")],
                       timeout=10, check=True)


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
