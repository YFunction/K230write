"""Temporary, read-only portal diagnostics; never print credentials."""

from http.cookiejar import CookieJar
from urllib.request import HTTPCookieProcessor, Request, build_opener
import json
import os
import subprocess


opener = build_opener(HTTPCookieProcessor(CookieJar()))
for url in ("http://neverssl.com/", "https://example.com/"):
    try:
        with opener.open(Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=15) as response:
            body = response.read(700).decode("utf-8", "replace")
            print("URL:", url, "STATUS:", response.status, "FINAL:", response.url)
            if url.startswith("http:"):
                print("BODY PREFIX:", repr(body[:500]))
    except Exception as exc:
        print("URL:", url, "ERROR:", type(exc).__name__, str(exc)[:200])

with open("/etc/k230-network.json", encoding="utf-8") as stream:
    config = json.load(stream)
env = os.environ.copy()
env.update(WHU_USER=config["whu_user"], WHU_PASS=config["whu_password"])
try:
    result = subprocess.run(
        ["/usr/bin/python3", "/root/whu_portal_login.py"],
        env=env, text=True, capture_output=True, timeout=90,
    )
    print("LOGIN EXIT:", result.returncode)
    for key, value in (("STDOUT", result.stdout), ("STDERR", result.stderr)):
        value = value.replace(config["whu_user"], "[redacted]").replace(config["whu_password"], "[redacted]")
        print(key + ":", value[-1500:])
except subprocess.TimeoutExpired:
    print("LOGIN TIMEOUT")
