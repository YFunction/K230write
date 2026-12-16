#!/usr/bin/env python3
"""Basic pre-commit guard: fail when tracked files look like credential stores.

This is a safety net, not a replacement for reviewing the staged diff. It scans
only files tracked by Git, skips binary assets, and never prints candidate
secret values.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
from pathlib import Path

FORBIDDEN_NAMES = {
    ".env",
    "model_profiles.json",
    "model_keys.json",
    "credentials.json",
    "secrets.json",
    "50-wifi.yaml",
    "50-wifi.yml",
    "k230-network.json",
    "hexbot-wifi.json",
}
FORBIDDEN_SUFFIXES = (".pem", ".key", ".p12", ".pfx")
BINARY_SUFFIXES = (
    ".png", ".jpg", ".jpeg", ".webp", ".gif", ".ttf", ".woff", ".woff2",
    ".bin", ".tar", ".gz", ".tgz", ".zip", ".ico", ".pdf",
)
PATTERNS = (
    ("google-style key", re.compile(r"AQ\.Ab8[0-9A-Za-z_-]{10,}")),
    ("sk- key", re.compile(r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}")),
    ("AIza key", re.compile(r"AIza[0-9A-Za-z_-]{20,}")),
    ("private key block", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----")),
    ("assigned API key", re.compile(
        r"(?i)\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|password)\b"
        r"\s*[:=]\s*['\"][^'\"\n]{20,}['\"]")),
)


def tracked_files() -> list[Path]:
    output = subprocess.check_output(["git", "ls-files", "-z"])
    root = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], text=True).strip())
    return [root / Path(item.decode("utf-8")) for item in output.split(b"\0") if item]


def main() -> int:
    problems = []
    for path in tracked_files():
        name = path.name
        if name in FORBIDDEN_NAMES or name.startswith(".env.") or name.lower().endswith(FORBIDDEN_SUFFIXES):
            problems.append(f"forbidden credential file: {path}")
            continue
        if path.suffix.lower() in BINARY_SUFFIXES:
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        for label, pattern in PATTERNS:
            if pattern.search(text):
                problems.append(f"{label}: {path}")
    if problems:
        print("Secret scan failed:", file=sys.stderr)
        for problem in problems:
            print(" - " + problem, file=sys.stderr)
        return 1
    print("Secret scan passed.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
