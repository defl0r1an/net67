from __future__ import annotations

from winws_runtime.runtime.commands import (
    cancel_start_after_conflict_prompt,
    cleanup_launch_threads,
    create_preset_runtime_coordinator,
    execute_windivert_autofix,
    handle_launch_method_changed,
    init_core_startup,
    init_launch_runtime,
    init_launch_runtime_api,
    init_process_monitor,
    is_dpi_running,
    request_preset_runtime_content_apply,
    request_selected_source_preset_apply,
    restart_dpi_async,
    resume_start_after_conflict_resolution,
    start_dpi_async,
    start_dpi_autostart,
    stop_and_exit_async,
    stop_dpi_async,
    shutdown_runtime_sync,
    switch_presets_async,
)
from winws_runtime.runners.engine_spawn import spawn_engine
from winws_runtime.runners.constants import CREATE_NO_WINDOW, ENGINE_CREATION_FLAGS, STARTF_USESHOWWINDOW, SW_HIDE


def at_config_launch_arg(config_path: str, work_dir: str) -> str:
    """Аргумент @config для winws2 без пробелов в пути; см. preset_runner_support."""
    from winws_runtime.runners.preset_runner_support import at_config_launch_arg as _at_config_launch_arg

    return _at_config_launch_arg(config_path, work_dir)


def preset_probe_config(source: str) -> str:
    """Тот же разбор, что при запуске выбранного пресета, без смены выбора и записи на диск."""
    from winws_runtime.preset_launch_text import (
        is_winws2_circular_preset_text,
        prepare_winws2_preset_text_for_launch,
    )
    from winws_runtime.runners.preset_runner_support import winws2_config_text

    prepared = prepare_winws2_preset_text_for_launch(source, source_is_circular=is_winws2_circular_preset_text(source))
    return winws2_config_text(prepared.text)


def prepare_probe_directories(config_text: str, work_dir: str) -> None:
    """Подбор может быть первым запуском пресета на чистой установке."""
    if "--writable=" in config_text.lower():
        from winws_runtime.runners.zapret2_runner import ensure_writable_dirs

        ensure_writable_dirs(config_text, work_dir, probe=True)


def selection_engine_busy() -> bool:
    """Редактировать обучение можно только между запусками своей копии."""
    from winws_runtime.runtime.process_probe import get_canonical_winws_process_pids
    from winws_runtime.runners.runner_factory import get_current_runner

    runner = get_current_runner()
    if runner is not None:
        snapshot = runner.get_runner_state_snapshot()
        if str(getattr(getattr(snapshot, "state", None), "value", "")) in {"starting", "running", "stopping"}:
            return True
    return bool(get_canonical_winws_process_pids())


def other_winws_running(owned_pid: int | None) -> bool:
    """Перед замером нужен один владелец фильтра, даже если вторая программа установлена в другой папке."""
    from winws_runtime.runtime.process_probe import scan_winws_processes

    processes = scan_winws_processes()
    return bool(processes.foreign_paths) or any(
        pid != owned_pid for pids in processes.canonical_pids.values() for pid in pids
    )


def get_running_preset():
    """Снимок пресета своего запущенного процесса для диагностики."""
    from winws_runtime.runners.runner_factory import get_current_runner

    runner = get_current_runner()
    return runner.get_running_preset() if runner is not None else None


from winws_runtime.state import (
    LaunchRuntimeOwnershipMap,
    LaunchRuntimeService,
    LaunchRuntimeSnapshot,
)

__all__ = [
    "LaunchRuntimeOwnershipMap",
    "LaunchRuntimeService",
    "LaunchRuntimeSnapshot",
    "CREATE_NO_WINDOW",
    "ENGINE_CREATION_FLAGS",
    "spawn_engine",
    "STARTF_USESHOWWINDOW",
    "SW_HIDE",
    "at_config_launch_arg",
    "preset_probe_config",
    "prepare_probe_directories",
    "cancel_start_after_conflict_prompt",
    "cleanup_launch_threads",
    "create_preset_runtime_coordinator",
    "execute_windivert_autofix",
    "get_running_preset",
    "other_winws_running",
    "handle_launch_method_changed",
    "init_core_startup",
    "init_launch_runtime",
    "init_launch_runtime_api",
    "init_process_monitor",
    "is_dpi_running",
    "request_preset_runtime_content_apply",
    "request_selected_source_preset_apply",
    "restart_dpi_async",
    "resume_start_after_conflict_resolution",
    "start_dpi_async",
    "start_dpi_autostart",
    "stop_and_exit_async",
    "stop_dpi_async",
    "shutdown_runtime_sync",
    "switch_presets_async",
]
