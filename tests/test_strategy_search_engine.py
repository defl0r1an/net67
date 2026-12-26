"""Порядок работы подбора стратегии на подставной сети и подставном winws2.

Каждый тест описывает сеть функцией «ответ на проверку при такой-то
запущенной стратегии» и смотрит, что подбор решил и сообщил.
"""

from __future__ import annotations

import unittest
from dataclasses import dataclass, replace

from blockcheck.strategy_search import verdict as rules
from blockcheck.strategy_search.engine import SearchRequest, StrategySearch
from blockcheck.strategy_search.history import TargetHistory
from blockcheck.strategy_search.ordering import Candidate
from blockcheck.strategy_search.verdict import ProbeOutcome
from blockcheck.strategy_search.winws_session import SessionStart

OK = ProbeOutcome(rules.PROBE_OK, "HTTP 200", 120.0)
RESET = ProbeOutcome(rules.PROBE_BLOCKED, "соединение сброшено", 30.0, "reset")
TIMEOUT = ProbeOutcome(rules.PROBE_BLOCKED, "нет шифрования (таймаут)", 4000.0, "timeout")
NO_CONNECT = ProbeOutcome(rules.PROBE_UNREACHABLE, "сервер не отвечает на подключение", 4000.0)


def cand(strategy_id: str, function: str = "fake") -> Candidate:
    return Candidate(strategy_id, strategy_id, f"--lua-desync={function}:id={strategy_id}")


def args_id(args: str | None) -> str | None:
    """Кто сейчас запущен: id стратегии, "pass" или None (winws2 не запущен)."""
    if args is None:
        return None
    if args.strip() == "--lua-desync=pass":
        return "pass"
    return args.split("id=", 1)[1].split()[0] if "id=" in args else args


class FakeSession:
    def __init__(self, env: "FakeEnv", config_text: str) -> None:
        self.env = env
        self.config_text = config_text
        self.strategy = next(
            (line.split("id=", 1)[1] for line in config_text.splitlines() if "id=" in line),
            "pass" if "--lua-desync=pass" in config_text else None,
        )
        # Профиль малого окна по адресам: «+w» к стратегии, одно малое окно — «wssize».
        if "--lua-desync=wssize" in config_text:
            self.strategy = f"{self.strategy}+w" if self.strategy else "wssize"

    def start(self):
        if self.env.start_fails.get(self.strategy, 0) > 0:
            self.env.start_fails[self.strategy] -= 1
            return SessionStart(False, exit_code=1, output_tail="lua error")
        self.env.running = self.strategy
        return SessionStart(True, ready_ms=100.0)

    def alive(self) -> bool:
        if self.env.die_during_probe.get(self.strategy, 0) > 0:
            self.env.die_during_probe[self.strategy] -= 1
            return False
        return True

    def stop(self) -> bool:
        self.env.running = None
        self.env.stops += 1
        return True

    def output_tail(self, lines: int = 6) -> str:
        return "crash"


@dataclass
class FakeEnv:
    network: object = None  # (running_id, call_number) -> ProbeOutcome
    candidates: list | None = None
    addresses: tuple = ("1.1.1.10", "1.1.1.11")
    resolve_error: str = ""
    control: list | None = None  # последовательность ответов control_alive
    port80_open: bool = False
    control_default: bool = True
    # Объём задаётся отдельно, чтобы короткий HTTP-ответ не подменял проверку передачи.
    volume: object = None
    http: object = None
    quic_cut_by_name: bool = False
    quic: object = None
    # Проба малого окна до запуска winws2: адрес -> True / False / None. По умолчанию не проходит.
    window: object = None
    # Соседние видеосерверы узла: хост -> адреса; и какие из адресов режут по ответу сервера.
    siblings: object = None
    sibling_windows: tuple = ()
    # Окно приёма сервера (байт) по адресу; по умолчанию не известно.
    window_of: object = None

    def __post_init__(self):
        self.running = None
        self.sessions: list[FakeSession] = []
        self.calls: dict = {}
        self.start_fails: dict = {}
        self.die_during_probe: dict = {}
        self.stops = 0
        self.pre_cleaned = False
        self.post_cleaned = False
        self.recovered = 0
        self.history_saved = None
        self.history_saves = []
        self.slept = 0.0
        self.volume_calls = []
        self.cancel_on_sleep = False
        self.clock = 0.0
        self.control = list(self.control or [])

    # каталог и история
    def load_candidates(self, scan_protocol):
        return list(self.candidates or [])

    def load_history(self, key):
        return TargetHistory()

    def record_history(self, key, *, confirmed, failed):
        self.history_saved = (key, list(confirmed), list(failed))
        self.history_saves.append(self.history_saved)

    def blob_lines(self, strategy_args):
        return []

    def games_ipset_paths(self, scope):
        return ["lists/ipset-roblox.txt"]

    # процессы
    def pre_cleanup(self):
        self.pre_cleaned = True

    def post_cleanup(self):
        self.post_cleaned = True

    def start_session(self, config_text):
        session = FakeSession(self, config_text)
        self.sessions.append(session)
        return session

    def recover_after_crash(self):
        self.recovered += 1

    def strategy_pause_seconds(self):
        return 0.0

    # сеть
    def control_alive(self):
        return self.control.pop(0) if self.control else self.control_default

    def resolve(self, host, port, *, udp):
        if self.resolve_error:
            return [], self.resolve_error
        return list(self.addresses), ""

    def _answer(self):
        key = self.running
        number = self.calls.get(key, 0)
        self.calls[key] = number + 1
        return self.network(key, number)

    def probe_https(self, host, addresses):
        outcome = self._answer()
        return [outcome for _address in addresses]

    def probe_http(self, host, addresses):
        outcome = (self.http or (lambda running, n: NO_CONNECT))(self.running, self.calls.setdefault(("http", self.running), 0))
        self.calls[("http", self.running)] += 1
        return [outcome for _address in addresses]

    def quic_blocked_by_name(self, host, address):
        return self.quic_cut_by_name

    def probe_quic(self, host, addresses):
        number = self.calls.setdefault(("quic", self.running), 0)
        self.calls[("quic", self.running)] += 1
        outcome = (self.quic or (lambda running, n: TIMEOUT))(self.running, number)
        return [outcome for _address in addresses]

    def probe_volume(self, host, address, answered):
        self.volume_calls.append((self.running, address))
        code = self.volume(self.running, address) if self.volume is not None else rules.VOLUME_OK
        if code == rules.VOLUME_CUT:
            return ProbeOutcome(rules.PROBE_BLOCKED, "соединение замирает после ~16 КБ (блокировка по объёму)", answered.time_ms, "reset", answered.body_size, rules.VOLUME_CUT)
        return replace(answered, volume=code)

    def probe_udp(self, specs):
        return [(spec, self.network(self.running, spec)) for spec in specs]

    def tcp_port_open(self, address, port):
        return self.port80_open

    def cancel_probes(self):
        pass

    # время
    def monotonic(self):
        self.clock += 0.01
        return self.clock

    def wall_time(self):
        return 1_000_000.0

    def sleep(self, seconds):
        self.slept += seconds
        self.clock += seconds


