"""Шлюз проб: без кнопки и без беды программа не устраивает пачек соединений."""

from __future__ import annotations

import threading
import unittest

from utils import probe_gate
from utils.probe_gate import BackgroundKind, Why, may_search, try_background, user_run

KIND = BackgroundKind("test_kind", 6 * 3600.0)


class _Clock:
    def __init__(self) -> None:
        self.now = 1_000_000.0
        self.stored: dict[str, float] = {}

    def ask(self, kind=KIND, *, at_start=False) -> probe_gate.BackgroundPermit | None:
        return try_background(
            kind,
            at_start=at_start,
            clock=lambda: self.now,
            last_run=lambda key: self.stored.get(key, 0.0),
            store_last_run=self.stored.__setitem__,
        )


class ProbeGateTests(unittest.TestCase):
    def test_opt_in_start_check_respects_exclusive_access_and_restarts_interval(self) -> None:
        clock = _Clock()
        kind = probe_gate.HOSTS_ADDRESSES
        with clock.ask(kind) as permit:
            self.assertIsNone(clock.ask(kind, at_start=True))
            permit.complete()
        self.assertIsNone(clock.ask(kind))
        clock.now += 60
        with clock.ask(kind, at_start=True) as permit:
            permit.complete()
        self.assertEqual(clock.stored[kind.key], clock.now)
        self.assertIsNone(clock.ask(kind))

    def test_interrupted_start_after_success_retries_after_half_an_hour(self) -> None:
        clock = _Clock()
        kind = probe_gate.HOSTS_ADDRESSES
        with clock.ask(kind) as permit:
            permit.complete()
        clock.now += 60
        with clock.ask(kind, at_start=True):
            pass
        clock.now += 1799
        self.assertIsNone(clock.ask(kind))
        clock.now += 1
        with clock.ask(kind) as retry:
            retry.complete()
        clock.now += 1800
        self.assertIsNone(clock.ask(kind))

    def test_event_shares_lock_without_consuming_the_schedule(self) -> None:
        clock = _Clock()
        with try_background(KIND, why=Why.SIGNAL, last_run=clock.stored.__getitem__,
                            store_last_run=clock.stored.__setitem__) as signal:
            self.assertIsNone(clock.ask())
            self.assertEqual(signal.why, Why.SIGNAL)
            signal.complete()
        self.assertFalse(clock.stored)
        with clock.ask():
            self.assertIsNone(try_background(KIND, why=Why.SIGNAL))

    def test_interrupted_check_retries_before_the_full_interval(self) -> None:
        clock = _Clock()
        kind = probe_gate.HOSTS_ADDRESSES
        with clock.ask(kind):
            pass
        self.assertNotIn(kind.key, clock.stored)
        self.assertIsNone(clock.ask(kind))
        clock.now += 1800
        with clock.ask(kind) as permit:
            clock.now += 30
            permit.complete()
            permit.complete()
        self.assertEqual(clock.stored[kind.key], clock.now)
        clock.now += 1800
        self.assertIsNone(clock.ask(kind))
        clock.now += kind.min_interval_s
        with clock.ask(kind):
            pass

    def test_exception_does_not_mark_a_check_complete_or_keep_the_background_lock(self) -> None:
        clock = _Clock()
        with self.assertRaises(RuntimeError):
            with clock.ask(probe_gate.HOSTS_ADDRESSES):
                raise RuntimeError("проверка прервана")
        self.assertNotIn(probe_gate.HOSTS_ADDRESSES.key, clock.stored)
        with clock.ask():
            pass

    def test_search_only_by_button_or_trouble(self) -> None:
        self.assertTrue(may_search(Why.USER))
        self.assertTrue(may_search(Why.SIGNAL))
        self.assertFalse(may_search(Why.SCHEDULE))

    def test_scheduled_check_runs_once_per_interval_even_across_restarts(self) -> None:
        clock = _Clock()
        permit = clock.ask()
        self.assertIsNotNone(permit)
        permit.release()
        # Время записано сразу: перезапуск через час (то же хранилище) проверку не повторяет.
        self.assertEqual(clock.stored, {"test_kind": clock.now})
        clock.now += 3600
        self.assertIsNone(clock.ask())
        clock.now += 6 * 3600
        again = clock.ask()
        self.assertIsNotNone(again)
        again.release()

    def test_no_background_check_while_a_button_run_is_going(self) -> None:
        clock = _Clock()
        with user_run("blockcheck"):
            self.assertTrue(probe_gate.user_run_active())
            self.assertIsNone(clock.ask())
        self.assertFalse(probe_gate.user_run_active())
        self.assertEqual(clock.stored, {})
        permit = clock.ask()
        self.assertIsNotNone(permit)
        permit.release()

    def test_only_one_background_check_at_a_time(self) -> None:
        first, second = _Clock(), _Clock()
        held = first.ask()
        self.assertIsNotNone(held)
        try:
            self.assertIsNone(second.ask())
        finally:
            held.release()
        later = second.ask()
        self.assertIsNotNone(later)
        later.release()

    def test_preset_scan_and_background_check_cannot_overlap(self) -> None:
        clock = _Clock()
        with clock.ask():
            self.assertIsNone(probe_gate.try_begin_exclusive_run("preset_scan"))
        token = probe_gate.try_begin_exclusive_run("preset_scan")
        self.assertIsNotNone(token)
        try:
            self.assertIsNone(probe_gate.try_begin_exclusive_run("strategy_scan"))
            self.assertIsNone(_Clock().ask())
        finally:
            probe_gate.end_user_run(token)

    def test_nested_and_parallel_button_runs_are_counted(self) -> None:
        started = threading.Event()
        finish = threading.Event()

        def other_run() -> None:
            with user_run("scan"):
                started.set()
                finish.wait(2)

        worker = threading.Thread(target=other_run)
        worker.start()
        started.wait(2)
        with user_run("scan"):
            pass
        self.assertTrue(probe_gate.user_run_active())
        finish.set()
        worker.join(2)
        self.assertFalse(probe_gate.user_run_active())


if __name__ == "__main__":
    unittest.main()
