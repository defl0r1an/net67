from __future__ import annotations

import os
import threading
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6 import sip

from core.runtime.signal_gate import SignalGate


def test_closed_gate_sends_nothing_and_reports_the_first_late_call_once():
    sent, late = [], []
    gate = SignalGate(on_late=lambda: late.append(1))
    send = gate.wrap(sent.append)
    send("a")
    gate.close()
    send("b")
    send("c")
    assert sent == ["a"]
    assert late == [1]


def test_close_waits_for_a_send_that_has_begun():
    began, finish, done = threading.Event(), threading.Event(), []
    gate = SignalGate()

    def slow() -> None:
        began.set()
        finish.wait(5)
        done.append("sent")

    thread = threading.Thread(target=gate.wrap(slow))
    thread.start()
    began.wait(5)
    closer = threading.Thread(target=lambda: (gate.close(), done.append("closed")))
    closer.start()
    closer.join(0.1)
    assert closer.is_alive()
    finish.set()
    thread.join(5)
    closer.join(5)
    assert done == ["sent", "closed"]


def test_threads_left_by_a_stopped_blockcheck_do_not_touch_the_worker():
    from blockcheck.worker import BlockcheckWorker

    calls = {}

    def engine(scope, *, emit, progress, partial, **_kwargs):
        calls.update(emit=emit, progress=progress, partial=partial)
        progress("sites", 1, 2)
        return {"stopped": True}

    from types import SimpleNamespace
    worker = BlockcheckWorker(
        start_run_log=lambda *_: SimpleNamespace(path="", created=True),
        append_run_log=lambda *_: None, close_run_log=lambda *_: None,
    )
    seen = []
    worker.progress.connect(lambda *args: seen.append(args))
    worker.log_message.connect(seen.append)
    worker.partial.connect(seen.append)
    with patch("diagnostics.engine.run_blockcheck", engine):
        worker.run()
    assert seen == [("sites", 1, 2)]

    errors = []

    def late() -> None:
        try:
            for _ in range(50):
                calls["progress"]("sites", 2, 2)
                calls["emit"]("поздняя строка")
                calls["partial"]({"partial": True})
        except BaseException as error:  # noqa: BLE001 — любая ошибка здесь и есть провал
            errors.append(error)

    # объект ещё жив: сообщений после конца проверки всё равно нет
    late()
    assert seen == [("sites", 1, 2)]
    sip.delete(worker)
    threads = [threading.Thread(target=late) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert errors == []
