"""Regression coverage for browser gating and the real motion pipeline with fake I/O."""
from pathlib import Path
from ipaddress import IPv4Interface
import re
from collections import Counter
import sys
from tempfile import TemporaryDirectory
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

WEB = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(WEB))
from app import create_app
from controller import Controller, LEASE_SECONDS
from dexarm.transport import SerialTransport, TransportError


class FakeDevice:
    def __init__(self):
        self.position = (0.0, 300.0, -70.0, 0.0)
        self.moves = []
        self.feeds = []
        self.holding = threading.Event()
        self.stopped = threading.Event()
        self.block = False

    def __call__(self, *args, **kwargs):
        return FakeArm(self)


class FakeArm:
    def __init__(self, device):
        self.device = device
        self.transport = SimpleNamespace(send_raw=lambda _: self.stop(), request_quickstop=self.stop)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def stop(self):
        self.device.stopped.set()
        return True

    def get_firmware_version(self):
        return "Firmware V2.4.4"

    def get_hardware_version(self):
        return "Hardware V3.2"

    def set_units_mm(self):
        self.send("G21")

    def set_absolute(self):
        self.send("G90")

    def home(self, timeout_s):
        self.device.position = (0.0, 300.0, 0.0, self.device.position[3])

    def move_to(self, feedrate, timeout_s, **coordinates):
        self.device.feeds.append(feedrate)
        self.send("G1 " + " ".join(axis.upper() + str(value) for axis, value in coordinates.items()))

    def sync(self, timeout_s):
        self.send("M400")

    def send(self, command, timeout_s=None):
        text = "ok"
        if command == "M114":
            values = " ".join(axis + ":" + str(value) for axis, value in zip("XYZE", self.device.position))
            text = "Real position " + values + "\nok"
        elif command == "M503":
            text = "M92 E170.4\nFRONT_MODULE_OFFSET101.50\nok"
        elif command == "M2014":
            text = "Conveyor belt stop\nok"
        elif command.startswith("G1 "):
            self.device.moves.append(command)
            if self.device.block:
                self.device.holding.set()
                if self.device.stopped.wait(5):
                    raise TransportError("interrupted")
                raise RuntimeError("test timeout")
            axes = dict(re.findall(r"([XYZE])(-?[\d.]+)", command))
            self.device.position = tuple(float(axes.get(axis, value))
                                         for axis, value in zip("XYZE", self.device.position))
        return SimpleNamespace(text=text, lines=text.splitlines())


class WebControllerTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.fake = FakeDevice()
        task_dir = WEB.parent / "output" / "json_gcode_tasks_20261022"
        if not task_dir.is_dir():
            task_dir = Path("/root/hexbot_tasks/precomputed")
        self.controller = Controller(
            "pc", "COM3", 115200, task_dir,
            Path(self.temp.name), self.fake,
        )

    def action(self, name, **data):
        self.controller.start(name, ("session", "page"), data)
        with self.controller.lock:
            operation = self.controller.operation
        if operation:
            self.assertTrue(operation.done.wait(3))

    def test_validated_single_character_runs_with_no_rail_confirmation(self):
        self.assertEqual(len(self.controller.tasks), 18)
        self.assertEqual(self.controller.failures, {})
        self.action("zero", confirmed=True)
        task = next(task for task in self.controller.tasks.values() if task.travel == 0)
        self.action("write", task=task.id, confirmed=True)
        self.assertEqual(self.controller.state()["message"], "书写已完成。")
        self.assertEqual(self.controller.report["status"], "COMPLETED")
        self.assertFalse(any(" E" in command for command in self.fake.moves))

    def test_z_and_e_jog_work_after_read_without_ranges_or_paper_zero(self):
        self.action("read")
        start_z = self.fake.position[2]
        self.action("jog", axis="z", delta=-0.5)
        self.action("jog", axis="e", delta=0.5)
        self.assertTrue(any(f"Z{start_z - 0.5:g}" in command for command in self.fake.moves))
        self.assertTrue(any("E0.5" in command for command in self.fake.moves))
        self.assertEqual(self.fake.feeds[-2:], [4200, 960])

    def test_large_jog_steps_and_five_speed_levels(self):
        self.action("read")
        self.action("jog", axis="z", delta=10, speed_level=5)
        self.action("jog", axis="e", delta=20, speed_level=5)
        self.assertEqual(self.fake.feeds[-2:], [6000, 1200])
        self.assertTrue(any("Z-60" in command for command in self.fake.moves))
        self.assertTrue(any("E20" in command for command in self.fake.moves))
        for invalid in (0, 6, 2.5, True):
            with self.assertRaisesRegex(ValueError, "1 到 5"):
                self.controller.start("jog", ("session", "page"),
                                      {"axis": "z", "delta": 20, "speed_level": invalid})

    def test_lost_browser_stops_active_motion_and_clears_calibration(self):
        self.action("zero", confirmed=True)
        self.fake.block = True
        self.controller.start("jog", ("session", "page"), {"axis": "z", "delta": 1})
        self.assertTrue(self.fake.holding.wait(2))
        with self.assertRaises(RuntimeError):
            self.controller.select_port("COM8")
        with self.controller.lock:
            operation = self.controller.operation
            operation.last_seen = time.monotonic() - LEASE_SECONDS - 1
        self.assertTrue(operation.done.wait(3))
        self.assertTrue(self.fake.stopped.is_set())
        self.assertIsNone(self.controller.state()["paper_z"])
        self.assertIsNone(self.controller.state()["position"])

    def test_pc_rejects_foreign_origin_and_k230_requires_authentication(self):
        client = create_app(self.controller).test_client()
        self.assertEqual(client.get("/").status_code, 200)
        with client.session_transaction() as state:
            csrf = state["csrf"]
        payload = {"action": "read", "client": "a" * 32}
        self.assertEqual(client.post("/api/action", json=payload, headers={
            "Origin": "http://other.invalid", "X-CSRF-Token": csrf,
        }).status_code, 403)
        self.controller.mode = "k230"
        host = "hexb.tailnet.ts.net:8443"
        remote_base = "https://" + host
        token = "test-token-not-a-deployment-secret"
        client = create_app(self.controller, token=token, host_name=host).test_client()
        self.assertEqual(client.get("/api/state", base_url=remote_base).status_code, 401)
        self.assertEqual(client.get("/login", base_url=remote_base).status_code, 200)
        with client.session_transaction(base_url=remote_base) as state:
            csrf = state["csrf"]
        login = client.post("/login", base_url=remote_base, headers={"Origin": remote_base},
                            data={"csrf": csrf, "token": token})
        self.assertEqual(login.status_code, 302)
        self.assertEqual(client.get("/api/state", base_url=remote_base).status_code, 200)
        self.assertNotIn(b'id="port-form"', client.get("/", base_url=remote_base).data)
        self.assertEqual(client.get("/api/ports", base_url=remote_base).status_code, 404)

    def test_k230_lan_serves_same_page_without_tailnet_redirect(self):
        controller = Controller("k230", "/dev/ttyS2", 1_000_000, self.controller.task_dir,
                                Path(self.temp.name), self.fake)
        token = "123456"
        with patch("app.wlan_address", return_value=IPv4Interface("192.168.5.2/24")):
            client = create_app(controller, token=token, lan_mode=True).test_client()
            client.environ_base["REMOTE_ADDR"] = "192.168.5.10"
            base = "http://192.168.5.2"
            self.assertEqual(client.get("/", base_url=base).status_code, 302)
            self.assertEqual(client.get("/login", base_url=base).status_code, 200)
            self.assertEqual(client.get("/login", base_url="http://192.168.5.3").status_code, 400)
            with client.session_transaction(base_url=base) as state:
                csrf = state["csrf"]
            bad_origin = client.post("/login", base_url=base, headers={"Origin": "http://other.invalid"},
                                     data={"csrf": csrf, "token": token})
            self.assertEqual(bad_origin.status_code, 403)
            login = client.post("/login", base_url=base, headers={"Origin": base},
                                data={"csrf": csrf, "token": token})
            self.assertEqual(login.status_code, 302)
            page = client.get("/", base_url=base)
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'id="candidates"', page.data)
            self.assertNotIn(b'id="limits-panel"', page.data)
            self.assertNotIn("Secure", page.headers.get("Set-Cookie", ""))
            self.assertEqual(client.get("/api/state", base_url=base).status_code, 200)
            self.assertIn(b'id="model-manager"', page.data)
            self.assertIn(b'id="custom-writing"', page.data)
            with client.session_transaction(base_url=base) as state:
                csrf = state["csrf"]
            with patch("app.analysis_request", return_value=(b'{"micuapi":true,"deepseek":false}', 200)) as upstream:
                self.assertEqual(client.get("/api/model-keys", base_url=base).get_json(),
                                 {name: name == "micuapi" for name in
                                  ("micuapi", "deepseek", "openai", "zhipu", "moonshot",
                                   "qwen", "siliconflow", "gemini")})
                self.assertEqual(client.post("/api/model-keys", base_url=base,
                                             json={"micuapi": "test-secret"}).status_code, 403)
                headers = {"Origin": base, "X-CSRF-Token": csrf}
                saved = client.post("/api/model-keys", base_url=base, headers=headers,
                                    json={"micuapi": "test-secret"})
                self.assertEqual(saved.status_code, 200)
                self.assertNotIn(b'test-secret', saved.data)
                self.assertEqual(client.post("/api/strokes", base_url=base, headers=headers,
                                             json={"char": "福"}).status_code, 200)
                self.assertEqual(client.post("/api/strokes", base_url=base, headers=headers,
                                             json={"text": "春风"}).status_code, 200)
                self.assertIn(b'input_mode=custom', upstream.call_args.kwargs["data"])
                self.assertEqual(client.post("/api/strokes", base_url=base, headers=headers,
                                             json={"text": "春风!"}).status_code, 400)
                self.assertEqual(upstream.call_count, 4)
            self.assertEqual(self.fake.moves, [])
            client.environ_base["REMOTE_ADDR"] = "192.168.6.10"
            self.assertEqual(client.get("/", base_url=base).status_code, 400)

    def test_pc_without_port_renders_tasks_but_rejects_device_actions(self):
        controller = Controller("pc", None, 115200, self.controller.task_dir,
                                Path(self.temp.name), self.fake)
        client = create_app(controller).test_client()
        page = client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'/static/control.css', page.data)
        self.assertIn(b'id="port-form"', page.data)
        self.assertNotIn(b'{% if login %}', page.data)
        state = client.get("/api/state").get_json()
        self.assertFalse(state["port_configured"])
        self.assertEqual(len(state["tasks"]), 18)
        with client.session_transaction() as session:
            csrf = session["csrf"]
        action = client.post("/api/action", json={"action": "read", "client": "a" * 32},
                             headers={"Origin": "http://localhost", "X-CSRF-Token": csrf})
        self.assertEqual(action.status_code, 400)
        self.assertEqual(self.fake.moves, [])
        detected = [SimpleNamespace(device="COM7", description="USB Serial Device")]
        with patch("serial.tools.list_ports.comports", return_value=detected):
            self.assertEqual(client.get("/api/ports").get_json()["ports"],
                             [{"name": "COM7", "description": "USB Serial Device"}])
        headers = {"Origin": "http://localhost", "X-CSRF-Token": csrf}
        self.assertEqual(client.post("/api/ports", json={"port": "/dev/ttyS2"}, headers=headers).status_code, 400)
        selected = client.post("/api/ports", json={"port": " com7 "}, headers=headers)
        self.assertEqual(selected.status_code, 200)
        self.assertEqual(selected.get_json()["port"], "COM7")
        self.assertTrue(selected.get_json()["port_configured"])
        self.assertEqual(self.fake.moves, [])

    def test_tailnet_account_and_browser_limits(self):
        controller = Controller("k230", "/dev/ttyS2", 1_000_000, self.controller.task_dir,
                                Path(self.temp.name), self.fake)
        host = "hexb.tailnet.ts.net:8443"
        base = "https://" + host
        login = "operator@example.test"
        client = create_app(controller, host_name=host, tailnet_login=login, behind_proxy=True).test_client()
        self.assertEqual(client.get("/api/state", base_url=base).status_code, 403)
        self.assertEqual(client.get("/api/state", base_url=base,
                                    headers={"Tailscale-User-Login": "guest@example.test"}).status_code, 403)
        identity = {"Tailscale-User-Login": login}
        forwarded = {**identity, "X-Forwarded-Host": host, "X-Forwarded-Proto": "https"}
        self.assertEqual(client.get("/api/state", base_url="http://localhost", headers=forwarded).status_code, 200)
        self.assertEqual(client.get("/api/state", base_url="http://localhost", headers={
            **forwarded, "X-Forwarded-Host": "foreign.example.test"}).status_code, 400)
        page = client.get("/", base_url=base, headers=identity)
        self.assertEqual(page.status_code, 200)
        self.assertIn(b'id="candidates"', page.data)
        with client.session_transaction(base_url=base) as session:
            csrf = session["csrf"]
        status = client.get("/api/state", base_url=base, headers=identity).get_json()
        self.assertEqual(Counter(task["kind"] for task in status["tasks"]), {"single": 5, "phrase": 5, "couplet": 8})
        headers = {**identity, "Origin": base, "X-CSRF-Token": csrf}
        self.assertEqual(client.post("/api/fence", base_url=base, headers=headers,
                                     json={"axis": "z", "bounds": [-80, 0], "confirmed": True}).status_code, 404)
        controller.start("read", ("session", "page"), {})
        with controller.lock:
            operation = controller.operation
        if operation:
            self.assertTrue(operation.done.wait(3))
        self.assertNotIn("z_fence", controller.state())
        self.assertEqual(self.fake.moves, [])

    def test_writing_page_serves_task_previews_and_samples(self):
        client = create_app(self.controller).test_client()
        page = client.get("/")
        self.assertIn(b'id="sample-candidates"', page.data)
        self.assertIn(b'id="write"', page.data)
        self.assertIn(b'id="zero"', page.data)
        task = next(iter(self.controller.tasks))
        with client.get(f"/preview/{task}") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/svg+xml")
            self.assertIn("sandbox", response.headers["Content-Security-Policy"])
        with client.get("/sample/longfeifengwu") as response:
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.mimetype, "image/png")
        self.assertEqual(client.get("/preview/missing").status_code, 404)
        self.assertEqual(client.get("/sample/missing").status_code, 404)

    def test_switching_port_resets_device_calibration(self):
        self.action("zero", confirmed=True)
        self.controller.select_port("COM3")
        self.assertIsNotNone(self.controller.state()["paper_z"])
        self.controller.select_port("COM7")
        status = self.controller.state()
        for key in ("paper_z", "position"):
            self.assertIsNone(status[key])


