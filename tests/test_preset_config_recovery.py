"""Временные параметры запуска проверяем без запущенного движка и без драйвера."""

import os
from pathlib import Path
import tempfile
import threading

import pytest

from winws_runtime.runners.preset_runner_support import resolve_at_config_arg
from winws_runtime.runners.zapret2_runner import Winws2StrategyRunner


@pytest.fixture
def config(tmp_path):
    root = tmp_path / "Пресеты с пробелами"
    root.mkdir()
    runner = object.__new__(Winws2StrategyRunner)
    runner.work_dir = str(root)
    runner.lists_dir = str(root / "lists")
    runner.bin_dir = str(root / "bin")
    runner._state_lock = threading.RLock()
    runner._prepared_preset_cache = {}
    source = root / "selected.txt"
    source.write_text("--wf-tcp-out=443\n", encoding="utf-8")
    return runner, str(source)


def _path(runner, artifact):
    assert artifact.validation_ok, artifact.validation_report
    return Path(resolve_at_config_arg(artifact.launch_args[0], runner.work_dir))


def test_cached_parameters_must_match_the_actual_preset(config):
    runner, source = config
    original = runner._compile_preset_artifact(source)
    occupied = _path(runner, original)
    before = occupied.stat()
    occupied.write_bytes(b"--wf-udp-out=443\n")
    os.utime(occupied, ns=(before.st_atime_ns, before.st_mtime_ns))

    recovered = runner._compile_preset_artifact(source)
    assert _path(runner, recovered).read_bytes() == b"--wf-tcp-out=443\n"
    assert occupied.read_bytes() == b"--wf-udp-out=443\n"
    assert runner._compile_preset_artifact(source) is recovered


def test_busy_name_uses_another_file_in_the_same_directory(config):
    runner, source = config
    first = runner._compile_preset_artifact(source)
    occupied = _path(runner, first)
    occupied.unlink()
    occupied.mkdir()
    replacement = runner._refresh_artifact_if_source_changed_locked(first)
    path = _path(runner, replacement)
    assert path.parent == occupied.parent
    assert path.read_bytes() == b"--wf-tcp-out=443\n"
    assert occupied.is_dir()


def test_unavailable_directory_falls_back_to_user_temp(config, tmp_path, monkeypatch):
    runner, source = config
    occupied = Path(runner._winws2_at_config_dir())
    occupied.parent.mkdir()
    occupied.write_bytes(b"occupied")
    backup = tmp_path / "Каталог с пробелами"
    backup.mkdir()
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(backup))
    artifact = runner._compile_preset_artifact(source)
    path = _path(runner, artifact)
    assert path.resolve().is_relative_to(tmp_path.resolve())
    assert path.parent.samefile(backup / "net67_winws2_at_config")
    assert path.read_bytes() == b"--wf-tcp-out=443\n"
    assert occupied.read_bytes() == b"occupied"
    assert runner._compile_preset_artifact(source) is artifact
    _fill_cache(path.resolve())
    checked = _path(runner, runner._artifact_for_dry_run_locked(artifact))
    assert b"--dry-run" in checked.read_bytes()
    assert path.read_bytes() == b"--wf-tcp-out=443\n"


def test_failed_fallback_does_not_return_launch_arguments(config, tmp_path, monkeypatch):
    runner, source = config
    occupied = Path(runner._winws2_at_config_dir())
    occupied.parent.mkdir()
    occupied.write_bytes(b"occupied")
    (tmp_path / "net67_winws2_at_config").write_bytes(b"occupied")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    artifact = runner._compile_preset_artifact(source)
    assert not artifact.validation_ok
    assert not artifact.launch_args
    assert not runner._prepared_preset_cache


def _fill_cache(needed):
    os.utime(needed, (10000, 10000))
    for index in range(63):
        (needed.parent / f"winws2_at_other{index}.txt").write_bytes(b"other")


def test_dry_run_keeps_real_config_even_when_it_is_oldest_in_full_cache(config):
    runner, source = config
    first = runner._compile_preset_artifact(source)
    needed = _path(runner, first)
    _fill_cache(needed)
    cached = runner._compile_preset_artifact(source)
    dry = _path(runner, runner._artifact_for_dry_run_locked(cached))
    assert b"--dry-run" in dry.read_bytes()
    assert needed.read_bytes() == b"--wf-tcp-out=443\n"
    assert len(list(needed.parent.glob("winws2_at_*.txt"))) == 64
