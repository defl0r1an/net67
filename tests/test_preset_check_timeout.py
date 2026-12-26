"""Проверка пресета (--dry-run) не успела или упала: запуск идёт дальше, а авария движка называет модуль."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

from settings.mode import ENGINE_WINWS2
from winws_runtime.health import engine_crash
from winws_runtime.runners import zapret2_runner
from winws_runtime.runners.preset_runner_support import DRY_RUN_TIMEOUT_S, dry_run_timeout_text


def _late(cmd, **kwargs):
    assert kwargs["timeout"] == DRY_RUN_TIMEOUT_S >= 15
    raise subprocess.TimeoutExpired(cmd, kwargs["timeout"])


def _runner(module, name):
    runner = object.__new__(getattr(module, name))
    runner.winws_exe, runner.work_dir = "winws.exe", "."
    runner._create_startup_info = lambda: None
    runner._get_missing_windows_system_dependencies = lambda: []
    runner.errors = []
    runner._set_last_error = lambda message, notify=True: runner.errors.append(message)
    runner._artifact_for_dry_run_locked = lambda artifact: SimpleNamespace(launch_args=("@x",))
    return runner


def test_a_late_check_does_not_cancel_the_start(monkeypatch):
    said = []
    monkeypatch.setattr(subprocess, "run", _late)
    for module in (zapret2_runner,):
        monkeypatch.setattr(module, "log", lambda text, level="INFO": said.append(text))
    two = _runner(zapret2_runner, "Winws2StrategyRunner")
    assert two._run_preset_dry_run_locked(SimpleNamespace(), "Пресет", preset_switch=False, notify_failure=True)


    assert two.errors == [] and ENGINE_WINWS2 in said[0]


def test_the_line_tells_a_busy_computer_from_a_hung_engine():
    text = dry_run_timeout_text(ENGINE_WINWS2)
    assert "запускаем без неё" in text and "процессор занят на" in text


def test_a_crash_of_the_check_names_the_module(monkeypatch):
    sent = []
    monkeypatch.setattr(engine_crash, "crash_record", lambda name: "Faulting module name: overlay64.dll")
    monkeypatch.setattr(engine_crash, "log", lambda text, level="INFO": sent.append(text))
    started = []
    real = engine_crash.report_engine_crash
    monkeypatch.setattr(engine_crash, "report_engine_crash", lambda *a: started.append(real(*a)))
    assert not engine_crash.report_check_crash("winws2.exe", 1) and not started
    assert engine_crash.report_check_crash("winws2.exe", 3221225477)
    started[0].join(5)
    assert "overlay64.dll" in sent[0]
    assert len(sent) == 1
