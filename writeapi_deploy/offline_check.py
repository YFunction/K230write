"""Exercise the deployed calligraphy GCode path without network or motion."""

from argparse import Namespace
from pathlib import Path
import sys


sys.path.insert(0, '/opt/writeapi/engine')
from run import build_gcode  # noqa: E402


result = {
    'characters': [{
        'character': '永',
        'strokes': [{
            'order': 1,
            'stroke_type': '横',
            'points': [
                {'x': 0.2, 'y': 0.5, 'z': 0.5, 'v': 0.5},
                {'x': 0.8, 'y': 0.5, 'z': 0.5, 'v': 0.5},
            ],
        }],
    }],
}
args = Namespace(
    gcode='arc', anchor=None, size=50.0, rotation=0.0,
    feed_depth=1.0, safe_height=10.0, step_mm=1.0,
)
gcode = build_gcode(args, result)
assert 'G1' in gcode and len(gcode.splitlines()) > 10
Path('/tmp/writeapi-offline.gcode').write_text(gcode, encoding='utf-8')
print('OFFLINE_GCODE_OK', len(gcode.splitlines()), 'lines')
