#!/usr/bin/env python3
"""Read-only audit of deployed paper-zero tasks; never opens a serial port."""

import hashlib
import json
import math
import sys
from pathlib import Path

sys.path.insert(0, "/opt/dexarm")
from dexarm.gcode_loader import Settings, compile_gcode


def main(root=Path("/root/hexbot_tasks/precomputed")):
    plans = sorted(root.rglob("task.plan.json"))
    failures = []
    checked = 0
    for plan_path in plans:
        try:
            plan = json.loads(plan_path.read_text(encoding="utf-8"))
            gcode = plan_path.with_name("task.gcode")
            payload = gcode.read_bytes()
            assert plan["task_id"] == plan_path.parent.name, "task ID mismatch"
            assert plan["coordinate_system"] == "paper_zero", "coordinate system mismatch"
            assert plan["gcode_file"] == "task.gcode", "GCode filename mismatch"
            assert hashlib.sha256(payload).hexdigest() == plan["gcode_sha256"], "GCode hash mismatch"
            initial = tuple(float(value) for value in plan["initial_work_xyze"])
            origin = float(plan.get("rail_origin_work_mm", 0))
            travel = float(plan["rail_required_travel_mm"])
            e_min = min(origin, initial[3])
            e_max = max(origin + travel, initial[3])
            if e_max - e_min < 1:
                e_max = e_min + 1
            settings = Settings(paper_z=float(plan["paper_z"]), initial=initial,
                                e_min=e_min, e_max=e_max, workspace=plan["workspace"])
            _, summary = compile_gcode(payload.decode("utf-8-sig"), settings)
            assert math.dist(summary["final_xyze"], initial) <= .001, "does not return to start"
            assert summary["bounds"]["E"][0] >= origin - .001, "E below task origin"
            assert summary["bounds"]["E"][1] <= origin + travel + .001, "E exceeds plan"
            checked += 1
        except (AssertionError, KeyError, OSError, TypeError, ValueError) as exc:
            failures.append({"task": str(plan_path.parent), "error": str(exc)})
    result = {"plans": len(plans), "checked": checked, "failures": failures}
    print(json.dumps(result, ensure_ascii=False))
    return 0 if plans and not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