class FakeEvents:
    def __init__(self, answer: bool = False) -> None:
        self.answer = answer
        self.questions: list[str] = []
        self.results = []
        self.logs: list[str] = []
        self.cancel_after_results: int | None = None
        self.started_args: list[str] = []
        self.stages: list[tuple[str, str]] = []
        self.stage_texts: list[str] = []

    def log(self, message):
        self.logs.append(message)

    def phase(self, text):
        pass

    def strategy_started(self, name, index, total, args=""):
        self.started_args.append(args)

    def stage(self, step, status, text=""):
        self.stages.append((step, status))
        self.stage_texts.append(text)

    def strategy_result(self, result):
        self.results.append(result)

    def ask_continue(self, reason):
        self.questions.append(reason)
        return self.answer

    def is_cancelled(self):
        return self.cancel_after_results is not None and len(self.results) >= self.cancel_after_results


def run(env: FakeEnv, events: FakeEvents | None = None, **request):
    events = events or FakeEvents()
    params = {"target": "discord.com", "mode": "quick"}
    params.update(request)
    report = StrategySearch(SearchRequest(**params), env=env, events=events).run()
    return report, events


def blocked_unless(*working: str):
    """Цель закрыта (сброс), пока не запущена одна из рабочих стратегий."""

    def network(running, _number):
        return OK if running in working else RESET

    return network


class BaselineTests(unittest.TestCase):
    def test_open_without_bypass_asks_and_stops_when_declined(self) -> None:
        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("a"), cand("b")])
        report, events = run(env, FakeEvents(answer=False))

        self.assertEqual(len(events.questions), 1)
        self.assertIn("без обхода", events.questions[0])
        self.assertTrue(report.baseline_accessible)
        self.assertEqual(report.total_tested, 0)
        self.assertEqual(env.sessions, [])
        self.assertTrue(env.post_cleaned)

    def test_open_without_bypass_continue_tests_all_without_controls(self) -> None:
        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("a"), cand("b")])
        report, events = run(env, FakeEvents(answer=True))

        self.assertTrue(report.baseline_accessible)
        self.assertEqual(report.total_tested, 2)
        # Ни контрольного pass, ни обратной проверки: цель и так открыта.
        self.assertEqual([session.strategy for session in env.sessions], ["a", "b"])
        self.assertTrue(all(result.raw_data.get("forced") for result in events.results))

    def test_connect_refused_everywhere_is_not_a_dpi_block(self) -> None:
        env = FakeEnv(
            network=lambda running, n: NO_CONNECT, candidates=[cand("a")], port80_open=True, http=lambda r, n: NO_CONNECT
        )
        report, _events = run(env)

        self.assertIn("порт 80 открыт", report.fatal_error)
        self.assertIn("Причина не установлена", report.fatal_error)
        self.assertEqual(env.sessions, [])
        self.assertTrue(report.cancelled)

    def test_unresolvable_target_stops(self) -> None:
        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("a")], resolve_error="нет такого имени")
        report, _events = run(env)

        self.assertIn("нет такого имени", report.fatal_error)
        self.assertEqual(env.sessions, [])

    def test_dns_stub_address_stops_with_dns_advice(self) -> None:
        env = FakeEnv(network=lambda running, n: RESET, candidates=[cand("a")], addresses=("195.82.146.214",))
        report, _events = run(env)

        self.assertIn("Настройка DNS", report.fatal_error)
        self.assertEqual(env.sessions, [])

    def test_no_internet_stops_before_anything(self) -> None:
        env = FakeEnv(network=lambda running, n: RESET, candidates=[cand("a")], control=[False])
        report, _events = run(env)

        self.assertIn("Нет интернета", report.fatal_error)
        self.assertEqual(env.sessions, [])
        self.assertTrue(env.pre_cleaned)
        self.assertTrue(env.post_cleaned)

    def test_pass_control_runs_first_and_passing_pass_asks_user(self) -> None:
        env = FakeEnv(network=blocked_unless("pass"), candidates=[cand("a")])
        report, events = run(env, FakeEvents(answer=False))

        self.assertEqual([session.strategy for session in env.sessions], ["pass"])
        self.assertEqual(len(events.questions), 1)
        self.assertIn("без приёмов обхода", events.questions[0])
        self.assertEqual(report.total_tested, 0)


@dataclass
class CompanionEnv(FakeEnv):
    """Сеть сервиса из двух имён: страница отвечает по ``network``, видеосервер — по ``video``."""

    video: object = None  # running_id -> ProbeOutcome
    unresolved: tuple = ()

    def resolve(self, host, port, *, udp):
        if host in self.unresolved:
            return [], "нет адреса"
        return super().resolve(host, port, udp=udp)

    def probe_https(self, host, addresses):
        if host == "video.example.com":
            return [self.video(self.running) for _address in addresses]
        return super().probe_https(host, addresses)


