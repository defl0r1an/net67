"""Жизненный цикл автоподбора без запуска перехвата трафика."""

import os
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from orchestra import public as selection
from winws_runtime.engine.startup import EngineStartOutcome, REASON_READY
from winws_runtime.runners import zapret2_runner as engine

_NATIVE = selection.MARKER + "\n--wf-tcp-out=443\n--lua-desync=orchestra:key=tls\n"


@pytest.fixture
def runner(tmp_path, monkeypatch):
    instance = object.__new__(engine.Winws2StrategyRunner)
    instance.winws_exe = "winws2.exe"
    instance.work_dir = str(tmp_path)
    instance._native_monitor = instance.running_process = None
    instance._preset_file_path = instance.current_launch_label = instance.current_strategy_args = None
    instance._last_spawn_exit_code = None
    instance._last_spawn_stderr = instance._last_startup_output_path = ""
    instance._prepare_state_for_spawn_locked = Mock()
    instance._set_runner_state_locked = Mock()
    instance._log_winws2_launch_command = Mock()
    instance._create_startup_info = Mock(return_value=None)
    instance._set_last_error = Mock()
    instance._run_preset_dry_run_locked = Mock(return_value=True)
    instance._start_process_exit_watcher = Mock()
    instance._stop_previous_process_after_handoff_locked = Mock()
    instance._artifact_for_handoff_locked = lambda artifact: artifact
    instance.is_running = lambda: instance.running_process is not None
    monkeypatch.setattr(selection, "NativeMonitor", Mock())
    monkeypatch.setattr(engine.subprocess, "Popen", Mock(return_value=SimpleNamespace(pid=1234)))
    monkeypatch.setattr(engine, "wait_engine_ready", Mock(return_value=EngineStartOutcome(True, REASON_READY, True, 0.03)))
    return instance


def _artifact(tmp_path, native=True, file_name="test"):
    path = tmp_path / (file_name + ".txt")
    text = _NATIVE if native else "--wf-tcp-out=443\n"
    path.write_text(text, encoding="utf-8")
    return SimpleNamespace(
        launch_args=("@" + path.name,), preset_path=str(path), normalized_text=text, validation_ok=True,
    )


@pytest.mark.parametrize("native", [False, True])
def test_window_recovery_is_local_to_the_automatic_engine(runner, tmp_path, monkeypatch, native):
    monkeypatch.delenv("WN_WINDOW", raising=False)
    monkeypatch.setenv("WN_REDIRECT", "foreign")
    monkeypatch.setenv("WN_DIRECT", "0")
    artifact = _artifact(tmp_path, native=native)
    assert runner._spawn_process_locked(artifact, "Проверка", preset_switch=False)
    environment = engine.subprocess.Popen.call_args.kwargs.get("env")
    if native:
        assert environment["WN_WINDOW"] == "1"
        assert "WN_REDIRECT" not in environment
        assert environment["WN_DIRECT"] == "0"
    else:
        assert environment is None
    assert "WN_WINDOW" not in os.environ and os.environ["WN_REDIRECT"] == "foreign"


def test_dry_run_failure_does_not_observe_events(runner, tmp_path):
    runner._run_preset_dry_run_locked.return_value = False
    assert not runner._spawn_process_locked(_artifact(tmp_path), "Подбор", preset_switch=False)
    selection.NativeMonitor.assert_not_called()
    engine.subprocess.Popen.assert_not_called()


def test_monitor_closed_on_spawn_failure(runner, tmp_path):
    engine.subprocess.Popen.side_effect = OSError("Ошибка запуска")
    assert not runner._spawn_process_locked(_artifact(tmp_path), "Подбор", preset_switch=False)
    selection.NativeMonitor.return_value.stop.assert_called_once_with()
    assert runner._native_monitor is runner.running_process is None


def test_native_switch_retains_one_monitor_and_ignores_late_exit(runner, tmp_path):
    assert runner._spawn_process_locked(_artifact(tmp_path), "Подбор", preset_switch=False)
    first = runner.running_process
    monitor = runner._native_monitor
    second = _artifact(tmp_path, file_name="second")
    runner._compile_preset_artifact = Mock(return_value=second)
    engine.subprocess.Popen.return_value = SimpleNamespace(pid=1235)
    assert runner.switch_preset_file_fast(second.preset_path)
    assert runner.running_process is not first
    selection.NativeMonitor.assert_called_once()
    monitor.start.assert_called_once()
    runner._on_watched_process_exit(first)
    monitor.stop.assert_not_called()
    assert runner._native_monitor is monitor
    with patch.object(engine.StrategyRunnerBase, "_on_watched_process_exit") as notify:
        runner._on_watched_process_exit(runner.running_process)
        notify.assert_called_once_with(runner.running_process)
    monitor.stop.assert_called_once()
    assert runner._native_monitor is None


def test_failure_preserves_working_preset_then_regular_switch_stops_monitor(runner, tmp_path):
    first = _artifact(tmp_path)
    runner._preset_file_path = first.preset_path
    assert runner._spawn_process_locked(first, "Подбор", preset_switch=False)
    process = runner.running_process
    monitor = runner._native_monitor
    regular = _artifact(tmp_path, native=False, file_name="other")
    runner._compile_preset_artifact = Mock(return_value=regular)
    engine.subprocess.Popen.side_effect = OSError("Процесс не запустился")
    assert not runner.switch_preset_file_fast(regular.preset_path)
    assert runner._preset_file_path == first.preset_path
    assert runner.running_process is process and runner._native_monitor is monitor
    monitor.stop.assert_not_called()
    runner._stop_previous_process_after_handoff_locked.assert_not_called()
    engine.subprocess.Popen.side_effect = None
    engine.subprocess.Popen.return_value = SimpleNamespace(pid=1236)
    assert runner.switch_preset_file_fast(regular.preset_path)
    monitor.stop.assert_called_once_with()
    assert runner._native_monitor is None
    runner._stop_previous_process_after_handoff_locked.assert_called_once()


def test_same_file_reused_but_user_edits_are_never_overwritten(tmp_path, monkeypatch):
    from core.paths import AppPaths
    from presets.file_store import PresetFileStore
    from presets.native_selection import prepare_native_preset
    from presets.preset_contract import normalize_preset_source_for_save
    from settings.mode import ENGINE_WINWS2

    paths = AppPaths(user_root=tmp_path / "user", local_root=tmp_path)
    paths.engine_paths(ENGINE_WINWS2).ensure_directories()
    store = PresetFileStore(paths)
    services = SimpleNamespace(preset_file_store=store, preset_store_winws2=Mock())
    config = Mock(return_value=SimpleNamespace(text=_NATIVE))
    monkeypatch.setattr(selection, "build_config", config)
    options = dict(mode="only", programs=("Chrome.exe", "CHROME.EXE", " Discord.exe "))
    made = prepare_native_preset(services, tmp_path, **options)
    config.assert_called_with(tmp_path, program_rule=("only", ("chrome.exe", "discord.exe")))
    source = store.get_source_path(ENGINE_WINWS2, made)
    raw = source.read_text("utf-8")
    normalized = normalize_preset_source_for_save(raw, ENGINE_WINWS2)
    assert raw == normalized and selection.is_native_config(normalized)
    source.write_text(normalized, encoding="utf-8", newline="\r\n")
    assert prepare_native_preset(services, tmp_path, **options) == made
    source.write_text("# Пользовательские правки\n", encoding="utf-8")
    other = prepare_native_preset(services, tmp_path, **options)
    assert made != other and source.read_text("utf-8") == "# Пользовательские правки\n"
    assert services.preset_store_winws2.notify_presets_changed.call_count == 2
