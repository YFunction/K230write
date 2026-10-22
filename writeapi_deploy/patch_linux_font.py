"""Adapt the extracted run.py image labels to the Linux CJK font."""

from pathlib import Path


path = Path('/opt/writeapi/engine/run.py')
text = path.read_text(encoding='utf-8')
old = 'for p in ("C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):'
new = 'for p in ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):'
if new not in text:
    if old not in text:
        raise SystemExit('Expected font list not found in run.py')
    path.write_text(text.replace(old, new, 1), encoding='utf-8')
print('Linux CJK font configured in', path)