class CompanionTests(unittest.TestCase):
    """Сервис — несколько имён: стратегия, открывшая одну страницу, без видеосервера не рабочая."""

    REQUEST = {"target": "www.youtube.com", "companions": (("googlevideo.com", "video.example.com"),)}

    def _env(self, page, video, **extra):
        return CompanionEnv(network=page, video=video, candidates=[cand("page_only"), cand("both", "multisplit")], **extra)

    def test_strategy_that_opens_only_the_page_is_not_working(self) -> None:
        env = self._env(
            lambda running, _n: OK if running in ("page_only", "both") else RESET,
            lambda running: OK if running == "both" else RESET,
        )
        _report, events = run(env, **self.REQUEST)

        by_id = {result.strategy_id: result for result in events.results}
        self.assertFalse(by_id["page_only"].success)
        self.assertIn("video.example.com", by_id["page_only"].error)
        self.assertTrue(by_id["both"].success)

    def test_profile_covers_every_name_of_the_service(self) -> None:
        env = self._env(lambda running, _n: OK if running == "both" else RESET, lambda running: OK if running == "both" else RESET)
        _report, events = run(env, **self.REQUEST)

        both = next(result for result in events.results if result.strategy_id == "both")
        self.assertIn("--hostlist-domains=youtube.com,googlevideo.com", both.apply_lines)
        # «Применить» проверит после запуска и остальные имена сервиса.
        self.assertEqual(both.raw_data["companions"], ["video.example.com"])

    def test_open_page_with_a_closed_video_server_is_still_searched(self) -> None:
        env = self._env(lambda running, _n: OK, lambda running: OK if running == "both" else RESET)
        report, events = run(env, FakeEvents(answer=False), **self.REQUEST)

        # Вопроса «открывается и без обхода, подбирать нечего» нет: видеосервер закрыт.
        self.assertFalse(report.baseline_accessible)
        self.assertTrue(any("без обхода video.example.com" in line for line in events.logs))
        self.assertTrue(any(result.strategy_id == "both" and result.success for result in events.results))

    def test_video_server_must_pass_the_volume_too(self) -> None:
        """Рукопожатие с видеосервером без видео — не победа: он набирает объём, как и цель."""
        env = self._env(
            lambda running, _n: OK if running in ("page_only", "both") else RESET,
            lambda running: OK if running in ("page_only", "both") else RESET,
        )
        hosts: list = []
        original = env.probe_volume

        def volume(host, address, answered):
            hosts.append(host)
            if host == "video.example.com" and env.running == "page_only":
                return ProbeOutcome(rules.PROBE_BLOCKED, "соединение замирает после ~16 КБ (блокировка по объёму)", 1.0, "reset", 0, rules.VOLUME_CUT)
            return original(host, address, answered)

        env.probe_volume = volume
        _report, events = run(env, **self.REQUEST)

        by_id = {result.strategy_id: result for result in events.results}
        self.assertIn("video.example.com", hosts)
        self.assertFalse(by_id["page_only"].success)
        self.assertIn("16 КБ", by_id["page_only"].error)
        self.assertTrue(by_id["both"].success)

    def test_closed_video_server_wins_over_quic(self) -> None:
        """Страница открыта, QUIC режут по имени, а видеосервер закрыт: подбирать надо TCP для видео, не QUIC."""
        env = self._env(lambda running, _n: OK, lambda running: OK if running == "both" else RESET, quic_cut_by_name=True)
        report, _events = run(env, FakeEvents(answer=False), **self.REQUEST)

        self.assertEqual(report.scan_protocol, "tcp_https")
        self.assertTrue(any(result.strategy_id == "both" and result.success for result in report.working_strategies))

    def test_everything_open_without_bypass_still_asks(self) -> None:
        env = self._env(lambda running, _n: OK, lambda running: OK)
        report, _events = run(env, FakeEvents(answer=False), **self.REQUEST)

        self.assertTrue(report.baseline_accessible)

    def test_name_that_cannot_be_resolved_is_skipped_not_fatal(self) -> None:
        env = self._env(
            lambda running, _n: OK if running == "page_only" else RESET,
            lambda running: RESET,
            unresolved=("video.example.com",),
        )
        _report, events = run(env, **self.REQUEST)

        self.assertTrue(any("это имя сервиса не проверяется" in line for line in events.logs))
        self.assertTrue(next(result for result in events.results if result.strategy_id == "page_only").success)


class StrategyVerdictTests(unittest.TestCase):
    def test_working_strategy_needs_three_passes_and_carries_apply_lines(self) -> None:
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("bad"), cand("good", "multisplit")])
        report, events = run(env)

        by_id = {result.strategy_id: result for result in events.results}
        good = by_id["good"]
        self.assertTrue(good.success)
        self.assertEqual(good.verdict, rules.VERDICT_WORKING)
        self.assertEqual((good.attempts_ok, good.attempts_total), (3, 3))
        self.assertEqual(env.calls["good"], 3)
        # «Применить» получит ровно проверенный профиль.
        good_config = next(session.config_text for session in env.sessions if session.strategy == "good")
        for line in good.apply_lines:
            self.assertIn(line, good_config)
        self.assertIn("--hostlist-domains=discord.com", good.apply_lines)
        self.assertFalse(by_id["bad"].success)
        self.assertEqual(by_id["bad"].apply_lines, ())
        self.assertEqual([result.strategy_id for result in report.working_strategies], ["good"])

    def test_strategy_that_fails_on_recheck_is_unstable_not_working(self) -> None:
        def network(running, number):
            if running == "flaky":
                return OK if number == 0 else TIMEOUT
            return RESET

        env = FakeEnv(network=network, candidates=[cand("flaky")])
        report, events = run(env)

        result = events.results[0]
        self.assertEqual(result.verdict, rules.VERDICT_UNSTABLE)
        self.assertFalse(result.success)
        self.assertEqual(report.working_strategies, [])

    def test_success_is_not_counted_when_target_opens_without_bypass_afterwards(self) -> None:
        state = {"flipped": False}

        def network(running, number):
            if running == "lucky":
                state["flipped"] = True
                return OK
            if running is None and state["flipped"]:
                return OK  # сеть «починилась» сама — стратегия тут ни при чём
            return RESET

        env = FakeEnv(network=network, candidates=[cand("lucky")])
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_NOT_COUNTED)
        self.assertFalse(events.results[0].success)

    def test_stop_during_last_control_probe_does_not_record_a_working_strategy(self) -> None:
        state = {"flipped": False, "controls": 0}
        events = FakeEvents()
        events.is_cancelled = lambda: state["controls"] >= 2

        def network(running, _number):
            if running == "good":
                state["flipped"] = True
                return OK
            if running is None and state["flipped"]:
                state["controls"] += 1  # проба «без обхода»; на второй нажали «Стоп», она оборвана
            return RESET

        env = FakeEnv(network=network, candidates=[cand("good")])
        report, events = run(env, events)

        self.assertTrue(report.cancelled)
        self.assertEqual(report.working_strategies, [])
        self.assertEqual(events.results, [])

    def test_winws2_crash_during_probe_is_retried_not_counted_as_failure(self) -> None:
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good")])
        env.die_during_probe["good"] = 1
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)
        self.assertEqual(env.recovered, 1)

    def test_strategy_that_never_starts_is_reported_as_crash(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand("broken")])
        env.start_fails["broken"] = 99
        report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_CRASH)
        # Одинаковое падение второй раз подряд — дело в стратегии: третий запуск
        # не нужен, а в следующий раз она пойдёт в конец очереди.
        self.assertEqual(len(env.sessions), 1 + 2)  # pass + два запуска «broken»
        self.assertEqual(env.history_saved[2], ["broken"])
        self.assertEqual(report.working_strategies, [])

    def test_blocked_start_of_one_strategy_does_not_stop_the_scan(self) -> None:
        # Антивирус не дал создать процесс winws2 (или занял файл пробы):
        # это сбой одной стратегии, остальные проверяются дальше.
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("blocked"), cand("good")])
        original = env.start_session

        def start_session(config_text):
            session = original(config_text)
            if session.strategy == "blocked":
                def start():
                    raise PermissionError(5, "Access is denied")

                session.start = start
            return session

        env.start_session = start_session
        report, events = run(env)

        self.assertEqual(report.fatal_error, "")
        verdicts = {result.strategy_id: result.verdict for result in events.results}
        self.assertEqual(verdicts["blocked"], rules.VERDICT_CRASH)
        self.assertEqual(verdicts["good"], rules.VERDICT_WORKING)

    def test_one_time_start_failure_is_retried_and_not_remembered(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand("racy")])
        env.start_fails["racy"] = 1
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_FAILED)
        self.assertEqual(env.recovered, 1)

    def test_network_drop_rechecks_strategy_instead_of_failing_it(self) -> None:
        state = {"down": True}

        def network(running, number):
            if running == "good" and not state["down"]:
                return OK
            if running == "good":
                state["down"] = False  # первая проверка попала на пропавший интернет
                return TIMEOUT
            return RESET

        # 1) перед подбором сеть есть; 2) после таймаута — нет; 3) через паузу вернулась.
        env = FakeEnv(network=network, candidates=[cand("good")], control=[True, False, True])
        _report, events = run(env)

        self.assertEqual(len(events.results), 1)
        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)
        self.assertGreater(env.slept, 0)

    def test_failure_on_a_network_that_drops_twice_is_not_remembered(self) -> None:
        # Сеть пропала на этой стратегии дважды: провал ничего о ней не говорит,
        # в историю провалов на 14 дней она не идёт.
        env = FakeEnv(
            network=lambda running, n: TIMEOUT,
            candidates=[cand("a")],
            control=[True, False, True, False, True],
        )
        _report, events = run(env)

        self.assertEqual(len(events.results), 1)
        self.assertFalse(events.results[0].success)
        self.assertEqual([save for save in env.history_saves if "a" in save[2]], [])

    def test_network_that_never_returns_stops_the_scan(self) -> None:
        env = FakeEnv(
            network=lambda running, n: TIMEOUT,
            candidates=[cand("a"), cand("b")],
            control=[True],
            control_default=False,
        )
        report, events = run(env)

        self.assertIn("пропал интернет", report.fatal_error)
        self.assertEqual(events.results, [])

    def test_reset_failure_does_not_waste_time_on_network_check(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand("a")], control=[True, False])
        _report, events = run(env)

        # Сброс — след работы DPI: сеть жива, второй ответ control не спрашивался.
        self.assertEqual(env.control, [False])
        self.assertEqual(events.results[0].verdict, rules.VERDICT_FAILED)


