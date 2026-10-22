#!/usr/bin/python3
"""Read-only on-device validation of the live Gwrite task pipeline."""

import hashlib
import importlib.util
import subprocess
import sys
from pathlib import Path


sys.path.insert(0, "/root")
menu_path = Path("/root/hexbot_task_menu.py")
spec = importlib.util.spec_from_file_location("hexbot_task_menu", menu_path)
menu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(menu)

tasks = menu.load_tasks()
presets = [task for task in tasks if task.pipeline_text]
if [task.pipeline_text for task in presets] != [text for _, text in menu.PIPELINE_PRESETS]:
    raise SystemExit("pipeline presets are missing or out of order")

for task in presets:
    process = subprocess.run(
        ["/usr/bin/python3", menu.GWRITE_SCRIPT, "--render", "--text", task.pipeline_text],
        cwd="/opt/gwrite", stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=120,
    )
    if process.returncode:
        raise SystemExit("render failed for %s: %s" %
                         (task.name, process.stderr.decode("utf-8", "replace")[-120:]))
    filename = "GWRITE_%s.gcode" % hashlib.sha256(
        task.pipeline_text.encode("utf-8")).hexdigest()[:12]
    rendered = menu.parse_task(
        Path(filename), {filename: task.pipeline_text},
        payload_override=process.stdout, live_pipeline=True,
    )
    if rendered.mode != "REAL MOTION":
        raise SystemExit("safety validation failed for %s: %s" %
                         (task.name, rendered.error))
    print("VALID %s %d commands" % (task.name, len(rendered.commands)))

saved = list(menu.TASK_DIR.glob("*.gcode"))
if saved:
    raise SystemExit("pipeline unexpectedly saved a G-code task")
print("PASS: six live pipelines validated; zero persistent task G-codes")
