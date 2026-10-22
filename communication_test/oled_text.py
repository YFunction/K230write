#!/usr/bin/env python3
"""Show shell output on the HEXBOT 128x64 I2C OLED.

Examples on K230:
    /root/oled_text.py --text "HELLO"
    /root/oled_text.py -c "uname -a"
    dmesg | /root/oled_text.py

Printable ASCII and GB2312 Chinese are rendered from embedded bitmap fonts.
Characters outside GB2312 are shown as '?' on the OLED.
"""

import argparse
import fcntl
import os
import re
import subprocess
import sys
import time
from collections import deque
from functools import lru_cache
from pathlib import Path

from oled_ascii_font import GLYPHS, GLYPH_HEIGHT, GLYPH_WIDTH


I2C_DEVICE = "/dev/i2c-0"
I2C_ADDRESS = 0x3C
I2C_SLAVE = 0x0703
WIDTH = 128
HEIGHT = 64
LINE_HEIGHT = 16
ROWS = HEIGHT // LINE_HEIGHT
COLS = WIDTH // GLYPH_WIDTH
CJK_FONT_PATH = Path(__file__).with_name("oled_gb2312_16x16.bin")
CJK_LEAD_COUNT = 0xF7 - 0xA1 + 1
CJK_TRAIL_COUNT = 94
CJK_GLYPH_BYTES = 32
try:
    CJK_GLYPHS = CJK_FONT_PATH.read_bytes()
except OSError:
    CJK_GLYPHS = b""
ANSI_ESCAPE = re.compile(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*(?:\x07|\x1b\\))")


@lru_cache(maxsize=512)
def cjk_glyph_offset(char):
    if not char or ord(char) < 128 or not CJK_GLYPHS:
        return None
    try:
        encoded = char.encode("gb2312")
    except UnicodeEncodeError:
        return None
    if len(encoded) != 2:
        return None
    lead, trail = encoded
    if not (0xA1 <= lead <= 0xF7 and 0xA1 <= trail <= 0xFE):
        return None
    index = (lead - 0xA1) * CJK_TRAIL_COUNT + trail - 0xA1
    offset = index * CJK_GLYPH_BYTES
    return offset if offset + CJK_GLYPH_BYTES <= len(CJK_GLYPHS) else None


