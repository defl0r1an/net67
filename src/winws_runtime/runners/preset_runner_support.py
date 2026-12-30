from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import hashlib
import os
import re
import shlex
import subprocess
import tempfile
import threading


# Флаг скрытия консольного окна. На Windows любой subprocess без него
# на мгновение показывает чёрный прямоугольник — человек описал это как
# «маленькое чёрное окошко при запуске». getattr нужен, потому что на
# не-Windows такого флага в модуле нет.
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)



_INLINE_ARG_SPLIT_RE = re.compile(r"(?<=\S)\s+(?=--)")


# Сколько ждать проверку пресета (--dry-run). Она лишь находит ошибку в пресете заранее, поэтому опоздавшая проверка
# запуску не мешает. Отчёты 2026-12-21…23: 26 человек остались без обхода, потому что за прежние 6 с движок на занятом
# компьютере (сразу после включения, при проверке файлов антивирусом) не успел ответить.
DRY_RUN_TIMEOUT_S = 15.0


def dry_run_timeout_text(engine: str) -> str:
    """Строка журнала об опоздавшей проверке; с занятостью компьютера: по ней видно, завис движок или занята машина."""
    try:
        import psutil

        load = f"процессор занят на {psutil.cpu_percent(interval=0.3):.0f} %, память на {psutil.virtual_memory().percent:.0f} %"
    except Exception:
        load = "занятость компьютера неизвестна"
    return f"Проверка пресета через {engine} не успела за {DRY_RUN_TIMEOUT_S:.0f} с ({load}) — запускаем без неё"


def _split_launch_line(raw_line: str) -> list[str]:
    """Split a preset line into one or more CLI arguments.

    Circular/source presets may store several `--...` arguments on one line to
    keep a single logical strategy together. `subprocess.Popen(creationflags=_NO_WINDOW)` still expects
    every CLI argument as a separate list item, so we split only on whitespace
    that introduces the next `--` argument.
    """
    stripped = str(raw_line or "").strip()
    if not stripped:
        return []
    if not stripped.startswith("--"):
        return [stripped]
    return [part.strip() for part in _INLINE_ARG_SPLIT_RE.split(stripped) if part.strip()]


def winws2_config_text(prepared_text: str) -> str:
    """Проба и постоянный запуск должны передать движку одинаковые аргументы, включая Lua с пробелами."""
    args = launch_args_from_preset_text(prepared_text)
    if not args:
        return ""
    return "\n".join(shlex.quote(arg) for arg in args) + "\n"


def launch_args_from_preset_text(content: str) -> list[str]:
    """Собирает argv из текста выбранного preset-файла.

    Ведущий BOM (U+FEFF от «UTF-8 с BOM» в Блокноте) — это часть кодировки
    файла, а не текста пресета: str.strip() его не убирает, и без явного
    снятия он прилипал бы к первой опции. Проверка пресета снимает его так же.
    """
    text = str(content or "").lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n")
    args: list[str] = []
    # Только «\n», как у парсера: splitlines() делил бы ещё по \x0b/\x85/\u2028.
    for raw in text.split("\n"):
        stripped = raw.strip()
        if not stripped:
            continue
        if stripped.startswith("#"):
            continue
        args.extend(_split_launch_line(stripped))
    return args

@dataclass(frozen=True)
class PreparedPresetArtifact:
    preset_path: str
    cache_key: tuple[object, ...] | None
    normalized_text: str
    launch_args: tuple[str, ...]
    validation_ok: bool
    validation_report: str
    # При переключении временный @config не кэшируется, но редактору
    # всё равно нужна версия файла, из которого он был собран.
    source_key: tuple[object, ...] | None = None


class PresetRunnerState(str, Enum):
    IDLE = "idle"
    STOPPING = "stopping"
    STARTING = "starting"
    RUNNING = "running"
    FAILED = "failed"


@dataclass(frozen=True)
class PresetRunnerStateSnapshot:
    state: PresetRunnerState
    generation: int
    preset_path: str
    strategy_name: str
    pid: int | None
    error: str
    reason: str


