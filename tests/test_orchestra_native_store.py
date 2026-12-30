"""SQLite, которую используют вместе интерфейс выбора и winws2. Все файлы находятся во временной папке."""

from __future__ import annotations

import os
import sqlite3
from contextlib import closing
from dataclasses import replace

import pytest

from orchestra import native_store
from orchestra.public import NativeMonitor, NativeStatus, SiteChoice, clear_learned, read_status, set_pinned

# Схема создаётся только в тесте. В поставке она принадлежит движку.
_SCHEMA = """
    CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT);
    INSERT INTO meta VALUES('schema_version','1');
    CREATE TABLE strategy(pool TEXT, id TEXT, tier INTEGER, PRIMARY KEY(pool, id));
    CREATE TABLE strategy_stat(pool TEXT, id TEXT, ok REAL, fail REAL, t REAL, PRIMARY KEY(pool, id));
    CREATE TABLE host_stat(pool TEXT, host TEXT, id TEXT, ok REAL, fail REAL, t REAL, PRIMARY KEY(pool, host, id));
    CREATE TABLE host_lock(pool TEXT, host TEXT, id TEXT, t REAL, PRIMARY KEY(pool, host));
    CREATE TABLE user_block(pool TEXT, host TEXT, id TEXT, PRIMARY KEY(pool, host, id));
    CREATE TABLE user_lock(pool TEXT, host TEXT, id TEXT, PRIMARY KEY(pool, host));
    INSERT INTO strategy VALUES ('tls','pass',0),('tls','a',0),('tls','b',0);
    INSERT INTO host_stat VALUES
        ('tls','example.org','a',1,5,0), ('tls','example.org','b',5,0,0),
        ('tls','img.example.org','pass',4,0,0), ('tls','img.example.org','a',2,1,1),
        ('tls','example.org#6','b',4.499,0.499,0),
        ('http','example.org','a',2,2,0), ('http','example.org','b',3,3,0),
        ('tls','no.test','b',0,2,0), ('tls','old.test','a',0.1,0.1,0);
    INSERT INTO host_lock VALUES ('tls','example.org','a',0), ('tls','img.example.org','a',0);
    INSERT INTO user_lock VALUES ('tls','example.org','b');
    INSERT INTO user_block VALUES ('tls','example.org','bad');
    INSERT INTO strategy_stat VALUES ('tls','b',5,0,0);
"""


def test_direct_observations_only_come_from_tls_pass(database, tmp_path):
    assert native_store.direct_history(tmp_path) == [("img.example.org", "pass", 4, 0)]


@pytest.fixture
def database(tmp_path):
    path = tmp_path / "user/orchestra/orchestra.sqlite"
    path.parent.mkdir(parents=True)
    with closing(sqlite3.connect(path)) as con:
        con.execute("PRAGMA synchronous=OFF")
        con.executescript(_SCHEMA)
    return path


def test_empty_state_does_not_create_any_files(tmp_path):
    assert read_status(tmp_path) == NativeStatus()
    with pytest.raises(RuntimeError, match="не создана"):
        clear_learned(tmp_path, is_running=lambda: False)
    assert not (tmp_path / "user").exists()


def test_priority_rounding_and_ipv6(tmp_path, database):
    before = database.read_bytes()
    state = read_status(tmp_path)
    assert state.sites == 5 and state.locked == 2
    assert state.choice_for("www.EXAMPLE.org.") == SiteChoice("example.org", "tls", "b", True, True, 5, 0)
    assert state.choice_for("cdn.img.example.org") == SiteChoice("img.example.org", "tls", "a", False, True, 2, 1)
    assert state.choice_for("example.org", "http") == SiteChoice("example.org", "http", "b", False, False, 3, 3)
    assert state.choice_for("img.example.org", ipv6=True) == SiteChoice("example.org#6", "tls", "b", False, False, 4, 0)
    assert state.choice_for("example.org#6") == state.choice_for("example.org", ipv6=True)
    assert state.choice_for("notexample.org") is None
    assert state.choice_for("example.org.example.test") is None
    assert state.choice_for("old.test") is None
    assert state.choice_for("no.test", ipv6=True) is None
    assert state.choice_for("no.test").successes == 0
    assert database.read_bytes() == before


def test_reading_does_not_interfere_with_a_running_writer(tmp_path, database):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("BEGIN IMMEDIATE")
        writer.execute("DELETE FROM user_lock")
        assert read_status(tmp_path).choice_for("example.org").manual
        writer.commit()
        assert not read_status(tmp_path).choice_for("example.org").manual


