from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest


def test_reused_launch_file_is_not_evicted_during_a_concurrent_dry_run(tmp_path, monkeypatch):
    from winws_runtime.runners import preset_runner_support as cache

    monkeypatch.setattr(cache, "_recent_configs", {})
    paths = [tmp_path / f"cfg_{i:02}.txt" for i in range(18)]
    unrelated = tmp_path / "other.txt"
    unrelated.touch()
    for path in paths[:2]:
        path.touch()
        cache.prune_at_config_cache(str(tmp_path), str(path), filename_prefix="cfg_", max_files=2)
    for path in paths[2:]:
        path.touch()
    cache.prune_at_config_cache(str(tmp_path), str(paths[0]), filename_prefix="cfg_", max_files=3)
    cache.prune_at_config_cache(str(tmp_path), str(paths[-1]), filename_prefix="cfg_", max_files=3)
    assert set(tmp_path.iterdir()) == {paths[0], paths[1], paths[-1], unrelated}


def test_recent_launch_files_are_eventually_pruned(tmp_path, monkeypatch):
    from winws_runtime.runners import preset_runner_support as cache

    monkeypatch.setattr(cache, "_recent_configs", {})
    for i in range(40):
        path = tmp_path / f"cfg_{i:02}.txt"
        path.touch()
        cache.prune_at_config_cache(str(tmp_path), str(path), filename_prefix="cfg_", max_files=20)
    assert path.is_file()
    assert len(list(tmp_path.glob("cfg_*.txt"))) == 20
    assert not (tmp_path / "cfg_00.txt").exists()


@pytest.mark.parametrize("eventual_exit", [True, False])
def test_wait_for_a_driver_is_bounded_and_read_only(monkeypatch, eventual_exit):
    from winws_runtime.engine import driver

    elapsed = [0.0]
    def query(name):
        assert name == "TestDriver"
        if eventual_exit and elapsed[0] >= 0.1:
            return None
        return SimpleNamespace(state=driver.winapi.SERVICE_STOP_PENDING)

    monkeypatch.setattr(driver, "DRIVER_SERVICE_NAMES", ("TestDriver",))
    monkeypatch.setattr(driver.winapi, "query_service", query)
    result = driver.wait_leaving_drivers(
        wait_seconds=0.25, clock=lambda: elapsed[0], sleep=lambda t: elapsed.append(elapsed.pop() + t)
    )
    assert result is eventual_exit
    assert 0.1 <= elapsed[0] <= 0.25 + driver._POLL_INTERVAL_SECONDS


@pytest.mark.parametrize("code,signalled,expected", [(259, False, False), (1, True, False), (0, False, True)])
def test_process_waiting_for_windows_has_an_exit_code_and_an_open_handle(monkeypatch, code, signalled, expected):
    from winws_runtime.engine import process_control as proc

    api = Mock()
    api.open_process.return_value = 456
    api.SYNCHRONIZE = 1
    api.PROCESS_QUERY_LIMITED_INFORMATION = 2
    api.get_exit_code.return_value = code
    api.wait_for_handle.return_value = signalled
    monkeypatch.setattr(proc, "winapi", api)
    assert proc.process_is_leaving(123) is expected
    api.close_handle.assert_called_once_with(456)
    api.terminate_process.assert_not_called()


def test_shutdown_waits_only_for_exiting_engines_before_driver_cleanup():
    from winws_runtime.runtime.sync_shutdown import shutdown_runtime_sync

    calls = []
    api = SimpleNamespace(
        has_residual_processes=lambda **kw: False,
        wait_leaving_engines=lambda seconds: calls.append(seconds) or (123,),
        cleanup_windivert_service=lambda: calls.append("driver") or True,
    )
    runtime = SimpleNamespace(
        objects=SimpleNamespace(launch_runtime_api=api, runtime_service=None),
        dependencies=SimpleNamespace(orchestra_feature=SimpleNamespace(stop_runner=lambda: calls.append("owner") or True)),
    )
    runner = SimpleNamespace(stop=lambda **kw: calls.append("runner") or True)
    with (
        patch("winws_runtime.runners.runner_factory.get_current_runner", return_value=runner),
        patch("winws_runtime.runners.runner_factory.invalidate_strategy_runner"),
    ):
        result = shutdown_runtime_sync(runtime_feature=runtime, late_exit_wait=1.5)
    assert calls == ["owner", "runner", 1.5, "driver"]
    assert result.leaving == (123,)
    assert not result.still_running


def test_shutdown_event_cannot_be_confused_with_a_crash_or_an_unrelated_warning():
    from winws_runtime.health import post_mortem as pm

    diagnose = pm.diagnose_unexpected_winws_exit
    output = "loaded in 15 ms, 0 packets passed untouched meanwhile\n(nonfatal) cannot apply dupsid\n"
    stopped = diagnose(0, output + "stop asked by Windows: console event 2 (close)\nTERM received", exe_name="winws2")
    assert stopped.kind == pm.KIND_CLOSED_FROM_OUTSIDE
    assert "close" in stopped.message
    assert diagnose(0x40010004, output, exe_name="winws2").kind == pm.KIND_SESSION_END
    assert diagnose(15, "Loading hostlist abc.txt", exe_name="winws2").kind == pm.KIND_CLOSED_FROM_OUTSIDE
    assert diagnose(15, "could not open lua file 'a.lua'", exe_name="winws2").kind != pm.KIND_CLOSED_FROM_OUTSIDE