class StageEventTests(unittest.TestCase):
    def test_successful_scan_walks_all_steps(self) -> None:
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good")])
        _report, events = run(env)

        done = [step for step, status in events.stages if status == "done"]
        self.assertEqual(done, ["network", "baseline", "control", "strategies"])
        self.assertIn("--lua-desync=fake:id=good", events.started_args)

    def test_stop_marks_running_step_failed_and_reports_kind(self) -> None:
        env = FakeEnv(
            network=lambda running, n: NO_CONNECT, candidates=[cand("a")], port80_open=True, http=lambda r, n: NO_CONNECT
        )
        report, events = run(env)

        self.assertEqual(report.stop_kind, "address_block")
        self.assertIn(("baseline", "failed"), events.stages)

    def test_stop_during_baseline_is_a_stop_not_a_diagnosis(self) -> None:
        # «Стоп» оборвал пробы «без обхода»: их «не отвечает» — отмена, а не
        # «провайдер блокирует адрес целиком».
        events = FakeEvents()
        stop = {"now": False}
        events.is_cancelled = lambda: stop["now"]

        def network(running, _number):
            stop["now"] = True
            return NO_CONNECT

        env = FakeEnv(network=network, candidates=[cand("a")], port80_open=True, http=lambda r, n: NO_CONNECT)
        report, _events = run(env, events)

        self.assertTrue(report.cancelled)
        self.assertEqual(report.fatal_error, "")
        self.assertEqual(report.stop_kind, "")

    def test_no_internet_kind(self) -> None:
        env = FakeEnv(network=lambda running, n: RESET, candidates=[cand("a")], control=[False])
        report, events = run(env)

        self.assertEqual(report.stop_kind, "no_internet")
        self.assertIn(("network", "failed"), events.stages)


class AddressFallbackTests(unittest.TestCase):
    def test_suggests_only_a_verified_address_and_only_on_stable_results(self):
        from unittest.mock import patch
        from blockcheck.strategy_search.sni_discovery import FILTER_WHITE, NameSearch
        from blockcheck.strategy_scan_page_plans import build_panel_outcome

        for unstable, verified in ((False, True), (True, True), (False, False)):
            with self.subTest(unstable=unstable, verified=verified):
                env = FakeEnv(network=blocked_unless(), candidates=[cand("a")])
                env.probe_hello = lambda *_: False
                env.probe_window = lambda *_: False
                env.server_window = lambda *_: 0
                env.site_addresses = lambda *_: ["9.9.9.9"]
                env.verify_site_address = lambda *_: verified
                result = NameSearch(FILTER_WHITE, tried=5, unstable=unstable)
                with patch("blockcheck.strategy_search.sni_discovery.discover", return_value=result):
                    report, _ = run(env, target="site.example")
                if verified and not unstable:
                    self.assertEqual(report.total_tested, 0)
                    self.assertEqual(report.hosts_suggestion[:2], ("9.9.9.9", "site.example"))
                    self.assertEqual(build_panel_outcome(report, []).hosts_entry, report.hosts_suggestion)
                else:
                    self.assertFalse(report.hosts_suggestion)


