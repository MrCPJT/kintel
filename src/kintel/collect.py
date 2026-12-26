"""Read what is recent in one competition through Kaggle's API, and store what a report needs.

Downloads go to a temporary folder. The store keeps the forum messages, the two leaderboard downloads that the report
compares, and only a hash and a length for each block of a notebook's code. The log says when a limit stops a run short.
"""

import csv
import hashlib
import io
import json
import logging
import re
import sqlite3
import tempfile
import zipfile
from datetime import timedelta
from pathlib import Path

from kintel import scores
from kintel.client import KaggleClient
from kintel.lineage import build_lineage
from kintel.report import TOP_ROWS, higher_is_better, ranked_scores
from kintel.store import counted, days_before, iso, next_window, utc_now

log = logging.getLogger(__name__)

THREAD_DAYS = 14
NOTEBOOKS_LISTED = 200
SOURCES_PULLED = 50
RANKS_LISTED = 100
OPENING_TOLERANCE = timedelta(seconds=60)
JSON_NOTEBOOKS = {".ipynb", ".irnb", ".ijlnb"}
PROFILE = re.compile(r"(?:https?://(?:www\.)?kaggle\.com)?/([\w-]+)/?")


def run(con: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    """Read topics, threads, leaderboard, notebook ranks and notebooks, then rebuild the lineage.

    The leaderboard comes before the ranks, which take their direction from it. When it cannot be downloaded, the
    notebooks are still read.
    """
    collect_threads(con, client, comp, collect_topics(con, client, comp, active_since(con, comp)))
    try:
        collect_leaderboard(con, client, comp)
    except Exception as exc:
        log.warning("leaderboard: the download failed, so standings come from an earlier one: %s", exc)
    collect_ranks(con, client, comp)
    collect_notebooks(con, client, comp)
    build_lineage(con, comp)


def active_since(con: sqlite3.Connection, comp: str) -> str:
    """The time after which a thread must have been active to be read, unless it is pinned.

    That is THREAD_DAYS ago before any session is finished. After that it is where the last finished session's window
    opened, not where it closed, because that session can have missed a post made while it was collecting. A thread
    that has not changed since it was read is not read again.
    """
    now = utc_now()
    return next_window(con, comp, now).previous or days_before(now, THREAD_DAYS)


def collect_topics(con: sqlite3.Connection, client: KaggleClient, comp: str, since: str) -> set[int]:
    """List the topics, and store the ones that are due. Returns their ids.

    A topic is due when it is pinned, was active after `since`, or is in the store with its thread unread, because an
    earlier run could not read it. A topic already in the store is updated even when it is quiet, because its author
    is no longer taken for a host once it is unpinned.
    """
    now, listing = utc_now(), client.topics(comp)
    window = next_window(con, comp, now)
    read = dict(con.execute("SELECT id, thread_fetched_at IS NOT NULL FROM topics WHERE comp = ?", (comp,)))
    due = {t.id for t in listing if t.is_sticky or not read.get(t.id, True)
           or (iso(t.last_comment_post_date or t.post_date) or now) > since}
    con.executemany(
        """
        INSERT INTO topics (id, comp, title, author_name, post_date, last_comment_date, comment_count, is_sticky, first_seen,
                            new_from)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(id) DO UPDATE SET
            title = excluded.title,
            author_name = COALESCE(excluded.author_name, topics.author_name),
            last_comment_date = excluded.last_comment_date,
            comment_count = excluded.comment_count,
            is_sticky = excluded.is_sticky
        """,
        [
            (t.id, comp, t.title, t.author_name or None, iso(t.post_date),
             iso(t.last_comment_post_date), t.comment_count, int(bool(t.is_sticky)), now, window.previous or window.since)
            for t in listing if t.id in due or t.id in read
        ],
    )
    con.commit()
    log.info("topics: %d listed", len(listing))
    if len(due) < len(listing):
        log.info("topics: left out %s with no activity since %s", counted(len(listing) - len(due), "topic"), since)
    return due


def collect_threads(con: sqlite3.Connection, client: KaggleClient, comp: str, due: set[int]) -> None:
    """Read each of the `due` threads that has changed since it was last read.

    One that could not be read counts as unread, which keeps it due until a run reads it.
    """
    stale = [r[0] for r in con.execute(
        """
        SELECT id FROM topics
        WHERE comp = ?
          AND (thread_fetched_at IS NULL OR comment_count IS NOT thread_comment_count OR last_comment_date > thread_fetched_at)
        """,
        (comp,),
    ) if r[0] in due]
    log.info("threads: %d to read, at least %d requests", len(stale), 3 * len(stale))
    failed = 0
    for i, topic_id in enumerate(stale, 1):
        now = utc_now()
        try:
            messages = client.topic_messages(comp, topic_id)
            topic, comments = client.topic_show(topic_id)
        except Exception as exc:
            log.warning("thread %s failed: %s", topic_id, exc)
            with con:
                con.execute("UPDATE topics SET thread_fetched_at = NULL WHERE id = ?", (topic_id,))
            failed += 1
            continue
        con.executemany(
            """
            INSERT INTO messages (id, topic_id, parent_id, author_name, author_username, post_date, is_deleted, markdown,
                                  first_seen)
            VALUES (:id, :topic_id, :parent_id, :author_name, :author_username, :post_date, :is_deleted, :markdown, :now)
            ON CONFLICT(id) DO UPDATE SET
                parent_id = excluded.parent_id,
                author_name = COALESCE(excluded.author_name, messages.author_name),
                author_username = COALESCE(excluded.author_username, messages.author_username),
                is_deleted = excluded.is_deleted,
                markdown = excluded.markdown
            """,
            [{**row, "now": now} for row in thread_rows(topic, messages, comments)],
        )
        con.execute(
            "UPDATE topics SET thread_fetched_at = ?, thread_comment_count = comment_count, "
            "author_name = COALESCE(?, author_name), author_username = COALESCE(?, author_username) WHERE id = ?",
            (now, topic.author_name or None, _username(topic.author_url), topic_id),
        )
        con.commit()
        if i % 25 == 0:
            log.info("threads: %d of %d", i, len(stale))
    if failed:
        log.warning("threads: %d of %d could not be read; run the command again to retry them", failed, len(stale))


def _username(profile_url: str | None) -> str | None:
    """The username in the address of an author's profile, or None when there is no address or it has another form."""
    match = PROFILE.fullmatch(profile_url or "")
    return match.group(1) if match else None


def _flatten(tree, parent_id=None):
    """Yield (node, parent_id) for a nested SDK message tree, parents before replies."""
    for node in tree or []:
        yield node, parent_id
        yield from _flatten(getattr(node, "replies", None), node.id)


def _opening_id(topic, flat) -> int | None:
    """The earliest top-level message, when it shares the topic's timestamp to within OPENING_TOLERANCE."""
    top_level = [m for m, parent_id in flat if parent_id is None and m.post_date is not None]
    if not top_level or topic.post_date is None:
        return None
    first = min(top_level, key=lambda m: m.post_date)
    return first.id if abs(first.post_date - topic.post_date) <= OPENING_TOLERANCE else None


def thread_rows(topic, messages, comments) -> list[dict]:
    """Merge the message tree (ids, text, structure) with the comment tree (authors).

    The comment tree leaves out the opening post, whose author is the topic's. A message without Markdown keeps
    its HTML as its text.
    """
    flat = list(_flatten(messages))
    authors = {_opening_id(topic, flat): topic, **{c.id: c for c, _ in _flatten(comments) if c.author_name}}
    return [
        {
            "id": msg.id,
            "topic_id": topic.id,
            "parent_id": parent_id,
            "author_name": authors[msg.id].author_name or None if msg.id in authors else None,
            "author_username": _username(authors[msg.id].author_url) if msg.id in authors else None,
            "post_date": iso(msg.post_date),
            "is_deleted": int(bool(msg.is_deleted)),
            "markdown": msg.raw_markdown or msg.content,
        }
        for msg, parent_id in flat
    ]


def _number(value: str | None, kind: type) -> float | int | None:
    try:
        return kind(value)
    except (TypeError, ValueError):
        return None


def _delete_old(con: sqlite3.Connection, comp: str, table: str, time: str) -> None:
    """Delete all but the last time in a table and the last one before the current window, which the report compares."""
    con.execute(
        f"""
        DELETE FROM {table} WHERE comp = :comp
          AND {time} IS NOT (SELECT MAX({time}) FROM {table} WHERE comp = :comp)
          AND {time} IS NOT (SELECT MAX({time}) FROM {table} WHERE comp = :comp AND {time} <= :since)
        """,
        {"comp": comp, "since": next_window(con, comp, utc_now()).since},
    )


def collect_leaderboard(con: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    """Store one leaderboard download and delete old ones."""
    now = utc_now()
    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(client.leaderboard(comp, Path(tmp))) as zf:
        name = next(n for n in zf.namelist() if n.endswith(".csv"))
        with zf.open(name) as fh:
            reader = csv.DictReader(io.TextIOWrapper(fh, encoding="utf-8-sig"))
            rows = [{k.lower(): v for k, v in r.items()} for r in reader]
    con.executemany(
        "INSERT OR REPLACE INTO lb_snapshots (comp, snapshot_at, team_id, team_name, rank, score, submission_count) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [
            (comp, now, int(r["teamid"]), r.get("teamname"), int(r.get("rank") or i),
             _number(r.get("score"), float), _number(r.get("submissioncount"), int))
            for i, r in enumerate(rows, 1)
        ],
    )
    con.execute("DELETE FROM team_members WHERE comp = ?", (comp,))
    con.executemany(
        "INSERT OR IGNORE INTO team_members (comp, team_id, username) VALUES (?, ?, ?)",
        [
            (comp, int(r["teamid"]), username.strip())
            for r in rows
            for username in (r.get("teammemberusernames") or "").split(",")
            if username.strip()
        ],
    )
    _delete_old(con, comp, "lb_snapshots", "snapshot_at")
    con.commit()
    log.info("leaderboard: %d rows", len(rows))


def _store_listing(con: sqlite3.Connection, comp: str, listing: list, now: str) -> None:
    """Upsert the notebooks of one API listing and link them to the competition."""
    con.executemany(
        """
        INSERT INTO notebooks (ref, title, author_name, author_username, total_votes, last_run_time)
        VALUES (?, ?, ?, ?, ?, ?)
        ON CONFLICT(ref) DO UPDATE SET
            title = excluded.title,
            author_name = excluded.author_name,
            total_votes = excluded.total_votes,
            last_run_time = excluded.last_run_time
        """,
        [(k.ref, k.title, k.author, k.ref.split("/")[0], k.total_votes, iso(k.last_run_time)) for k in listing],
    )
    con.executemany(
        "INSERT OR IGNORE INTO notebook_comps (comp, ref, first_seen) VALUES (?, ?, ?)",
        [(comp, k.ref, now) for k in listing],
    )


def collect_ranks(con: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    """Record the first RANKS_LISTED notebooks in Kaggle's own order by best public score.

    The listing gives the order without the scores, so `scores.find` looks up those of the first TOP_ROWS. A search
    that fails leaves the ranks without scores. The latest leaderboard download shows whether high or low scores win.
    Without one, high scores are assumed to win.
    """
    now, high_wins = utc_now(), higher_is_better(ranked_scores(con, comp, utc_now()))
    if high_wins is None:
        log.warning("ranks: no leaderboard download shows whether high or low scores win in %s; assuming high", comp)
    listing = client.notebooks_by_score(comp, RANKS_LISTED, low_wins=high_wins is False)
    _store_listing(con, comp, listing, now)
    con.commit()
    try:
        best = scores.find(client, comp, listing, TOP_ROWS)
    except Exception as exc:
        log.warning("scores: the search failed, so the ranks have no scores: %s", exc)
        best = {}
    con.executemany(
        "INSERT OR REPLACE INTO notebook_score_ranks (comp, listed_at, rank, ref, best_score) VALUES (?, ?, ?, ?, ?)",
        [(comp, now, rank, k.ref, best.get(k.ref)) for rank, k in enumerate(listing, 1)],
    )
    _delete_old(con, comp, "notebook_score_ranks", "listed_at")
    con.commit()
    log.info("ranks: %s in Kaggle's order by score", counted(len(listing), "notebook"))


def collect_notebooks(con: sqlite3.Connection, client: KaggleClient, comp: str) -> None:
    """List the notebooks run most recently, then pull sources that are new or have run since they were pulled.

    Only notebooks in this listing or in the latest `ranks` listing are pulled. The ranked ones come first and in
    rank order, so the limit of SOURCES_PULLED leaves out the least useful.
    """
    listing = client.recent_notebooks(comp, NOTEBOOKS_LISTED)
    _store_listing(con, comp, listing, utc_now())
    con.commit()
    log.info("notebooks: %d listed", len(listing))
    if len(listing) == NOTEBOOKS_LISTED:
        log.info("notebooks: the listing stopped at the %d run most recently", NOTEBOOKS_LISTED)
    ranked = [r[0] for r in con.execute(
        "SELECT ref FROM notebook_score_ranks WHERE comp = :comp AND listed_at = "
        "(SELECT MAX(listed_at) FROM notebook_score_ranks WHERE comp = :comp) ORDER BY rank", {"comp": comp}
    )]
    unread = {r[0] for r in con.execute(
        "SELECT ref FROM notebooks WHERE source_fetched_at IS NULL OR last_run_time > source_fetched_at"
    )}
    to_pull = [ref for ref in dict.fromkeys([*ranked, *(k.ref for k in listing)]) if ref in unread]
    if len(to_pull) > SOURCES_PULLED:
        log.info("notebooks: %d have code not read yet; pulling the %d best-ranked", len(to_pull), SOURCES_PULLED)
    to_pull, failed = to_pull[:SOURCES_PULLED], 0
    for i, ref in enumerate(to_pull, 1):
        try:
            _pull(con, client, ref)
        except Exception as exc:
            log.warning("pull of %s failed: %s", ref, exc)
            failed += 1
        if i % 25 == 0:
            log.info("notebooks: %d of %d", i, len(to_pull))
    log.info("notebooks: %d pulled, %d failed", len(to_pull) - failed, failed)


def _pull(con: sqlite3.Connection, client: KaggleClient, ref: str) -> None:
    """Pull one notebook and replace the hashes stored for it, all or nothing."""
    now = utc_now()
    with tempfile.TemporaryDirectory() as tmp:
        path, metadata = client.pull_notebook(ref, Path(tmp))
        version, blocks = decompose(path)
    with con:
        if con.execute("SELECT source_hash FROM notebooks WHERE ref = ?", (ref,)).fetchone()[0] != version:
            con.execute("DELETE FROM notebook_blocks WHERE ref = ?", (ref,))
            con.executemany("INSERT INTO notebook_blocks (ref, block_hash, n_chars) VALUES (?, ?, ?)",
                            [(ref, block_hash, n_chars) for block_hash, n_chars in blocks.items()])
            con.execute("UPDATE notebooks SET source_hash = ?, code_changed_at = ? WHERE ref = ?", (version, now, ref))
        con.execute(
            "UPDATE notebooks SET source_fetched_at = ?, kernel_id = ?, kernel_sources = ?, dataset_sources = ?, "
            "model_sources = ? WHERE ref = ?",
            (now, metadata.get("id_no"),
             *(json.dumps(metadata.get(key) or []) for key in ("kernel_sources", "dataset_sources", "model_sources")), ref),
        )


def _cells(path: Path) -> list[str]:
    """The source of each code cell of a pulled notebook. A script counts as one cell."""
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix not in JSON_NOTEBOOKS:
        return [text]
    sources = [cell.get("source", "") for cell in json.loads(text).get("cells", []) if cell.get("cell_type") == "code"]
    return ["".join(source) if isinstance(source, list) else source for source in sources]


def split_blocks(source: str) -> list[str]:
    """Split source into blocks of consecutive non-blank lines."""
    blocks, current = [], []
    for line in [*source.splitlines(), ""]:
        if line.strip():
            current.append(line.rstrip())
        elif current:
            blocks.append("\n".join(current))
            current = []
    return blocks


def block_hash(text: str) -> str:
    """Hash with whitespace collapsed, so a reformatted block still matches."""
    return hashlib.sha1(" ".join(text.split()).encode()).hexdigest()


def decompose(path: Path) -> tuple[str, dict[str, int]]:
    """A hash of all the code, and the length of each distinct block by its hash."""
    blocks = [(block_hash(text), len(text)) for cell in _cells(path) for text in split_blocks(cell)]
    version = hashlib.sha1("\n".join(h for h, _ in blocks).encode()).hexdigest()
    return version, dict(blocks)
