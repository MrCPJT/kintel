import zipfile
from datetime import datetime, timedelta
from types import SimpleNamespace as Obj

import pytest

from kintel import collect
from kintel.lineage import sha1

NOW = "2026-05-20T12:00:00"
OLD, NEW = datetime(2026, 1, 1), datetime(2026, 5, 19)
HEADER = "Rank,TeamId,TeamName,Score,SubmissionCount,TeamMemberUserNames"
FINCH, MOTH = '1,5,Copper Finch,0.9,12,"alice, bob, "', "2,6,Lantern Moth,,,carol"


class Kaggle:
    def __init__(self, **given):
        self.listing, self.board = [], [MOTH, FINCH]
        self.recent, self.ranked, self.scores = ["a/good", "a/gone"], [], {}
        self.last_run, self.source, self.broken = OLD, "x = 1\n\ny = 2\n", ()
        self.read, self.sorts, self.pulled, self.folders = [], [], [], []
        vars(self).update(given)

    def topics(self, comp):
        return self.listing

    def thread(self, comp, topic_id):
        self.read.append(topic_id)
        if topic_id in self.broken:
            raise RuntimeError("503")
        return topic(topic_id), [message(topic_id * 10)], []

    def leaderboard(self, comp, folder):
        self.folders.append(folder)
        if not self.board:
            raise OSError("404")
        with zipfile.ZipFile(folder / f"{comp}.zip", "w") as archive:
            archive.writestr("board.csv", "\ufeff" + "\n".join([HEADER, *self.board]))
        return folder / f"{comp}.zip"

    def notebooks(self, comp, sort_by, limit):
        self.sorts.append(sort_by)
        refs = self.recent if sort_by == "dateRun" else self.ranked
        return [Obj(ref=ref, title=ref, author="A", total_votes=0, last_run_time=self.last_run) for ref in refs[:limit]]

    def search(self, query, **options):
        if self.scores is None:
            raise OSError("503")
        return self.scores

    def pull(self, ref, folder):
        self.pulled.append(ref)
        self.folders.append(folder)
        if ref in self.broken:
            raise RuntimeError("404")
        (folder / "nb.py").write_text(self.source)
        return folder / "nb.py", {"id_no": 7, "dataset_sources": ["", "a/data"]}


@pytest.fixture
def db(db, set_time):
    set_time(NOW)
    return db


def topic(id, last=None, sticky=False, comments=0, posted=OLD, author="Opener"):
    return Obj(
        id=id,
        title=f"T{id}",
        author_name=author,
        author_url="https://www.kaggle.com/opener",
        post_date=posted,
        last_comment_post_date=last,
        comment_count=comments,
        is_sticky=sticky,
    )


def message(id, minutes=0, replies=(), text="hello"):
    posted = OLD + timedelta(minutes=minutes)
    return Obj(id=id, post_date=posted, is_deleted=False, raw_markdown=text, content=f"<p>m{id}</p>", replies=replies)


def comment(id, author, url="", replies=()):
    return Obj(id=id, author_name=author, author_url=url, replies=replies)


def session(db, since, until, done="t"):
    db.execute("INSERT INTO catchups (comp, since, until, done_at) VALUES ('comp', ?, ?, ?)", (since, until, done))


def rows(db, query):
    return [tuple(row) for row in db.execute(query)]


def column(db, query):
    return [row[0] for row in db.execute(query)]


def test_only_pinned_and_recent_topics_are_stored(db, caplog):
    listing = [topic(1, sticky=True), topic(2, NEW), topic(3, posted=NEW), topic(4, OLD), topic(5)]
    assert collect.collect_topics(db, Kaggle(listing=listing), "comp") == {1, 2, 3}
    assert column(db, "SELECT id FROM topics ORDER BY id") == [1, 2, 3]
    assert "topics: 3 pinned, unread or active since 2026-05-17T12:00:00" in caplog.text


def test_a_stored_topic_is_updated_when_it_is_unpinned_and_quiet(db):
    kaggle = Kaggle(listing=[topic(1, sticky=True)])
    collect.run(db, kaggle, "comp")
    kaggle.listing = [topic(1)]
    assert collect.collect_topics(db, kaggle, "comp") == set()
    assert column(db, "SELECT is_sticky FROM topics") == [0]


