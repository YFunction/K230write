"""Manual-control backend that never opens a serial device.

The simulator models reported coordinates and command order, not DexArm
kinematics, collisions, acceleration, or physical reachability.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from pathlib import Path
from types import SimpleNamespace


class SimulatedArm:
    """The subset of DexArm used by ManualController, with persistent state."""

    def __init__(self, state_path):
        self.state_path = Path(state_path).expanduser()
        self.transport = SimpleNamespace(port="SIMULATOR", baudrate=0)
        self._position = [0.0, 300.0, 0.0, 0.0]
        self._connected = False
        self.last_feedrate = None

    def connect(self):
        if self.state_path.exists():
            with self.state_path.open("r", encoding="utf-8") as stream:
                state = json.load(stream)
            position = state.get("position") if isinstance(state, dict) else None
            if (not isinstance(state, dict) or state.get("schema") != 1
                    or not isinstance(position, list)
                    or len(position) != 4 or not all(
                        isinstance(v, (int, float)) and not isinstance(v, bool)
                        and math.isfinite(v) for v in position)):
                raise ValueError("invalid simulator state; move or remove the state file explicitly")
            self._position = [float(v) for v in position]
        self._connected = True
        return self

    def close(self):
        self._connected = False

    def _require_connected(self):
        if not self._connected:
            raise RuntimeError("simulator is not connected")

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        fd, temp_name = tempfile.mkstemp(prefix=".sim_state_", dir=str(self.state_path.parent))
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                json.dump({"schema": 1, "position": self._position}, stream)
                stream.write("\n")
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temp_name, self.state_path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def set_units_mm(self):
        self._require_connected()

    def set_absolute(self):
        self._require_connected()

    def sync(self, timeout_s=120.0):
        self._require_connected()

    def get_position(self):
        self._require_connected()
        return tuple(self._position)

    def get_firmware_version(self):
        return "SIMULATOR 1"

    def get_hardware_version(self):
        return "SIMULATOR"

    def move_to(self, x=None, y=None, z=None, e=None, feedrate=None, timeout_s=None):
        self._require_connected()
        update = [x, y, z, e]
        for value in update:
            if value is not None and (not isinstance(value, (int, float))
                                      or not math.isfinite(value)):
                raise ValueError("simulated position must be finite")
        if feedrate is not None and (not isinstance(feedrate, (int, float))
                                     or not math.isfinite(feedrate) or feedrate <= 0):
            raise ValueError("feedrate must be positive and finite")
        for index, value in enumerate(update):
            if value is not None:
                self._position[index] = float(value)
        self.last_feedrate = feedrate
        self._save()

    def home(self, timeout_s=120.0):
        self._require_connected()
        self._position = [0.0, 300.0, 0.0, 0.0]
        self._save()

    def quickstop(self):
        self._require_connected()
        # Simulated moves complete immediately; there is no pending motion.