class PresetRunnerStateMachine:
    _ALLOWED: dict[PresetRunnerState, set[PresetRunnerState]] = {
        PresetRunnerState.IDLE: {PresetRunnerState.STARTING, PresetRunnerState.FAILED},
        PresetRunnerState.STOPPING: {PresetRunnerState.IDLE, PresetRunnerState.STARTING, PresetRunnerState.FAILED},
        PresetRunnerState.STARTING: {PresetRunnerState.RUNNING, PresetRunnerState.FAILED, PresetRunnerState.IDLE},
        PresetRunnerState.RUNNING: {
            PresetRunnerState.STARTING,
            PresetRunnerState.STOPPING,
            PresetRunnerState.FAILED,
            PresetRunnerState.IDLE,
        },
        # Неудачная смена пресета оставляет прежний winws живым: «Стоп» из FAILED
        # обязан пройти через STOPPING, иначе переход падал бы исключением и
        # собственная остановка runner-а (драйвер, состояние) пропускалась.
        PresetRunnerState.FAILED: {PresetRunnerState.IDLE, PresetRunnerState.STARTING, PresetRunnerState.STOPPING},
    }

    def __init__(self) -> None:
        self._generation = 0
        self._snapshot = PresetRunnerStateSnapshot(
            state=PresetRunnerState.IDLE,
            generation=0,
            preset_path="",
            strategy_name="",
            pid=None,
            error="",
            reason="initialized",
        )

    def snapshot(self) -> PresetRunnerStateSnapshot:
        return self._snapshot

    def transition(
        self,
        target: PresetRunnerState,
        *,
        preset_path: str = "",
        strategy_name: str = "",
        pid: int | None = None,
        error: str = "",
        reason: str = "",
        allow_same: bool = False,
    ) -> PresetRunnerStateSnapshot:
        current = self._snapshot.state
        if target == current and not allow_same:
            return self._snapshot

        allowed = self._ALLOWED.get(current, set())
        if target != current and target not in allowed:
            raise RuntimeError(f"Invalid preset runner state transition: {current.value} -> {target.value}")

        self._generation += 1
        self._snapshot = PresetRunnerStateSnapshot(
            state=target,
            generation=self._generation,
            preset_path=str(preset_path or ""),
            strategy_name=str(strategy_name or ""),
            pid=pid,
            error=str(error or ""),
            reason=str(reason or ""),
        )
        return self._snapshot