def test_the_listing_is_read_only_as_far_as_the_window_or_an_unread_topic_needs(db):
    def topics(comp):
        yield topic(1, sticky=True)
        for day in (19, 18, 16, 12, 11, 9):
            kaggle.read.append(day)
            yield topic(day, datetime(2026, 5, day))

    kaggle = Kaggle(topics=topics)
    assert collect.collect_topics(db, kaggle, "comp") == {1, 18, 19}
    assert kaggle.read == [19, 18, 16]
    db.execute("UPDATE topics SET thread_fetched_at = 't'")
    unread = "INSERT INTO topics (id, comp, last_comment_date, first_seen) VALUES (12, 'comp', '2026-05-12T09', 't')"
    db.execute(unread)
    kaggle.read.clear()
    assert collect.collect_topics(db, kaggle, "comp") == {1, 12, 18, 19}
    assert kaggle.read == [19, 18, 16, 12, 11]


def test_topics_are_due_from_where_the_last_finished_window_opened(db):
    kaggle = Kaggle(listing=[topic(day, datetime(2026, 5, day)) for day in (18, 14, 12, 9)])
    session(db, "2026-05-10T00:00:00", "2026-05-13T00:00:00", done=None)
    assert collect.collect_topics(db, kaggle, "comp") == {18}
    session(db, "2026-05-10T00:00:00", "2026-05-13T00:00:00")
    assert collect.collect_topics(db, kaggle, "comp") == {12, 14, 18}
    opened, first = "2026-05-10T00:00:00", "2026-05-17T12:00:00"
    assert rows(db, "SELECT id, new_from FROM topics ORDER BY id") == [(12, opened), (14, opened), (18, first)]


def test_a_topic_deleted_before_it_could_be_read_no_longer_counts_as_unread(db):
    collect.collect_topics(db, Kaggle(listing=[topic(1, NEW), topic(2, NEW)]), "comp")
    collect.collect_topics(db, Kaggle(listing=[topic(2, NEW)]), "comp")
    assert column(db, "SELECT thread_fetched_at FROM topics ORDER BY id") == [NOW, None]


def test_a_due_thread_is_read_only_when_it_is_new_or_changed(db, caplog):
    before, after = "2026-05-01T10:00:00", "2026-05-03T10:00:00"
    db.executemany(
        """
        INSERT INTO topics (id, comp, comment_count, last_comment_date, thread_fetched_at, thread_comment_count,
                            first_seen)
        VALUES (?, 'comp', ?, ?, ?, ?, 't')
        """,
        [
            (1, 0, before, None, None),
            (2, 3, before, "2026-05-02T00:00:00", 3),
            (3, 4, before, "2026-05-02T00:00:00", 3),
            (4, 3, after, "2026-05-02T00:00:00", 3),
            (5, 9, after, "2026-05-02T00:00:00", 3),
        ],
    )
    kaggle = Kaggle()
    for _ in range(2):
        collect.collect_threads(db, kaggle, "comp", {1, 2, 3, 4})
    assert kaggle.read == [1, 3, 4]
    assert "threads: 3 to read, at least 9 requests" in caplog.text
    query = "SELECT id, author_name, author_username, markdown, first_seen FROM messages WHERE topic_id = 1"
    assert rows(db, query) == [(10, "Opener", "opener", "hello", NOW)]


def test_a_thread_gives_its_authors_display_name_and_username_and_the_listing_keeps_them(db):
    kaggle = Kaggle(listing=[topic(1, sticky=True, author="opener")])
    for _ in range(2):
        collect.collect_threads(db, kaggle, "comp", collect.collect_topics(db, kaggle, "comp"))
        assert rows(db, "SELECT author_name, author_username FROM topics") == [("Opener", "opener")]


