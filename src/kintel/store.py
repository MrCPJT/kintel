import math
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

FIRST_WINDOW_DAYS = 3
MARKUP = re.compile(r"([\\`|\[\]<])")
HIDDEN = re.compile("[\0-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff\U000e0000-\U000e0fff]")
SCHEMA = """
CREATE TABLE IF NOT EXISTS topics (
  id INTEGER PRIMARY KEY, comp TEXT NOT NULL, title TEXT, author_name TEXT, author_username TEXT, post_date TEXT,
  last_comment_date TEXT, comment_count INTEGER, is_sticky INTEGER, first_seen TEXT NOT NULL,
  new_from TEXT NOT NULL DEFAULT '', thread_fetched_at TEXT, thread_comment_count INTEGER
);
CREATE TABLE IF NOT EXISTS messages (
  id INTEGER PRIMARY KEY, topic_id INTEGER NOT NULL REFERENCES topics(id), parent_id INTEGER, author_name TEXT,
  author_username TEXT, post_date TEXT, is_deleted INTEGER NOT NULL DEFAULT 0, markdown TEXT,
  first_seen TEXT NOT NULL, extracted INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS messages_topic ON messages(topic_id);
CREATE TABLE IF NOT EXISTS claims (
  id INTEGER PRIMARY KEY, comp TEXT NOT NULL, message_id INTEGER NOT NULL REFERENCES messages(id), technique TEXT,
  cv REAL, lb REAL, summary TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS notebooks (
  ref TEXT PRIMARY KEY, title TEXT, author_name TEXT, author_username TEXT, total_votes INTEGER, last_run_time TEXT,
  source_fetched_at TEXT, source_hash TEXT, code_changed_at TEXT, kernel_id INTEGER, kernel_sources TEXT,
  dataset_sources TEXT, model_sources TEXT
);
CREATE TABLE IF NOT EXISTS notebook_comps (
  comp TEXT NOT NULL, ref TEXT NOT NULL REFERENCES notebooks(ref), first_seen TEXT NOT NULL, PRIMARY KEY (comp, ref)
);
CREATE TABLE IF NOT EXISTS notebook_blocks (
  ref TEXT NOT NULL REFERENCES notebooks(ref), block_hash TEXT NOT NULL, n_chars INTEGER NOT NULL,
  PRIMARY KEY (ref, block_hash)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS notebook_score_ranks (
  comp TEXT NOT NULL, listed_at TEXT NOT NULL, rank INTEGER NOT NULL, ref TEXT NOT NULL, best_score REAL,
  PRIMARY KEY (comp, listed_at, rank)
);
CREATE TABLE IF NOT EXISTS lb_snapshots (
  comp TEXT NOT NULL, snapshot_at TEXT NOT NULL, team_id INTEGER NOT NULL, team_name TEXT, rank INTEGER, score REAL,
  submission_count INTEGER, PRIMARY KEY (comp, snapshot_at, team_id)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS team_members (
  comp TEXT NOT NULL, team_id INTEGER NOT NULL, username TEXT NOT NULL, PRIMARY KEY (comp, team_id, username)
);
CREATE TABLE IF NOT EXISTS catchups (
  id INTEGER PRIMARY KEY, comp TEXT NOT NULL, since TEXT NOT NULL, until TEXT NOT NULL, done_at TEXT
);
"""

sqlite3.register_adapter(str, lambda text: HIDDEN.sub("", text))


def data_folder() -> Path:
    return Path(os.environ.get("KINTEL_HOME") or "~/.local/share/kintel").expanduser().resolve()


def connect() -> sqlite3.Connection:
    folder = data_folder()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "kintel.db", timeout=60)
    db.row_factory = sqlite3.Row
    db.executescript(SCHEMA)
    db.execute("PRAGMA foreign_keys = ON")
    return db


def in_window(time: str) -> str:
    return f"({time} > :since AND {time} <= :until)"


@dataclass(frozen=True)
class Window:
    since: str
    until: str
    previous: str | None = None

    def new_post(self, table: str) -> str:
        posted = f"COALESCE({table}.post_date, {table}.first_seen)"
        if self.previous is None:
            return in_window(posted)
        return f"({in_window(f'{table}.first_seen')} AND {posted} > t.new_from)"

    def new_notebook(self) -> str:
        ran = "COALESCE(n.last_run_time, c.first_seen)"
        if self.previous is None:
            return in_window(ran)
        unread = f"{in_window(ran)} AND {ran} > COALESCE(n.source_fetched_at, '')"
        return f"({ran} > :previous AND ({in_window('c.first_seen')} OR {in_window('n.code_changed_at')} OR {unread}))"


def next_window(db: sqlite3.Connection, comp: str, until: str) -> Window:
    last = db.execute(
        "SELECT since, until FROM catchups WHERE comp = ? AND done_at IS NOT NULL ORDER BY until DESC, id DESC LIMIT 1",
        (comp,),
    ).fetchone()
    if last:
        return Window(last["until"], until, previous=last["since"])
    return Window(iso(datetime.fromisoformat(until) - timedelta(days=FIRST_WINDOW_DAYS)), until)


def open_window(db: sqlite3.Connection, comp: str) -> Window:
    window = next_window(db, comp, utc_now())
    with db:
        db.execute("DELETE FROM catchups WHERE comp = ? AND done_at IS NULL", (comp,))
        db.execute("INSERT INTO catchups (comp, since, until) VALUES (?, ?, ?)", (comp, window.since, window.until))
    return window


def pending_window(db: sqlite3.Connection, comp: str) -> Window:
    row = db.execute("SELECT until FROM catchups WHERE comp = ? AND done_at IS NULL", (comp,)).fetchone()
    if not row:
        raise ValueError(f"no session is open for {comp}; run collect first")
    return next_window(db, comp, row["until"])


def close_window(db: sqlite3.Connection, comp: str) -> Window:
    window = pending_window(db, comp)
    with db:
        db.execute("UPDATE catchups SET done_at = ? WHERE comp = ? AND done_at IS NULL", (utc_now(), comp))
    return window


def utc_now() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


def iso(time: datetime | None) -> str | None:
    return time.isoformat() if time else None


def file_time(time: str) -> str:
    return re.sub("[-:]", "", time) + "Z"


def to_number(value: object) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) and not isinstance(value, bool) else None


def counted(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def escape(text: object) -> str:
    return MARKUP.sub(r"\\\1", " ".join(str(text).split()))


def in_quotes(text: object) -> str:
    return '"' + escape(text).replace('"', "'") + '"'
