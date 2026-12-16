"""Browser control for the HEXBOT writing station."""
from __future__ import annotations

import argparse
import hmac
from ipaddress import IPv4Address, IPv4Interface
import json
import os
from pathlib import Path
import re
import secrets
import signal
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import webbrowser

from flask import Flask, Response, abort, jsonify, redirect, render_template, request, send_file, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "dexarm_control"), str(ROOT)]
from controller import Controller
from writeapi.showcase_presets import preset_items, preset_source

ANALYSIS_URL = "http://127.0.0.1:8080"
ANALYSIS_FILES = {"result_depth.png": "image/png", "result.gcode": "text/plain"}
MODEL_KEY_NAMES = {"micuapi", "deepseek", "openai", "zhipu", "moonshot",
                   "qwen", "siliconflow", "gemini", "routerteam"}
DEFAULT_LAN_PASSWORD = "998244353"


def analysis_request(path, *, data=None, content_type=None, timeout=10):
    headers = {"Content-Type": content_type} if content_type else {}
    upstream = Request(ANALYSIS_URL + path, data=data, headers=headers)
    try:
        with urlopen(upstream, timeout=timeout) as response:
            return response.read(), response.status
    except HTTPError as exc:
        try:
            message = json.loads(exc.read(4096)).get("error", "笔画服务拒绝了请求。")
        except (ValueError, AttributeError):
            message = "笔画服务拒绝了请求。"
        raise ValueError(message) from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("笔画分析服务暂时不可用。") from exc


def wlan_address():
    """Return the current private Wi-Fi address, including its subnet."""
    try:
        output = subprocess.check_output(
            ["/usr/sbin/ip", "-j", "-4", "addr", "show", "dev", "wlan0", "scope", "global"],
            text=True, timeout=3, stderr=subprocess.DEVNULL,
        )
        for interface in json.loads(output):
            for address in interface["addr_info"]:
                candidate = IPv4Interface(f'{address["local"]}/{address["prefixlen"]}')
                if candidate.ip.is_private:
                    return candidate
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None


