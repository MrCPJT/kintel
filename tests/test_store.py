import sqlite3
from pathlib import Path

import pytest

from kintel import store
from kintel.store import Hosts, Window, connect, counted, escape


def test_kintel_home_wins_over_the_default(tmp_path):
    assert store.data_folder({"KINTEL_HOME": str(tmp_path / "store")}) == (tmp_path / "store").resolve()
    assert store.data_folder({"KINTEL_HOME": "~/store"}) == (Path.home() / "store").resolve()


def test_the_data_folder_is_never_beside_the_code():
    assert store.data_folder({}) == Path.home() / ".local" / "share" / "kintel"
    assert store.data_folder({"KINTEL_HOME": ""}) == Path.home() / ".local" / "share" / "kintel"


def test_connect_applies_the_schema_and_reopens_an_existing_store(tmp_path):
    path = tmp_path / "new" / "store.db"
    first = connect(path)
    first.execute("INSERT INTO topics (id, comp, first_seen) VALUES (1, 'comp', 't')")
    first.commit()
    assert connect(path).execute("SELECT comp FROM topics").fetchone()["comp"] == "comp"


def test_connect_enforces_foreign_keys(tmp_path):
    con = connect(tmp_path / "store.db")
    with pytest.raises(sqlite3.IntegrityError):
        con.execute("INSERT INTO messages (id, topic_id, first_seen) VALUES (1, 99, 't')")


def test_hosts_are_the_authors_of_the_competitions_pinned_topics(tmp_path):
    con = connect(tmp_path / "store.db")
    con.executemany("INSERT INTO topics (id, comp, author_name, is_sticky, first_seen) VALUES (?, ?, ?, ?, 't')",
                    [(1, "comp", "Host H", 1), (2, "comp", "Alice", 0), (3, "comp", None, 1), (4, "other", "Elsewhere", 1)])
    assert _wrote(con, ("Host H", None), ("Alice", None), ("Elsewhere", None), (None, None)) == [True, False, False, False]


def _wrote(con, *authors):
    return [Hosts(con, "comp").wrote({"author_name": name, "author_username": username}) for name, username in authors]


def test_a_host_with_a_username_is_not_known_by_a_display_name_that_anyone_can_take(tmp_path):
    con = connect(tmp_path / "store.db")
    con.executemany("INSERT INTO topics (id, comp, author_name, author_username, is_sticky, first_seen) VALUES (?, 'comp', ?, ?, 1, 't')",
                    [(1, "Host H", "hosth"), (2, "Host H", None), (3, "Second Host", None)])
    assert _wrote(con, ("Host H", "hosth"), ("Renamed", "hosth"), ("Host H", "impostor"), ("Host H", None), ("hosth", None)) == [
        True, True, False, False, False]
    assert _wrote(con, ("Second Host", None), ("Second Host", "second")) == [True, True]


def _open(con, monkeypatch, now, comp="comp"):
    monkeypatch.setattr(store, "utc_now", lambda: now)
    return store.open_window(con, comp)


def test_the_first_window_is_three_days_and_the_next_starts_where_the_finished_one_ended(tmp_path, monkeypatch):
    con = connect(tmp_path / "store.db")
    assert _open(con, monkeypatch, "2026-03-12T06:00:00") == Window("2026-03-09T06:00:00", "2026-03-12T06:00:00")
    assert _open(con, monkeypatch, "2026-03-12T07:00:00") == Window("2026-03-09T07:00:00", "2026-03-12T07:00:00")
    assert con.execute("SELECT COUNT(*) FROM catchups").fetchone()[0] == 1
    assert store.finish(con, "comp") == "2026-03-12T07:00:00"
    with pytest.raises(ValueError, match="no session is open for comp"):
        store.finish(con, "comp")
    later = Window("2026-03-12T07:00:00", "2026-03-13T06:00:00", "2026-03-09T07:00:00")
    assert _open(con, monkeypatch, "2026-03-13T06:00:00") == later == store.pending_window(con, "comp")


def test_finishing_one_competitions_session_leaves_anothers_open(tmp_path, monkeypatch):
    con = connect(tmp_path / "store.db")
    window = _open(con, monkeypatch, "2026-03-12T06:00:00")
    _open(con, monkeypatch, "2026-03-12T06:00:00", comp="sister")
    store.finish(con, "sister")
    assert store.pending_window(con, "comp") == window


def test_counted_gives_one_thing_no_plural():
    assert [counted(n, "place") for n in (0, 1, 1200)] == ["0 places", "1 place", "1,200 places"]


def test_escape_keeps_a_name_inside_its_table_cell_and_free_of_links_code_and_html():
    assert escape("A | B") == "A \\| B"
    assert escape("[win](http://x) `rm` <img>") == "\\[win\\](http://x) \\`rm\\` \\<img>"
    assert escape("two\n# lines\\") == "two # lines\\\\"


def test_escape_leaves_an_ordinary_name_alone_and_accepts_a_team_id():
    assert escape("Copper Finch_2") == "Copper Finch_2"
    assert escape(7) == "7"