class BatchTests(unittest.TestCase):
    def test_whole_quick_batch_is_tested_even_after_finding_working(self) -> None:
        candidates = [cand(f"s{i}", f"f{i % 5}") for i in range(40)]
        env = FakeEnv(network=blocked_unless("s0", "s1", "s2", "s3"), candidates=candidates)
        report, events = run(env)

        self.assertEqual(report.total_available, 40)
        self.assertEqual(report.total_tested, 30)
        self.assertEqual(len(events.results), 30)

    def test_history_records_confirmed_and_failed(self) -> None:
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good"), cand("bad", "multisplit")])
        run(env)

        key, confirmed, failed = env.history_saved
        self.assertEqual(key, "tcp_https|discord.com")
        self.assertEqual(confirmed, ["good"])
        self.assertEqual(failed, ["bad"])

    def test_recent_failures_go_last_unless_started_over(self) -> None:
        candidates = [cand("a", "fake"), cand("b", "multisplit")]

        class HistoryEnv(FakeEnv):
            def load_history(self, key):
                # «a» не сработала минуту назад — обычный запуск отодвигает её в конец.
                return TargetHistory(failed={"a": 1_000_000.0 - 60})

        _report, events = run(HistoryEnv(network=blocked_unless(), candidates=candidates))
        self.assertEqual([result.strategy_id for result in events.results], ["b", "a"])

        started_over = HistoryEnv(network=blocked_unless(), candidates=candidates)
        _report, events = run(started_over, from_start=True)
        self.assertEqual([result.strategy_id for result in events.results], ["a", "b"])
        self.assertTrue(any("заново" in line for line in events.logs))
        # История не стирается: итоги нового прохода дописываются как обычно.
        self.assertEqual(started_over.history_saved[2], ["a", "b"])

    def test_forced_scan_does_not_pollute_history(self) -> None:
        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("a")])
        run(env, FakeEvents(answer=True))

        self.assertIsNone(env.history_saved)

    def test_pass_strategy_from_catalog_is_never_a_candidate(self) -> None:
        env = FakeEnv(
            network=blocked_unless(),
            candidates=[Candidate("pass", "pass", "--lua-desync=pass"), cand("a")],
        )
        report, events = run(env)

        self.assertEqual([result.strategy_id for result in events.results], ["a"])
        self.assertEqual(report.total_available, 1)

    def test_cancel_stops_and_cleans_up(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand(f"s{i}") for i in range(5)])
        events = FakeEvents()
        events.cancel_after_results = 2
        report, events = run(env, events)

        self.assertTrue(report.cancelled)
        self.assertEqual(len(events.results), 2)
        self.assertTrue(env.post_cleaned)
        self.assertIsNone(env.running)

    def test_googlevideo_probe_host_differs_from_profile_domain(self) -> None:
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good")])
        seen_hosts = []
        original = env.probe_https

        def probe_https(host, addresses):
            seen_hosts.append(host)
            return original(host, addresses)

        env.probe_https = probe_https
        _report, events = run(env, target="googlevideo.com", probe_host="rr1---sn-abc.googlevideo.com")

        self.assertEqual(set(seen_hosts), {"rr1---sn-abc.googlevideo.com"})
        self.assertIn("--hostlist-domains=googlevideo.com", events.results[0].apply_lines)

    def test_www_target_profile_covers_the_whole_site(self) -> None:
        # Профиль на www.googlevideo.com не ловил ни одного видеосервера rr…googlevideo.com.
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good")])
        _report, events = run(env, target="www.googlevideo.com", probe_host="rr1---sn-abc.googlevideo.com")

        self.assertIn("--hostlist-domains=googlevideo.com", events.results[0].apply_lines)
        env = FakeEnv(network=blocked_unless("good"), candidates=[cand("good")])
        _report, events = run(env, target="https://www.youtube.com/")
        self.assertIn("--hostlist-domains=youtube.com", events.results[0].apply_lines)


class UdpTests(unittest.TestCase):
    def test_games_success_ignores_probes_open_without_bypass(self) -> None:
        # Основная цель (Google STUN) открыта и без обхода, игровой сервер закрыт.
        def network(running, spec):
            if spec.primary:
                return OK
            if spec.name == "Rust A2S" and running == "good":
                return OK
            return TIMEOUT

        env = FakeEnv(
            network=network,
            candidates=[cand("useless"), cand("good", "udplen")],
            addresses=("9.9.9.9",),
        )
        report, events = run(env, target="stun.l.google.com:19302", scan_protocol="udp_games")

        by_id = {result.strategy_id: result for result in events.results}
        self.assertFalse(by_id["useless"].success)
        self.assertTrue(by_id["good"].success)
        profile = by_id["good"].apply_lines
        self.assertIn("--ipset=lists/ipset-roblox.txt", profile)
        self.assertIn("--ipset-ip=9.9.9.9", profile)

    def test_games_profile_intercepts_every_probe_port(self) -> None:
        env = FakeEnv(network=lambda running, spec: OK if running == "good" else TIMEOUT, candidates=[cand("good")])
        _report, events = run(env, target="stun.cloudflare.com:3478", scan_protocol="udp_games")

        lines = events.results[0].apply_lines
        wf = next(line for line in lines if line.startswith("--wf-udp-out="))
        flt = next(line for line in lines if line.startswith("--filter-udp="))
        # Иначе winws2 не видит ни одного проверяемого пакета и стратегия ни при чём.
        for port in (3478, 28015, 27015, 19132):
            self.assertIn(str(port), wf.split("=", 1)[1].split(","))
            self.assertIn(str(port), flt.split("=", 1)[1].split(","))
        self.assertEqual(wf.split("=", 1)[1], flt.split("=", 1)[1])

    def test_voice_requires_the_users_target(self) -> None:
        def network(running, spec):
            return OK if running == "good" else TIMEOUT

        env = FakeEnv(network=network, candidates=[cand("good"), cand("bad", "udplen")], addresses=("8.8.8.8",))
        _report, events = run(env, target="stun.l.google.com:19302", scan_protocol="stun_voice")

        by_id = {result.strategy_id: result for result in events.results}
        self.assertTrue(by_id["good"].success)
        self.assertFalse(by_id["bad"].success)
        self.assertIn("--filter-l7=stun,discord", by_id["good"].apply_lines)


if __name__ == "__main__":
    unittest.main()


