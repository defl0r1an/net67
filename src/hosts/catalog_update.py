"""Подписанный каталог hosts, независимый от установщика net67."""
from __future__ import annotations

import base64
import ipaddress
import json
import os
from pathlib import Path
import re
import tempfile
import threading
import time

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

URL = "https://raw.githubusercontent.com/defl0r1an/net67/dev/catalog/hosts-v1.signed"
PUBLIC_KEY = bytes.fromhex("45ab5c1d17b05d0013e4e73ccadf88d8c763197bba42e3597ae3247ac039c09e")
MAX_BYTES = 2_000_000
_LOCK = threading.Lock()


def verify(raw: bytes) -> tuple[int, str]:
    from hosts import proxy_domains as p

    if len(raw) > MAX_BYTES:
        raise ValueError("Каталог слишком большой")
    signature, body = raw.split(b"\n", 1)
    Ed25519PublicKey.from_public_bytes(PUBLIC_KEY).verify(base64.b64decode(signature, validate=True), body)
    doc = json.loads(body)
    revision = doc["revision"]
    if doc["format"] != "net67-hosts-v1" or type(revision) is not int or revision < 1:
        raise ValueError("Неизвестный формат каталога")
    text = json.dumps(doc["catalog"], ensure_ascii=False, sort_keys=True)
    cat = p._parse_hosts_catalog_json(text)
    if not cat.service_entries or not cat.dns_profiles:
        raise ValueError("Пустой каталог")
    for service, rows in cat.service_entries.items():
        if not rows or not p._get_service_available_dns_profiles_from_catalog(cat, service):
            raise ValueError(f"Нет полного профиля для {service}")
        for domain, values in rows:
            if not re.fullmatch(r"[a-zA-Z0-9._-]{1,253}", domain):
                raise ValueError("Недопустимое имя в каталоге")
            for value in filter(None, values):
                ip = ipaddress.ip_address(value)
                if not ip.is_global or ip.is_multicast or "%" in value:
                    raise ValueError("Недопустимый IP в каталоге")
    return revision, text


def _cache(root: Path) -> Path:
    return root / "user" / "hosts-v1.signed"


def _read(path: Path) -> bytes:
    with path.open("rb") as stream:
        return stream.read(MAX_BYTES + 1)


def current(root: Path) -> tuple[int, str]:
    marker = root / "json" / "hosts_revision.txt"
    floor = int(marker.read_text(encoding="ascii")) if marker.is_file() else 0
    path = _cache(root)
    if path.exists():
        try:
            revision, text = verify(_read(path))
            if revision > floor:
                return revision, text
        except Exception as exc:
            from hosts.proxy_domains import _log
            _log(f"Повреждён кэш hosts, используется встроенный каталог ({type(exc).__name__})", "WARNING")
    return floor, ""


def _fetch() -> bytes:
    import requests

    deadline = time.monotonic() + 20
    with requests.get(URL, stream=True, timeout=(4, 6), allow_redirects=False) as response:
        if response.status_code != 200:
            raise ValueError(f"GitHub HTTP {response.status_code}")
        data = bytearray()
        for chunk in response.iter_content(16384):
            if time.monotonic() > deadline or len(data) + len(chunk) > MAX_BYTES:
                raise ValueError("Превышено время или размер загрузки каталога")
            data.extend(chunk)
        return bytes(data)


def _replace(path: Path, raw: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    tmp = Path(stream.name)
    try:
        with stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def update():
    from hosts import commands, proxy_domains as p
    from hosts.hosts import HOSTS_EDIT_LOCK
    from hosts.state import HostsCommandResult

    with _LOCK:
        raw = _fetch()
        revision, text = verify(raw)
        root = p._get_app_root()
        path = _cache(root)
        # Сеть и проверка подписи не занимают очередь записи hosts.
        with commands._CHECK_LOCK, HOSTS_EDIT_LOCK:
            old_revision, old_text = current(root)
            if revision <= old_revision:
                return HostsCommandResult(success=True, changed=False, message=f"Каталог актуален · {old_revision}")
            candidate = p._parse_hosts_catalog_json(text)
            previous = p.load_shipped_catalog()
            if set(previous.service_entries) - set(candidate.service_entries):
                raise ValueError("В обновлении отсутствуют сервисы текущего каталога")
            before = _read(path) if old_text else None
            _replace(path, raw)
            try:
                p.invalidate_hosts_catalog_cache()
                if p.load_shipped_catalog().content_sha256 != candidate.content_sha256:
                    raise ValueError("Каталог не загрузился")
                result = commands.refresh_applied_selection()
                if not result.success:
                    raise ValueError(result.message)
            except Exception:
                if before is None:
                    path.unlink(missing_ok=True)
                else:
                    _replace(path, before)
                p.invalidate_hosts_catalog_cache()
                raise
            p.catalog_updated()
            return HostsCommandResult(success=True, changed=True, message=f"Каталог обновлён · {revision}")