def test_manual_lock_uses_existing_engine_row_and_can_be_removed(tmp_path, database, monkeypatch):
    from orchestra import _config

    monkeypatch.setattr(_config, "has_strategy", lambda root, pool, name: name in {"a", "b"})
    chosen = read_status(tmp_path).choice_for("img.example.org")
    set_pinned(tmp_path, chosen, True, is_running=lambda: False)
    pinned = read_status(tmp_path).choice_for(chosen.host)
    assert pinned == replace(chosen, manual=True)
    set_pinned(tmp_path, pinned, False, is_running=lambda: False)
    learned = read_status(tmp_path).choice_for(chosen.host)
    assert learned.strategy == "pass" and not learned.locked and not learned.manual
    with pytest.raises(ValueError, match="изменился"):
        set_pinned(tmp_path, pinned, False, is_running=lambda: False)
    with pytest.raises(ValueError, match="изменился"):
        set_pinned(tmp_path, chosen, True, is_running=lambda: False)
    with pytest.raises(ValueError, match="не сработал"):
        set_pinned(tmp_path, read_status(tmp_path).choice_for("no.test"), True, is_running=lambda: False)
    with pytest.raises(ValueError, match="каталоге"):
        set_pinned(tmp_path, replace(chosen, strategy="bad"), True, is_running=lambda: False)


def test_running_engine_or_monitor_refuses_edits(tmp_path, database):
    before = database.read_bytes()
    choice = read_status(tmp_path).choice_for("example.org")
    with pytest.raises(RuntimeError, match="остановите"):
        set_pinned(tmp_path, choice, False, is_running=lambda: True)
    with pytest.raises(RuntimeError, match="остановите"):
        clear_learned(tmp_path, is_running=lambda: True)
    monitor = NativeMonitor(tmp_path)
    monitor.start()
    try:
        monitor.start()
        with pytest.raises(RuntimeError, match="остановите"):
            clear_learned(tmp_path, is_running=lambda: False)
        with pytest.raises(RuntimeError, match="уже запущено"):
            NativeMonitor(tmp_path).start()
    finally:
        monitor.stop()
        monitor.stop()
    assert database.read_bytes() == before
    assert not native_store.RUNNING


def test_clear_learned_keeps_pins_bans_and_catalog(tmp_path, database):
    clear_learned(tmp_path, is_running=lambda: False)
    assert read_status(tmp_path).choices == (SiteChoice("example.org", "tls", "b", True, True),)
    with closing(sqlite3.connect(database)) as con:
        assert con.execute("SELECT id FROM user_block").fetchall() == [("bad",)]
        assert con.execute("SELECT COUNT(*) FROM strategy").fetchone() == (3,)
        for table in ("host_stat", "host_lock", "strategy_stat"):
            assert con.execute(f"SELECT COUNT(*) FROM {table}").fetchone() == (0,)


def test_undo_restores_only_learning_and_keeps_new_manual_pins(tmp_path, database):
    with closing(sqlite3.connect(database)) as con:
        before = {table: con.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall()
                  for table in ("host_stat", "host_lock", "strategy_stat")}
    assert not read_status(tmp_path).can_undo_reset
    clear_learned(tmp_path, is_running=lambda: False)
    with closing(sqlite3.connect(database)) as con, con:
        con.execute("DELETE FROM user_lock")
        con.execute("DELETE FROM user_block")
    assert read_status(tmp_path).can_undo_reset and not read_status(tmp_path).sites
    with closing(sqlite3.connect(database)) as con, con:
        con.execute("INSERT INTO user_lock VALUES ('tls','new.test','pass')")
    native_store.undo_reset(tmp_path, is_running=lambda: False)
    assert not read_status(tmp_path).can_undo_reset
    with closing(sqlite3.connect(database)) as con:
        for table, rows in before.items():
            assert con.execute(f"SELECT * FROM {table} ORDER BY 1,2,3").fetchall() == rows
        assert con.execute("SELECT * FROM user_lock").fetchall() == [("tls", "new.test", "pass")]
        assert not con.execute("SELECT * FROM user_block").fetchall()


def test_undo_never_replaces_new_learning_or_edits_a_live_database(tmp_path, database):
    clear_learned(tmp_path, is_running=lambda: False)
    assert read_status(tmp_path).can_undo_reset
    with pytest.raises(RuntimeError, match="остановите"):
        native_store.undo_reset(tmp_path, is_running=lambda: True)
    with closing(sqlite3.connect(database)) as con, con:
        con.execute("INSERT INTO strategy_stat VALUES ('tls','new',1,0,9)")
    assert not read_status(tmp_path).can_undo_reset
    with pytest.raises(RuntimeError, match="новые результаты"):
        native_store.undo_reset(tmp_path, is_running=lambda: False)
    with closing(sqlite3.connect(database)) as con:
        assert con.execute("SELECT id FROM strategy_stat").fetchall() == [("new",)]
        assert not con.execute("SELECT * FROM host_stat").fetchall()


