"""Жизненный цикл подбора. Настоящие процессы, сеть и рабочие настройки не затрагиваются."""

from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from blockcheck import preset_scan_worker as worker
from blockcheck.preset_scan import Sites
from blockcheck.preset_scan_sites import PreparedSites
from blockcheck.strategy_search.environment import RealEnvironment
from diagnostics.services import Service, Target
from presets.models import PresetManifest
from utils.probe_gate import user_run, user_run_active
from winws_runtime.runtime.scan_guard import is_external_winws_scan_active


class _Presets:
    def __init__(self, root):
        self.root = root
        self.entries = []
        self.selected = "Мой.txt"
        for index in range(8):
            name = self.selected if index == 0 else f"Встроенный {index}.txt"
            self.entries.append(PresetManifest(name, name[:-4], "", storage_scope="builtin" if index else "user"))
            (root / name).write_bytes(f"--wf-tcp-out=443\r\n--name=site{index}\r\n".encode("utf-8"))

    def get_stored_source_preset_file_name(self, method):
        return self.selected

    def get_preset_source_path_by_file_name(self, method, name):
        return self.root / name

    def list_preset_manifests(self, method):
        return self.entries

    def get_preset_manifest_by_file_name(self, method, name):
        return next((entry for entry in self.entries if entry.file_name == name), None)


class _Runtime:
    def __init__(self):
        self.running = True
        self.started = 0
        self.shutdowns = []
        self.transition = self.foreign = self.refuse = self.late_stop = False

    def is_running(self):
        return self.running

    def is_strategy_scan_active(self):
        return is_external_winws_scan_active()

    def transition_pipeline_in_progress(self):
        return self.transition

    def start(self):
        assert not self.is_strategy_scan_active()
        self.started += 1
        self.running = not self.refuse
        return self.running

    def shutdown_sync_from_worker(self, *, reason, **kwargs):
        assert self.is_strategy_scan_active()
        self.shutdowns.append(reason)
        self.running = self.late_stop and len(self.shutdowns) == 1
        return NS(still_running=self.running)


class _Session:
    def __init__(self, state, config):
        self.data = state
        self.config = config

    def start(self):
        assert self.data.session is None
        self.data.session = self
        self.data.launched.append(self.config)
        if self.data.action == "error":
            raise RuntimeError("Ошибка в запуске")
        if self.data.action == "stop":
            self.data.scan.stop()
        return NS(ok=self.data.action != "fail", output_tail="сбой запуска")

    def alive(self):
        return self.data.action != "crash"

    def stop(self):
        assert self.data.session is self
        self.data.session = None
        self.data.closed += 1
        return self.data.action != "stuck"


@pytest.fixture
def state(tmp_path, monkeypatch):
    presets = _Presets(tmp_path)
    runtime = _Runtime()
    sites = Sites(tuple(
        Service(host, host, (Target(host, "сайт", main=True),), control=host == "ok")
        for host in ("ok", "a", "b")
    ))
    prepared = PreparedSites(sites, ())
    snapshot = (NS(preset_path=presets.selected, pid=111), NS(normalized_text=(tmp_path / presets.selected).read_text()))
    data = NS(
        runtime=runtime, presets=presets, session=None, closed=0, launched=[], action="", messages=[],
        scan=worker.PresetScan(presets=presets, runtime=runtime, all_presets=False), snapshot=snapshot,
    )

    def env(**kwargs):
        result = RealEnvironment(**kwargs)
        result._root = str(tmp_path)
        result.start_session = lambda config: _Session(data, config)
        result.strategy_pause_seconds = lambda: 0.0
        return result

    def measure(prepared_sites, stopped):
        assert prepared_sites is prepared
        if data.session and data.action == "network_error":
            raise OSError("Проверка прервана")
        if data.action == "timeout":
            return sites.coverage([])
        hosts = ["ok", "a"]
        if data.session and "site3" in data.session.config:
            hosts.append("b")
        return sites.coverage(hosts)

    monkeypatch.setattr(worker.active_preset, "current", lambda: data.snapshot if runtime.running else None)
    monkeypatch.setattr("winws_runtime.runtime.process_probe.scan_winws_processes", lambda: NS(
        canonical_pids={"winws2.exe": [111]} if runtime.running else {},
        foreign_paths={222: "другая копия"} if runtime.foreign else {},
    ))
    monkeypatch.setattr(worker, "prepare_sites", lambda stopped: prepared)
    monkeypatch.setattr(worker, "measure_sites", measure)
    monkeypatch.setattr(worker, "RealEnvironment", env)
    data.run = lambda: data.scan.run(lambda *args: data.messages.append(args))
    yield data
    assert data.session is None and not is_external_winws_scan_active()
    assert not user_run_active()


