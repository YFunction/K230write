"""Package the current showcase for the K230 without secrets or job data."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
SOURCE = HERE.parent / "writeapi"
ARCHIVE = HERE / "showcase_update.zip"
FILES = (
    "web_app.py",
    "showcase.py",
    "stage_visuals.py",
    "model_keys.py",
    "templates/showcase.html",
    "static/showcase.css",
    "static/showcase.js",
    "static/idioms/bizuolongshe-source.png",
    "static/idioms/longfeifengwu-source.png",
    "static/idioms/xingyunliushui-source.png",
    "static/idioms/yitihecheng-source.png",
    "engine/run.py",
    "engine/core/keypoint_cache.py",
)

missing = [name for name in FILES if not (SOURCE / name).is_file()]
if missing:
    raise SystemExit(f"Missing showcase files: {', '.join(missing)}")

with ZipFile(ARCHIVE, "w", ZIP_DEFLATED, compresslevel=6) as archive:
    for name in FILES:
        archive.write(SOURCE / name, name)

print(f"{ARCHIVE}: {ARCHIVE.stat().st_size} bytes, {len(FILES)} files")
