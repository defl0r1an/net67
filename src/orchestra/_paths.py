"""Изменяемые файлы автоподбора принадлежат только этой установке net67."""

from __future__ import annotations

import os
import stat
import tempfile
import threading
from pathlib import Path

# Файл SQLite загружается в память процесса один раз. Не даём запустить его посреди ручного изменения.
STATE_LOCK = threading.RLock()
RUNNING: dict[Path, int] = {}

DATA_DIR = "user/orchestra"
DATABASE = "orchestra.sqlite"
EVENTS = "events.jsonl"
SYSTEM_NAMES = "whitelist.txt"
TRY_PASS_LAST = "skip-pass.txt"


def _check_path(path: Path, *, directory: bool = False) -> None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    # SQLite создаёт служебные файлы рядом. Ссылка даже на один из них может затронуть другую установку.
    is_link = stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    )
    correct_kind = stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if is_link or not correct_kind:
        raise ValueError(f"Недопустимый путь к данным автоподбора — {path}")


def data_dir(root: str | Path, *, create: bool = False) -> Path:
    if not root or not str(root).strip():
        raise ValueError("Не задана папка net67")
    base = Path(root).resolve(strict=True)
    if base.parent == base or not base.is_dir():
        raise ValueError("Укажите папку установки net67")
    folder = base / DATA_DIR
    for part in (folder.parent, folder):
        if create:
            part.mkdir(exist_ok=True)
        _check_path(part, directory=True)
    for name in (DATABASE, DATABASE + "-wal", DATABASE + "-shm", DATABASE + "-journal", EVENTS,
                 TRY_PASS_LAST, SYSTEM_NAMES):
        _check_path(folder / name)
    return folder


def write_lines(path: Path, values: set[str]) -> None:
    """Старый процесс может ещё читать список до передачи управления новому."""
    content = "".join(f"{line}\n" for line in sorted(values)).encode("utf-8")
    if path.exists() and path.stat().st_size == len(content) and path.read_bytes() == content:
        return
    tmp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    try:
        with tmp:
            tmp.write(content)
        os.replace(tmp.name, path)
    finally:
        Path(tmp.name).unlink(missing_ok=True)
