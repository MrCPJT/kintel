import csv
import io
import json
import logging
import re
import sqlite3
import tempfile
import zipfile
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from kintel import scores
from kintel.client import KaggleClient
from kintel.lineage import decompose
from kintel.report import TOP_ROWS, Report
from kintel.store import iso, next_window, to_number, utc_now

log = logging.getLogger(__name__)

NOTEBOOKS_LISTED, RANKS_LISTED, SOURCES_PULLED = 200, 100, 50
OPENING_TOLERANCE = timedelta(seconds=60)
PROFILE = re.compile(r"(?:https?://(?:www\.)?kaggle\.com)?/([\w-]+)/?")
UNKNOWN = SimpleNamespace(author_name=None, author_url=None)

SAVE_TOPIC = """
INSERT INTO topics
  (id, comp, title, author_name, post_date, last_comment_date, comment_count, is_sticky, first_seen, new_from)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET title = excluded.title, last_comment_date = excluded.last_comment_date,
  comment_count = excluded.comment_count, is_sticky = excluded.is_sticky
"""
UNREAD_TOPICS = """
SELECT id, COALESCE(last_comment_date, post_date, '') FROM topics WHERE comp = ? AND thread_fetched_at IS NULL
"""
CHANGED_TOPICS = """
SELECT id FROM topics WHERE comp = ?
  AND (thread_fetched_at IS NULL OR comment_count IS NOT thread_comment_count OR last_comment_date > thread_fetched_at)
"""
THREAD_READ = """
UPDATE topics SET thread_fetched_at = ?, thread_comment_count = comment_count,
  author_name = COALESCE(?, author_name), author_username = COALESCE(?, author_username)
WHERE id = ?
"""
SAVE_MESSAGE = """
INSERT INTO messages
  (id, topic_id, parent_id, author_name, author_username, post_date, is_deleted, markdown, first_seen)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(id) DO UPDATE SET parent_id = excluded.parent_id, is_deleted = excluded.is_deleted,
  markdown = excluded.markdown, author_name = COALESCE(excluded.author_name, author_name),
  author_username = COALESCE(excluded.author_username, author_username)
"""
SAVE_NOTEBOOK = """
INSERT INTO notebooks (ref, title, author_name, author_username, total_votes, last_run_time)
VALUES (?, ?, ?, ?, ?, ?)
ON CONFLICT(ref) DO UPDATE SET title = excluded.title, author_name = excluded.author_name,
  total_votes = excluded.total_votes, last_run_time = excluded.last_run_time
"""
NOTEBOOK_READ = """
UPDATE notebooks SET source_fetched_at = ?, kernel_id = ?, kernel_sources = ?, dataset_sources = ?, model_sources = ?
WHERE ref = ?
"""
LATEST_RANKS = """
SELECT ref FROM notebook_score_ranks
WHERE comp = :comp AND listed_at = (SELECT MAX(listed_at) FROM notebook_score_ranks WHERE comp = :comp) ORDER BY rank
"""
UNREAD_NOTEBOOKS = "SELECT ref FROM notebooks WHERE source_fetched_at IS NULL OR last_run_time > source_fetched_at"


