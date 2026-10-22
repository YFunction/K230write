"""Build a small update archive from the reviewed full deployment bundle."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

HERE = Path(__file__).resolve().parent
FULL = HERE / "bundle.zip"
UPDATE = HERE / "update.zip"
NAMES = (
    "web_app.py", "stage_visuals.py", "templates/index.html",
    "static/style.css", "static/manual.js", "engine/run.py",
)

with ZipFile(FULL) as source, ZipFile(UPDATE, "w", ZIP_DEFLATED, compresslevel=6) as target:
    for name in NAMES:
        target.writestr(name, source.read(name))
print(f"{UPDATE}: {UPDATE.stat().st_size} bytes, {len(NAMES)} files")
