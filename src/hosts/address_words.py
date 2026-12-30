"""Короткое описание результата проверки адресов, без сети и записи файлов."""

def describe_address_check(report) -> str:
    """Что нашла проверка адресов — одной-двумя фразами для человека. Пусто — сказать нечего."""
    if report is None or not report.network:
        return ""
    parts: list[str] = []
    if getattr(report, "deferred", 0):
        parts.append(f"Не успели проверить часть сервисов ({report.deferred}). У них оставлены прежние адреса.")
    if report.added:
        parts.append("Взяты свежие адреса: " + ", ".join(_short(name) for name in report.added) + ".")
    if getattr(report, "released", ()):
        parts.append("Для части имён DNS больше не использует посредника. Возвращены обычные адреса у сервисов "
                     + ", ".join(_short(name) for name in report.released) + ".")
    if report.dropped:
        parts.append("Неработающие адреса убраны: " + ", ".join(_short(name) for name in report.dropped) + ".")
    if report.silent:
        parts.append(
            "Ни один адрес не ответил: " + ", ".join(_short(name) for name in report.silent) + " — оставлены прежние адреса."
        )
    return " ".join(parts)

def _short(service_name: str) -> str:
    """Название сервиса без пояснения в скобках."""
    return str(service_name).split(" (", 1)[0]