def test_a_thread_that_fails_is_reported_and_stays_due_until_it_is_read(db, caplog):
    kaggle = Kaggle(listing=[topic(1, NEW)])

    def due_and_read():
        due = collect.collect_topics(db, kaggle, "comp")
        collect.collect_threads(db, kaggle, "comp", due)
        return due

    assert due_and_read() == {1}
    kaggle.listing, kaggle.broken = [topic(1, NEW, comments=1), topic(2, NEW)], {1, 2}
    assert due_and_read() == {1, 2}
    assert "threads: 2 of 2 could not be read; run the command again to retry them" in caplog.text
    session(db, "2026-06-01T00:00:00", "2026-06-04T00:00:00")
    assert due_and_read() == {1, 2}
    kaggle.broken = ()
    assert due_and_read() == {1, 2}
    assert due_and_read() == set()


def test_a_thread_that_cannot_be_stored_does_not_stop_the_others(db, caplog):
    threads = {1: [message(10**30)], 2: [message(20)]}
    kaggle = Kaggle(
        listing=[topic(1, NEW), topic(2, NEW)], thread=lambda comp, topic_id: (topic(topic_id), threads[topic_id], [])
    )
    collect.collect_threads(db, kaggle, "comp", collect.collect_topics(db, kaggle, "comp"))
    assert "threads: 1 of 2 could not be read" in caplog.text
    assert rows(db, "SELECT id, thread_fetched_at FROM topics") == [(1, None), (2, NOW)]


def test_a_thread_read_again_takes_edits_and_deletions_and_keeps_its_authors_and_when_it_was_first_seen(db, set_time):
    tree, comments = [message(1), message(2, 5)], [comment(2, "Alice", "/alice01")]
    kaggle = Kaggle(listing=[topic(9, NEW)], thread=lambda comp, topic_id: (topic(9), tree, comments))
    collect.collect_threads(db, kaggle, "comp", collect.collect_topics(db, kaggle, "comp"))
    tree[0].raw_markdown, tree[1].is_deleted, comments[:] = "edited", True, []
    db.execute("UPDATE topics SET thread_fetched_at = NULL")
    set_time("2026-05-22T00:00:00")
    collect.collect_threads(db, kaggle, "comp", {9})
    query = "SELECT author_name, author_username, markdown, is_deleted, first_seen FROM messages ORDER BY id"
    assert rows(db, query) == [("Opener", "opener", "edited", 0, NOW), ("Alice", "alice01", "hello", 1, NOW)]


@pytest.mark.parametrize(
    "url, username",
    [
        ("https://www.kaggle.com/alice-01", "alice-01"),
        ("/alice01/", "alice01"),
        ("https://www.kaggle.com/u/77/alice01", None),
        ("https://example.com/alice01", None),
        ("", None),
        (None, None),
    ],
)
def test_a_username_comes_only_from_a_profile_address(url, username):
    assert collect.username(url) == username


def test_messages_take_their_place_from_one_tree_and_their_authors_from_the_other():
    tree = [message(1), message(2, 5, [message(3, 9, text="")]), message(4, 9)]
    comments = [comment(2, "Alice", "/alice01", [comment(3, "Bob")])]
    found = [(row[0], *row[2:5], row[-1]) for row in collect.thread_rows(topic(9), tree, comments)]
    assert found == [
        (1, None, "Opener", "opener", "hello"),
        (2, None, "Alice", "alice01", "hello"),
        (3, 2, "Bob", None, "<p>m3</p>"),
        (4, None, None, None, "hello"),
    ]


def test_the_topics_author_is_not_given_to_a_message_posted_at_another_time():
    ((*_, name, username, _, _, _),) = collect.thread_rows(topic(9), [message(2, 30)], [])
    assert (name, username) == (None, None)