@pytest.mark.parametrize("running", [True, False])
@pytest.mark.parametrize("full,count", [(True, 7), (False, 5)])
def test_candidates_are_temporary_and_return_to_original_state(state, running, full, count):
    state.runtime.running = running
    state.scan = worker.PresetScan(presets=state.presets, runtime=state.runtime, all_presets=full)
    source = state.presets.root / state.presets.selected
    before = source.read_bytes()
    state.run()
    assert state.scan.error == ""
    report = state.scan.report
    assert report.attempts == count
    assert report.winner.candidate.file_name == "Встроенный 3.txt"
    assert report.gained == {"b"} and bool(report.current) is running
    assert state.closed == len(state.launched) == count + 1
    assert all("site0" not in text for text in state.launched)
    assert state.presets.selected == "Мой.txt" and source.read_bytes() == before
    assert state.runtime.shutdowns == ["blockcheck_pre_scan", "blockcheck_post_scan"]
    assert state.scan.restore() is running
    assert state.scan.restore() is False and state.runtime.started == int(running)
    assert state.runtime.running is running
    assert state.scan.choice_is_current()
    (state.presets.root / "Встроенный 3.txt").write_text("--wf-tcp-out=80\n")
    assert not state.scan.choice_is_current()


@pytest.mark.parametrize("action", ["stop", "error", "network_error", "crash", "stuck", "fail", "timeout"])
def test_failed_or_cancelled_run_also_restores(state, action):
    state.action = action
    state.run()
    assert state.closed == len(state.launched)
    assert state.scan.stopped if action == "stop" else state.scan.error
    assert not state.scan.choice_is_current()
    assert state.scan.restore()
    assert state.runtime.started == 1


def test_cancellation_before_background_worker_starts_does_nothing(state):
    state.scan.stop()
    state.run()
    assert not state.runtime.shutdowns and not state.launched
    assert not state.scan.restore()


@pytest.mark.parametrize("running", [True, False])
def test_perfect_network_does_not_touch_driver_or_running_preset(state, monkeypatch, running):
    state.runtime.running = running
    monkeypatch.setattr(worker, "measure_sites", lambda p, _stop: p.sites.coverage(p.sites.hosts))
    state.run()
    assert not state.scan.error and not state.scan.report.attempts
    assert not state.runtime.shutdowns and not state.launched
    assert not state.scan.restore() and state.runtime.running is running


def test_activation_during_initial_pass_cannot_be_interrupted(state, monkeypatch):
    state.runtime.running = False

    def measure(prepared, stopped):
        state.runtime.running = True
        return prepared.sites.coverage(("ok", "a"))

    monkeypatch.setattr(worker, "measure_sites", measure)
    state.run()
    assert "изменился" in state.scan.error
    assert not state.runtime.shutdowns and not state.launched
    assert state.runtime.running and not state.scan.restore()


def test_control_outage_during_repeat_does_not_stop_working_engine(state, monkeypatch):
    passes = iter([("ok", "a"), ()])
    monkeypatch.setattr(worker, "measure_sites", lambda p, _stop: p.sites.coverage(next(passes)))
    state.run()
    assert "перестали отвечать" in state.scan.error
    assert not state.runtime.shutdowns and not state.launched
    assert not state.scan.restore() and state.runtime.running


