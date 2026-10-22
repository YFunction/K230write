"""无硬件回放：覆盖串口事务失步和工作 Z 坐标换算。"""

import sys
import os
import tempfile
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dexarm import DexArmError
from dexarm.arm import _parse_xyz
from dexarm.manual import ManualController, ManualControlError
from dexarm.transport import CommandError, Response, SerialTransport, TimeoutError_, TransportError


class FakeSerial:
    def __init__(self, *args, script=None, **kwargs):
        self.script = deque(script or [])
        self.pending = deque()
        self.writes = []
        self.is_open = True

    def write(self, data):
        self.writes.append(data)
        if self.script:
            self.pending.extend(self.script.popleft())
        return len(data)

    def read(self, size):
        return self.pending.popleft() if self.pending else b""

    def readline(self):
        return self.pending.popleft() if self.pending else b""

    def flush(self):
        pass

    def reset_input_buffer(self):
        self.pending.clear()

    def close(self):
        self.is_open = False


class TransportTests(unittest.TestCase):
    def _transport(self, script):
        fake = FakeSerial(script=script)
        serial_module = SimpleNamespace(
            Serial=lambda *a, **k: fake,
            EIGHTBITS=8, PARITY_NONE="N", STOPBITS_ONE=1,
        )
        context = patch.dict(sys.modules, {"serial": serial_module})
        context.start()
        self.addCleanup(context.stop)
        transport = SerialTransport("FAKE", timeout=0.001)
        transport.open()
        self.addCleanup(transport.close)
        return transport, fake

    def test_split_lines_and_ok(self):
        transport, fake = self._transport([[b"X:1 Y:2 Z:3 E:4\r", b"\nok\r", b"\n"]])
        result = transport.transact("M114", timeout_s=0.1)
        self.assertTrue(result.ok)
        self.assertEqual(result.lines, ["X:1 Y:2 Z:3 E:4", "ok"])
        self.assertEqual(fake.writes, [b"M114\r\n"])

    def test_error_is_not_success_and_blocks_next_command(self):
        transport, fake = self._transport([[b"echo:Unknown command: M999\r\nok\r\n"]])
        with self.assertRaises(CommandError):
            transport.transact("M999", timeout_s=0.1)
        with self.assertRaises(TransportError):
            transport.transact("M115", timeout_s=0.1)
        self.assertEqual(fake.writes, [b"M999\r\n"])

    def test_timeout_blocks_next_command(self):
        transport, fake = self._transport([[]])
        with self.assertRaises(TimeoutError_):
            transport.transact("M114", timeout_s=0.01)
        with self.assertRaises(TransportError):
            transport.transact("G1 X10", timeout_s=0.01)
        self.assertEqual(fake.writes, [b"M114\r\n"])

    def test_malformed_position_never_defaults_to_zero(self):
        with self.assertRaises(DexArmError):
            _parse_xyz(Response("M114", lines=["echo:busy", "ok"], ok=True))

    def test_get_position_prefers_real_over_planned(self):
        response = Response("M114", lines=[
            "X:12.95 Y:290.60 Z:-62.50 E:405.00",
            "Real position X:13.42 Y:291.32 Z:-55.73 E:405.00",
            "ok"], ok=True)
        self.assertEqual(_parse_xyz(response), (13.42, 291.32, -55.73, 405.))


class FakeArm:
    def __init__(self):
        self.xyz = [10.0, 200.0, 12.5, 0.0]
        self.transport = SimpleNamespace(port="/dev/ttyS2", baudrate=1000000)
        self.moves = []

    def sync(self, **kwargs):
        pass

    def get_position(self):
        return tuple(self.xyz)

    def send(self, code):
        if code != 'M114':
            raise AssertionError('unexpected command: '+code)
        row='X:%g Y:%g Z:%g E:%g'%tuple(self.xyz)
        return SimpleNamespace(text=row+'\nReal position '+row+'\nok')

    def get_firmware_version(self):
        return "Firmware V2.4.4"

    def get_hardware_version(self):
        return "Hardware V3.2"

    def move_to(self, **kwargs):
        self.moves.append(kwargs)
        for i, axis in enumerate("xyze"):
            if axis in kwargs:
                self.xyz[i] = kwargs[axis]


class ManualTests(unittest.TestCase):
    def test_work_height_profile_round_trip(self):
        fd, path = tempfile.mkstemp(dir=Path(__file__).resolve().parent)
        os.close(fd)
        os.unlink(path)
        try:
            arm = FakeArm()
            first = ManualController(arm, path)
            self.assertEqual(first.zero_at_current(), 12.5)
            second = ManualController(arm, path)
            self.assertIsNone(second.work_zero_device_z)
            self.assertEqual(second.load_zero(), 12.5)
        finally:
            if os.path.exists(path):
                os.unlink(path)

    def test_zero_jog_and_work_absolute(self):
        arm = FakeArm()
        control = ManualController(arm, "unused.json")
        saved = {}
        with patch.object(control, "_write_profile", side_effect=lambda data: saved.update(data)):
            self.assertEqual(control.zero_at_current(), 12.5)
        self.assertEqual(saved["device_zero_z_mm"], 12.5)
        self.assertEqual(control.work_z(12.5), 0.0)
        control.jog("z", -0.5)
        self.assertEqual(arm.xyz[2], 12.0)
        self.assertEqual(control.work_z(arm.xyz[2]), -0.5)
        control.axis_to("z", 2)
        self.assertEqual(arm.xyz[2], 14.5)

        next_session = ManualController(arm, "unused.json")
        self.assertIsNone(next_session.work_zero_device_z)
        with self.assertRaises(ManualControlError):
            next_session.axis_to("z", 0)
        with patch.object(next_session, "_read_profile", return_value=saved):
            self.assertEqual(next_session.load_zero(), 12.5)
        next_session.axis_to("z", 0)
        self.assertEqual(arm.xyz[2], 12.5)


if __name__ == "__main__":
    unittest.main()
