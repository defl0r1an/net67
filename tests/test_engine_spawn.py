"""Отказ Windows запустить движок пробуется ещё раз, а причина в журнале настоящая (winws_runtime.runners.engine_spawn)."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from winws_runtime.health import startup_error_diagnosis as diagnosis
from winws_runtime.runners import engine_spawn


def _refusal(code: int) -> OSError:
    error = PermissionError(13, "Отказано в доступе") if code == 5 else OSError(22, "другая ошибка")
    error.winerror = code
    return error


@pytest.fixture
def windows(monkeypatch):
    """answers: код отказа или None (запустилось); возвращает вызовы, паузы и журнал."""
    seen = SimpleNamespace(calls=0, pauses=[], lines=[], answers=[])

    def popen(cmd, **options):
        seen.calls += 1
        answer = seen.answers.pop(0)
        if answer is not None:
            raise _refusal(answer)
        return SimpleNamespace(pid=7, options=options)

    monkeypatch.setattr(subprocess, "Popen", popen)
    monkeypatch.setattr(subprocess, "run", popen)
    monkeypatch.setattr(engine_spawn.time, "sleep", seen.pauses.append)
    monkeypatch.setattr(engine_spawn, "log", lambda text, level="INFO": seen.lines.append((level, text)))
    return seen


@pytest.mark.parametrize("start", [engine_spawn.spawn_engine, engine_spawn.run_engine_check])
@pytest.mark.parametrize("code", [5, 32])
def test_a_short_refusal_is_no_failure(windows, code, start):
    windows.answers = [code, None]
    assert start(["C:/net67/exe/winws2.exe"], cwd=".").pid == 7
    assert windows.pauses == [0.3] and {level for level, _ in windows.lines} == {"INFO"}
    assert f"код {code}" in windows.lines[0][1] and "с попытки 2" in windows.lines[1][1]


def test_a_lasting_refusal_reaches_the_caller(windows):
    windows.answers = [5, 5, 5]
    with pytest.raises(PermissionError):
        engine_spawn.spawn_engine(["winws2.exe"])
    assert windows.calls == 3


def test_another_error_is_not_repeated(windows):
    windows.answers = [2]
    with pytest.raises(OSError):
        engine_spawn.spawn_engine(["winws2.exe"])
    assert windows.calls == 1 and not windows.lines


@pytest.mark.parametrize("names", [[], ["Проводник"]])
def test_file_lock_identifies_program_only_when_known(monkeypatch, names):
    monkeypatch.setattr("winws_runtime.health.file_locks.lock_holders", lambda path: names)
    said = diagnosis.diagnose_startup_error(_refusal(32), "C:/net67/exe/winws2.exe", only_checking=True)
    assert "ФАЙЛ ЗАНЯТ" in said
    assert ("Проводник" in said) == bool(names)
    assert "администратор" not in said.lower()


@pytest.mark.parametrize("code", [225, 226])
def test_explicit_security_refusal_is_not_retried(monkeypatch, windows, code):
    monkeypatch.setattr(diagnosis, "_detect_active_antivirus", lambda: "")
    windows.answers = [code]
    with pytest.raises(OSError) as exc:
        engine_spawn.spawn_engine(["winws2.exe"])
    assert windows.calls == 1
    assert diagnosis.refused_by_antivirus(diagnosis.diagnose_startup_error(exc.value))