def test_new_override_even_with_identical_text_blocks_apply(state):
    state.run()
    assert state.scan.choice_is_current()
    state.presets.entries[3] = PresetManifest("Встроенный 3.txt", "Моя копия", "", storage_scope="user")
    assert not state.scan.choice_is_current()
    assert state.scan.restore()


def test_refused_restart_never_claims_success(state):
    state.runtime.refuse = True
    state.run()
    assert not state.scan.restore() and "запустить" in state.scan.error
    assert not state.scan.choice_is_current()


def test_engine_finishing_late_is_restored_once(state):
    state.runtime.late_stop = True
    state.run()
    assert not state.launched and state.scan.error
    assert state.scan.restore()
    assert not state.scan.restore()


@pytest.mark.parametrize("condition", ["foreign", "switch", "changed", "different", "missing"])
def test_refuse_to_interrupt_an_unknown_or_changing_process(state, condition):
    if condition == "foreign":
        state.runtime.running = False
        state.runtime.foreign = True
    elif condition == "switch":
        state.runtime.transition = True
    elif condition == "different":
        state.snapshot[0].preset_path = "Другой.txt"
    elif condition == "missing":
        state.snapshot = None
    else:
        state.snapshot[1].normalized_text = "устарел"
    state.run()
    assert state.scan.error and not state.runtime.shutdowns
    assert not state.scan.restore()


def test_parallel_blockcheck_is_left_alone(state):
    with user_run("strategy_scan"):
        state.run()
        assert "Уже идёт" in state.scan.error
        assert not state.runtime.shutdowns and not state.scan.restore()
        assert user_run_active()


@pytest.mark.parametrize("foreign", [True, False])
def test_second_process_next_to_running_preset_blocks_scan(state, monkeypatch, foreign):
    state.runtime.foreign = foreign
    if not foreign:
        monkeypatch.setattr("winws_runtime.runtime.process_probe.scan_winws_processes", lambda: NS(
            canonical_pids={"winws2.exe": [111, 222]}, foreign_paths={},
        ))
    state.run()
    assert "другой запущенный" in state.scan.error
    assert state.runtime.running and not state.runtime.shutdowns and not state.launched


def test_queued_checks_cannot_start_during_preset_scan():
    from blockcheck.strategy_scan_worker import StrategyScanWorker
    from blockcheck.worker import BlockcheckWorker
    from utils.probe_gate import end_user_run, try_begin_exclusive_run

    def forbidden(*args, **kwargs):
        pytest.fail("Параллельная проверка не должна менять состояние обхода")

    logging = dict(start_run_log=forbidden, append_run_log=forbidden, close_run_log=forbidden)
    diagnostic = BlockcheckWorker(**logging)
    strategy = StrategyScanWorker("example.org", shutdown_sync=forbidden, **logging)
    strategy.set_runtime_restore(was_running=True, restore=forbidden)
    done = []
    diagnostic.finished.connect(done.append)
    strategy.finished.connect(done.append)
    token = try_begin_exclusive_run("preset_scan")
    assert token is not None
    try:
        diagnostic.run()
        strategy.run()
        assert done[0]["failed"] and "проверка" in done[0]["error"]
        assert done[1] is None
        assert not strategy.restore_runtime_if_needed()
        assert not diagnostic.is_running and not strategy.is_running
        assert user_run_active()
    finally:
        end_user_run(token)


def test_all_shipped_presets_use_the_same_arguments_as_normal_launch():
    from winws_runtime.public import preset_probe_config
    from winws_runtime.runners.zapret2_runner import Winws2StrategyRunner

    runner = Winws2StrategyRunner.__new__(Winws2StrategyRunner)
    paths = list((Path(__file__).resolve().parents[1] / "src/presets/builtin/winws2").glob("*.txt"))
    assert len(paths) >= 100
    for path in paths:
        raw = path.read_text(encoding="utf-8-sig")
        expected = runner._build_winws2_at_config_text(runner._prepare_preset_text_for_launch(raw))
        assert expected and preset_probe_config(raw) == expected, path.name
