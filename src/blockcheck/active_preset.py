"""Сопоставление HTTPS-пробы с правилами запущенного пресета."""

from __future__ import annotations

import os

from blockcheck.preset_match import https_profile_matches
from diagnostics.verdict import ReachState
from settings.mode import ENGINE_WINWS2, ZAPRET2_MODE


def current():
    from winws_runtime.public import get_running_preset

    return get_running_preset()


def _file(state) -> str:
    return os.path.basename(state.preset_path)


def _identity(state) -> dict:
    return {"file": _file(state), "pid": state.pid, "generation": state.generation}


def _strategy_name(profile, catalogs) -> str:
    from profile.derived_cache import basic_strategy_entries, resolve_strategy

    return resolve_strategy(profile, basic_strategy_entries(profile, catalogs))[1]


def _is_native(text: str) -> bool:
    if "--lua-desync=orchestra:" not in text:
        return False
    from orchestra.public import is_native_config

    return is_native_config(text)


def _native_status():
    from config.runtime_layout import APPLICATION_PATHS
    from orchestra.public import read_status

    return read_status(APPLICATION_PATHS.root)


def _annotate_native(snapshot, probes) -> None:
    """Решения меняются во время проверки, поэтому показываем состояние после неё.

    Обычный разборщик нашёл бы первую из множества стратегий одной области.
    У автоподбора это не выбор движка. Данные читаются один раз в потоке проверки.
    """
    state, _artifact = snapshot
    try:
        status = _native_status()
    except (OSError, RuntimeError, ValueError):
        status = None
    for probe in probes:
        host = probe.host
        ipv6 = ":" in str(probe.reach.ip)
        choice = status.choice_for(host, "tls", ipv6=ipv6) if status is not None else None
        family = "IPv6" if ipv6 else "IPv4"
        if status is None:
            what = "не удалось прочитать решения для сайта"
        elif choice is None or not choice.strategy:
            what = "решений для сайта пока нет"
        elif choice.locked:
            how = "вручную" if choice.manual else "автоматически"
            what = f"закреплена стратегия «{choice.strategy}» ({how})"
        else:
            what = f"идёт подбор, пока лучшая оценка у «{choice.strategy}»"
        # Движок может хранить одну запись для всех поддоменов или
        # отдельную запись с #6 для IPv6. Переходим именно к найденной.
        site = choice.host if choice is not None else host
        probe.preset_profile = {
            "text": f"{host} (TLS, {family}) по окончании проверки — {what}.",
            "action": {**_identity(state), "native_site": site},
            "label": host,
        }
    if current() != snapshot:
        for probe in probes:
            probe.preset_profile = None


def annotate(snapshot, probes) -> None:
    """Добавляет факты только если движок не переключился во время проб."""
    if snapshot is None or current() != snapshot:
        return
    eligible = [
        probe for probe in probes
        if probe.reach_state in {ReachState.DPI, ReachState.FREEZE, ReachState.IP_BLOCK}
        and probe.reach is not None and probe.reach.ip
    ]
    if not eligible:
        return
    state, artifact = snapshot
    if _is_native(artifact.normalized_text):
        _annotate_native(snapshot, eligible)
        return
    from config.runtime_layout import APPLICATION_PATHS
    from lists.core.paths import get_lists_dir
    from profile.parser import parse_preset_text
    from profile.strategy_catalog import load_strategy_catalogs

    file_name = _file(state)
    preset = parse_preset_text(artifact.normalized_text, engine=ENGINE_WINWS2, source_name=file_name)
    name = state.strategy_name.removeprefix("Пресет: ").strip() or file_name
    catalogs = None
    strategies: dict[str, str] = {}
    matches = https_profile_matches(
        preset, [(probe.host, probe.reach.ip) for probe in eligible], lists_dir=get_lists_dir(),
    )
    for probe, match in zip(eligible, matches):
        if match is None:
            continue
        profile, reason = match
        if profile is None:
            probe.preset_profile = {"text": f"В пресете «{name}» не найден профиль для этого HTTPS-запроса."}
            continue
        if profile.key not in strategies:
            if catalogs is None:
                catalogs = load_strategy_catalogs(APPLICATION_PATHS, ENGINE_WINWS2)
            strategies[profile.key] = _strategy_name(profile, catalogs)
        strategy = strategies[profile.key]
        probe.preset_profile = {
            "text": f"Пресет «{name}», профиль «{profile.display_name}»: {reason}. Стратегия: {strategy}.",
            "action": {**_identity(state), "profile_key": profile.key},
            "label": profile.display_name,
        }
    if current() != snapshot:
        for probe in eligible:
            probe.preset_profile = None


def open_profile(action: dict, *, selected_path, navigate, navigate_native=None) -> bool:
    """Не переходим к чужой строке, если поменялся процесс, пресет или его файл."""
    snapshot = current()
    if snapshot is None:
        return False
    state, artifact = snapshot
    if any(action.get(key) != value for key, value in _identity(state).items()):
        return False
    source_key = artifact.source_key or artifact.cache_key
    profile_key = str(action.get("profile_key") or "")
    native_site = str(action.get("native_site") or "").strip()
    if not source_key or bool(profile_key) == bool(native_site):
        return False
    if bool(native_site) != _is_native(artifact.normalized_text):
        return False
    try:
        path = selected_path(ZAPRET2_MODE)
        if not path or os.path.normcase(os.fspath(path)) != source_key[0]:
            return False
        stat = os.stat(path)
    except (OSError, RuntimeError, ValueError):
        # Имя могло остаться в настройках после удаления файла. В этом
        # случае PresetFileStore.get_source_path не возвращает путь.
        return False
    if (stat.st_mtime_ns, stat.st_size) != source_key[1:3] or current() != snapshot:
        return False
    if native_site:
        return bool(navigate_native and navigate_native(native_site))
    return bool(navigate(ZAPRET2_MODE, profile_key))
