"""Пересобирает контроллер и проверяет поставляемый сетевой движок."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "2.39.0"
SOURCE_COMMIT = "fcf5f2f62e7448ac67f4c98d99cc45601ed3c239"
PAYLOAD_SHA = "2b85caa67ffbdf3176a77cfea00efda4988cc8aa8cf6c8dd04625a35297fd2bc"
INSTALLER_URL = f"https://github.com/confeden/Antigravity/releases/download/v{VERSION}/AI_Unlocker_setup-{VERSION}.exe"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cargo", default=str(Path.home() / ".cargo/bin/cargo.exe"))
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--test", action="store_true")
    parser.add_argument("--payload", type=Path, help="ag_unlocker.exe, извлечённый из официального установщика")
    args = parser.parse_args()
    destination = ROOT / "bin/antigravity"
    destination.mkdir(parents=True, exist_ok=True)
    payload = destination / "ag_network.exe"
    source = args.payload or payload
    if not source.is_file():
        raise SystemExit(f"Извлеките ag_unlocker.exe из {INSTALLER_URL} и укажите файл через --payload.")
    if hashlib.sha256(source.read_bytes()).hexdigest() != PAYLOAD_SHA:
        raise SystemExit("Сетевой движок повреждён; замените ag_network.exe.")
    # Системные линковщики спотыкаются о кириллицу в папке target.
    target = Path(tempfile.gettempdir()) / "net67-ag-msvc"
    command = [args.cargo, "+stable-x86_64-pc-windows-msvc", "test" if args.test else "build",
               "--release", "--locked", "--target-dir", str(target)]
    if args.offline:
        command.append("--offline")
    subprocess.run(command, cwd=ROOT / "vendor/antigravity_core", check=True)
    if args.test:
        return
    if source.resolve() != payload.resolve():
        shutil.copy2(source, payload)
    controller = destination / "net67_antigravity.exe"
    shutil.copy2(target / "release/net67_antigravity.exe", controller)
    manifest = {
        "version": VERSION,
        "source_tag": f"v{VERSION}",
        "source_commit": SOURCE_COMMIT,
        "files": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (controller, payload)},
    }
    (destination / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    check = subprocess.run([str(controller), "--check"], capture_output=True, check=True)
    print(check.stdout.decode("utf-8").strip())


if __name__ == "__main__":
    main()