def run(db: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    collect_threads(db, client, comp, collect_topics(db, client, comp))
    try:
        collect_leaderboard(db, client, comp)
    except Exception as err:
        log.warning("leaderboard: the download failed, so any standings come from an earlier one: %s", err)
    collect_ranks(db, client, comp)
    collect_notebooks(db, client, comp)
    delete_old(db, comp, "lb_snapshots", "snapshot_at")
    delete_old(db, comp, "notebook_score_ranks", "listed_at")


def progress(name: str, items: list) -> Iterator:
    for number, item in enumerate(items, 1):
        yield item
        if number % 25 == 0:
            log.info("%s: %d of %d", name, number, len(items))


def collect_topics(db: sqlite3.Connection, client: KaggleClient, comp: str) -> set[int]:
    now = utc_now()
    window = next_window(db, comp, now)
    since = window.previous or window.since
    unread = dict(db.execute(UNREAD_TOPICS, (comp,)).fetchall())
    oldest_day = min([since, *unread.values()])[:10]
    due = {}
    for topic in client.topics(comp):
        active = iso(topic.last_comment_post_date) or iso(topic.post_date) or now
        if not topic.is_sticky and active < oldest_day:
            break
        if topic.is_sticky or topic.id in unread or active > since:
            due[topic.id] = topic
    with db:
        db.execute("UPDATE topics SET is_sticky = 0 WHERE comp = ?", (comp,))
        for topic in due.values():
            posted, active = iso(topic.post_date), iso(topic.last_comment_post_date)
            author, count, sticky = topic.author_name or None, topic.comment_count, bool(topic.is_sticky)
            db.execute(SAVE_TOPIC, (topic.id, comp, topic.title, author, posted, active, count, sticky, now, since))
        for gone in unread.keys() - due.keys():
            db.execute("UPDATE topics SET thread_fetched_at = ? WHERE id = ?", (now, gone))
    log.info("topics: %d pinned, unread or active since %s", len(due), since)
    return set(due)


def collect_threads(db: sqlite3.Connection, client: KaggleClient, comp: str, due: set[int]) -> None:
    stale = [topic_id for (topic_id,) in db.execute(CHANGED_TOPICS, (comp,)).fetchall() if topic_id in due]
    log.info("threads: %d to read, at least %d requests", len(stale), 3 * len(stale))
    failed = 0
    for topic_id in progress("threads", stale):
        now = utc_now()
        try:
            topic, messages, comments = client.thread(comp, topic_id)
            with db:
                db.executemany(SAVE_MESSAGE, [(*row, now) for row in thread_rows(topic, messages, comments)])
                db.execute(THREAD_READ, (now, topic.author_name or None, username(topic.author_url), topic_id))
        except Exception as err:
            log.warning("thread %s failed: %s", topic_id, err)
            failed += 1
            with db:
                db.execute("UPDATE topics SET thread_fetched_at = NULL WHERE id = ?", (topic_id,))
    if failed:
        log.warning("threads: %d of %d could not be read; run the command again to retry them", failed, len(stale))


def username(profile_url: str | None) -> str | None:
    match = PROFILE.fullmatch(profile_url or "")
    return match[1] if match else None


def flatten(tree: list | None, parent_id: int | None = None) -> Iterator[tuple[Any, int | None]]:
    for node in tree or []:
        yield node, parent_id
        yield from flatten(node.replies, node.id)


def opening_id(topic: Any, flat: list[tuple[Any, int | None]]) -> int | None:
    posts = [message for message, parent_id in flat if parent_id is None and message.post_date]
    first = min(posts, key=lambda message: message.post_date, default=None)
    if first and topic.post_date and abs(first.post_date - topic.post_date) <= OPENING_TOLERANCE:
        return first.id
    return None


def thread_rows(topic: Any, messages: list, comments: list) -> list[tuple]:
    flat, rows = list(flatten(messages)), []
    authors = {opening_id(topic, flat): topic, **{comment.id: comment for comment, _ in flatten(comments)}}
    for message, parent_id in flat:
        author = authors.get(message.id, UNKNOWN)
        name, user = author.author_name or None, username(author.author_url)
        posted, text = iso(message.post_date), message.raw_markdown or message.content
        rows.append((message.id, topic.id, parent_id, name, user, posted, bool(message.is_deleted), text))
    return rows


def collect_leaderboard(db: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    now = utc_now()
    with tempfile.TemporaryDirectory() as folder, zipfile.ZipFile(client.leaderboard(comp, Path(folder))) as archive:
        name = next(name for name in archive.namelist() if name.endswith(".csv"))
        text = archive.read(name).decode("utf-8-sig")
    rows = [{field.lower(): value for field, value in row.items()} for row in csv.DictReader(io.StringIO(text))]
    with db:
        db.execute("DELETE FROM team_members WHERE comp = ?", (comp,))
        for position, row in enumerate(rows, 1):
            team, rank = row["teamid"], row.get("rank") or position
            score, submissions = to_number(row.get("score")), to_number(row.get("submissioncount"))
            standing = (comp, now, team, row.get("teamname"), rank, score, submissions)
            db.execute("INSERT OR REPLACE INTO lb_snapshots VALUES (?, ?, ?, ?, ?, ?, ?)", standing)
            for member in filter(None, map(str.strip, (row.get("teammemberusernames") or "").split(","))):
                db.execute("INSERT OR IGNORE INTO team_members VALUES (?, ?, ?)", (comp, team, member))
    log.info("leaderboard: %d rows", len(rows))


def store_listing(db: sqlite3.Connection, comp: str, listing: list) -> None:
    now = utc_now()
    with db:
        for book in listing:
            owner, ran = book.ref.split("/")[0], iso(book.last_run_time)
            db.execute(SAVE_NOTEBOOK, (book.ref, book.title, book.author, owner, book.total_votes, ran))
            db.execute("INSERT OR IGNORE INTO notebook_comps VALUES (?, ?, ?)", (comp, book.ref, now))


def collect_ranks(db: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    now = utc_now()
    high_wins = Report(db, comp, next_window(db, comp, now)).high_wins
    if high_wins is None:
        log.warning("ranks: no leaderboard download shows whether high or low scores win in %s; assuming high", comp)
    listing = client.notebooks(comp, "scoreAscending" if high_wins is False else "scoreDescending", RANKS_LISTED)
    store_listing(db, comp, listing)
    best = scores.find(client, comp, {book.ref: book.title for book in listing}, TOP_ROWS)
    rows = [(comp, now, rank, book.ref, best.get(book.ref)) for rank, book in enumerate(listing, 1)]
    with db:
        db.executemany("INSERT OR REPLACE INTO notebook_score_ranks VALUES (?, ?, ?, ?, ?)", rows)


def collect_notebooks(db: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    listing = client.notebooks(comp, "dateRun", NOTEBOOKS_LISTED)
    store_listing(db, comp, listing)
    ranked = [ref for (ref,) in db.execute(LATEST_RANKS, {"comp": comp}).fetchall()]
    unread = {ref for (ref,) in db.execute(UNREAD_NOTEBOOKS).fetchall()}
    waiting = [ref for ref in dict.fromkeys([*ranked, *(book.ref for book in listing)]) if ref in unread]
    pulled, failed = waiting[:SOURCES_PULLED], 0
    log.info("notebooks: %d have code not read yet; pulling %d, best-ranked first", len(waiting), len(pulled))
    for ref in progress("notebooks", pulled):
        try:
            pull(db, client, ref)
        except Exception as err:
            log.warning("pull of %s failed: %s", ref, err)
            failed += 1
    if failed:
        log.warning("notebooks: %d of %d could not be pulled", failed, len(pulled))


def pull(db: sqlite3.Connection, client: KaggleClient, ref: str) -> None:
    now = utc_now()
    with tempfile.TemporaryDirectory() as folder:
        path, metadata = client.pull(ref, Path(folder))
        try:
            version, blocks = decompose(path)
        except Exception as err:
            log.warning("the code of %s is unreadable, so it counts as empty: %s", ref, err)
            version, blocks = "", {}
    kinds = ("kernel_sources", "dataset_sources", "model_sources")
    inputs = [json.dumps([s for s in metadata.get(kind) or [] if s], ensure_ascii=False) for kind in kinds]
    with db:
        if db.execute("SELECT source_hash FROM notebooks WHERE ref = ?", (ref,)).fetchone()[0] != version:
            db.execute("UPDATE notebooks SET source_hash = ?, code_changed_at = ? WHERE ref = ?", (version, now, ref))
            db.execute("DELETE FROM notebook_blocks WHERE ref = ?", (ref,))
            rows = [(ref, block, size) for block, size in blocks.items()]
            db.executemany("INSERT INTO notebook_blocks VALUES (?, ?, ?)", rows)
        db.execute(NOTEBOOK_READ, (now, metadata.get("id_no"), *inputs, ref))


def delete_old(db: sqlite3.Connection, comp: str, table: str, time: str) -> None:
    latest = f"SELECT MAX({time}) FROM {table} WHERE comp = :comp"
    since = next_window(db, comp, utc_now()).since
    with db:
        db.execute(
            f"DELETE FROM {table} WHERE comp = :comp "
            f"AND {time} IS NOT ({latest}) AND {time} IS NOT ({latest} AND {time} <= :since)",
            {"comp": comp, "since": since},
        )
