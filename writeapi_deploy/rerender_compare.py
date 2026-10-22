"""Re-render the completed smoke-test image without making model API calls."""

from argparse import Namespace
from pathlib import Path
import json
import sys


sys.path.insert(0, '/opt/writeapi/engine')
from run import render_compare  # noqa: E402


job = Path('/opt/writeapi/data/jobs/2dbc5f354d1f40bbb85adc66f678ee2a')
result = json.loads((job / 'result.json').read_text(encoding='utf-8'))
args = Namespace(image=job / 'input.png', model='gpt-6-astra')
render_compare(args, result, '永', job / 'result')
print('Re-rendered', (job / 'result_compare.png').stat().st_size, 'bytes')
