"""Queue forum messages for claim extraction and store the claims a model returns.

Extraction itself runs in a Claude Code session, under the agent in agents/claim-extractor.md, which says what a
claim is. This module only prepares batches and checks what comes back.
"""

import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

from kintel.store import Window, stamp, utc_now

PARENT_CHARS = 400
QUOTE_WORDS = 20
BATCH_SIZE = 40
NUMBER = re.compile(r"(\d*\.?\d+(?:e[+-]?\d+)?)(\s*(?:%|percent))?", re.IGNORECASE)
LINK = re.compile(r"!?\[([^\]]*)\]\([^)]*\)")
MARKS = re.compile(r"[*_`~\\]|^\s*[>#]+", re.MULTILINE)
PUNCTUATION = str.maketrans("\u2018\u2019\u201c\u201d\u2013\u2014\u2212", "''\"\"---")


def _waiting(con: sqlite3.Connection, comp: str, window: Window, select: str) -> sqlite3.Cursor:
    """Select from the window's messages that no model has read, newest first."""
    return con.execute(
        f"""
        SELECT {select} FROM messages m JOIN topics t ON t.id = m.topic_id LEFT JOIN messages p ON p.id = m.parent_id
        WHERE t.comp = :comp AND NOT m.is_deleted AND m.markdown IS NOT NULL AND NOT m.extracted
          AND {window.holds("m")}
        ORDER BY m.post_date DESC, m.id DESC
        """,
        {"comp": comp, **window.params},
    )


def waiting(con: sqlite3.Connection, comp: str, window: Window) -> int:
    """The number of messages in the window that no model has read."""
    return _waiting(con, comp, window, "COUNT(*)").fetchone()[0]


def queue(con: sqlite3.Connection, comp: str, window: Window) -> list[dict]:
    """The messages that `waiting` counts, with their thread title and parent for context."""
    return [dict(r) for r in _waiting(
        con, comp, window,
        "m.id, m.author_name, m.post_date, t.title, m.markdown, p.author_name AS parent_author, "
        f"substr(p.markdown, 1, {PARENT_CHARS}) AS parent_text",
    )]


def write_batches(messages: list[dict], folder: Path, size: int = BATCH_SIZE) -> list[Path]:
    """Write the messages to JSON files of at most `size` each, named by the time and a number, and return their paths."""
    folder.mkdir(parents=True, exist_ok=True)
    at, paths = stamp(utc_now()), []
    for start in range(0, len(messages), size):
        paths.append(folder / f"{at}-{len(paths) + 1:03d}.json")
        paths[-1].write_text(json.dumps(messages[start:start + size], ensure_ascii=False, indent=1), encoding="utf-8")
    return paths


def _normal(text: str) -> str:
    """Text without case, spacing, link targets and Markdown marks, and with plain quotes and dashes.

    A model often changes these when it copies a phrase, and none of them changes what was said.
    """
    text = LINK.sub(r"\1", unicodedata.normalize("NFKC", text).translate(PUNCTUATION))
    return "".join(MARKS.sub("", text).casefold().split())


def _number(value) -> float | None:
    if value is None:
        return None
    number = float(value)
    if isinstance(value, bool) or not math.isfinite(number):
        raise ValueError(value)
    return number


def _states(text: str, score: float) -> bool:
    """Whether the text holds the number, which may have a decimal comma, commas between thousands, or a percent
    sign or the word after it.

    The sign of the number is not compared.
    """
    text = unicodedata.normalize("NFKC", text)
    versions = (text, text.replace(",", "."), text.replace(",", ""))
    found = [(float(number), percent) for version in versions for number, percent in NUMBER.findall(version)]
    return any(math.isclose(abs(score), n) or percent and math.isclose(abs(score), n / 100) for n, percent in found)


def _checked(claim: dict, message: sqlite3.Row) -> dict:
    """The claim with its scores as numbers. Raises ValueError naming the message when a field is wrong.

    The quote ties the claim to the message and is not stored. Any field that is not named here is ignored.
    """
    where = f"message {message['id']}"
    for field in ("technique", "summary", "quote"):
        if not isinstance(claim.get(field), str | None):
            raise ValueError(f"{where}: {field} is not text: {claim[field]!r}")
    if not (claim.get("summary") or "").strip():
        raise ValueError(f"{where}: claim without a summary")
    quote = claim.get("quote") or ""
    if not _normal(quote):
        raise ValueError(f"{where}: claim without a quote")
    if len(quote.split()) > QUOTE_WORDS:
        raise ValueError(f"{where}: quote of {len(quote.split())} words, over the limit of {QUOTE_WORDS}")
    if _normal(quote) not in _normal(message["markdown"] or ""):
        raise ValueError(f"{where}: quote is not in the message: {quote!r}")
    scores = {}
    for field in ("cv", "lb"):
        try:
            scores[field] = _number(claim.get(field))
        except (TypeError, ValueError, OverflowError):
            raise ValueError(f"{where}: {field} is not a number: {claim[field]!r}") from None
        if scores[field] is not None and not _states(message["markdown"] or "", scores[field]):
            raise ValueError(f"{where}: {field} is not in the message: {claim[field]!r}")
    return {**claim, **scores}


def _message(con: sqlite3.Connection, comp: str, message_id) -> sqlite3.Row:
    if not isinstance(message_id, int | str) or not str(message_id).isdecimal():
        raise ValueError(f"message_id is not a whole number: {message_id!r}")
    row = con.execute(
        "SELECT m.id, m.markdown FROM messages m JOIN topics t ON t.id = m.topic_id WHERE m.id = ? AND t.comp = ?",
        (str(message_id), comp),
    ).fetchone()
    if row is None:
        raise ValueError(f"message {message_id} is not in {comp}")
    return row


def add(con: sqlite3.Connection, comp: str, path: Path) -> tuple[int, int]:
    """Store claims from a JSON file of [{"message_id": ..., "claims": [...]}, ...].

    Every listed message is marked as extracted, including those with no claims. The whole file is checked
    before any of it is stored. Returns (messages, claims) stored.
    """
    results = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(results, list) or not all(isinstance(r, dict) for r in results):
        raise ValueError(f"{path.name} is not a list of message results")
    checked, seen = [], set()
    for result in results:
        message, found = _message(con, comp, result.get("message_id")), result.get("claims")
        if message["id"] in seen:
            raise ValueError(f"message {message['id']} is in the file twice")
        seen.add(message["id"])
        if found is None:
            found = []
        if not isinstance(found, list) or not all(isinstance(claim, dict) for claim in found):
            raise ValueError(f"message {message['id']}: claims is not a list of objects")
        checked.append((message, [_checked(claim, message) for claim in found]))
    for message, claims in checked:
        con.execute("DELETE FROM claims WHERE message_id = ?", (message["id"],))
        con.executemany(
            "INSERT INTO claims (comp, message_id, technique, cv, lb, summary) VALUES (?, ?, ?, ?, ?, ?)",
            [(comp, message["id"], (c.get("technique") or "").strip().lower() or None, c["cv"], c["lb"], c["summary"])
             for c in claims],
        )
        con.execute("UPDATE messages SET extracted = 1 WHERE id = ?", (message["id"],))
    con.commit()
    return len(checked), sum(len(claims) for _, claims in checked)