def test_a_notebook_is_pulled_once_and_again_only_after_a_new_run(db, set_time):
    kaggle = Kaggle(recent=["a/good"])
    query = "SELECT kernel_id, dataset_sources, source_fetched_at, code_changed_at FROM notebooks"
    for _ in range(2):
        collect.collect_notebooks(db, kaggle, "comp")
    assert kaggle.pulled == ["a/good"]
    assert rows(db, query) == [(7, '["a/data"]', NOW, NOW)]

    kaggle.last_run, same_code = datetime(2026, 5, 21), "2026-05-22T00:00:00"
    set_time(same_code)
    collect.collect_notebooks(db, kaggle, "comp")
    assert rows(db, query) == [(7, '["a/data"]', same_code, NOW)]

    kaggle.last_run, kaggle.source, new_code = datetime(2026, 5, 23), "z = 3\n", "2026-05-24T00:00:00"
    set_time(new_code)
    collect.collect_notebooks(db, kaggle, "comp")
    assert rows(db, query) == [(7, '["a/data"]', new_code, new_code)]
    assert rows(db, "SELECT block_hash, n_chars FROM notebook_blocks") == [(sha1("z = 3"), 5)]


def test_a_failed_pull_is_logged_and_tried_again_while_kaggle_lists_the_notebook(db, caplog):
    kaggle = Kaggle(broken={"a/gone"})
    collect.collect_notebooks(db, kaggle, "comp")
    assert "pull of a/gone failed: 404" in caplog.text
    assert "notebooks: 1 of 2 could not be pulled" in caplog.text
    kaggle.broken = ()
    collect.collect_notebooks(db, kaggle, "comp")
    assert kaggle.pulled == ["a/good", "a/gone", "a/gone"]
    kaggle.recent, kaggle.last_run = ["a/good"], datetime(2026, 5, 21)
    collect.collect_notebooks(db, kaggle, "comp")
    assert kaggle.pulled[3:] == ["a/good"]


def test_unreadable_code_counts_as_empty_and_is_not_pulled_again(db, tmp_path, caplog):
    def pull(ref, folder):
        kaggle.pulled.append(ref)
        (folder / "nb.ipynb").write_text("[]")
        return folder / "nb.ipynb", {}

    kaggle = Kaggle(recent=["a/broken"], pull=pull)
    for _ in range(2):
        collect.collect_notebooks(db, kaggle, "comp")
    assert kaggle.pulled == ["a/broken"]
    assert "the code of a/broken is unreadable, so it counts as empty" in caplog.text
    assert rows(db, "SELECT source_hash, source_fetched_at FROM notebooks") == [("", NOW)]


def test_downloads_go_to_a_temporary_folder_and_no_code_is_stored(db, tmp_path):
    kaggle = Kaggle(source="secret_sauce = 1\n")
    collect.run(db, kaggle, "comp")
    assert len(kaggle.folders) == 3 and not any(folder.exists() for folder in kaggle.folders)
    assert not any(b"secret_sauce" in path.read_bytes() for path in tmp_path.iterdir())


def test_the_pull_limit_takes_the_latest_ranks_first(db, caplog, monkeypatch):
    monkeypatch.setattr(collect, "SOURCES_PULLED", 0)
    for listed_at, ranked in (("2026-05-01", ["z/old-best"]), (NOW, ["b/first", "c/second"])):
        monkeypatch.setattr(collect, "utc_now", lambda now=listed_at: now)
        collect.run(db, Kaggle(ranked=ranked, recent=[]), "comp")
    monkeypatch.setattr(collect, "SOURCES_PULLED", 3)
    kaggle = Kaggle()
    for _ in range(2):
        collect.collect_notebooks(db, kaggle, "comp")
    assert "notebooks: 4 have code not read yet; pulling 3, best-ranked first" in caplog.text
    assert kaggle.pulled == ["b/first", "c/second", "a/good", "a/gone"]


def test_a_notebook_in_two_competitions_is_listed_in_both_and_pulled_once(db):
    kaggle = Kaggle(recent=["a/good"])
    for comp in ("comp", "sister"):
        collect.collect_notebooks(db, kaggle, comp)
    assert kaggle.pulled == ["a/good"]
    assert rows(db, "SELECT comp, ref FROM notebook_comps") == [("comp", "a/good"), ("sister", "a/good")]


