"""Сравнение готовых пресетов на одном и том же списке адресов BlockCheck."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from diagnostics.services import Service

# В первых пяти нужны разные способы, иначе в короткую проверку попадает
# целая серия почти одинаковых вариантов из одной папки.
QUICK_PRESETS = (
    "Стандартный 1.txt",
    "Ростелеком.txt",
    "Default multisplit_sni.txt",
    "ALL TCP & UDP hostfakesplit.txt",
    "ALL TCP & UDP multidisorder complex.txt",
)


@dataclass(frozen=True, slots=True)
class Candidate:
    file_name: str
    label: str
    digest: str
    config: str = field(repr=False)


def ordered_builtins(manifests, selected: str):
    """Импортированная ссылка может содержать свой Lua. Самостоятельно её не запускаем."""
    ranks = {name.casefold(): index for index, name in enumerate(QUICK_PRESETS)}
    ranks[selected.casefold()] = -1
    return sorted(
        (item for item in manifests if item.storage_scope == "builtin"),
        key=lambda item: (ranks.get(item.file_name.casefold(), len(ranks)), item.file_name.casefold()),
    )


@dataclass(frozen=True, slots=True)
class Coverage:
    """Успехи по исходным именам. Вместо имени видеоузла здесь общий ключ цели YouTube."""

    hits: frozenset[str]
    services: frozenset[str]
    controls: frozenset[str]

    @property
    def score(self) -> tuple[int, int]:
        return len(self.services), len(self.hits - self.controls)


@dataclass(frozen=True, slots=True)
class Sites:
    services: tuple[Service, ...]
    unresolved: frozenset[str] = frozenset()

    def coverage(self, hits: Iterable[str]) -> Coverage:
        hits = frozenset(hits)
        full = frozenset(
            service.key for service in self.services
            if not service.control and all(target.host in hits for target in service.targets)
        )
        controls = frozenset(
            target.host for service in self.services if service.control
            for target in service.targets if target.host in hits
        )
        return Coverage(hits, full, controls)

    @property
    def hosts(self) -> frozenset[str]:
        return frozenset(target.host for service in self.services for target in service.targets)

    def labels(self, hosts: frozenset[str]) -> tuple[str, ...]:
        return tuple(
            service.label for service in self.services
            if any(target.host in hosts for target in service.targets)
        )

    def improvements(self, result: Coverage, known: frozenset[str]) -> frozenset[str]:
        # Ответ от сервера картинок не поможет войти в Discord, пока лежит сам сайт.
        return frozenset(
            target.host for service in self.services
            if not service.control and all(t.host in result.hits for t in service.targets if t.main)
            for target in service.targets if target.host in result.hits and target.host not in known
        )

    def covered_by(self, result: Coverage) -> bool:
        # Недоступный контрольный адрес сам по себе не повод прерывать работающий обход.
        return all(
            target.host in result.hits or target.host in self.unresolved
            for service in self.services if not service.control for target in service.targets
        )


@dataclass(frozen=True, slots=True)
class Measurement:
    candidate: Candidate
    coverage: Coverage


@dataclass(slots=True)
class ScanReport:
    sites: Sites
    current: Coverage | None = None
    direct: Coverage | None = None
    attempts: int = 0
    failed: int = 0
    winner: Measurement | None = None
    gained: frozenset[str] = frozenset()
    message: str = ""


class ScanStopped(Exception):
    """Остановка по просьбе человека, в том числе во время подготовки."""


class ScanError(Exception):
    """Причина, которую можно показать в окне подбора."""


def compare_presets(
    *,
    sites: Sites,
    candidates: list[Candidate],
    current: Coverage | None,
    current_repeat: Coverage | None = None,
    measure: Callable[[Candidate | None], Coverage | None],
    progress: Callable[[str, int, int], None],
) -> ScanReport:
    """Выбор по подтверждённым ответам. Неполные прогоны не участвуют в сравнении."""
    # Разовый ответ не считаем ни надёжной работой, которую нельзя потерять,
    # ни отсутствием связи, которое можно записать в заслуги новому пресету.
    seen_current = current.hits if current is not None else frozenset()
    if current is not None and current_repeat is not None:
        seen_current |= current_repeat.hits
        current = sites.coverage(current.hits & current_repeat.hits)
    report = ScanReport(sites, current=current)
    total = len(candidates)

    if current and current.controls and sites.covered_by(current):
        report.message = "Все доступные для проверки сайты ответили с текущим пресетом."
        return report

    def direct_pass() -> Coverage:
        direct = measure(None)
        if direct is None or not direct.controls:
            raise ScanError("Нет ответа от контрольных сайтов. Проверьте подключение и повторите подбор.")
        return direct

    progress("Проверяем без обхода", 0, total)
    direct = report.direct = direct_pass()
    known = direct.hits
    if sites.covered_by(direct):
        report.message = "Все доступные для проверки сайты ответили без обхода."
        return report

    def improvements(result: Coverage) -> frozenset[str]:
        # Прямое соединение и текущий пресет могут открывать разные сайты.
        # Если кандидат объединяет оба набора, он лучше каждого по отдельности.
        extra = sites.improvements(result, known)
        if extra and current is not None:
            return sites.improvements(result, seen_current)
        return extra

    scored = []
    with_control = 0
    for index, candidate in enumerate(candidates, 1):
        progress(f"{index} из {total} · {candidate.label}", index - 1, total)
        result = measure(candidate)
        report.attempts += 1
        if result is None:
            report.failed += 1
        elif result.controls:
            with_control += 1
            if improvements(result):
                scored.append(Measurement(candidate, result))

    if report.failed == total:
        raise ScanError("Ни один пресет не запустился. Проверьте запуск обхода на главной странице.")
    if not with_control:
        raise ScanError("С пресетами контрольные сайты не ответили. Сравнить результаты не удалось.")
    if not scored:
        report.message = "Ни один из проверенных пресетов не добавил работающих адресов."
        return report

    # Сам сайт или связь могли восстановиться за время длинного подбора.
    # Не приписываем пресету то, что уже заработало само.
    progress("Повторяем проверку без обхода", total, total)
    repeat = direct_pass()
    known |= repeat.hits
    report.direct = sites.coverage(direct.hits & repeat.hits)
    keep = report.direct.hits | (current.hits if current is not None else frozenset())
    for item in sorted(scored, key=lambda row: row.coverage.score, reverse=True):
        # Повторный замер может только уменьшить число подтверждённых ответов.
        if report.winner and report.winner.coverage.score >= item.coverage.score:
            break
        if not keep <= item.coverage.hits or not improvements(item.coverage):
            continue
        progress(f"Перепроверяем · {item.candidate.label}", total, total)
        again = measure(item.candidate)
        if again is None:
            continue
        confirmed = sites.coverage(again.hits & item.coverage.hits)
        gained = improvements(confirmed)
        if not confirmed.controls or not keep <= confirmed.hits or not gained:
            continue
        if report.winner is None or confirmed.score > report.winner.coverage.score:
            report.winner = Measurement(item.candidate, confirmed)
            report.gained = gained
    if report.winner is None:
        report.message = "Стабильного улучшения без потери работающих адресов нет."
    return report
