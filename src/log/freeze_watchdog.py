"""Сторож зависаний главного потока.

Зачем он нужен. Приложение переставало отвечать при запуске BlockCheck,
подбора стратегии и диагностики, и в журнале об этом не оставалось
ничего: последняя запись, потом двадцать шесть минут тишины, потом
выход. Пустой журнал — худший вид отчёта об ошибке: видно, что беда
случилась, и не видно, где.

Обычный обработчик крашей здесь бесполезен. Он ловит падение, а
зависание падением не является: процесс жив, потоки на месте, просто
главный поток стоит в вызове, который не возвращается. Ни исключения,
ни сигнала — ловить нечего.

Устройство простое. В главном потоке тикает таймер и отмечает время
последнего удара. Отдельный поток-наблюдатель просыпается раз в секунду
и смотрит, давно ли был удар. Если дольше порога — значит главный поток
занят и очередь событий не обрабатывается: наблюдатель пишет стеки всех
потоков в файл. В стеке главного потока и будет та самая строка, на
которой всё встало.

Наблюдатель намеренно живёт в обычном потоке Python, а не в потоке Qt:
поток Qt со своей очередью событий встанет ровно там же, где и главный,
и промолчит вместе с ним.

Стоимость сторожа — один таймер на секунду и один спящий поток. Ложные
срабатывания отсекаются порогом: короткие задержки на тяжёлой отрисовке
в него не попадают, а повторные записи о том же зависании прижаты
паузой, иначе журнал заполнится одним и тем же стеком.
"""

from __future__ import annotations

import datetime
import faulthandler
import threading
import time
from pathlib import Path

#: Через сколько молчания главного потока считаем, что он завис.
#:
#: Десять секунд — с запасом. Отрисовка страницы укладывается в
#: доли секунды, самые тяжёлые шаги запуска — в две-три; порог ниже
#: давал бы записи о занятости, которая пройдёт сама.
FREEZE_THRESHOLD_SECONDS = 10.0

#: Как часто наблюдатель просыпается.
WATCH_INTERVAL_SECONDS = 1.0

#: Сколько ждать, прежде чем записать следующий стек того же зависания.
#:
#: Без паузы наблюдатель писал бы стек каждую секунду, пока длится
#: зависание, и файл превращался бы в тысячу одинаковых копий.
REPEAT_DUMP_SECONDS = 30.0

#: Как часто главный поток отмечается живым.
HEARTBEAT_INTERVAL_MS = 1000

_state_lock = threading.Lock()
_last_heartbeat = 0.0
_installed = False
_dump_path: Path | None = None


def _touch_heartbeat() -> None:
    global _last_heartbeat
    with _state_lock:
        _last_heartbeat = time.monotonic()


def _seconds_since_heartbeat() -> float:
    with _state_lock:
        last = _last_heartbeat
    if not last:
        return 0.0
    return time.monotonic() - last


def _dump_stacks(stalled_for: float) -> None:
    """Пишет стеки всех потоков в файл сторожа.

    Файл открывается на время записи. Раньше он висел открытым всю жизнь
    процесса: каждый запуск оставлял пустой freeze.log, а папку с отчётами
    о сбоях нельзя было удалить, пока программа работает.
    """
    if _dump_path is None:
        return
    try:
        with open(_dump_path, "a", encoding="utf-8") as dump_file:
            dump_file.write(f"\n{'=' * 60}\n")
            dump_file.write(f"Главный поток не отвечает {stalled_for:.0f} с\n")
            dump_file.write(f"Время: {datetime.datetime.now()}\n")
            dump_file.write(f"{'=' * 60}\n")
            dump_file.flush()
            # dump_traceback безопасно звать из чужого потока: он читает
            # состояние интерпретатора, а не ждёт главный поток.
            faulthandler.dump_traceback(file=dump_file, all_threads=True)
            dump_file.write("\n")
    except Exception:
        # Сторож не имеет права уронить приложение, которое стережёт.
        pass


def _watch_loop(stop: threading.Event) -> None:
    last_dump = 0.0
    reported = False

    while not stop.wait(WATCH_INTERVAL_SECONDS):
        stalled_for = _seconds_since_heartbeat()

        if stalled_for < FREEZE_THRESHOLD_SECONDS:
            if reported:
                _log("Главный поток снова отвечает")
                reported = False
            continue

        now = time.monotonic()
        if last_dump and (now - last_dump) < REPEAT_DUMP_SECONDS:
            continue

        last_dump = now
        reported = True
        _dump_stacks(stalled_for)
        _log(
            f"Главный поток не отвечает {stalled_for:.0f} с — стеки записаны в freeze.log",
            level="WARNING",
        )


def _log(message: str, *, level: str = "INFO") -> None:
    try:
        from log.log import log

        log(message, level)
    except Exception:
        pass


def install_freeze_watchdog(app, *, crash_folder: Path | str | None = None) -> bool:
    """Заводит сторож. Возвращает, удалось ли.

    `app` нужен как хозяин таймера: таймер живёт в главном потоке и
    гибнет вместе с приложением.
    """
    global _installed, _dump_path

    if _installed:
        return True

    try:
        from PyQt6.QtCore import QTimer
    except Exception:
        return False

    try:
        if crash_folder is None:
            from log.crash_handler import _get_crash_logs_folder

            crash_folder = _get_crash_logs_folder()

        folder = Path(crash_folder)
        folder.mkdir(parents=True, exist_ok=True)
        _dump_path = folder / "freeze.log"
    except Exception:
        _dump_path = None

    _touch_heartbeat()

    timer = QTimer(app)
    timer.setInterval(HEARTBEAT_INTERVAL_MS)
    timer.timeout.connect(_touch_heartbeat)
    timer.start()
    # Ссылка на таймер живёт в приложении — хозяин задан явно, поэтому
    # сборщик мусора его не унесёт.
    app._freeze_watchdog_timer = timer

    app._startup_watchdog_stop = threading.Event()
    watcher = threading.Thread(
        target=_watch_loop,
        args=(app._startup_watchdog_stop,),
        name="freeze-watchdog",
        daemon=True,
    )
    watcher.start()

    _installed = True
    return True


def shutdown_freeze_watchdog(app) -> None:
    """После запуска окна наблюдение продолжает UiFreezeWatchdog.

    Два таймера одновременно записывали одни и те же стеки и после выхода
    из сна оставляли ошибочное сообщение о зависшем окне.
    """
    global _installed
    stop = getattr(app, "_startup_watchdog_stop", None)
    if stop is not None:
        stop.set()
        app._startup_watchdog_stop = None
    timer = getattr(app, "_freeze_watchdog_timer", None)
    if timer is not None:
        timer.stop()
        timer.deleteLater()
        app._freeze_watchdog_timer = None
    _installed = False


__all__ = [
    "shutdown_freeze_watchdog",
    "FREEZE_THRESHOLD_SECONDS",
    "install_freeze_watchdog",
]
