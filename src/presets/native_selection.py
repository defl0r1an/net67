"""Подготовка обычного файла winws2 из каталога, без смены пресета до явного выбора."""

from __future__ import annotations

import threading
from pathlib import Path

from settings.mode import ENGINE_WINWS2

_LOCK = threading.Lock()
TITLE = "Автоподбор для сайтов"


def _programs(mode: str, names) -> tuple[str, tuple[str, ...]]:
    if mode == "off":
        return mode, ()
    if mode not in ("only", "skip") or isinstance(names, str):
        raise ValueError("Выберите способ обработки программ")
    unique = {str(item).strip().lower() for item in names if str(item).strip()}
    if not unique:
        raise ValueError("Укажите хотя бы один файл .exe")
    if len(unique) > 128:
        raise ValueError("В список можно добавить до 128 программ")
    return mode, tuple(sorted(unique))


def prepare_native_preset(services, root: Path, *, mode: str = "off", programs=()) -> str:
    """Вызывается в очереди пресетов. Возвращает имя файла для штатного переключения."""
    from orchestra.public import build_config
    from winws_runtime.preset_launch_text import prepare_winws2_preset_text_for_launch

    rule = _programs(mode, programs)
    with _LOCK:
        config = build_config(root, program_rule=rule)
        title = TITLE
        if rule[1]:
            label = "без" if mode == "skip" else "только"
            summary = rule[1][0] if len(rule[1]) == 1 else f"{rule[1][0][:36]} и ещё {len(rule[1]) - 1}"
            title = f"{TITLE} · {label} {summary[:52]}"
        marker, _, body = config.text.partition("\n")
        text = f"{marker}\n# Preset: {title}\n{body}"
        prepare_winws2_preset_text_for_launch(text, source_is_circular=True)
        store = services.preset_file_store
        # Созданный файл можно отредактировать. Совпадения названия недостаточно,
        # чтобы подменить пользовательский вариант или выбрать его вместо нового.
        for item in store.list_manifests(ENGINE_WINWS2):
            if item.storage_scope != "user" or not item.file_name.startswith(TITLE):
                continue
            if store.read_source_text(ENGINE_WINWS2, item.file_name).replace("\r\n", "\n") == text:
                return item.file_name
        created = store.create_preset(ENGINE_WINWS2, title, text)
        services.preset_store_winws2.notify_presets_changed()
        return created.file_name
