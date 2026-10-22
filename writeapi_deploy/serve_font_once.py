"""Serve only the local font archive once on the campus LAN, then exit."""

from __future__ import annotations

import secrets
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ARCHIVE = Path(__file__).with_name("font_update.zip")
HOST = "10.128.144.195"
PORT = 48731
TOKEN = secrets.token_urlsafe(18)


class FontHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != f"/{TOKEN}" or not ARCHIVE.is_file():
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Length", str(ARCHIVE.stat().st_size))
        self.end_headers()
        with ARCHIVE.open("rb") as source:
            while chunk := source.read(64 * 1024):
                self.wfile.write(chunk)
        self.server.delivered = True


server = HTTPServer((HOST, PORT), FontHandler)
server.timeout = 10
server.delivered = False
print(f"FONT_URL=http://{HOST}:{PORT}/{TOKEN}", flush=True)
deadline = time.monotonic() + 180
while not server.delivered and time.monotonic() < deadline:
    server.handle_request()
server.server_close()
print("FONT_DELIVERED" if server.delivered else "FONT_TIMEOUT", flush=True)
