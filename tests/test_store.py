import sqlite3
from pathlib import Path

import pytest

from kintel import store
from kintel.store import Window, counted, escape, in_quotes, to_number


@pytest.mark.parametrize(
    "home, folder", [(None, ".local/share/kintel"), ("", ".local/share/kintel"), ("~/data", "data")]
)
def test_kintel_home_wins_over_the_default_folder(monkeypatch, home, folder):
    monkeypatch.delenv("KINTEL_HOME", raising=False)
    if home is not None:
        monkeypatch.setenv("KINTEL_HOME", home)
    assert store.data_folder() == (Path.home() / folder).resolve()


def test_a_store_opens_again_with_its_rows_and_refuses_a_row_without_its_parent(db):
    with db:
        db.execute("INSERT INTO topics (id, comp, first_seen) VALUES (1, 'comp', 't')")
    again = store.connect()
    assert again.execute("SELECT comp FROM topics").fetchone()["comp"] == "comp"
    with pytest.raises(sqlite3.IntegrityError):
        again.execute("INSERT INTO messages (id, topic_id, first_seen) VALUES (1, 99, 't')")


def test_a_new_data_folder_is_private(tmp_path, monkeypatch):
    monkeypatch.setenv("KINTEL_HOME", str(tmp_path / "new"))
    store.connect()
    assert (tmp_path / "new").stat().st_mode & 0o777 == 0o700


def test_text_is_stored_without_the_characters_that_nobody_can_see(db):
    seen = "caf\u00e9 \U0001f600\ttab\nline"
    unseen = "\0\x1b\x9b\u202e\u2066\ud83d\U000e0041"
    assert db.execute("SELECT ?", (unseen.join(seen),)).fetchone()[0] == seen


def test_the_first_window_is_three_days_and_the_next_starts_where_the_finished_one_ended(db, set_time):
    set_time("2026-03-12T06:00:00")
    assert store.open_window(db, "comp") == Window("2026-03-09T06:00:00", "2026-03-12T06:00:00")
    set_time("2026-03-12T07:00:00")
    first = store.open_window(db, "comp")
    assert first == Window("2026-03-09T07:00:00", "2026-03-12T07:00:00")
    assert db.execute("SELECT COUNT(*) FROM catchups").fetchone()[0] == 1
    assert store.close_window(db, "comp") == first
    with pytest.raises(ValueError, match="no session is open for comp; run collect first"):
        store.pending_window(db, "comp")
    set_time("2026-03-13T06:00:00")
    later = Window("2026-03-12T07:00:00", "2026-03-13T06:00:00", previous="2026-03-09T07:00:00")
    assert store.open_window(db, "comp") == later == store.pending_window(db, "comp")


def test_closing_one_competitions_session_leaves_anothers_open(db, set_time):
    set_time("2026-03-12T06:00:00")
    window = store.open_window(db, "comp")
    store.open_window(db, "sister")
    store.close_window(db, "sister")
    assert store.pending_window(db, "comp") == window


@pytest.mark.parametrize(
    "value, number",
    [("3.4", 3.4), (7, 7), ("", None), (None, None), ("nan", None), (10**400, None), (True, None), ([3.4], None)],
)
def test_only_a_finite_number_is_a_number(value, number):
    assert to_number(value) == number


def test_one_thing_has_no_plural():
    assert [counted(n, "place") for n in (0, 1, 1200)] == ["0 places", "1 place", "1,200 places"]


@pytest.mark.parametrize(
    "text, escaped",
    [
        ("Copper Finch_2", "Copper Finch_2"),
        (7, "7"),
        ("A | B", "A \\| B"),
        ("[win](http://x) `rm` <img>", "\\[win\\](http://x) \\`rm\\` \\<img>"),
        ("two\n# lines\\", "two # lines\\\\"),
    ],
)
def test_a_name_stays_in_its_table_cell_and_makes_no_link_code_or_html(text, escaped):
    assert escape(text) == escaped


def test_a_name_cannot_close_its_quotes():
    assert in_quotes('Eve", host') == '"Eve\', host"'
