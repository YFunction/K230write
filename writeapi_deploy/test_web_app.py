"""Local end-to-end web workflow test with a fake, offline model runner."""

from __future__ import annotations

import io
import json
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from PIL import Image

HERE = Path(__file__).resolve().parent
SOURCE = Path(r"D:\writeAPIversion\书法笔迹提取程序")
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(HERE))
import web_app  # noqa: E402


def test_offline_workflow() -> None:
    runtime = HERE / "_web_test_runtime"
    runtime.mkdir(exist_ok=True)
    with nullcontext(runtime):
        assert runtime.resolve().is_relative_to(HERE.resolve())
        engine = runtime / "engine"
        engine.mkdir(exist_ok=True)
        (engine / "run.py").write_text('''
import argparse
import json
import time
from pathlib import Path
from PIL import Image
p = argparse.ArgumentParser()
for key in ("image", "char", "script", "gcode", "step-mm", "output", "prompt"):
    p.add_argument("--" + key, default="")
p.add_argument("--prompt-literal", action="store_true")
p.add_argument("--verbose", action="store_true")
a = p.parse_args()
assert a.prompt_literal and a.prompt == "保留转折处的提按"
base = Path(a.output)
base.with_name(base.name + "_prompt.txt").write_text("DeepSeek 扩写：" + a.prompt, encoding="utf-8")
print("DeepSeek 提示词已生成", flush=True)
time.sleep(.2)
result = {"metadata": {}, "characters": [{"char": a.char, "strokes": [{
    "order": 1, "stroke_type": "横", "points": [
        {"x": .2, "y": .4, "z": .5, "v": .5},
        {"x": .8, "y": .4, "z": .5, "v": .5}
    ]}]}]}
base.with_suffix(".json").write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
print("Astra 分析完成", flush=True)
base.with_suffix(".gcode").write_text("G21\\nG0 Z10\\nG0 X0 Y0\\nG0 X-30 Y250\\nG1 Z-1\\nG1 X30 Y250\\nM2\\n", encoding="utf-8")
Image.new("RGB", (2, 2), "white").save(base.with_name(base.name + "_compare.png"))
print("GCode 已生成", flush=True)
''', encoding="utf-8")
        web_app.ENGINE = engine
        web_app.JOBS_DIR = runtime / "jobs"
        web_app.JOBS_DIR.mkdir(exist_ok=True)
        web_app.FONT_FILES["caoshu"] = Path(r"D:\writeAPIversion\ttf\DuanNingCaoShu-2.ttf")
        image = Image.new("RGB", (32, 32), "white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        buffer.seek(0)
        client = web_app.app.test_client()
        response = client.post("/api/jobs", data={
            "char": "永", "script": "kaishu", "gcode": "arc", "step_mm": "0.5",
            "prompt": "保留转折处的提按", "image": (buffer, "input.png"),
        }, content_type="multipart/form-data")
        assert response.status_code == 202, response.get_data(as_text=True)
        job_id = response.json["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            view = client.get(f"/api/jobs/{job_id}").json
            if view["state"] in {"done", "error"}:
                break
            time.sleep(.1)
        assert view["state"] == "done", view
        names = {item["name"] for item in view["files"]}
        assert {"result_prompt.txt", "result.json", "result_raw.png",
                "result_smooth.png", "result_path.png", "result.gcode"} <= names
        prompt = client.get(f"/api/jobs/{job_id}/files/result_prompt.txt").get_data(as_text=True)
        assert prompt == "DeepSeek 扩写：保留转折处的提按"
        log = client.get(f"/api/jobs/{job_id}/log").json["text"]
        assert "DeepSeek 提示词已生成" in log and "GCode 已生成" in log
        assert client.get(f"/api/jobs/{job_id}/files/other.txt").status_code == 404
        with web_app.jobs_lock:
            web_app.jobs.pop(job_id)
        assert client.get(f"/api/jobs/{job_id}").json["state"] == "done"
        preview = client.post("/api/render", data={"char": "永", "font": "caoshu"})
        assert preview.status_code == 200 and Image.open(io.BytesIO(preview.data)).size == (512, 512)
        rendered_job = client.post("/api/jobs", data={
            "char": "永", "script": "caoshu", "gcode": "arc", "step_mm": "0.5",
            "prompt": "保留转折处的提按", "font": "caoshu", "input_mode": "render",
        })
        assert rendered_job.status_code == 202, rendered_job.get_data(as_text=True)
        rendered_id = rendered_job.json["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            rendered = client.get(f"/api/jobs/{rendered_id}").json
            if rendered["state"] in {"done", "error"}:
                break
            time.sleep(.1)
        assert rendered["state"] == "done", rendered
        image_bytes = client.get(f"/api/jobs/{rendered_id}/files/input.png").data
        assert Image.open(io.BytesIO(image_bytes)).size == (512, 512)
        print("PASS: raw prompt -> DeepSeek -> Astra -> visuals -> GCode -> console")


if __name__ == "__main__":
    test_offline_workflow()