@pytest.mark.parametrize("damage", ["missing", "corrupt", "schema", "sidecar", "link"])
def test_undo_is_atomic_if_the_snapshot_is_unusable(tmp_path, database, damage):
    clear_learned(tmp_path, is_running=lambda: False)
    copy = database.with_name(native_store.BEFORE_RESET)
    if damage == "schema":
        with closing(sqlite3.connect(copy)) as con, con:
            con.execute("ALTER TABLE strategy_stat ADD COLUMN unknown_column INTEGER")
    elif damage == "missing":
        copy.unlink()
    elif damage == "corrupt":
        copy.write_bytes(b"broken")
    elif damage == "sidecar":
        copy.with_suffix(".sqlite-wal").touch()
    elif damage == "link":
        os.link(copy, tmp_path / "copy.sqlite")
    with pytest.raises(RuntimeError):
        native_store.undo_reset(tmp_path, is_running=lambda: False)
    with closing(sqlite3.connect(database)) as con:
        for table in ("host_stat", "host_lock", "strategy_stat"):
            assert not con.execute(f"SELECT * FROM {table}").fetchall()
        assert con.execute("SELECT id FROM user_lock").fetchall() == [("b",)]


def test_reset_includes_committed_wal_and_preserves_backup_after_empty_reset(tmp_path, database):
    with closing(sqlite3.connect(database)) as writer:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("INSERT INTO host_stat VALUES ('tls','new.example','a',5,0,0)")
        writer.commit()
        clear_learned(tmp_path, is_running=lambda: False)
    copy = database.with_name(native_store.BEFORE_RESET)
    snapshot = copy.read_bytes()
    clear_learned(tmp_path, is_running=lambda: False)
    assert snapshot == copy.read_bytes()
    with closing(sqlite3.connect(copy.as_uri() + "?mode=ro", uri=True)) as con:
        assert con.execute("PRAGMA quick_check").fetchone() == ("ok",)
        assert con.execute("SELECT id FROM host_stat WHERE host='new.example'").fetchall() == [("a",)]
        assert con.execute("SELECT id FROM user_lock").fetchall() == [("b",)]
        assert con.execute("SELECT id FROM user_block").fetchall() == [("bad",)]


def test_failed_backup_does_not_clear_choices_or_overwrite_previous_copy(tmp_path, database, monkeypatch):
    before = read_status(tmp_path)
    copy = database.with_name(native_store.BEFORE_RESET)
    copy.write_bytes(b"previous")

    def locked(source, destination):
        raise PermissionError("locked")

    with monkeypatch.context() as scoped:
        scoped.setattr(native_store.os, "replace", locked)
        with pytest.raises(RuntimeError, match="копию"):
            clear_learned(tmp_path, is_running=lambda: False)
    assert read_status(tmp_path) == before
    assert copy.read_bytes() == b"previous"
    assert not list(database.parent.glob(".before-reset-*"))


def test_clear_is_atomic_on_error(tmp_path, database):
    with closing(sqlite3.connect(database)) as con:
        con.execute("CREATE TRIGGER stop_delete BEFORE DELETE ON host_lock BEGIN SELECT RAISE(FAIL, 'stop'); END")
    before = read_status(tmp_path)
    with pytest.raises(RuntimeError):
        clear_learned(tmp_path, is_running=lambda: False)
    assert read_status(tmp_path) == before


def test_rejects_foreign_or_broken_databases(tmp_path, database):
    with closing(sqlite3.connect(database)) as con, con:
        con.execute("UPDATE meta SET value='2'")
    for content in (database.read_bytes(), b"broken file"):
        database.write_bytes(content)
        with pytest.raises(RuntimeError):
            clear_learned(tmp_path, is_running=lambda: False)
        with pytest.raises(RuntimeError):
            read_status(tmp_path)
        assert database.read_bytes() == content


@pytest.mark.parametrize("filename", ["orchestra.sqlite", "orchestra.sqlite-wal", "orchestra.sqlite-shm", "events.jsonl"])
def test_a_link_to_an_unrelated_file_is_never_touched(tmp_path, database, filename):
    other = tmp_path / "сторонний файл.txt"
    other.write_bytes(b"untouched")
    target = database.with_name(filename)
    target.unlink(missing_ok=True)
    os.link(other, target)
    before = database.read_bytes()
    with pytest.raises(ValueError, match="Недопустимый"):
        clear_learned(tmp_path, is_running=lambda: False)
    with pytest.raises(ValueError, match="Недопустимый"):
        NativeMonitor(tmp_path).start()
    assert other.read_bytes() == b"untouched"
    assert database.read_bytes() == before


def test_invalid_root_never_falls_back_to_the_current_directory(tmp_path):
    with pytest.raises(ValueError):
        clear_learned("", is_running=lambda: False)
    with pytest.raises(ValueError):
        clear_learned(tmp_path.anchor, is_running=lambda: False)
