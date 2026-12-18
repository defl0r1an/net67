"""Собирает подписанный снимок hosts для отдельной публикации в dev."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import sys
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from hosts import catalog_update, proxy_domains


def build(root: Path, key: Ed25519PrivateKey, revision: int) -> bytes:
    source = root / "json" / "hosts_catalog"
    for path in proxy_domains._split_catalog_files(source):
        json.loads(path.read_text(encoding="utf-8-sig"))
    catalog = proxy_domains._load_split_catalog_data(source)
    doc = {"format": "net67-hosts-v1", "revision": revision, "catalog": catalog}
    body = json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    raw = base64.b64encode(key.sign(body)) + b"\n" + body
    catalog_update.verify(raw)
    return raw


def main():
    import win32crypt

    # Ключ расшифровывает только учётная запись издателя, в сборку он не входит.
    path = Path(os.environ["LOCALAPPDATA"]) / "net67-publisher" / "hosts-v1.dpapi"
    key = Ed25519PrivateKey.from_private_bytes(win32crypt.CryptUnprotectData(path.read_bytes(), None, None, None, 1)[1])
    target = ROOT / "catalog" / "hosts-v1.signed"
    marker = ROOT / "json" / "hosts_revision.txt"
    revision = int(time.time())
    raw = build(ROOT, key, revision)
    if target.exists():
        previous, old = catalog_update.verify(target.read_bytes())
        if previous >= revision:
            raise ValueError("Номер каталога должен увеличиваться")
        if old == catalog_update.verify(raw)[1]:
            print("Изменений каталога нет")
            return
    catalog_update._replace(target, raw)
    catalog_update._replace(marker, f"{revision}\n".encode("ascii"))
    print(f"Каталог {revision}, {len(raw)} байт. Проверить и отправить в dev вместе с исходными данными.")


if __name__ == "__main__":
    main()
