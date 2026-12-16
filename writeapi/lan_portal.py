"""Open the unified writing page from the current Wi-Fi IPv4 address."""
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from ipaddress import IPv4Address, IPv4Interface
import json
from pathlib import Path
import subprocess
import time

from showcase_presets import ASSETS, preset_items

def wlan_address():
    try:
        data = subprocess.check_output(
            ["/usr/sbin/ip", "-j", "-4", "addr", "show", "dev", "wlan0", "scope", "global"],
            text=True, timeout=3, stderr=subprocess.DEVNULL,
        )
        for interface in json.loads(data):
            for address in interface["addr_info"]:
                candidate = IPv4Interface(f'{address["local"]}/{address["prefixlen"]}')
                if candidate.ip.is_private:
                    return candidate
    except (OSError, subprocess.SubprocessError, ValueError, KeyError):
        pass
    return None


def homepage():
    cards = "".join(
        f'<a href="{escape(item["preview"], quote=True)}">'
        f'<img src="{escape(item["preview"], quote=True)}" alt=""><span>{escape(item["text"])}</span></a>'
        for item in preset_items()
    )
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>HEXBOT 书法展示</title><style>
:root{{background:#f7f6f1;color:#263c34;font:16px/1.6 "Microsoft YaHei",sans-serif}}
body{{margin:60px auto;width:min(760px,calc(100% - 32px))}} h1{{margin:0 0 8px}}
p{{margin:0 0 23px;color:#50685e}} .list{{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px}}
a{{display:block;overflow:hidden;border:1px solid #dce2d9;border-radius:8px;background:#fffefa;color:inherit;text-decoration:none;text-align:center}}
a:hover{{border-color:#527d6d}} a:focus-visible{{outline:2px solid #527d6d;outline-offset:3px}}
img{{display:block;width:100%;height:auto}} span{{display:block;padding:10px}}
@media(max-width:440px){{body{{margin:24px auto}}.list{{grid-template-columns:1fr}}}}
</style></head><body><main><h1>HEXBOT 书法展示</h1>
<p>当前可浏览样张。启用网页控制服务后，此地址会打开完整书写页面。</p>
<div class="list">{cards}</div></main></body></html>""".encode("utf-8")


class LanPortal(BaseHTTPRequestHandler):
    timeout = 5

    def do_GET(self):
        address = self.server.wlan
        if (self.headers.get("Host") not in (str(address.ip), f"{address.ip}:{self.server.server_port}")
                or IPv4Address(self.client_address[0]) not in address.network):
            self.send_error(403)
            return
        if self.path == "/":
            self.send_content("text/html; charset=utf-8", homepage(), no_store=True)
            return
        if self.path == "/health":
            self.send_content("application/json", b'{"status":"ok"}')
            return
        assets = {item["preview"]: ASSETS / Path(item["preview"]).name for item in preset_items()}
        asset = assets.get(self.path)
        if asset and asset.is_file():
            self.send_content("image/png", asset.read_bytes())
        else:
            self.send_error(404)

    def send_content(self, content_type, content, *, no_store=False):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        if no_store:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(content)


def main():
    server = None
    try:
        while True:
            address = wlan_address()
            if server and server.wlan != address:
                server.server_close()
                server = None
            if address and server is None:
                try:
                    server = ThreadingHTTPServer((str(address.ip), 80), LanPortal)
                except OSError as exc:
                    print(f"WLAN HTTP listener unavailable: {exc}", flush=True)
                else:
                    server.wlan = address
                    server.timeout = 2
                    print(f"LAN portal ready at http://{address.ip}/", flush=True)
            if server is None:
                time.sleep(2)
                continue
            deadline = time.monotonic() + 2
            while time.monotonic() < deadline:
                server.handle_request()
    finally:
        if server:
            server.server_close()


if __name__ == "__main__":
    main()