class HonestCheckTests(unittest.TestCase):
    """Честная проверка: объём, одна прощённая тишина, контроль двумя пробами."""

    def test_volume_block_is_found_without_bypass_and_judges_every_strategy(self) -> None:
        # Короткая страница открывается всегда, но без «good» соединение замирает на объёме.
        env = FakeEnv(
            network=lambda running, n: OK,
            candidates=[cand("bad"), cand("good")],
            volume=lambda running, address: rules.VOLUME_OK if running == "good" else rules.VOLUME_CUT,
        )
        report, events = run(env)

        self.assertFalse(report.baseline_accessible)
        self.assertEqual(events.questions, [])
        by_id = {result.strategy_id: result for result in events.results}
        self.assertEqual(by_id["bad"].verdict, rules.VERDICT_FAILED)
        self.assertIn("объёму", by_id["bad"].error)
        self.assertEqual(by_id["good"].verdict, rules.VERDICT_WORKING)
        # Каждая попытка «good» и проверка без обхода после неё судятся объёмом.
        self.assertGreaterEqual(sum(1 for running, _a in env.volume_calls if running == "good"), 3)
        self.assertIn(None, [running for running, _a in env.volume_calls[-2:]])

    def test_short_answer_under_strategy_is_topped_up_once(self) -> None:
        env = FakeEnv(
            network=blocked_unless("cut", "good"),
            candidates=[cand("cut"), cand("good")],
            volume=lambda running, address: rules.VOLUME_CUT if running == "cut" else rules.VOLUME_OK,
        )
        _report, events = run(env)

        by_id = {result.strategy_id: result for result in events.results}
        self.assertEqual(by_id["cut"].verdict, rules.VERDICT_FAILED)
        self.assertEqual(by_id["good"].verdict, rules.VERDICT_WORKING)
        self.assertEqual(by_id["good"].raw_data["volume"], rules.VOLUME_OK)
        # Для обычной блокировки объём добирается один раз, а не в каждой попытке
        # (адреса 1.1.1.10 и 1.1.1.11 — одна подсеть, проверяется один).
        self.assertEqual(sum(1 for running, _a in env.volume_calls if running == "good"), 1)

    def test_unknown_volume_is_named_in_the_log(self) -> None:
        env = FakeEnv(
            network=blocked_unless("good"),
            candidates=[cand("good")],
            volume=lambda running, address: rules.VOLUME_UNKNOWN,
        )
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)
        self.assertTrue(any("объём не проверен" in line for line in events.logs))

    def test_one_silent_failure_after_success_is_forgiven(self) -> None:
        def network(running, number):
            if running == "good":
                return TIMEOUT if number == 1 else OK
            return RESET

        env = FakeEnv(network=network, candidates=[cand("good")])
        _report, events = run(env)

        result = events.results[0]
        self.assertEqual(result.verdict, rules.VERDICT_WORKING)
        self.assertEqual((result.attempts_ok, result.attempts_total), (3, 4))

    def test_explicit_failure_after_success_is_unstable(self) -> None:
        def network(running, number):
            if running == "flaky":
                return RESET if number == 1 else OK
            return RESET

        env = FakeEnv(network=network, candidates=[cand("flaky")])
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_UNSTABLE)
        self.assertEqual(env.calls["flaky"], 2)

    def test_first_silent_failure_is_final_and_cheap(self) -> None:
        env = FakeEnv(network=lambda running, n: TIMEOUT if running == "a" else RESET, candidates=[cand("a")])
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_FAILED)
        self.assertEqual(env.calls["a"], 1)

    def test_target_open_only_once_is_treated_as_blocked(self) -> None:
        def network(running, number):
            if running is None:
                return OK if number == 0 else RESET
            return OK if running == "good" else RESET

        env = FakeEnv(network=network, candidates=[cand("good")])
        report, events = run(env)

        self.assertEqual(events.questions, [])
        self.assertFalse(report.baseline_accessible)
        self.assertTrue(any("через раз" in line for line in events.logs))
        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)

    def test_pass_control_tries_twice(self) -> None:
        def network(running, number):
            if running == "pass":
                return RESET if number == 0 else OK
            return RESET

        env = FakeEnv(network=network, candidates=[cand("a")])
        report, events = run(env, FakeEvents(answer=False))

        self.assertEqual(env.calls["pass"], 2)
        self.assertEqual(len(events.questions), 1)
        self.assertTrue(report.baseline_accessible)

    def test_recheck_without_bypass_tries_twice(self) -> None:
        state = {"after": 0}

        def network(running, number):
            if running == "lucky":
                state["after"] = 0
                return OK
            if running is None and number > 0:
                state["after"] += 1
                return OK if state["after"] == 2 else RESET
            return RESET

        env = FakeEnv(network=network, candidates=[cand("lucky")])
        _report, events = run(env)

        self.assertEqual(events.results[0].verdict, rules.VERDICT_NOT_COUNTED)

    def test_network_lost_during_confirmation_rechecks_strategy(self) -> None:
        state = {"down": True}

        def network(running, number):
            if running == "good" and number == 1 and state["down"]:
                state["down"] = False
                return TIMEOUT
            return OK if running == "good" else RESET

        # 1) перед подбором сеть есть; 2) после тишины на подтверждении — нет; 3) вернулась.
        env = FakeEnv(network=network, candidates=[cand("good")], control=[True, False, True])
        _report, events = run(env)

        self.assertEqual(len(events.results), 1)
        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)
        self.assertGreater(env.slept, 0)

    def test_full_flow_strategy_gets_incoming_packets(self) -> None:
        env = FakeEnv(network=blocked_unless("rec"), candidates=[cand("rec", "tlsrec")])
        _report, events = run(env)

        result = events.results[0]
        self.assertTrue(result.success)
        self.assertIn("--wf-tcp-in=443", result.apply_lines)
        self.assertIn("--in-range=a", result.apply_lines)
        self.assertNotIn("--out-range=-d8", result.apply_lines)


class FamilyOrderTests(unittest.TestCase):
    def test_external_sibling_replaces_waiting_tail_without_expanding_budget(self) -> None:
        from collections import deque

        winner, other, sibling = cand("winner"), cand("other", "multisplit"), cand("sibling")
        engine = StrategySearch(SearchRequest(target="example.org", mode="quick"), env=FakeEnv(), events=FakeEvents())
        queue = deque([(other, False)])
        seen = {"winner", "other"}
        batch = engine._bring_siblings(winner, [winner, other, sibling], [winner, other], queue, seen)
        self.assertEqual([item.strategy_id for item, _rechecked in queue], ["sibling"])
        self.assertEqual(len(batch), 2)
        self.assertEqual(seen, {"winner", "sibling"})

    """Семейства приёмов, соседи удачной стратегии, история после смены фильтра."""

    def test_modifiers_do_not_make_their_own_family(self) -> None:
        from blockcheck.strategy_search.ordering import family_key

        plain = Candidate("a", "a", "--lua-desync=multidisorder:pos=1")
        boosted = Candidate("b", "b", "--lua-desync=send:repeats=2\n--lua-desync=syndata\n--lua-desync=multidisorder:pos=1")
        md5 = Candidate("c", "c", "--lua-desync=fake:blob=tls1:tcp_md5:tcp_ts=-1000")
        self.assertEqual(family_key(plain), family_key(boosted))
        self.assertEqual(family_key(md5), ("fake", "md5"))

    def test_big_family_gets_more_early_places_than_a_single(self) -> None:
        from blockcheck.strategy_search.ordering import interleave_by_technique, main_technique

        fakes = [Candidate(f"f{i}", "f", f"--lua-desync=fake:n={i}") for i in range(16)]
        singles = [Candidate(f"s{i}", "s", f"--lua-desync=custom{i}") for i in range(8)]
        first = interleave_by_technique([*singles, *fakes])[:8]
        self.assertGreaterEqual(sum(1 for item in first if main_technique(item) == "fake"), 2)
        self.assertLess(sum(1 for item in first if main_technique(item) == "fake"), 8)

    def test_siblings_of_unstable_strategy_are_checked_next(self) -> None:
        def network(running, number):
            if running == "fam1":
                return OK if number == 0 else RESET  # открылась один раз — нестабильно
            return OK if running == "fam3" else RESET

        candidates = [
            cand("fam1", "fake"),
            cand("other1", "multisplit"),
            cand("other2", "hostfakesplit"),
            cand("other3", "multidisorder"),
            cand("fam2", "fake"),
            cand("fam3", "fake"),
        ]
        env = FakeEnv(network=network, candidates=candidates)
        _report, events = run(env)

        order = [args_id(args) for args in events.started_args if args_id(args) not in (None, "pass")]
        self.assertEqual(order[:3], ["fam1", "fam2", "fam3"])
        self.assertEqual(len(order), len(set(order)))
        self.assertTrue(any("соседи" in line for line in events.logs))

    def test_confirmed_then_failed_strategy_leaves_the_head(self) -> None:
        from blockcheck.strategy_search.ordering import order_candidates

        items = [cand("a"), cand("b", "multisplit"), cand("c", "hostfakesplit")]
        ordered = order_candidates(items, confirmed_ids=["c", "b"], failed_at={"c": 999_000.0}, now=1_000_000.0)
        self.assertEqual([item.strategy_id for item in ordered][0], "b")
        self.assertEqual([item.strategy_id for item in ordered][-1], "c")

    def test_record_results_drops_failed_from_confirmed(self) -> None:
        from unittest import mock

        from blockcheck.strategy_search import history

        store = {"strategy_history": {"k": {"confirmed": ["a", "b"], "failed": {}}}}
        with mock.patch("settings.store.update_blockcheck_settings", side_effect=lambda mutate: mutate(store)):
            history.record_results("k", confirmed=["c"], failed=["a"], now=5.0)
        entry = store["strategy_history"]["k"]
        self.assertEqual(entry["confirmed"], ["c", "b"])
        self.assertEqual(entry["failed"], {"a": 5.0})

    def test_family_search_keeps_quick_limit_without_continuation(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand(f"x{i}") for i in range(35)])
        report, _events = run(env)

        self.assertEqual(report.total_tested, 30)