def preset_cache_key(path: str) -> tuple[object, ...] | None:
    p = str(path or "").strip()
    if not p:
        return None
    try:
        stat = os.stat(p)
    except Exception:
        return None

    digest = ""
    try:
        h = hashlib.blake2b(digest_size=16)
        with open(p, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        digest = h.hexdigest()
    except Exception:
        digest = ""

    return (os.path.normcase(p), int(stat.st_mtime_ns), int(stat.st_size), digest)


def remember_cache_entry(cache: dict, key, value, max_entries: int = 128) -> None:
    if key is None:
        return
    cache[key] = value
    if len(cache) <= max_entries:
        return
    try:
        oldest_key = next(iter(cache))
        cache.pop(oldest_key, None)
    except Exception:
        pass


AT_CONFIG_MAX_FILES = 64
_recent_configs: dict[str, None] = {}
_recent_configs_lock = threading.Lock()


def _remember_config(path: str) -> set[str]:
    # Время файла не меняется при повторном использовании. Между проверкой и
    # запуском другой поток может принять активный конфиг за самый старый.
    with _recent_configs_lock:
        _recent_configs.pop(path, None)
        _recent_configs[path] = None
        while len(_recent_configs) > 16:
            _recent_configs.pop(next(iter(_recent_configs)))
        return set(_recent_configs)


def prune_at_config_cache(
    config_dir: str,
    keep_path: str,
    *,
    filename_prefix: str,
    launch_path: str = "",
    max_files: int = AT_CONFIG_MAX_FILES,
) -> None:
    try:
        limit = max(1, int(max_files))
    except Exception:
        limit = AT_CONFIG_MAX_FILES

    # Проверка --dry-run может вытеснить самый старый файл, который нужен сразу после неё.
    keep = _remember_config(os.path.normcase(os.path.abspath(keep_path)))
    if launch_path:
        # В аргументе движка бывает короткое имя 8.3, а scandir отдаёт длинное.
        keep.add(os.path.normcase(os.path.abspath(launch_path)))
        keep.add(os.path.normcase(os.path.realpath(launch_path)))
    entries: list[tuple[bool, int, str, str]] = []

    try:
        with os.scandir(config_dir) as scan:
            for entry in scan:
                if not entry.is_file(follow_symlinks=False):
                    continue
                if not entry.name.startswith(filename_prefix) or not entry.name.endswith(".txt"):
                    continue
                try:
                    stat = entry.stat()
                except OSError:
                    continue
                path = os.path.abspath(entry.path)
                norm = os.path.normcase(path)
                entries.append((norm in keep, int(stat.st_mtime_ns), entry.name, path))
    except OSError:
        return

    if len(entries) <= limit:
        return

    keep_count = max(0, limit - sum(is_keep for is_keep, *_ in entries))
    newest = sorted(
        (item for item in entries if not item[0]),
        key=lambda item: (item[1], item[2]),
        reverse=True,
    )[:keep_count]
    allowed = {os.path.normcase(os.path.abspath(path)) for _is_keep, _mtime, _name, path in newest}
    allowed.update(keep)

    for _is_keep, _mtime, _name, path in entries:
        norm = os.path.normcase(os.path.abspath(path))
        if norm in allowed:
            continue
        with _recent_configs_lock:
            if norm in _recent_configs:
                continue
            try:
                os.remove(path)
            except OSError:
                pass


def at_config_launch_arg(config_path: str, work_dir: str) -> str:
    """Аргумент @config для winws без пробелов в пути.

    winws и winws2 — cygwin-бинарники, и путь с пробелом в аргументе
    @file они не разбирают: процесс печатает свой баннер версии и
    выходит с кодом 1. Диагностика при этом бесполезная — в выводе
    только «github version ... lua_compat_ver 6», ни слова о пути.

    Поймано на разнице между машинами: в
    C:\\Users\\User\\Downloads\\...\\artifact всё работало, а после
    установки в C:\\Program Files\\net67 тот же самый пресет с тем же
    sha1 конфига падал на проверке. Пробел был единственным отличием.

    Порядок выбора:

    1. Путь относительно рабочего каталога — winws запускается с
       cwd=work_dir, поэтому «@tmp\\winws2_at_x.txt» и короче, и
       вообще не содержит пробелов, откуда бы ни ставили программу.
    2. Короткое имя 8.3 (C:\\PROGRA~1\\...) — если конфиг почему-то
       оказался вне рабочего каталога.
    3. Исходный абсолютный путь — лучше попытаться, чем не запустить.
    """
    path = str(config_path or "")
    if not path:
        return ""

    root = str(work_dir or "")
    if root:
        try:
            relative = os.path.relpath(os.path.abspath(path), os.path.abspath(root))
            # os.path.relpath охотно выдаёт «..\..\что-то» — такой путь
            # зависит от cwd не меньше абсолютного и ничего не чинит.
            if not relative.startswith("..") and not os.path.isabs(relative):
                return f"@{relative}"
        except (ValueError, OSError):
            pass

    if " " in path:
        short = _short_path_name(path)
        if short and " " not in short:
            return f"@{short}"

    return f"@{path}"


def _short_path_name(path: str) -> str:
    """Имя 8.3 для пути. Пустая строка — получить не удалось.

    Короткие имена можно отключить на томе (fsutil 8dot3name), поэтому
    успех не гарантирован и вызывающий обязан иметь запасной путь.
    """
    if os.name != "nt":
        return ""
    try:
        import ctypes
        from ctypes import wintypes

        get_short = ctypes.windll.kernel32.GetShortPathNameW
        get_short.argtypes = [wintypes.LPCWSTR, wintypes.LPWSTR, wintypes.DWORD]
        get_short.restype = wintypes.DWORD

        needed = get_short(path, None, 0)
        if not needed:
            return ""
        buffer = ctypes.create_unicode_buffer(int(needed))
        if not get_short(path, buffer, int(needed)):
            return ""
        return str(buffer.value or "")
    except Exception:
        return ""


def resolve_at_config_arg(arg: str, work_dir: str) -> str:
    """Путь к файлу из аргумента «@...». Пустая строка — аргумент не тот.

    Парная к at_config_launch_arg. Аргумент относительный и рассчитан на
    cwd=work_dir у winws, а у процесса приложения каталог совсем другой:
    проверять существование и читать такой путь напрямую нельзя.
    """
    value = str(arg or "")
    if not value.startswith("@") or len(value) <= 1:
        return ""
    path = value[1:]
    if os.path.isabs(path):
        return path
    return os.path.join(str(work_dir or ""), path)


def matches_at_config(path: str, expected: bytes) -> bool:
    # После сбоя запись могла оборваться. Имя файла зависит от пресета и не меняется.
    try:
        if not path or os.path.islink(path) or not os.path.isfile(path):
            return False
        with open(path, "rb") as stream:
            return stream.read(len(expected) + 1) == expected
    except OSError:
        return False


def write_at_config(directory: str, digest: str, data: bytes) -> str:
    """Сохраняет параметры запуска, не перезаписывая занятый или повреждённый файл."""
    prefix = f"winws2_at_{digest}"
    path = os.path.join(directory, prefix + ".txt")
    if matches_at_config(path, data):
        return path
    try:
        os.makedirs(directory, exist_ok=True)
        with open(path, "xb") as stream:
            stream.write(data)
        return path
    except OSError as original:
        # Windows иногда запрещает запись только под конкретным именем.
        # При недоступной папке установки остаётся каталог текущего пользователя.
        for folder in (directory, os.path.join(tempfile.gettempdir(), "net67_winws2_at_config")):
            try:
                os.makedirs(folder, exist_ok=True)
                with tempfile.NamedTemporaryFile(
                    dir=folder, prefix=prefix + "_", suffix=".txt", delete=False,
                ) as stream:
                    stream.write(data)
                return stream.name
            except OSError:
                continue
        raise original
