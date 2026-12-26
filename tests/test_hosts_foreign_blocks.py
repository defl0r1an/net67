from hosts import foreign_blocks as fb


def test_distinguishes_foreign_sinks_and_managed_entries(tmp_path):
    (tmp_path / "russia-blacklist.txt").write_text("example.com\n# example.org\n", encoding="utf-8")
    (tmp_path / "porn.txt").write_text("*.example.net\n", encoding="utf-8")
    text = """# >>> net67:hosts managed begin >>>
0.0.0.0 net.example.com
# <<< net67:hosts managed end <<<
# AG_UNLOCKER_HOSTS_BEGIN abc
127.0.0.1 ag.example.com
# AG_UNLOCKER_HOSTS_END
# --- Telegram Proxy (auto-managed by Zapret 2 GUI) ---
0.0.0.0 tg.example.com

127.0.0.1 localhost Example.Com. ignored.example.org # comment
::1 cdn.example.net example.com
1.2.3.4 ok.example.net
0.0.0.0 notexample.com
"""
    sinks = fb.scan(read=lambda: text, list_dirs=[tmp_path])
    assert sinks == [fb.Sink(10, "127.0.0.1", "example.com"), fb.Sink(11, "::1", "cdn.example.net")]


def test_empty_hosts_skips_loading_lists(monkeypatch):
    monkeypatch.setattr(fb, "list_matcher", lambda dirs: 1 / 0)
    assert fb.scan(read=lambda: "127.0.0.1 localhost\n") == []


def test_advisory_only_shows_line_numbers(monkeypatch):
    monkeypatch.setattr(fb, "scan", lambda: [fb.Sink(13, "::1", "hidden.example")])
    note = fb.startup_notification()
    assert "13" in note["content"] and "hidden.example" not in str(note)
    assert not note.get("actions")
