"""Make a separate archive for the original project's cursive TTF font."""

from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

here = Path(__file__).resolve().parent
font = Path(r"D:\writeAPIversion\ttf\DuanNingCaoShu-2.ttf")
archive = here / "font_update.zip"
with ZipFile(archive, "w", ZIP_DEFLATED, compresslevel=9) as output:
    output.write(font, "fonts/" + font.name)
print(f"{archive}: {archive.stat().st_size} bytes")
