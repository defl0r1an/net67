"""Объявления списков программ при добавлении профиля из шаблона."""

from __future__ import annotations

from dataclasses import replace
from typing import Iterable, Mapping

from .models import Preset, Profile
from .winws2_language.declarations import declared_in_lines, normalize_name


# Известные списки программ: имя списка → программы. Профиль-шаблон из all_profiles.txt ссылается на
# имя (``--filter-applist=tankix``), а объявление при добавлении профиля берётся отсюда.
KNOWN_PROGRAM_LISTS: Mapping[str, tuple[str, ...]] = {
    "tankix": ("tankix.exe",),
}

APPLIST_OPTION = "--applist="
FILTER_APPLIST_OPTION = "--filter-applist="


def _names(value: str) -> list[str]:
    return [item.strip() for item in str(value or "").split(",") if item.strip()]


def declared_program_lists(lines: Iterable[str]) -> dict[str, tuple[str, ...]]:
    """Списки, объявленные строками ``--applist=имя:программы`` (имя → программы; регистр имени важен, как в
    движке). Список из файла (``имя:@файл``) даёт кортеж с одной строкой ``@файл``. Разбор — общий модуль
    объявлений ``winws2_language.declarations``."""
    found: dict[str, list[str]] = {}
    for name, values in declared_in_lines("applist", lines).items():
        bucket = found.setdefault(name, [])
        for rest in values:
            bucket.extend([rest] if rest.startswith("@") else _names(rest))
    return {name: tuple(items) for name, items in found.items()}


def profile_program_lists(profile: Profile) -> tuple[str, ...]:
    """Имена списков, на которые ссылается профиль (``--filter-applist=``), по порядку, без повторов."""
    seen: list[str] = []
    for raw in profile.match.all_lines():
        line = str(raw or "").strip()
        if line.lower().startswith(FILTER_APPLIST_OPTION):
            for name in _names(line[len(FILTER_APPLIST_OPTION):]):
                if normalize_name("applist", name) not in seen:
                    seen.append(normalize_name("applist", name))
    return tuple(seen)


def _insert_index(preamble: list[str]) -> int:
    """Куда вставить объявление: после последнего ``--applist=``; иначе перед первым ``--blob=``/``--wf-``;
    иначе в конец преамбулы перед пустыми строками."""
    last = [index for index, line in enumerate(preamble) if line.strip().lower().startswith(APPLIST_OPTION)]
    if last:
        return last[-1] + 1
    for index, line in enumerate(preamble):
        if line.strip().startswith(("--blob=", "--wf-")):
            return index
    end = len(preamble)
    while end > 0 and not preamble[end - 1].strip():
        end -= 1
    return end


def with_declared_program_lists(
    preset: Preset,
    profile: Profile,
    known: Mapping[str, tuple[str, ...]] = KNOWN_PROGRAM_LISTS,
) -> tuple[Preset, tuple[str, ...]]:
    """Дописать в преамбулу объявления списков программ профиля, которых в пресете ещё нет.

    Неизвестные списки остаются без изменений. Редактор подскажет, какое объявление добавить.
    """
    declared = declared_program_lists(preset.preamble_lines)
    added: list[str] = []
    for name in profile_program_lists(profile):
        if name in declared or name not in known or not known[name]:
            continue
        added.append(f"{APPLIST_OPTION}{name}:{','.join(known[name])}")
    if not added:
        return preset, ()
    preamble = list(preset.preamble_lines)
    at = _insert_index(preamble)
    preamble[at:at] = added
    return replace(preset, preamble_lines=preamble), tuple(added)
