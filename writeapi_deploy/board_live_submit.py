"""Submit one real K230 web job using the existing test image on the board."""

import json
import uuid
from pathlib import Path
from urllib.request import Request, urlopen

images = sorted(Path("/opt/writeapi/data/jobs").glob("*/input.png"))
if not images:
    raise SystemExit("No existing input.png on board")
image = images[0].read_bytes()
boundary = "k230-" + uuid.uuid4().hex
fields = {
    "char": "永",
    "script": "kaishu",
    "gcode": "arc",
    "step_mm": "0.5",
    "prompt": "请特别保留起笔、收笔和转折处的提按变化。",
}
parts = []
for key, value in fields.items():
    parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"{key}\"\r\n\r\n{value}\r\n".encode())
parts.append(f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"input.png\"\r\nContent-Type: image/png\r\n\r\n".encode() + image + b"\r\n")
parts.append(f"--{boundary}--\r\n".encode())
request = Request(
    "http://127.0.0.1:8080/api/jobs",
    data=b"".join(parts),
    headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
    method="POST",
)
with urlopen(request, timeout=15) as response:
    result = json.load(response)
print("JOB_ID=" + result["id"])
