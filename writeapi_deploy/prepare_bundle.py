"""Package only the calligraphy runtime and web UI (never package .env)."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
SOURCE = Path(r"D:\writeAPIversion\书法笔迹提取程序")
FONT_SOURCE = Path(r"D:\writeAPIversion\ttf\DuanNingCaoShu-2.ttf")
ARCHIVE = HERE / "bundle.zip"

files = [HERE / "web_app.py", HERE / "stage_visuals.py", HERE / "templates" / "index.html", HERE / "static" / "style.css", HERE / "static" / "manual.js"]
files += [SOURCE / name for name in ("run.py", "main.py", "config.json", "requirements.txt")]
files += list((SOURCE / "core").glob("*.py"))
files += [p for p in (SOURCE / "hanzi_data").glob("*.json") if p.name != "all.json"]
files.append(FONT_SOURCE)
if not all(p.is_file() for p in files):
    raise SystemExit("A source file is missing")

with ZipFile(ARCHIVE, "w", compression=ZIP_DEFLATED, compresslevel=6) as zipfile:
    for path in files:
        if path.is_relative_to(HERE):
            name = path.relative_to(HERE).as_posix()
        elif path == FONT_SOURCE:
            name = "fonts/" + path.name
        else:
            name = "engine/" + path.relative_to(SOURCE).as_posix()
        if path == SOURCE / 'run.py':
            source = path.read_text(encoding='utf-8')
            old = 'for p in ("C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):'
            new = 'for p in ("/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc", "C:/Windows/Fonts/simhei.ttf", "C:/Windows/Fonts/msyh.ttc", "C:/Windows/Fonts/simsun.ttc"):'
            if old not in source:
                raise SystemExit('Source run.py font list changed; inspect before packaging')
            source = source.replace(old, new, 1)
            old = 'if args.prompt and pfile.is_file():'
            new = 'if args.prompt and not args.prompt_literal and pfile.is_file():'
            if old not in source:
                raise SystemExit('Source run.py prompt handling changed; inspect before packaging')
            source = source.replace(old, new, 1)
            old = '    p.add_argument("--prompt-max-tokens", type=int, default=16000,'
            new = '    p.add_argument("--prompt-literal", action="store_true", help="Treat --prompt as raw DeepSeek input")\n' + old
            if old not in source:
                raise SystemExit('Source run.py arguments changed; inspect before packaging')
            source = source.replace(old, new, 1)
            zipfile.writestr(name, source)
        else:
            zipfile.write(path, name)

print("Archive:", ARCHIVE)
print("Files:", len(files))
print("Bytes:", ARCHIVE.stat().st_size)
