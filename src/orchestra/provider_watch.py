"""Общий сбой связи по событиям движка. Новых сетевых запросов нет."""

from __future__ import annotations

import ipaddress
import re
import time
from collections import deque
from functools import lru_cache
from pathlib import Path

WINDOW_S = 180.0
HOLD_S = 120.0
CALM_S = 120.0
FRESH_S = min(HOLD_S, CALM_S) / 2
FORGET_S = 1800.0
SILENT = frozenset({"silent", "retrans", "cut", "stalled", "no_answer"})
_PASS = re.compile(r"pass(?:_[0-9a-f]{4})?\Z")
_LIMIT = 20_000

DOWN = "Несколько сайтов, которые обычно открываются напрямую, не отвечают. Проверьте подключение к интернету."
UP = "Сайты, которые обычно открываются напрямую, снова отвечают."


def _direct(value) -> bool:
    return isinstance(value, str) and _PASS.fullmatch(value) is not None


def _home_check(root: Path):
    # Это тот же список, что получает движок. Сравнение по префиксу учитывает и вложенные подсети.
    masks: dict[int, dict[int, set[int]]] = {4: {}, 6: {}}
    try:
        path = root / "lists" / "ipset-ru-white.txt"
        if path.stat().st_size <= 4 * 1024 * 1024:
            for row in path.read_text("utf-8-sig").splitlines():
                try:
                    network = ipaddress.ip_network(row.partition("#")[0].strip(), strict=False)
                except ValueError:
                    continue
                mask = int(network.netmask)
                masks[network.version].setdefault(mask, set()).add(int(network.network_address))
    except (OSError, UnicodeError):
        pass

    @lru_cache(maxsize=1024)
    def contains(ip):
        return any(int(ip) & mask in addresses for mask, addresses in masks[ip.version].items())

    return contains


def from_installation(root: Path) -> ProviderWatch:
    from orchestra.native_store import direct_history

    return ProviderWatch(direct_history(root), is_home=_home_check(root))


class ProviderWatch:
    """Сравниваем только ранее устойчивые подключения без стратегии в разных сетях."""

    def __init__(self, rows=(), *, is_home, clock=time.monotonic):
        self._clock = clock
        self._home = is_home
        self._proven: dict[str, list[float]] = {}
        for host, strategy, ok, fail in rows:
            if not isinstance(host, str) or not _direct(strategy):
                continue
            if len(self._proven) >= _LIMIT:
                break
            if isinstance(ok, (int, float)) and isinstance(fail, (int, float)):
                counts = self._proven.setdefault(host, [0.0, 0.0])
                counts[0] += ok
                counts[1] += fail
        self._history: deque[tuple[float, bool]] = deque(maxlen=4000)
        self._latest: dict[tuple[int, int], tuple[float, str, bool, bool]] = {}
        self._failed_since = self._calm_since = None
        self._last = self._checked = self._last_bad = float("-inf")
        self._warning = False
        self._suspended: set[str] = set()

    @property
    def warning(self) -> bool:
        return self._warning and self._clock() - self._last_bad <= FORGET_S

    def _clear(self):
        self._history.clear()
        self._latest.clear()
        self._failed_since = self._calm_since = None
        self._checked = self._last_bad = float("-inf")
        self._warning = False

    def note(self, event: dict) -> str | None:
        kind = event.get("ev")
        if kind in ("tunnel", "portal"):
            self._suspended.add(kind)
            self._clear()
            return None
        if kind in ("tunnel_over", "portal_over"):
            self._suspended.discard(kind.removesuffix("_over"))
        if self._suspended or kind not in ("success", "fail") or event.get("pool") != "tls":
            return None
        now = self._clock()
        if now - self._last > FORGET_S or (self._warning and now - self._last_bad > FORGET_S):
            self._clear()
        elif now - self._last > FRESH_S:
            # Пауза без трафика не подтверждает ни аварию, ни восстановление.
            self._failed_since = self._calm_since = None
            self._latest.clear()
        self._last = now
        opened = kind == "success"
        self._history.append((now, opened))
        if _direct(event.get("strategy")):
            self._observe(event, now, opened)
        # На занятой линии за секунду могут прийти тысячи событий.
        if now - self._checked < 1:
            return None
        self._checked = now
        return self._judge(now)

    def _observe(self, event, now, opened):
        host = event.get("host")
        if not isinstance(host, str) or not host or len(host) > 255:
            return
        try:
            ip = ipaddress.ip_address(str(event.get("ip", "")).strip("[] "))
        except ValueError:
            return
        if not ip.is_global or ip.is_multicast or "%" in str(ip):
            return
        if host not in self._proven and len(self._proven) >= _LIMIT:
            return
        counts = self._proven.setdefault(host, [0.0, 0.0])
        reliable = counts[0] >= 3 and counts[1] * 4 <= counts[0]
        key = ip.version, int(ip) >> (8 if ip.version == 4 else 80)
        if (reliable and (opened or str(event.get("why", "")) in SILENT)) or (opened and key in self._latest):
            if key not in self._latest and len(self._latest) >= 1024:
                self._latest.pop(next(iter(self._latest)))
            self._latest[key] = (now, host.lower().removesuffix("#6").rstrip("."), opened, self._home(ip))
        # Пока линия работает с перебоями, прежние удачные наблюдения остаются опорой.
        if opened:
            counts[0] += 1
        elif self._failed_since is None:
            counts[1] += 1

    def _judge(self, now):
        while self._history and now - self._history[0][0] > WINDOW_S:
            self._history.popleft()
        self._latest = {key: item for key, item in self._latest.items() if now - item[0] <= FRESH_S}
        silent = [(host, home) for _, host, ok, home in self._latest.values() if not ok]
        working = len(self._latest) - len(silent)
        # Даже несколько недоступных зарубежных серверов ещё не говорят о сбое всей линии.
        bad = (
            len({host for host, _ in silent}) >= 3 and len(silent) >= 0.6 * len(self._latest)
            and any(home for _, home in silent)
        )
        if bad:
            self._last_bad = now
            self._calm_since = None
            if self._failed_since is None:
                self._failed_since = now
            # В начале сбоя в окне ещё много успешных соединений. Считаем
            # длительность с первого совпадения, долю отказов проверяем перед выводом.
            if (not self.warning and now - self._failed_since >= HOLD_S
                    and 2 * sum(not ok for _, ok in self._history) >= len(self._history)):
                self._warning = True
                return DOWN
        else:
            self._failed_since = None
            if self.warning and working >= 2 and working > len(silent):
                if self._calm_since is None:
                    self._calm_since = now
                if now - self._calm_since >= CALM_S:
                    self._warning = False
                    self._calm_since = None
                    return UP
            else:
                self._calm_since = None
        return None