class HomeCalibrationTests(unittest.TestCase):
    def test_home_preserves_paper_zero(self):
        with TemporaryDirectory() as temp:
            fake = FakeDevice()
            controller = Controller("pc", "COM3", 115200, Path(temp) / "tasks", Path(temp), fake)

            def action(name, **data):
                controller.start(name, ("session", "page"), data)
                with controller.lock:
                    operation = controller.operation
                if operation:
                    self.assertTrue(operation.done.wait(3))

            action("zero", confirmed=True)
            saved_z = controller.state()["paper_z"]
            action("jog", axis="z", delta=5)
            action("home", confirmed=True)
            status = controller.state()
            self.assertEqual(status["position"][:3], (0.0, 300.0, 0.0))
            self.assertEqual(status["paper_z"], saved_z)
            self.assertIn("Z0 已保留", status["message"])


class TransportTests(unittest.TestCase):
    def test_stop_does_not_wait_for_pending_ack(self):
        written = []
        sending = threading.Event()

        def write(data):
            written.append(data)
            sending.set()
            return len(data)

        def readline():
            time.sleep(0.01)
            return b""

        transport = SerialTransport("COM3")
        transport._ser = SimpleNamespace(is_open=True, write=write, flush=lambda: None, readline=readline)
        errors = []

        def wait_for_ack():
            try:
                transport.transact("M400", 5)
            except TransportError as exc:
                errors.append(exc)

        thread = threading.Thread(target=wait_for_ack)
        thread.start()
        self.assertTrue(sending.wait(1))
        self.assertTrue(transport.request_quickstop())
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertEqual(written, [b"M400\r\n", b"M410\r\n"])
        self.assertEqual(len(errors), 1)
        with self.assertRaises(TransportError):
            transport.transact("G1 Z0")