class OLEDText:
    rows = ROWS

    def __init__(self, device=I2C_DEVICE, address=I2C_ADDRESS):
        self.fd = os.open(device, os.O_RDWR)
        fcntl.ioctl(self.fd, I2C_SLAVE, address)
        self.lines = deque(maxlen=100)
        # Select page addressing explicitly before using B0..B7 page writes.
        # Also stop any scrolling left by an earlier program.
        self.command(0xAE, 0x2E, 0x20, 0x02, 0x40, 0xA4, 0xA6, 0xAF)

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        self.close()

    def write(self, payload):
        written = os.write(self.fd, payload)
        if written != len(payload):
            raise OSError(f"short I2C write: {written}/{len(payload)}")

    def command(self, *values):
        self.write(bytes((0x00, *values)))

    def clear(self):
        self.lines.clear()
        self.render()

    def push_line(self, text):
        text = ANSI_ESCAPE.sub("", text.rstrip("\r\n"))
        text = text.rsplit("\r", 1)[-1].expandtabs(4)
        if not text:
            self.lines.append("")
            return
        line = ""
        used = 0
        for char in text:
            char_width = self.char_width(char)
            if line and used + char_width > WIDTH:
                self.lines.append(line)
                line = ""
                used = 0
            line += char
            used += char_width
        self.lines.append(line)

    @staticmethod
    def char_width(char):
        if 32 <= ord(char) <= 126:
            return GLYPH_WIDTH
        return 16 if cjk_glyph_offset(char) is not None else GLYPH_WIDTH

    @classmethod
    def fit_text(cls, text, width=WIDTH):
        """Trim text to one OLED row, leaving a small ASCII ellipsis if needed."""
        text = str(text)
        if sum(cls.char_width(char) for char in text) <= width:
            return text
        result = ""
        used = 0
        ellipsis = "..."
        ellipsis_width = 3 * GLYPH_WIDTH
        for char in text:
            char_width = cls.char_width(char)
            if used + char_width + ellipsis_width > width:
                break
            result += char
            used += char_width
        return result + ellipsis

    @staticmethod
    def draw_ascii(frame, x, top, char):
        codepoint = ord(char)
        if not 32 <= codepoint <= 126:
            codepoint = ord("?")
        glyph_start = (codepoint - 32) * GLYPH_HEIGHT
        top += (LINE_HEIGHT - GLYPH_HEIGHT) // 2
        for dy in range(GLYPH_HEIGHT):
            bits = GLYPHS[glyph_start + dy]
            y = top + dy
            page_start = (y >> 3) * WIDTH
            bit = 1 << (y & 7)
            for dx in range(GLYPH_WIDTH):
                if bits & (1 << (7 - dx)):
                    frame[page_start + x + dx] |= bit

    @staticmethod
    def draw_cjk(frame, x, top, offset):
        for dy in range(16):
            bits = (CJK_GLYPHS[offset + dy * 2] << 8) | CJK_GLYPHS[offset + dy * 2 + 1]
            y = top + dy
            page_start = (y >> 3) * WIDTH
            bit = 1 << (y & 7)
            for dx in range(16):
                if bits & (1 << (15 - dx)):
                    frame[page_start + x + dx] |= bit

    @classmethod
    def draw_text(cls, frame, row, text):
        x = 0
        top = row * LINE_HEIGHT
        for char in text:
            if 32 <= ord(char) <= 126:
                cls.draw_ascii(frame, x, top, char)
                x += GLYPH_WIDTH
            else:
                offset = cjk_glyph_offset(char)
                if offset is not None:
                    cls.draw_cjk(frame, x, top, offset)
                    x += 16
                else:
                    cls.draw_ascii(frame, x, top, "?")
                    x += GLYPH_WIDTH

    def render(self, prompt=None):
        usable_rows = ROWS - (1 if prompt is not None else 0)
        visible = list(self.lines)[-usable_rows:]
        frame = bytearray(WIDTH * (HEIGHT // 8))
        for row_number, line in enumerate(visible):
            self.draw_text(frame, row_number, line)
        if prompt is not None:
            self.draw_text(frame, ROWS - 1, self.fit_text(prompt))
        for page in range(HEIGHT // 8):
            self.command(0xB0 | page, 0x00, 0x10)
            start = page * WIDTH
            self.write(b"\x40" + frame[start:start + WIDTH])


def show_stream(screen, stream, delay):
    for line in stream:
        sys.stdout.write(line)
        sys.stdout.flush()
        screen.push_line(line)
        screen.render()
        if delay:
            time.sleep(delay)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", help="display a fixed line of text")
    parser.add_argument("-c", "--command", help="run one sh command and display its output")
    parser.add_argument("--delay", type=float, default=0.08,
                        help="seconds between displayed output lines (default: 0.08)")
    args = parser.parse_args()
    if args.text is None and args.command is None and sys.stdin.isatty():
        parser.error("pipe output in, or use --text or -c")

    with OLEDText() as screen:
        if args.text is not None:
            for line in args.text.splitlines() or [""]:
                screen.push_line(line)
            screen.render()
            return 0
        if args.command is not None:
            screen.push_line("> " + args.command)
            screen.render()
            process = subprocess.Popen(
                ["/bin/bash", "-c", args.command],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                text=True,
                errors="replace",
                bufsize=1,
            )
            with process.stdout:
                show_stream(screen, process.stdout, args.delay)
            return process.wait()
        show_stream(screen, sys.stdin, args.delay)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