class HistoryProgressTests(unittest.TestCase):
    def test_failed_strategy_stays_unconfirmed_after_json_reload(self) -> None:
        import json
        from blockcheck.strategy_search import history
        from settings import store

        history.record_results("site", confirmed=["a", "b"], failed=[], now=1.0)
        history.record_results("site", confirmed=["c"], failed=["a"], now=2.0)
        saved = json.loads(store.get_settings_path().read_text(encoding="utf-8-sig"))
        self.assertEqual(saved["blockcheck"]["strategy_history"]["site"]["confirmed"], ["c", "b"])
        store.close_settings_database()
        restored = history.load_target_history("site")
        self.assertEqual(restored.confirmed, ["c", "b"])
        self.assertEqual(restored.failed, {"a": 2.0})

    def test_failed_incremental_save_keeps_results_for_final_retry(self) -> None:
        from unittest.mock import Mock

        env = FakeEnv()
        env.record_history = Mock(side_effect=[OSError("временная ошибка записи"), None])
        engine = StrategySearch(SearchRequest(target="example.org", mode="quick"), env=env, events=FakeEvents())
        confirmed, failed = ["a"], ["b"]
        engine._save_history("site", confirmed, failed)
        self.assertEqual((confirmed, failed), (["a"], ["b"]))
        engine._save_history("site", confirmed, failed)
        self.assertEqual((confirmed, failed), ([], []))

    def test_history_is_saved_along_the_way(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand(f"x{i}") for i in range(25)])
        run(env)

        self.assertEqual([len(saved[2]) for saved in env.history_saves], [10, 10, 5])


class StopDuringStartTests(unittest.TestCase):
    def test_stop_while_winws2_starts_is_not_a_crash(self) -> None:
        events = FakeEvents()
        env = FakeEnv(network=blocked_unless(), candidates=[cand("a"), cand("b")])
        original = env.start_session

        def start_session(config_text):
            session = original(config_text)
            if session.strategy == "a":
                def start():
                    events.cancel_after_results = 0  # «Стоп» нажали, пока winws2 запускался
                    return SessionStart(False, output_tail="остановлено")

                session.start = start
            return session

        env.start_session = start_session
        report, _events = run(env, events)

        self.assertTrue(report.cancelled)
        self.assertEqual(events.results, [])
        self.assertEqual(env.recovered, 0)
        self.assertEqual(env.history_saves, [])


class TimeLeftTests(unittest.TestCase):
    def test_progress_names_the_time_left(self) -> None:
        env = FakeEnv(network=blocked_unless(), candidates=[cand(f"x{i}") for i in range(10)])
        original = env.probe_https

        def slow_probe(host, addresses):
            env.clock += 20.0  # каждая стратегия — около 20 с
            return original(host, addresses)

        env.probe_https = slow_probe
        _report, events = run(env)

        texts = [text for text in events.stage_texts if text.startswith("Проверяем")]
        self.assertNotIn("осталось", texts[0])
        self.assertTrue(any("осталось ≈ 2 мин" in text for text in texts), texts)


class HttpOnlySiteTests(unittest.TestCase):
    """Сайт без HTTPS: порт 443 молчит, обычный HTTP закрыт фильтром — подбор сам идёт по HTTP."""

    STUB = ProbeOutcome(rules.PROBE_BLOCKED, "заглушка провайдера: код 451", 40.0, "http")

    def test_http_only_site_is_searched_over_port_80(self) -> None:
        env = FakeEnv(
            network=lambda running, n: NO_CONNECT,
            candidates=[cand("tls")],
            port80_open=True,
            http=lambda running, n: OK if running == "web" else self.STUB,
        )
        env.load_candidates = lambda protocol: [cand("web")] if protocol == "tcp_http" else [cand("tls")]
        report, events = run(env, target="old-site.ru")

        self.assertEqual(report.fatal_error, "")
        self.assertEqual(report.scan_protocol, "tcp_http")
        result = events.results[0]
        self.assertEqual((result.strategy_id, result.verdict), ("web", rules.VERDICT_WORKING))
        self.assertIn("--filter-tcp=80", result.apply_lines)
        self.assertIn("--wf-tcp-out=80", result.apply_lines)
        self.assertIn("--hostlist-domains=old-site.ru", result.apply_lines)
        self.assertTrue(env.history_saves[-1][0].startswith("tcp_http|"))

    def test_port_80_answering_honestly_is_not_a_block(self) -> None:
        env = FakeEnv(
            network=lambda running, n: NO_CONNECT,
            candidates=[cand("tls")],
            port80_open=True,
            http=lambda running, n: OK,
        )
        report, events = run(env, FakeEvents(answer=False), target="old-site.ru")

        self.assertTrue(report.baseline_accessible)
        self.assertEqual(report.fatal_error, "")
        self.assertIn("без HTTPS", events.questions[0])

    def test_closed_port_80_keeps_the_address_block_explanation(self) -> None:
        env = FakeEnv(network=lambda running, n: NO_CONNECT, candidates=[cand("tls")], port80_open=False)
        report, _events = run(env)

        self.assertIn("не отвечает", report.fatal_error)

    def test_http_redirect_to_unreachable_https_is_not_an_open_site(self) -> None:
        redirect = ProbeOutcome(rules.PROBE_OK, "HTTP 301", redirect_https=True)
        env = FakeEnv(network=lambda running, n: NO_CONNECT, candidates=[cand("tls")],
                      http=lambda running, n: redirect)
        report, events = run(env)
        self.assertFalse(report.baseline_accessible)
        self.assertIn("перенаправляет на HTTPS", report.fatal_error)
        self.assertEqual(events.questions, [])
        self.assertEqual(env.sessions, [])

    def test_http_fallback_checks_other_address_when_first_port_is_closed(self) -> None:
        env = FakeEnv(network=lambda running, n: NO_CONNECT, candidates=[cand("web")])
        env.probe_http = lambda host, addresses: [NO_CONNECT, self.STUB]
        report, _events = run(env)
        self.assertEqual(report.scan_protocol, "tcp_http")
        self.assertEqual(report.fatal_error, "")
        self.assertEqual(report.total_tested, 1)


