"""Custom trajectories must become checked, reloadable writing tasks."""
import json
from ipaddress import IPv4Interface
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))
sys.path.insert(0, str(WEB.parent / "dexarm_control"))

from controller import Controller
from app import create_app
from custom_tasks import build_custom_task
from shared_control import snapshot
import time


class CustomTaskTests(unittest.TestCase):
    def test_eight_characters_use_rail_and_full_sized_character_boxes(self):
        text = "春夏秋冬梅兰竹菊"
        trajectory = {"coordinate_system": "arc", "characters": [
            {"character": char, "strokes": [{"points": [
                [index * 24, 270, 0, .5], [index * 24 + 2, 272, 0, .5]]}]}
            for index, char in enumerate(text)]}
        _, payload, plan, preview = build_custom_task(text, json.dumps(trajectory).encode())
        self.assertEqual(plan["rail_required_travel_mm"], 840)
        self.assertEqual(plan["source_scales"], [50] * 8)
        self.assertIn(b"G1 E840 F900", payload)
        self.assertIn(b"G1 E0 F900", payload)
        self.assertIn(b"E 840 mm", preview)

    def test_generated_task_is_available_after_controller_restart(self):
        trajectory = {"coordinate_system": "arc", "characters": [
            {"character": char, "strokes": [{"points": [
                [x, 270, 0, .5], [x + 2, 272, 0, .5]]}]}
            for char, x in (("你", -10), ("好", 10))]}
        with TemporaryDirectory() as directory:
            base = Path(directory)
            tasks = base / "precomputed"
            tasks.mkdir()
            runs = base / "runs"
            controller = Controller("k230", "/dev/ttyS3", 1_000_000, tasks, runs)
            task = controller.register_custom_task("你好", json.dumps(trajectory).encode())
            self.assertEqual(task.kind, "custom")
            self.assertEqual(task.travel, 120)
            self.assertNotIn("G1 Z-", task.path.read_text(encoding="utf-8"))
            self.assertIn("G1 E120 F900", task.path.read_text(encoding="utf-8"))
            self.assertIn("G1 E0 F900", task.path.read_text(encoding="utf-8"))
            reloaded = Controller("k230", "/dev/ttyS3", 1_000_000, tasks, runs)
            self.assertEqual(reloaded.failures, {})
            self.assertEqual(reloaded.tasks[task.id], task)

    def test_one_time_calibration_restore_requires_matching_position(self):
        with TemporaryDirectory() as directory:
            base = Path(directory)
            runs = base / "runs"
            runs.mkdir()
            (runs / "resume-state.json").write_text(json.dumps({
                "port": "/dev/ttyS3", "epoch": snapshot()["epoch"],
                "saved_at": time.time(), "paper_z": -70,
                "position": [0, 300, 0, 0],
            }), encoding="utf-8")
            controller = Controller("k230", "/dev/ttyS3", 1_000_000, base / "tasks", runs)
            self.assertEqual(controller.paper_z, -70)
            self.assertIsNone(controller.position)
            self.assertFalse((runs / "resume-state.json").exists())

    def test_completed_job_becomes_selectable_from_web(self):
        trajectory = {"coordinate_system": "arc", "characters": [{
            "character": "你", "strokes": [{"points": [[0, 270, 0, .5], [2, 272, 0, .5]]}]}]}
        job_id = "a" * 32
        files = [{"name": name} for name in ("trajectory.json", "result_depth.png", "result.gcode")]
        responses = {
            f"/api/jobs/{job_id}": json.dumps({"state": "done", "source": "自定义文字",
                                            "text": "你", "files": files}).encode(),
            f"/api/jobs/{job_id}/files/trajectory.json": json.dumps(trajectory).encode(),
        }
        with TemporaryDirectory() as directory:
            base = Path(directory)
            controller = Controller("k230", "/dev/ttyS3", 1_000_000, base / "tasks", base / "runs")
            with patch("app.wlan_address", return_value=IPv4Interface("192.168.5.2/24")), \
                    patch("app.analysis_request", side_effect=lambda path: (responses[path], 200)):
                client = create_app(controller, token="123456", lan_mode=True).test_client()
                client.environ_base["REMOTE_ADDR"] = "192.168.5.10"
                base_url = "http://192.168.5.2"
                self.assertEqual(client.get("/login", base_url=base_url).status_code, 200)
                with client.session_transaction(base_url=base_url) as session:
                    csrf = session["csrf"]
                self.assertEqual(client.post("/login", base_url=base_url,
                    headers={"Origin": base_url}, data={"csrf": csrf, "token": "123456"}).status_code, 302)
                self.assertEqual(client.get("/", base_url=base_url).status_code, 200)
                with client.session_transaction(base_url=base_url) as session:
                    csrf = session["csrf"]
                response = client.post("/api/custom-tasks", base_url=base_url,
                                       headers={"Origin": base_url, "X-CSRF-Token": csrf},
                                       json={"job_id": job_id})
                self.assertEqual(response.status_code, 200, response.get_data(as_text=True))
                task = response.json["task"]
                self.assertEqual(task["kind"], "custom")
                preview = client.get("/preview/" + task["id"], base_url=base_url)
                self.assertEqual(preview.status_code, 200)
                self.assertEqual(preview.mimetype, "image/svg+xml")
                preview.close()


if __name__ == "__main__":
    unittest.main()
