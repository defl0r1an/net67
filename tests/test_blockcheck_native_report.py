from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace

import pytest

from blockcheck import active_preset
from blockcheck.ui.result_cards import card_plain_text
from blockcheck.ui.result_cards_model import site_card
from diagnostics import report_text
from diagnostics.run_context import Probe
from diagnostics.services import Target
from diagnostics.tls_probe import KIND_TIMEOUT, ProbeResult
from diagnostics.verdict import ReachState
from winws_runtime.runners.preset_runner_support import PreparedPresetArtifact, preset_cache_key


@pytest.fixture
def native(tmp_path, monkeypatch):
    source = tmp_path / "Автоподбор для сайтов.txt"
    text = "# net67:native-selection:v1\n--lua-desync=orchestra:key=tls\n"
    source.write_text(text, encoding="utf-8")
    state = SimpleNamespace(preset_path=str(source), strategy_name="Автоподбор", pid=943, generation=2)
    artifact = PreparedPresetArtifact(str(source), preset_cache_key(str(source)), text, (), True, "")
    snapshot = (state, artifact)
    monkeypatch.setattr(active_preset, "current", lambda: snapshot)
    return SimpleNamespace(path=source, snapshot=snapshot)


def _probe(host="chat.example.test", ip="192.0.2.7"):
    probe = Probe(Target(host, "сайт", main=True), "test", host)
    probe.reach = ProbeResult(ip, KIND_TIMEOUT)
    probe.reach_state = ReachState.DPI
    return probe


def test_report_preserves_site_and_family_without_treating_the_pool_as_a_preset(native, monkeypatch):
    lookups, reads = [], []

    def choice_for(host, pool, *, ipv6):
        lookups.append((host, pool, ipv6))
        return SimpleNamespace(strategy="a6" if ipv6 else "a4", locked=ipv6, manual=ipv6, host=host)

    monkeypatch.setattr(active_preset, "_native_status", lambda: reads.append(True) or SimpleNamespace(choice_for=choice_for))
    v4, v6 = _probe(), _probe("app.example.test", "2001:db8::8")
    active_preset.annotate(native.snapshot, [v4, v6])
    assert reads == [True]
    assert lookups == [(v4.host, "tls", False), (v6.host, "tls", True)]
    card = site_card({"key": "test", "label": "Тест", "targets": [report_text.target_report(v4)]})
    assert "Автоподбор" in card_plain_text(card)
    assert "лучшая оценка у «a4»" in card_plain_text(card)
    assert card.preset_action["action"]["native_site"] == v4.host
    assert "profile_key" not in card.preset_action["action"]
    assert "IPv6" in v6.preset_profile["text"] and "«a6» (вручную)" in v6.preset_profile["text"]


def test_native_action_follows_the_learning_key_of_the_right_protocol_and_family(native, monkeypatch):
    from orchestra.public import NativeStatus, SiteChoice

    choices = (
        SiteChoice("example.test", "quic", "q4", locked=True),
        SiteChoice("example.test", "tls", "a4", locked=True),
        SiteChoice("example.test#6", "tls", "a6", locked=True),
    )
    monkeypatch.setattr(active_preset, "_native_status", lambda: NativeStatus(choices=choices))
    v4, v6 = _probe(), _probe(ip="2001:db8::8")
    active_preset.annotate(native.snapshot, [v4, v6])
    assert v4.preset_profile["action"]["native_site"] == "example.test"
    assert v6.preset_profile["action"]["native_site"] == "example.test#6"
    assert v4.preset_profile["label"] == v6.preset_profile["label"] == "chat.example.test"
    assert "«a4» (автоматически)" in v4.preset_profile["text"]
    assert "«a6» (автоматически)" in v6.preset_profile["text"]


def test_missing_or_busy_database_does_not_replace_a_failure_with_a_guessed_strategy(native, monkeypatch):
    probe = _probe()
    monkeypatch.setattr(active_preset, "_native_status", lambda: SimpleNamespace(choice_for=lambda *args, **kw: None))
    active_preset.annotate(native.snapshot, [probe])
    assert "решений для сайта пока нет" in probe.preset_profile["text"]

    def busy():
        raise RuntimeError("занято")

    monkeypatch.setattr(active_preset, "_native_status", busy)
    active_preset.annotate(native.snapshot, [probe])
    assert "не удалось прочитать" in probe.preset_profile["text"]


def test_change_during_status_read_drops_the_native_action(native, monkeypatch):
    probe = _probe()

    def changed():
        monkeypatch.setattr(active_preset, "current", lambda: None)
        return SimpleNamespace(choice_for=lambda *args, **kw: None)

    monkeypatch.setattr(active_preset, "_native_status", changed)
    active_preset.annotate(native.snapshot, [probe])
    assert probe.preset_profile is None


def test_navigation_from_blockcheck_only_opens_the_same_running_native_preset(native, monkeypatch):
    from ui.page_deps.system import build_blockcheck_page_kwargs

    state, artifact = native.snapshot
    # При быстрой смене в артефакте остаётся ключ исходного файла.
    handoff = replace(artifact, source_key=artifact.cache_key, cache_key=None)
    monkeypatch.setattr(active_preset, "current", lambda: (state, handoff))
    opened = []
    feature = SimpleNamespace(
        get_stored_source_preset_file_name=lambda _: native.path.name,
        get_preset_source_path_by_file_name=lambda _, name: native.path.parent / name,
    )
    kwargs = build_blockcheck_page_kwargs(
        page_name=None,
        blockcheck_feature=None, dns_feature=None,
        runtime_feature=SimpleNamespace(is_running=lambda: True, start=lambda: True, stop=lambda: True),
        presets_feature=feature, open_profile_setup=lambda *_: pytest.fail("Открыл настройки обычного профиля"),
        open_native_site=lambda host: opened.append(host) or True,
    )
    go = kwargs["open_report_profile"]
    action = {"file": native.path.name, "pid": 943, "generation": 2, "native_site": "example.test"}
    assert go(action)
    assert not go(dict(action, pid=944))
    assert not go(dict(action, generation=3))
    assert not go(dict(action, profile_key="profile:1"))
    assert not go(dict(action, native_site="", profile_key="profile:1"))

    def missing_file(*args):
        raise ValueError("Preset not found")

    with monkeypatch.context() as patch:
        patch.setattr(feature, "get_preset_source_path_by_file_name", missing_file)
        assert not go(action)
    native.path.write_text("заменили исходник", encoding="utf-8")
    assert not go(action)
    assert opened == ["example.test"]


def test_native_button_does_not_offer_to_edit_a_regular_profile():
    from PyQt6.QtWidgets import QApplication, QWidget

    from blockcheck.ui.report_dialog import BlockcheckReportDialog

    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    parent.resize(1000, 720)
    action = {"native_site": "example.test"}
    opened = []
    dialog = BlockcheckReportDialog(
        "Отчёт", parent, preset_action={"label": action["native_site"], "action": action},
        open_profile=lambda payload: opened.append(payload) or True,
    )
    dialog.show()
    app.processEvents()
    assert dialog._profile_button.text() == "Решения для сайта"
    dialog._profile_button.click()
    assert opened == [action] and not dialog.isVisible()
    parent.close()