class QuicSearchTests(unittest.TestCase):
    """Сайт по TCP открыт, а QUIC режут по имени — подбор сам идёт для QUIC."""

    def test_one_lost_quic_packet_after_success_is_forgiven(self) -> None:
        # У QUIC провал — всегда тишина: одна потеря после первого успеха
        # не делает рабочую стратегию «нестабильной».
        def quic(running, number):
            if running != "qfake":
                return TIMEOUT
            return TIMEOUT if number == 1 else OK

        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("tls")], quic_cut_by_name=True, quic=quic)
        env.load_candidates = lambda protocol: [cand("qfake")] if protocol == "udp_quic" else [cand("tls")]
        _report, events = run(env, target="www.youtube.com")

        self.assertEqual(events.results[0].verdict, rules.VERDICT_WORKING)

    def test_quic_cut_by_name_is_searched_without_a_question(self) -> None:
        env = FakeEnv(
            network=lambda running, n: OK,
            candidates=[cand("tls")],
            quic_cut_by_name=True,
            quic=lambda running, n: OK if running == "qfake" else TIMEOUT,
        )
        env.load_candidates = lambda protocol: [cand("qfake")] if protocol == "udp_quic" else [cand("tls")]
        report, events = run(env, target="www.youtube.com")

        self.assertEqual(events.questions, [])
        self.assertEqual(report.scan_protocol, "udp_quic")
        self.assertFalse(report.baseline_accessible)
        result = events.results[0]
        self.assertEqual((result.strategy_id, result.verdict), ("qfake", rules.VERDICT_WORKING))
        self.assertIn("--filter-udp=443", result.apply_lines)
        self.assertIn("--payload=quic_initial", result.apply_lines)
        self.assertIn("--hostlist-domains=youtube.com", result.apply_lines)

    def test_after_tcp_strategy_quic_cut_by_name_gets_its_own(self) -> None:
        # Владелец 2026-12-20, вариант А: сайт закрыт по TCP, стратегия для TCP нашлась, а QUIC режут
        # по имени — подбор продолжается для QUIC, и в итоге обе.
        env = FakeEnv(
            network=blocked_unless("tls"),
            quic_cut_by_name=True,
            quic=lambda running, n: OK if running == "qfake" else TIMEOUT,
        )
        env.load_candidates = lambda protocol: [cand("qfake"), cand("qdead")] if protocol == "udp_quic" else [cand("tls")]
        report, events = run(env, target="www.youtube.com")

        self.assertEqual(report.scan_protocol, "tcp_https")
        self.assertEqual(report.quic_state, "cut")
        found = {(r.strategy_id, r.scan_protocol) for r in report.working_strategies}
        self.assertEqual(found, {("tls", "tcp_https"), ("qfake", "udp_quic")})
        quic = next(r for r in report.working_strategies if r.scan_protocol == "udp_quic")
        self.assertIn("--payload=quic_initial", quic.apply_lines)
        self.assertTrue(any(key.startswith("udp_quic") for key, _ok, _bad in env.history_saves))

    def test_after_tcp_strategy_free_quic_is_left_alone(self) -> None:
        env = FakeEnv(network=blocked_unless("tls"), candidates=[cand("tls")], quic_cut_by_name=False)
        report, _events = run(env, target="www.youtube.com")

        self.assertEqual(report.quic_state, "free")
        self.assertEqual([r.scan_protocol for r in report.working_strategies], ["tcp_https"])

    def test_combined_tcp_and_quic_stay_within_the_mode_budget(self):
        for mode, budget in (("quick", 30), ("standard", 80), ("smart", 5)):
            with self.subTest(mode=mode):
                env = FakeEnv(network=blocked_unless("x0"), quic_cut_by_name=True,
                              candidates=[cand(f"x{i}") for i in range(100)], quic=lambda *args: TIMEOUT)
                report, events = run(env, mode=mode)
                self.assertLessEqual(report.total_tested, budget)
                protocols = {r.scan_protocol for r in events.results}
                if mode == "smart":
                    self.assertEqual(protocols, {"tcp_https"})
                    self.assertEqual(report.total_tested, 1)
                else:
                    self.assertEqual(protocols, {"tcp_https", "udp_quic"})
                    self.assertEqual(report.total_tested, budget)

    def test_quic_that_works_leaves_the_usual_question(self) -> None:
        env = FakeEnv(network=lambda running, n: OK, candidates=[cand("tls")], quic_cut_by_name=False)
        report, events = run(env, FakeEvents(answer=False))

        self.assertEqual(len(events.questions), 1)
        self.assertTrue(report.baseline_accessible)
        self.assertEqual(report.scan_protocol, "tcp_https")

    def test_protocol_switch_preserves_mode_budget(self) -> None:
        for protocol in ("tcp_http", "udp_quic"):
            for mode, limit in (("smart", 5), ("quick", 30), ("standard", 80)):
                with self.subTest(protocol=protocol, mode=mode):
                    env = FakeEnv(
                        network=lambda running, n: NO_CONNECT if protocol == "tcp_http" else OK,
                        candidates=[cand(f"x{i}") for i in range(100)],
                        http=lambda running, n: RESET,
                        quic_cut_by_name=protocol == "udp_quic",
                        quic=lambda running, n: TIMEOUT,
                    )
                    report, _events = run(env, mode=mode)
                    self.assertEqual(report.scan_protocol, protocol)
                    self.assertEqual(report.total_tested, limit)
                    self.assertTrue(all(saved[0].startswith(protocol + "|") for saved in env.history_saves))
