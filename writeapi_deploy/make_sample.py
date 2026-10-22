"""Create a small black-on-white sample image for the web smoke test."""

from pathlib import Path
from PIL import Image, ImageDraw, ImageFont


here = Path(__file__).resolve().parent
font = ImageFont.truetype(r'D:\writeAPIversion\ttf\DuanNingCaoShu-2.ttf', 390)
canvas = Image.new('RGB', (512, 512), 'white')
draw = ImageDraw.Draw(canvas)
bounds = draw.textbbox((0, 0), '永', font=font)
width, height = bounds[2] - bounds[0], bounds[3] - bounds[1]
draw.text(((512 - width) / 2 - bounds[0], (512 - height) / 2 - bounds[1]), '永', font=font, fill='black')
output = here / 'sample_yong.png'
canvas.save(output)
print(output, output.stat().st_size)