def test_the_leaderboard_download_becomes_standings_and_team_members(db):
    kaggle = Kaggle()
    collect.collect_leaderboard(db, kaggle, "comp")
    query = "SELECT team_id, team_name, rank, score, submission_count FROM lb_snapshots ORDER BY rank"
    assert rows(db, query) == [(5, "Copper Finch", 1, 0.9, 12), (6, "Lantern Moth", 2, None, None)]
    members = "SELECT team_id, username FROM team_members ORDER BY username"
    assert rows(db, members) == [(5, "alice"), (5, "bob"), (6, "carol")]
    kaggle.board = ['1,5,Copper Finch,0.9,13,"alice, bob, carol"']
    collect.collect_leaderboard(db, kaggle, "comp")
    assert rows(db, members) == [(5, "alice"), (5, "bob"), (5, "carol")]


def test_a_run_keeps_the_last_download_and_the_one_before_the_window_and_deletes_none_when_it_fails(db, set_time):
    def times():
        listed = column(db, "SELECT DISTINCT listed_at FROM notebook_score_ranks ORDER BY 1")
        assert column(db, "SELECT DISTINCT snapshot_at FROM lb_snapshots WHERE comp = 'comp' ORDER BY 1") == listed
        return [time[8:10] for time in listed]

    session(db, "2026-05-01T00:00:00", "2026-05-03T12:00:00")
    db.execute("INSERT INTO lb_snapshots (comp, snapshot_at, team_id) VALUES ('sister', '2026-01-01', 1)")
    kaggle = Kaggle(ranked=["a/good"])
    for day in range(1, 8):
        set_time(f"2026-05-0{day}T00:00:00")
        collect.run(db, kaggle, "comp")
    assert times() == ["03", "07"]
    assert column(db, "SELECT comp FROM lb_snapshots WHERE snapshot_at = '2026-01-01'") == ["sister"]

    set_time("2026-05-08T00:00:00")
    kaggle.recent = None
    with pytest.raises(TypeError):
        collect.run(db, kaggle, "comp")
    assert times() == ["03", "07", "08"]


def test_ranks_keep_kaggles_order_with_the_scores_that_were_found(db, monkeypatch):
    monkeypatch.setattr(collect, "RANKS_LISTED", 2)
    kaggle = Kaggle(ranked=["b/best", "a/good", "c/cut"], scores={"b/best": 0.9})
    collect.collect_ranks(db, kaggle, "comp")
    query = "SELECT listed_at, rank, ref, best_score FROM notebook_score_ranks ORDER BY rank"
    assert rows(db, query) == [(NOW, 1, "b/best", 0.9), (NOW, 2, "a/good", None)]
    assert column(db, "SELECT ref FROM notebook_comps ORDER BY ref") == ["a/good", "b/best"]


def test_a_failed_score_search_keeps_the_ranks(db, caplog):
    collect.collect_ranks(db, Kaggle(ranked=["b/best"], scores=None), "comp")
    assert rows(db, "SELECT rank, ref, best_score FROM notebook_score_ranks") == [(1, "b/best", None)]
    assert "scores: a search failed, so some notebooks may have no score: 503" in caplog.text


@pytest.mark.parametrize(
    "scores, sort_by, unknown",
    [
        ([0.9, 0.5], "scoreDescending", False),
        ([1.5, 3.0], "scoreAscending", False),
        ([0.5, 0.5], "scoreDescending", True),
        ([], "scoreDescending", True),
    ],
)
def test_a_run_ranks_notebooks_the_way_its_own_leaderboard_download_runs(db, caplog, scores, sort_by, unknown):
    kaggle = Kaggle(board=[f"{rank},{rank},T{rank},{score},1," for rank, score in enumerate(scores, 1)])
    collect.run(db, kaggle, "comp")
    assert kaggle.sorts == [sort_by, "dateRun"]
    assert ("whether high or low scores win in comp; assuming high" in caplog.text) is unknown
    failed = "leaderboard: the download failed, so any standings come from an earlier one: 404"
    assert (failed in caplog.text) is not scores


def test_long_steps_log_their_progress(caplog):
    caplog.set_level("INFO")
    assert list(collect.progress("threads", list(range(60)))) == list(range(60))
    assert [record.getMessage() for record in caplog.records] == ["threads: 25 of 60", "threads: 50 of 60"]
