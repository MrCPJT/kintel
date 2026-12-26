"""The data folder, the SQLite store, the window of a session, and the small helpers that every other module uses."""

import os
import re
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from importlib.resources import files
from pathlib import Path

FIRST_WINDOW_DAYS = 3
SPECIAL = re.compile(r"([\\`|\[\]<])")


def data_folder(env: Mapping[str, str] = os.environ) -> Path:
    """KINTEL_HOME if set, else ~/.local/share/kintel. The store and every file that kintel writes go here.

    It is never the code's own folder, because Claude Code replaces a plugin's folder on update.
    """
    if env.get("KINTEL_HOME"):
        return Path(env["KINTEL_HOME"]).expanduser().resolve()
    return Path.home() / ".local" / "share" / "kintel"


DATA = data_folder()
DB_PATH = DATA / "kintel.db"


def connect(path: Path = DB_PATH) -> sqlite3.Connection:
    """Open the store and apply the schema, which only creates what is missing."""
    path.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(path, timeout=60)
    con.row_factory = sqlite3.Row
    con.executescript(files("kintel").joinpath("schema.sql").read_text(encoding="utf-8"))
    con.execute("PRAGMA foreign_keys = ON")
    return con


class Hosts:
    """The competition's hosts, taken to be the authors of its pinned topics.

    Display names are not unique, so a host is known by username. The display name stands in only for a host whose
    username Kaggle does not give.
    """

    def __init__(self, con: sqlite3.Connection, comp: str):
        authors = [tuple(r) for r in con.execute(
            "SELECT author_username, author_name FROM topics WHERE comp = ? AND is_sticky AND author_name IS NOT NULL", (comp,)
        )]
        self.usernames = {username for username, _ in authors if username}
        self.names = {name for _, name in authors} - {name for username, name in authors if username}

    def wrote(self, row: sqlite3.Row) -> bool:
        """Whether a host is the author of a message or notebook, from its `author_username` and `author_name`."""
        return row["author_username"] in self.usernames or row["author_name"] in self.names


@dataclass(frozen=True)
class Window:
    """The time a session covers, after `since` and up to `until`, in naive UTC.

    The first window goes by post date. A later one goes by when a post entered the store, so a post made while the
    last session was collecting is in exactly one window. A quiet thread that becomes active again enters the store
    with all its old posts, so a later window also leaves out posts from before the thread's `new_from`. That is where
    the last finished session's window opened when the thread was stored, so a thread that no run could read for a
    while still brings the posts missed. `previous` is the same time for this window, and notebooks go by it.
    """

    since: str
    until: str
    previous: str | None = None

    @property
    def params(self) -> dict[str, str | None]:
        return {"since": self.since, "until": self.until, "previous": self.previous}

    def holds(self, table: str) -> str:
        """SQL that is true for a row of messages `m` or topics `t` that is new in this window. Both need the topic as `t`."""
        posted = f"COALESCE({table}.post_date, {table}.first_seen)"
        if self.previous is None:
            return f"({posted} > :since AND {posted} <= :until)"
        return f"({table}.first_seen > :since AND {table}.first_seen <= :until AND {posted} > t.new_from)"

    def holds_notebook(self) -> str:
        """The same for notebooks `n` joined to notebook_comps `c`. A new run counts once its code is found to have
        changed, or while its code is still waiting to be pulled."""
        ran = "COALESCE(n.last_run_time, c.first_seen)"
        if self.previous is None:
            return f"({ran} > :since AND {ran} <= :until)"
        return f"""({ran} > :previous AND (
            (c.first_seen > :since AND c.first_seen <= :until)
            OR (n.code_changed_at > :since AND n.code_changed_at <= :until)
            OR ({ran} > :since AND {ran} <= :until AND {ran} > COALESCE(n.source_fetched_at, ''))))"""


def next_window(con: sqlite3.Connection, comp: str, until: str) -> Window:
    """From the end of the last finished session, or FIRST_WINDOW_DAYS back when there is none."""
    last = con.execute(
        "SELECT since, until FROM catchups WHERE comp = ? AND done_at IS NOT NULL ORDER BY until DESC, id DESC LIMIT 1", (comp,)
    ).fetchone()
    if last is None:
        return Window(days_before(until, FIRST_WINDOW_DAYS), until)
    return Window(last["until"], until, previous=last["since"])


def open_window(con: sqlite3.Connection, comp: str) -> Window:
    """Record the next window as pending, in place of any pending one."""
    window = next_window(con, comp, utc_now())
    with con:
        con.execute("DELETE FROM catchups WHERE comp = ? AND done_at IS NULL", (comp,))
        con.execute("INSERT INTO catchups (comp, since, until) VALUES (?, ?, ?)", (comp, window.since, window.until))
    return window


def pending_window(con: sqlite3.Connection, comp: str) -> Window:
    """The window of the session that is not finished yet."""
    row = con.execute("SELECT until FROM catchups WHERE comp = ? AND done_at IS NULL", (comp,)).fetchone()
    if row is None:
        raise ValueError(f"no session is open for {comp}; run collect first")
    return next_window(con, comp, row["until"])


def finish(con: sqlite3.Connection, comp: str) -> str:
    """Mark the pending session as finished, so the next window starts where it ended."""
    window = pending_window(con, comp)
    con.execute("UPDATE catchups SET done_at = ? WHERE comp = ? AND done_at IS NULL", (utc_now(), comp))
    con.commit()
    return window.until


def utc_now() -> str:
    """Current UTC time as naive ISO text, matching the SDK's timestamp format."""
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds")


def days_before(at: str, days: int) -> str:
    return (datetime.fromisoformat(at) - timedelta(days=days)).isoformat(timespec="seconds")


def stamp(at: str) -> str:
    """A naive UTC time for use in a file name, e.g. 20260501T120000Z."""
    return at.replace("-", "").replace(":", "") + "Z"


def iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def counted(n: int, noun: str) -> str:
    return f"{n:,} {noun}{'' if n == 1 else 's'}"


def escape(text) -> str:
    """Text written by a stranger, on one line, with every character escaped that could split a table cell or open a
    link, code or HTML."""
    return SPECIAL.sub(r"\\\1", " ".join(str(text).split()))
