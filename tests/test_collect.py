import json
import logging
import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace as Obj

import pytest

from kintel import collect
from kintel.collect import block_hash, decompose, split_blocks, thread_rows
from kintel.store import Hosts, connect

NOW = "2026-05-20T12:00:00"


@pytest.fixture
def con(tmp_path, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    monkeypatch.setattr(collect, "utc_now", lambda: NOW)
    return connect(tmp_path / "store.db")


def _session(con, since, until, done="t"):
    con.execute("INSERT INTO catchups (comp, since, until, done_at) VALUES ('comp', ?, ?, ?)", (since, until, done))


def _topic(id, posted, last=None, sticky=False, comments=0, author="opener"):
    return Obj(id=id, title=f"T{id}", author_name=author, post_date=posted, last_comment_post_date=last,
               comment_count=comments, is_sticky=sticky)


def test_only_pinned_and_recent_topics_are_stored_and_the_rest_are_counted_in_the_log(con, caplog):
    old, new = datetime(2026, 1, 1), datetime(2026, 5, 19)
    listing = [_topic(1, old, sticky=True), _topic(2, old, new), _topic(3, new), _topic(4, old, old), _topic(5, old)]
    client = Obj(topics=lambda comp: listing)
    assert collect.collect_topics(con, client, "comp") == {1, 2, 3}
    assert [r[0] for r in con.execute("SELECT id FROM topics ORDER BY id")] == [1, 2, 3]
    assert "topics: 5 listed" in caplog.text
    assert "topics: left out 2 topics with no activity since 2026-05-17T12:00:00" in caplog.text


def test_a_stored_topic_is_updated_when_it_is_unpinned_and_quiet(con):
    old = datetime(2026, 1, 1)
    collect.collect_topics(con, Obj(topics=lambda comp: [_topic(1, old, sticky=True)]), "comp")
    con.execute("UPDATE topics SET thread_fetched_at = ?", (NOW,))
    assert collect.collect_topics(con, Obj(topics=lambda comp: [_topic(1, old)]), "comp") == set()
    assert con.execute("SELECT is_sticky FROM topics").fetchone()[0] == 0


def test_topics_are_due_from_where_the_window_opens_or_later_from_where_the_last_finished_one_opened(con):
    listing = [_topic(day, datetime(2026, 1, 1), datetime(2026, 5, day)) for day in (9, 12, 14, 18)]
    client = Obj(topics=lambda comp: listing)
    _session(con, "2026-05-10T00:00:00", "2026-05-13T00:00:00", done=None)
    assert collect.collect_topics(con, client, "comp") == {18}
    _session(con, "2026-05-10T00:00:00", "2026-05-13T00:00:00")
    assert collect.collect_topics(con, client, "comp") == {12, 14, 18}
    new_from = dict(con.execute("SELECT id, new_from FROM topics").fetchall())
    assert new_from == {12: "2026-05-10T00:00:00", 14: "2026-05-10T00:00:00", 18: "2026-05-17T12:00:00"}


def test_a_topic_deleted_before_it_could_be_read_no_longer_counts_as_unread(con):
    _stored_topics(con, (1, 0, 0, None, None, None), (2, 0, 0, None, None, None))
    collect.collect_topics(con, Obj(topics=lambda comp: [_topic(2, T0)]), "comp")
    assert [r[0] for r in con.execute("SELECT thread_fetched_at FROM topics ORDER BY id")] == [NOW, None]


class ThreadClient:
    def __init__(self, broken=()):
        self.broken, self.asked = broken, []

    def topic_messages(self, comp, topic_id):
        self.asked.append(topic_id)
        if topic_id in self.broken:
            raise RuntimeError("503")
        return [_message(topic_id * 10, 0)]

    def topic_show(self, topic_id):
        return Obj(id=topic_id, author_name="Opener", author_url="/opener", post_date=T0), []


T0 = datetime(2026, 5, 1, 12, 0, 0)


def _message(id, minutes, replies=(), markdown="hello"):
    return Obj(id=id, post_date=T0 + timedelta(minutes=minutes), is_deleted=False, raw_markdown=markdown,
               content=f"<p>m{id}</p>", replies=list(replies))


def _comment(id, author, replies=(), url=""):
    return Obj(id=id, author_name=author, author_url=url, replies=list(replies))


def _stored_topics(con, *rows):
    con.executemany("INSERT INTO topics (id, comp, is_sticky, comment_count, post_date, last_comment_date, thread_fetched_at, "
                    "thread_comment_count, first_seen) VALUES (?, 'comp', ?, ?, '2026-01-01', ?, ?, ?, 't')", rows)


def test_threads_are_read_only_when_new_or_changed(con, caplog):
    _stored_topics(con, (1, 0, 0, "2026-05-01T09:00:00", None, None),
                   (2, 0, 3, "2026-05-01T10:00:00", "2026-05-02T00:00:00", 3),
                   (3, 0, 4, "2026-05-01T10:00:00", "2026-05-02T00:00:00", 3),
                   (4, 0, 3, "2026-05-03T10:00:00", "2026-05-02T00:00:00", 3))
    client = ThreadClient()
    collect.collect_threads(con, client, "comp", {1, 2, 3, 4})
    assert client.asked == [1, 3, 4]
    assert "threads: 3 to read, at least 9 requests" in caplog.text
    row = con.execute("SELECT author_name, author_username, markdown, first_seen FROM messages WHERE id = 10").fetchone()
    assert tuple(row) == ("Opener", "opener", "hello", NOW)
    assert con.execute("SELECT author_username FROM topics WHERE id = 1").fetchone()[0] == "opener"
    collect.collect_threads(con, client, "comp", {1, 2, 3, 4})
    assert client.asked == [1, 3, 4]


def test_a_hosts_reply_is_known_by_display_name_although_the_listing_gives_the_username(con):
    client = ThreadClient()
    client.topics = lambda comp: [_topic(1, T0, sticky=True, author="opener")]
    for _ in range(2):
        collect.collect_threads(con, client, "comp", collect.collect_topics(con, client, "comp"))
        assert Hosts(con, "comp").wrote({"author_name": "Opener", "author_username": None})


def test_a_thread_that_is_not_due_is_not_read(con):
    _stored_topics(con, (1, 0, 5, "2026-04-01T00:00:00", "2026-03-01T00:00:00", 4), (2, 1, 5, "2026-04-01T00:00:00", None, None))
    client = ThreadClient()
    collect.collect_threads(con, client, "comp", {2})
    assert client.asked == [2]


def test_a_thread_that_fails_is_reported_and_stays_due_until_it_is_read(con, caplog):
    _stored_topics(con, (1, 0, 0, None, "2026-01-02T00:00:00", 0))
    old, client = datetime(2026, 1, 1), ThreadClient(broken={1, 2})
    listing = Obj(topics=lambda comp: [_topic(1, old, old, comments=1), _topic(2, old, old)])

    def run():
        due = collect.collect_topics(con, listing, "comp")
        collect.collect_threads(con, client, "comp", due)
        return due

    _session(con, "2025-12-01T00:00:00", "2025-12-04T00:00:00")
    assert run() == {1, 2}
    assert "threads: 2 of 2 could not be read; run the command again to retry them" in caplog.text
    _session(con, "2026-05-01T00:00:00", "2026-05-04T00:00:00")
    assert run() == {1, 2}
    client.broken = ()
    assert run() == {1, 2}
    assert run() == set()


def test_a_thread_read_again_takes_edits_and_deletions_and_keeps_when_it_was_first_seen(con, monkeypatch):
    _stored_topics(con, (9, 0, 2, "2026-05-01T09:00:00", None, None))
    tree, authors = [_message(1, 0), _message(2, 5)], [_comment(2, "Alice", url="/alice01")]
    client = Obj(topic_messages=lambda comp, id: tree,
                 topic_show=lambda id: (Obj(id=9, author_name="Opener", author_url="", post_date=T0), authors))
    collect.collect_threads(con, client, "comp", {9})
    tree[0].raw_markdown, tree[1].is_deleted, authors[:] = "edited", True, []
    con.execute("UPDATE topics SET thread_fetched_at = NULL")
    monkeypatch.setattr(collect, "utc_now", lambda: "2026-05-22T00:00:00")
    collect.collect_threads(con, client, "comp", {9})
    rows = con.execute("SELECT author_name, author_username, markdown, is_deleted, first_seen FROM messages ORDER BY id")
    assert [tuple(r) for r in rows] == [("Opener", None, "edited", 0, NOW), ("Alice", "alice01", "hello", 1, NOW)]


@pytest.mark.parametrize("url, username", [
    ("https://www.kaggle.com/alice-01", "alice-01"), ("/alice01/", "alice01"), ("", None), (None, None),
    ("https://www.kaggle.com/u/77/alice01", None), ("https://example.com/alice01", None)])
def test_a_username_comes_only_from_a_profile_address_of_the_known_form(url, username):
    assert collect._username(url) == username


TOPIC = Obj(id=9, author_name="Opener", author_url="https://www.kaggle.com/opener", post_date=T0)


def test_thread_rows_merge_structure_with_authors():
    messages = [_message(1, 0), _message(2, 5, [_message(3, 9)])]
    rows = {r["id"]: r for r in thread_rows(TOPIC, messages, [_comment(2, "Alice", [_comment(3, "Bob")], url="/alice01")])}
    assert {(r["id"], r["topic_id"], r["parent_id"], r["author_name"], r["author_username"]) for r in rows.values()} == {
        (1, 9, None, "Opener", "opener"), (2, 9, None, "Alice", "alice01"), (3, 9, 2, "Bob", None)}


def test_the_topics_author_is_not_given_to_a_message_posted_at_another_time():
    row, = thread_rows(TOPIC, [_message(2, 30)], [])
    assert row["author_name"] is None and row["author_username"] is None


def test_a_message_keeps_its_markdown_and_falls_back_to_html_only_without_any():
    rows = thread_rows(TOPIC, [_message(1, 0), _message(2, 5, markdown="")], [])
    assert [r["markdown"] for r in rows] == ["hello", "<p>m2</p>"] and "<p>m1</p>" not in str(rows)


class NotebookClient:
    def __init__(self, broken=(), refs=("a/good", "a/gone"), ranked=()):
        self.broken, self.refs, self.ranked, self.search_error = broken, refs, ranked, None
        self.pulled, self.folders, self.last_run = [], [], datetime(2026, 5, 1)
        self.source = "x = 1\n\ny = 2\n"

    def _listing(self, refs):
        return [Obj(ref=ref, title=ref, author="A", total_votes=0, last_run_time=self.last_run) for ref in refs]

    def recent_notebooks(self, comp, limit):
        return self._listing(self.refs[:limit])

    def notebooks_by_score(self, comp, limit, low_wins):
        self.low_wins = low_wins
        return self._listing(self.ranked[:limit])

    def search_notebooks(self, query, pages=1, sort_by=None):
        if self.search_error:
            raise self.search_error
        return [("b/best", 0.9)]

    def pull_notebook(self, ref, dest):
        self.pulled.append(ref)
        self.folders.append(dest)
        if ref in self.broken:
            raise RuntimeError("404")
        path = dest / "nb.py"
        path.write_text(self.source)
        return path, {"id_no": 7, "dataset_sources": ["", "a/data"]}


def _refs(con, comp):
    return [r[0] for r in con.execute("SELECT ref FROM notebook_comps WHERE comp = ? ORDER BY ref", (comp,))]


def test_a_notebook_is_pulled_once_and_again_only_after_a_new_run(con, monkeypatch):
    client = NotebookClient()
    collect.collect_notebooks(con, client, "comp")
    assert len(client.pulled) == 2
    row = con.execute("SELECT kernel_id, dataset_sources, source_fetched_at, code_changed_at FROM notebooks WHERE ref = 'a/good'").fetchone()
    assert tuple(row) == (7, '["a/data"]', NOW, NOW)
    collect.collect_notebooks(con, client, "comp")
    assert len(client.pulled) == 2

    client.last_run = datetime(2026, 5, 21)
    monkeypatch.setattr(collect, "utc_now", lambda: "2026-05-22T00:00:00")
    collect.collect_notebooks(con, client, "comp")
    assert len(client.pulled) == 4
    row = con.execute("SELECT source_fetched_at, code_changed_at FROM notebooks WHERE ref = 'a/good'").fetchone()
    assert tuple(row) == ("2026-05-22T00:00:00", NOW)

    client.last_run, client.source = datetime(2026, 5, 23), "z = 3\n"
    monkeypatch.setattr(collect, "utc_now", lambda: "2026-05-24T00:00:00")
    collect.collect_notebooks(con, client, "comp")
    assert con.execute("SELECT code_changed_at FROM notebooks WHERE ref = 'a/good'").fetchone()[0] == "2026-05-24T00:00:00"
    blocks = con.execute("SELECT block_hash, n_chars FROM notebook_blocks WHERE ref = 'a/good'").fetchall()
    assert [tuple(b) for b in blocks] == [(block_hash("z = 3"), 5)]


def test_a_failed_pull_is_logged_and_tried_again_while_kaggle_lists_the_notebook(con, caplog):
    client = NotebookClient(broken={"a/gone"})
    collect.collect_notebooks(con, client, "comp")
    assert "pull of a/gone failed: 404" in caplog.text and "notebooks: 1 pulled, 1 failed" in caplog.text
    client.broken = ()
    collect.collect_notebooks(con, client, "comp")
    assert client.pulled == ["a/good", "a/gone", "a/gone"]
    client.refs, client.last_run = ("a/good",), datetime(2026, 5, 21)
    collect.collect_notebooks(con, client, "comp")
    assert client.pulled[3:] == ["a/good"]


def test_pulls_go_to_a_temporary_folder_and_no_code_is_stored(con, tmp_path):
    client = NotebookClient()
    client.source = "secret_sauce = 1\n"
    collect.collect_notebooks(con, client, "comp")
    con.commit()
    assert client.folders and not any(folder.exists() for folder in client.folders)
    assert not any(b"secret_sauce" in p.read_bytes() for p in tmp_path.iterdir())


def test_the_pull_limit_takes_the_latest_ranks_first_and_says_what_it_left_out(con, caplog, monkeypatch):
    monkeypatch.setattr(collect, "SOURCES_PULLED", 3)
    con.executemany("INSERT INTO notebooks (ref) VALUES (?)", [("z/old-best",), ("c/second",), ("b/first",)])
    con.executemany("INSERT INTO notebook_comps VALUES ('comp', ?, 't')", [("z/old-best",), ("c/second",), ("b/first",)])
    con.executemany("INSERT INTO notebook_score_ranks (comp, listed_at, rank, ref) VALUES ('comp', ?, ?, ?)",
                    [("2026-05-01", 1, "z/old-best"), ("2026-05-02", 2, "c/second"), ("2026-05-02", 1, "b/first")])
    client = NotebookClient()
    collect.collect_notebooks(con, client, "comp")
    assert client.pulled == ["b/first", "c/second", "a/good"]
    assert "notebooks: 4 have code not read yet; pulling the 3 best-ranked" in caplog.text
    collect.collect_notebooks(con, client, "comp")
    assert client.pulled[3:] == ["a/gone"]


def test_the_listing_limit_says_that_it_stopped(con, caplog, monkeypatch):
    collect.collect_notebooks(con, NotebookClient(), "comp")
    assert "the listing stopped" not in caplog.text
    monkeypatch.setattr(collect, "NOTEBOOKS_LISTED", 1)
    collect.collect_notebooks(con, NotebookClient(), "comp")
    assert "notebooks: the listing stopped at the 1 run most recently" in caplog.text


def test_a_notebook_in_two_competitions_is_listed_in_both_and_pulled_once(con):
    client = NotebookClient()
    collect.collect_notebooks(con, client, "comp")
    collect.collect_notebooks(con, client, "sister")
    assert len(client.pulled) == 2
    assert _refs(con, "comp") == _refs(con, "sister") == ["a/gone", "a/good"]


class BoardClient:
    rows = ("2,6,Lantern Moth,2026-05-01 09:00:00,,,carol\n"
            "1,5,Copper Finch,2026-05-01 10:00:00,0.9,12,\"alice, bob, \"\n")

    def leaderboard(self, comp, dest):
        self.path = dest / f"{comp}.zip"
        with zipfile.ZipFile(self.path, "w") as z:
            z.writestr("board.csv", "\ufeffRank,TeamId,TeamName,LastSubmissionDate,Score,SubmissionCount,TeamMemberUserNames\n" + self.rows)
        return self.path


def test_the_leaderboard_download_becomes_snapshot_rows_and_team_members_and_is_not_kept(con):
    client = BoardClient()
    collect.collect_leaderboard(con, client, "comp")
    rows = con.execute("SELECT team_id, team_name, rank, score, submission_count FROM lb_snapshots ORDER BY rank")
    assert [tuple(r) for r in rows] == [(5, "Copper Finch", 1, 0.9, 12), (6, "Lantern Moth", 2, None, None)]
    assert _members(con) == [(5, "alice"), (5, "bob"), (6, "carol")]
    assert not client.path.exists()


def _members(con):
    return [tuple(r) for r in con.execute("SELECT team_id, username FROM team_members ORDER BY username")]


def test_a_competitor_who_changes_team_belongs_only_to_the_new_one(con):
    client = BoardClient()
    collect.collect_leaderboard(con, client, "comp")
    client.rows = "1,5,Copper Finch,2026-05-02 10:00:00,0.9,13,\"alice, bob, carol\"\n"
    collect.collect_leaderboard(con, client, "comp")
    assert _members(con) == [(5, "alice"), (5, "bob"), (5, "carol")]


def _times(con, table, time):
    return [r[0] for r in con.execute(f"SELECT DISTINCT {time} FROM {table} WHERE comp = 'comp' ORDER BY 1")]


class WholeClient(BoardClient, NotebookClient):
    def topics(self, comp):
        return []


def test_a_run_keeps_the_last_download_and_the_one_before_the_window_and_deletes_none_when_it_fails(con, monkeypatch):
    _session(con, "2026-05-01T00:00:00", "2026-05-03T12:00:00")
    con.execute("INSERT INTO lb_snapshots (comp, snapshot_at, team_id) VALUES ('sister', '2026-01-01', 1)")
    client = WholeClient(ranked=["a/good"])
    for day in range(1, 8):
        monkeypatch.setattr(collect, "utc_now", lambda: f"2026-05-0{day}T00:00:00")
        collect.run(con, client, "comp")
    kept = ["2026-05-03T00:00:00", "2026-05-07T00:00:00"]
    assert _times(con, "lb_snapshots", "snapshot_at") == _times(con, "notebook_score_ranks", "listed_at") == kept
    assert con.execute("SELECT COUNT(*) FROM lb_snapshots WHERE comp = 'sister'").fetchone()[0] == 1

    monkeypatch.setattr(collect, "utc_now", lambda: "2026-05-08T00:00:00")
    monkeypatch.setattr(client, "recent_notebooks", lambda comp, limit: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        collect.run(con, client, "comp")
    kept.append("2026-05-08T00:00:00")
    assert _times(con, "lb_snapshots", "snapshot_at") == _times(con, "notebook_score_ranks", "listed_at") == kept


def test_ranks_store_kaggles_order_and_add_notebooks_the_date_listing_missed(con, monkeypatch):
    monkeypatch.setattr(collect, "RANKS_LISTED", 2)
    collect.collect_ranks(con, NotebookClient(ranked=["b/best", "a/good", "c/cut"]), "comp")
    ranks = con.execute("SELECT listed_at, rank, ref, best_score FROM notebook_score_ranks WHERE comp = 'comp' ORDER BY rank")
    assert [tuple(r) for r in ranks] == [(NOW, 1, "b/best", 0.9), (NOW, 2, "a/good", None)]
    assert _refs(con, "comp") == ["a/good", "b/best"]


def test_a_failed_score_search_keeps_the_ranks(con, caplog):
    client = NotebookClient(ranked=["b/best"])
    client.search_error = OSError("503")
    collect.collect_ranks(con, client, "comp")
    assert [tuple(r) for r in con.execute("SELECT rank, ref, best_score FROM notebook_score_ranks")] == [(1, "b/best", None)]
    assert "scores: the search failed, so the ranks have no scores: 503" in caplog.text


@pytest.mark.parametrize("scores, low_wins, logged", [([0.9, 0.5], False, False), ([1.5, 3.0], True, False),
                                                      ([0.5, 0.5], False, True), ([], False, True)])
def test_ranks_take_their_direction_from_the_latest_leaderboard_download(con, caplog, scores, low_wins, logged):
    con.executemany("INSERT INTO lb_snapshots (comp, snapshot_at, team_id, rank, score) VALUES ('comp', '2026-05-01', ?, ?, ?)",
                    [(rank, rank, score) for rank, score in enumerate(scores, 1)])
    client = NotebookClient(ranked=["a/good"])
    collect.collect_ranks(con, client, "comp")
    assert client.low_wins is low_wins
    assert ("whether high or low scores win in comp; assuming high" in caplog.text) is logged


@pytest.mark.parametrize("failing", [None, "collect_leaderboard"])
def test_a_run_reads_the_leaderboard_before_the_ranks_and_goes_on_without_it(con, monkeypatch, caplog, failing):
    ran = []
    for name in ("collect_topics", "collect_threads", "collect_leaderboard", "collect_ranks", "collect_notebooks", "build_lineage"):
        def step(con, *args, name=name):
            ran.append((name, args[2:]))
            if name == failing:
                raise OSError("404")
            return {7}
        monkeypatch.setattr(collect, name, step)
    collect.run(con, "client", "comp")
    assert ran == [("collect_topics", ()), ("collect_threads", ({7},)), ("collect_leaderboard", ()),
                   ("collect_ranks", ()), ("collect_notebooks", ()), ("build_lineage", ())]
    assert ("leaderboard: the download failed, so standings come from an earlier one: 404" in caplog.text) is bool(failing)


def test_split_blocks_on_blank_lines():
    assert split_blocks("a\nb\n\n\n  \nc\n") == ["a\nb", "c"]
    assert split_blocks("") == []


def test_block_hash_ignores_whitespace():
    assert block_hash("x = 1\n    y = 2") == block_hash("x  =  1 y = 2")
    assert block_hash("x = 1") != block_hash("x = 2")


@pytest.mark.parametrize("suffix", [".ipynb", ".irnb"])
def test_decompose_reads_only_the_code_cells_of_a_notebook(tmp_path, suffix):
    path = tmp_path / f"demo{suffix}"
    path.write_text(json.dumps({"cells": [
        {"cell_type": "markdown", "source": ["# Title\n", "\n", "Intro"]},
        {"cell_type": "code", "source": ["import numpy as np\n", "\n", "print(np.pi)"]},
        {"cell_type": "code", "source": "x = 1"},
    ]}))
    version, blocks = decompose(path)
    assert blocks == {block_hash(text): len(text) for text in ("import numpy as np", "print(np.pi)", "x = 1")}
    assert decompose(path)[0] == version


def test_a_script_is_one_cell(tmp_path):
    path = tmp_path / "demo.py"
    path.write_text("a = 1\n\nb = 2\n")
    assert decompose(path)[1] == {block_hash("a = 1"): 5, block_hash("b = 2"): 5}
