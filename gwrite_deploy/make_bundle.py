from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path


WORKSPACE = Path(__file__).resolve().parents[1]
UPSTREAM = WORKSPACE / "research" / "Gwrite_upstream"
DEPLOY = WORKSPACE / "gwrite_deploy"
MENU = WORKSPACE / "research" / "hexbot_task_menu_k230.py"
GCODE_LOADER = WORKSPACE / "dexarm_control" / "dexarm" / "gcode_loader.py"
OUTPUT = WORKSPACE / "output" / "gwrite_k230_deploy_20261017.tar.gz"


def main():
    data_files = sorted((UPSTREAM / "hanzi_data").glob("*"))
    data_files = [path for path in data_files if path.is_file()]
    json_files = [path for path in data_files if path.suffix == ".json"]
    character_json_files = [path for path in json_files if path.name != "pre.json"]
    data_bytes = sum(path.stat().st_size for path in data_files)
    revision = subprocess.check_output(
        ["git", "-C", str(UPSTREAM), "rev-parse", "HEAD"], text=True
    ).strip()
    manifest = {
        "upstream": "https://github.com/YFunction/Gwrite",
        "commit": revision,
        "character_json_count": len(character_json_files),
        "auxiliary_json_count": len(json_files) - len(character_json_files),
        "json_file_count": len(json_files),
        "data_file_count": len(data_files),
        "data_bytes": data_bytes,
        "data_sha256": "covered by the deployment archive SHA256",
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(OUTPUT, "w:gz", compresslevel=1) as archive:
        archive.add(UPSTREAM / "hanzi_data", arcname="gwrite/hanzi_data")
        archive.add(UPSTREAM / "src" / "hanzi.cpp", arcname="gwrite/src/hanzi.cpp")
        for name in ("hanzi.h", "json.hpp", "preDEBUG.h"):
            archive.add(UPSTREAM / "include" / name, arcname=f"gwrite/include/{name}")
        for name in ("smooth_config.json", "writing_config.json"):
            archive.add(UPSTREAM / "config" / name, arcname=f"gwrite/config/{name}")
        archive.add(UPSTREAM / "README.markdown", arcname="gwrite/README_UPSTREAM.md")
        archive.add(UPSTREAM / "license.md", arcname="gwrite/license.md")
        archive.add(UPSTREAM / "APL", arcname="gwrite/APL")
        archive.add(DEPLOY / "GwriteCli.cpp", arcname="gwrite/bin/GwriteCli.cpp")
        archive.add(DEPLOY / "gwrite.py", arcname="gwrite/bin/gwrite.py")
        archive.add(DEPLOY / "build.sh", arcname="gwrite/build.sh")
        archive.add(DEPLOY / "launcher.sh", arcname="gwrite/gwrite-launcher")
        archive.add(DEPLOY / "README_K230.md", arcname="gwrite/README_K230.md")
        archive.add(MENU, arcname="gwrite/hexbot_task_menu.py")
        archive.add(GCODE_LOADER, arcname="gwrite/dexarm/gcode_loader.py")
        manifest_bytes = (json.dumps(manifest, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        manifest_info = tarfile.TarInfo("gwrite/deployment_manifest.json")
        manifest_info.size = len(manifest_bytes)
        archive.addfile(manifest_info, io.BytesIO(manifest_bytes))
    print(f"Package: {OUTPUT}")
    print(f"Bytes: {OUTPUT.stat().st_size}")
    import hashlib
    digest = hashlib.sha256()
    with OUTPUT.open("rb") as stream:
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    print(f"SHA256: {digest.hexdigest()}")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
