"""Программа просит Windows прочитать подключённые библиотеки в фоне."""

from main import read_ahead


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds


def _reader(loaded, asked, clock, answer=True):
    def prefetch(start, size):
        asked.append((clock.now, start, size))
        clock.now += 0.01
        return answer

    return read_ahead.ReadAhead(lambda: [(start, size) for at, start, size in loaded if at <= clock.now], prefetch, clock, clock.sleep)


def test_every_file_is_asked_once_and_soon_after_it_is_loaded():
    clock, asked = _Clock(), []
    loaded = [(0.0, 0x1000, 93 << 20), (0.4, 0x2000, 5 << 20), (6.0, 0x3000, 1 << 20)]
    reader = _reader(loaded, asked, clock)
    reader.run()
    assert [start for _at, start, _size in asked] == [0x1000, 0x2000, 0x3000]
    assert all(when - at <= 0.2 for (when, _s, _n), (at, _s2, _n2) in zip(asked, loaded))
    assert reader.files == 3 and reader.total_bytes == 99 << 20 and round(reader.spent_s, 2) == 0.03


def test_it_ends_when_nothing_is_loaded_any_more():
    clock, asked = _Clock(), []
    _reader([(0.0, 0x1000, 10)], asked, clock).run()
    assert read_ahead.QUIET_S <= clock.now < read_ahead.QUIET_S + 1

    clock, asked = _Clock(), []  # файлы идут без конца: предел всё равно есть
    _reader([(at / 2, at + 1, 10) for at in range(1000)], asked, clock).run()
    assert clock.now < read_ahead.LONGEST_S + 1


def test_a_refusal_is_counted_and_not_repeated():
    clock, asked = _Clock(), []
    reader = _reader([(0.0, 0x1000, 10)], asked, clock, answer=False)
    reader.run()
    assert len(asked) == 1 and reader.files == 0 and reader.refused == 1


def test_no_reading_when_memory_is_short(monkeypatch):
    from utils import windows_working_set

    calls = []
    monkeypatch.setattr(read_ahead, "_windows_calls", lambda: calls.append(True))
    for free in (None, 300 << 20, 4 << 30):
        monkeypatch.setattr(windows_working_set, "available_physical_bytes", lambda free=free: free)
        read_ahead._work()
    assert calls == [True]


def test_source_launch_does_not_read_python_modules(monkeypatch):
    calls = []
    monkeypatch.setattr("config.runtime_layout.is_packaged_runtime", lambda: False)
    monkeypatch.setattr(read_ahead.threading, "Thread", lambda **kwargs: calls.append(kwargs))
    read_ahead.start_read_ahead()
    assert not calls


def test_both_spellings_of_the_program_folder_are_ours():
    def own(name: str) -> bool:
        return read_ahead.is_own_file(name, "c:\\program files\\net67\\_internal\\", lambda path: path.replace(
            "PROGRA~1", "Program Files").replace("_INTER~1", "_internal"))

    assert own("C:\\Program Files\\net67\\_internal\\net67.exe")
    assert own("C:\\PROGRA~1\\net67\\_INTER~1\\libcrypto-3.dll")
    assert own("C:\\Program Files\\net67\\_INTER~1\\PyQt6\\QtCore.pyd")
    assert not own("C:\\Windows\\System32\\ntdll.dll")
    assert not own("C:\\Program Files\\net67\\_internal.bak\\QtCore.dll")
    assert not own("C:\\PROGRA~1\\Other\\x.dll")