def create_app(controller, *, token=None, host_name=None, tailnet_login=None,
               behind_proxy=False, lan_mode=False):
    app = Flask(__name__)
    remote = controller.mode == "k230"
    if lan_mode and (not remote or behind_proxy or tailnet_login or host_name):
        raise ValueError("局域网模式只适用于 K230 直接访问。")
    if remote and behind_proxy:
        # The systemd-managed Unix socket restricts these headers to Tailscale Serve.
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=0, x_host=1, x_proto=1)
    app.config.update(
        SECRET_KEY=secrets.token_hex(32), MAX_CONTENT_LENGTH=4096,
        SESSION_COOKIE_NAME="hexbot_" + controller.mode,
        SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Strict",
        SESSION_COOKIE_SECURE=remote and not lan_mode,
    )
    if host_name:
        authority = urlsplit("//" + host_name)
        if not authority.hostname or authority.path or authority.query or authority.fragment or authority.username:
            raise ValueError("请指定 Tailscale HTTPS 主机名及可选端口。")
    if lan_mode and (not token or len(token) < 6):
        raise ValueError("K230 局域网模式需要至少 6 字符的控制密码。")
    if remote and not lan_mode and (not host_name or not (tailnet_login or (token and len(token) >= 24))):
        raise ValueError("K230 模式需要 HTTPS 主机名和授权的 Tailscale 账号或至少 24 字符的口令。")

    @app.before_request
    def guard():
        if lan_mode:
            address = wlan_address()
            try:
                visitor = IPv4Address(request.remote_addr)
            except (ValueError, TypeError):
                visitor = None
            valid_host = (address is not None and request.host in
                          {str(address.ip), f"{address.ip}:80"} and
                          visitor is not None and visitor in address.network)
        elif remote:
            valid_host = request.host.lower() == host_name.lower()
        else:
            valid_host = (urlsplit("//" + request.host).hostname or "").lower() in {"127.0.0.1", "localhost"}
        if not valid_host:
            abort(400)
        if tailnet_login and not hmac.compare_digest(
                request.headers.get("Tailscale-User-Login", "").encode("utf-8"), tailnet_login.encode("utf-8")):
            return (jsonify(error="请使用已授权的 Tailscale 账号。"), 403) if request.path.startswith("/api/") else (
                "请使用已授权的 Tailscale 账号打开控制台。", 403)
        if request.method == "POST":
            origin = request.headers.get("Origin", "")
            expected_origin = f"https://{host_name}" if remote and not lan_mode else f"http://{request.host}"
            if origin != expected_origin:
                abort(403)
            submitted = (request.form.get("csrf", "") if request.endpoint == "login"
                         else request.headers.get("X-CSRF-Token", ""))
            expected = session.get("csrf")
            if not expected or not hmac.compare_digest(expected, submitted):
                abort(403)
        if request.endpoint not in {"login", "static"}:
            if token and not session.get("authorized"):
                if request.path.startswith("/api/"):
                    return jsonify(error="请重新登录。"), 401
                return redirect(url_for("login", next="developer") if
                                request.path == "/" and request.args.get("developer") == "1" else url_for("login"))

    @app.after_request
    def prevent_cache(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        if request.endpoint == "preview":
            response.headers["Content-Security-Policy"] = "default-src 'none'; sandbox; frame-ancestors 'none'"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    def csrf():
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(32)
        return session["csrf"]

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if not token:
            return redirect(url_for("index"))
        failed = False
        if request.method == "POST":
            provided = request.form.get("token", "").encode("utf-8")
            if hmac.compare_digest(token.encode("utf-8"), provided):
                session.clear()
                session["authorized"] = True
                return redirect(url_for("index", developer=1) if
                                request.args.get("next") == "developer" else url_for("index"))
            failed = True
        return render_template("control.html", login=True, csrf=csrf(), failed=failed), 401 if failed else 200

    @app.get("/")
    def index():
        samples = [item for item in preset_items() if preset_source(item["id"]).is_file()]
        return render_template("control.html", login=False, pc=not remote, csrf=csrf(), samples=samples)

    def owner(client):
        if not isinstance(client, str) or re.fullmatch(r"[0-9a-f]{32}", client) is None:
            raise ValueError("浏览器会话无效，请刷新页面。")
        return session["csrf"], client

    @app.get("/api/state")
    def state():
        client = request.args.get("client")
        return jsonify(controller.state(owner(client) if client and "csrf" in session else None))

    @app.get("/api/diagnostics")
    def diagnostics():
        return jsonify(controller.diagnostics())

    @app.route("/api/model-keys", methods=["GET", "POST"])
    def model_keys():
        if not remote:
            abort(404)
        try:
            if request.method == "POST":
                values = request.get_json(silent=True)
                if not isinstance(values, dict) or not values or any(
                        key not in MODEL_KEY_NAMES or not isinstance(value, str)
                        for key, value in values.items()):
                    raise ValueError("请输入有效的模型密钥。")
                raw, _ = analysis_request("/api/model-keys", data=json.dumps(values).encode("utf-8"),
                                          content_type="application/json")
            else:
                raw, _ = analysis_request("/api/model-keys")
            status = json.loads(raw)
            return jsonify({name: bool(status.get(name)) for name in MODEL_KEY_NAMES})
        except (ValueError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503 if isinstance(exc, RuntimeError) else 400

    @app.get("/api/model-providers")
    def model_providers():
        if not remote:
            abort(404)
        try:
            raw, status = analysis_request("/api/model-providers")
            return Response(raw, status=status, mimetype="application/json")
        except (ValueError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503 if isinstance(exc, RuntimeError) else 400

    @app.route("/api/models", methods=["GET", "POST"])
    def saved_models():
        if not remote:
            abort(404)
        try:
            if request.method == "POST":
                values = request.get_json(silent=True)
                if not isinstance(values, dict) or values.get("action") not in {"add", "remove"}:
                    raise ValueError("模型参数无效。")
                raw, status = analysis_request("/api/models", data=json.dumps(values).encode("utf-8"),
                                               content_type="application/json")
            else:
                raw, status = analysis_request("/api/models")
            return Response(raw, status=status, mimetype="application/json")
        except (ValueError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503 if isinstance(exc, RuntimeError) else 400

    @app.get("/api/strokes/cache")
    def stroke_cache():
        if not remote:
            abort(404)
        try:
            raw, _ = analysis_request("/api/showcase/diagnostics")
            data = json.loads(raw)
            entries = data["cache"]["entries"]
            listed = [{
                "text": entry["text"] or "未标注字", "strokes": entry["stroke_count"],
                "image_hash": entry["image_sha256"], "settings_hash": entry["settings_hash"],
            } for entry in entries[:128]]
            listed.extend({"text": entry["text"], "strokes": entry["strokes"],
                           "image_hash": "", "settings_hash": "custom"}
                          for entry in data.get("custom_cache", [])[:128])
            return jsonify(entries=listed)
        except (ValueError, RuntimeError, KeyError, TypeError) as exc:
            return jsonify(error="无法读取笔画缓存。"), 503

    @app.post("/api/strokes")
    def create_strokes():
        if not remote:
            abort(404)
        data = request.get_json(silent=True)
        char = data.get("char") if isinstance(data, dict) else None
        preset_id = data.get("preset_id") if isinstance(data, dict) else None
        text = data.get("text") if isinstance(data, dict) else None
        if isinstance(text, str) and 1 <= len(text) <= 8 and re.fullmatch(r"[\u4e00-\u9fff]+", text):
            fields = {"input_mode": "custom", "text": text}
        elif text is not None:
            return jsonify(error="请输入 1 至 8 个汉字，不含空格或标点。"), 400
        elif isinstance(char, str) and re.fullmatch(r"[\u4e00-\u9fff]", char):
            fields = {"input_mode": "render", "char": char, "font": "regular",
                      "script": "kaishu", "gcode": "cartesian", "step_mm": "0.5"}
        elif not char and isinstance(preset_id, str) and (
                source := preset_source(preset_id)) is not None and source.is_file():
            fields = {"input_mode": "preset", "preset_id": preset_id,
                      "script": "caoshu", "gcode": "cartesian", "step_mm": "0.5"}
        else:
            return jsonify(error="请输入一个汉字或选择样张。"), 400
        for name in ("vision_model_id", "prompt_model_id", "vision_provider",
                     "vision_model", "prompt_provider"):
            value = data.get(name) if isinstance(data, dict) else None
            if value is not None:
                if not isinstance(value, str) or len(value) > 128:
                    return jsonify(error="模型参数无效。"), 400
                fields[name] = value
        body = urlencode(fields).encode()
        try:
            raw, status = analysis_request("/api/jobs", data=body,
                                           content_type="application/x-www-form-urlencoded")
            return Response(raw, status=status, mimetype="application/json")
        except (ValueError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503 if isinstance(exc, RuntimeError) else 400

    @app.get("/api/strokes/<job_id>")
    @app.get("/api/strokes/<job_id>/log")
    @app.get("/api/strokes/<job_id>/files/<filename>")
    def stroke_result(job_id, filename=None):
        if not remote:
            abort(404)
        if re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            abort(404)
        if filename is not None and filename not in ANALYSIS_FILES:
            abort(404)
        suffix = ("/files/" + filename if filename else
                  "/log" if request.path.endswith("/log") else "")
        try:
            raw, status = analysis_request(f"/api/jobs/{job_id}{suffix}")
            return Response(raw, status=status,
                            mimetype=ANALYSIS_FILES.get(filename, "application/json"))
        except (ValueError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503 if isinstance(exc, RuntimeError) else 400

    @app.post("/api/custom-tasks")
    def custom_task():
        if not remote:
            abort(404)
        body = request.get_json(silent=True)
        job_id = body.get("job_id") if isinstance(body, dict) else None
        if not isinstance(job_id, str) or re.fullmatch(r"[0-9a-f]{32}", job_id) is None:
            return jsonify(error="请选择已生成的自定义轨迹。"), 400
        try:
            raw, _ = analysis_request(f"/api/jobs/{job_id}")
            job = json.loads(raw)
            files = {item["name"] for item in job.get("files", [])}
            if (job.get("state") != "done" or job.get("source") != "自定义文字"
                    or not {"trajectory.json", "result_depth.png", "result.gcode"} <= files):
                raise ValueError("自定义轨迹尚未生成完毕。")
            trajectory, _ = analysis_request(f"/api/jobs/{job_id}/files/trajectory.json")
            task = controller.register_custom_task(job["text"], trajectory)
            return jsonify(task=task.view())
        except (ValueError, KeyError, TypeError, json.JSONDecodeError) as exc:
            return jsonify(error=str(exc)), 400
        except (OSError, RuntimeError) as exc:
            return jsonify(error=str(exc)), 503

    @app.get("/preview/<task_id>")
    def preview(task_id):
        task = controller.tasks.get(task_id)
        if task is None:
            abort(404)
        custom = task.kind == "custom"
        path = (task.path.with_name("preview.svg") if custom else
                ROOT / "control_web" / "previews" / task_id / f"{task.digest}.svg" if remote
                else task.path.with_name("preview.svg"))
        if path.is_symlink() or not path.is_file() or path.stat().st_size > (2_000_000 if custom else 1_000_000):
            abort(404)
        return send_file(path, mimetype="image/svg+xml")

    @app.get("/sample/<sample_id>")
    def sample_image(sample_id):
        path = preset_source(sample_id)
        if path is None or not path.is_file():
            abort(404)
        return send_file(path, mimetype="image/png")

    @app.route("/api/ports", methods=["GET", "POST"])
    def ports():
        if controller.mode != "pc":
            abort(404)
        if request.method == "GET":
            from serial.tools import list_ports

            return jsonify(ports=[
                {"name": port.device, "description": port.description}
                for port in sorted(list_ports.comports())
            ])
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify(error="无效串口设置。"), 400
        try:
            controller.select_port(data.get("port"))
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409
        return jsonify(controller.state())

    @app.post("/api/action")
    def action():
        data = request.get_json(silent=True)
        if not isinstance(data, dict) or not isinstance(data.get("action"), str):
            return jsonify(error="无效操作请求。"), 400
        try:
            controller.start(data["action"], owner(data.get("client")), data)
        except (ValueError, OverflowError) as exc:
            return jsonify(error=str(exc)), 400
        except RuntimeError as exc:
            return jsonify(error=str(exc)), 409
        return jsonify(controller.state()), 202

    @app.post("/api/stop")
    def stop():
        return jsonify(accepted=controller.stop())

    @app.errorhandler(ValueError)
    def invalid(exc):
        return jsonify(error=str(exc)), 400

    return app


def options():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("pc", "k230"), default="pc")
    parser.add_argument("--port", help="电脑串口如 COM3；K230 可选 /dev/ttyS2 或 /dev/ttyS3")
    parser.add_argument("--baud", type=int)
    parser.add_argument("--listen", type=int, default=8090)
    parser.add_argument("--lan", action="store_true", help="K230 直接在 Wi-Fi 局域网提供控制页")
    parser.add_argument("--socket", type=Path, help="K230 供 Tailscale Serve 连接的私有 Unix socket")
    parser.add_argument("--tasks", type=Path)
    parser.add_argument("--runs", type=Path, default=ROOT / "control_web" / "runs")
    parser.add_argument("--list-ports", action="store_true")
    parser.add_argument("--open-browser", action="store_true", help="启动后打开本机控制台")
    args = parser.parse_args()
    if args.list_ports:
        from serial.tools.list_ports import comports
        for port in sorted(comports()):
            print(f"{port.device}\t{port.description}\t{port.hwid}")
        return None
    if args.mode == "k230" and args.port not in (None, "/dev/ttyS2", "/dev/ttyS3"):
        parser.error("K230 模式只允许使用 /dev/ttyS2 或 /dev/ttyS3。")
    if args.mode == "k230" and args.open_browser:
        parser.error("--open-browser 适用于电脑直连模式。")
    if args.socket and (args.mode != "k230" or not args.socket.is_absolute()):
        parser.error("--socket 只适用于 K230 模式，须使用绝对路径。")
    if args.lan and (args.mode != "k230" or args.socket):
        parser.error("--lan 只适用于 K230 的直接局域网服务。")
    if not 1 <= args.listen <= 65535 or args.baud is not None and args.baud <= 0:
        parser.error("监听端口或波特率无效。")
    return args


def main():
    args = options()
    if args is None:
        return
    pc = args.mode == "pc"
    task_dir = args.tasks or (ROOT / "output" / "json_gcode_tasks_20261022" if pc
                             else Path("/root/hexbot_tasks/precomputed"))
    controller = Controller(
        args.mode, args.port if args.port else (None if pc else "/dev/ttyS3"),
        args.baud or (115200 if pc else 1_000_000),
        task_dir, args.runs,
    )
    tailnet_login = None if pc or args.lan else os.environ.get("HEXBOT_TAILNET_LOGIN")
    if tailnet_login:
        if not args.socket:
            raise SystemExit("Tailscale 账号认证需要权限受限的 Unix socket。")
        parent = args.socket.parent.stat()
        if parent.st_uid != os.geteuid() or parent.st_mode & 0o077:
            raise SystemExit("Tailscale 控制套接字的目录只允许控制服务账号访问。")
    app = create_app(controller, token=None if pc or tailnet_login else os.environ.get(
        "HEXBOT_WEB_TOKEN", DEFAULT_LAN_PASSWORD if args.lan else None),
                     host_name=None if pc or args.lan else os.environ.get("HEXBOT_WEB_HOST"),
                     tailnet_login=tailnet_login, behind_proxy=bool(args.socket), lan_mode=args.lan)

    def shutdown(_signal, _frame):
        controller.stop("控制服务正在退出")
        with controller.lock:
            operation = controller.operation
        if operation:
            operation.done.wait(3)
        raise SystemExit(0)

    signal.signal(signal.SIGTERM, shutdown)
    try:
        if args.lan:
            with make_server("0.0.0.0", args.listen, app, threaded=True) as server:
                print(f"HEXBOT LAN controller listening on port {server.server_port}", flush=True)
                server.serve_forever()
        elif args.socket:
            with make_server(f"unix://{args.socket}", 0, app, threaded=True) as server:
                server.serve_forever()
        elif args.open_browser:
            with make_server("127.0.0.1", args.listen, app, threaded=True) as server:
                url = f"http://127.0.0.1:{server.server_port}/"
                print(f"HEXBOT: {url}", flush=True)
                webbrowser.open(url)
                server.serve_forever()
        else:
            app.run(host="127.0.0.1", port=args.listen, debug=False, threaded=True, use_reloader=False)
    finally:
        controller.stop("控制服务正在退出")


if __name__ == "__main__":
    main()
