import itertools
import json
import math
import re
import sqlite3
import unicodedata
from pathlib import Path

from kintel.store import Window, file_time, to_number, utc_now

BATCH_SIZE = 40
MAX_QUOTE_WORDS, MAX_FIELD_CHARS = 20, 500
PARENT_CHARS = 400
NUMBER = re.compile(r"(\d*\.?\d+(?:e[+-]?\d+)?)(\s*(?:%|percent))?", re.IGNORECASE)
LINK = re.compile(r"!?\[([^\[\]]*)\]\([^()]*\)")
MARKS = re.compile(r"[*_`~\\\[\]]|^[^\S\n]*[>#]+", re.MULTILINE)
PUNCTUATION = str.maketrans("‘’“”–—−", "''\"\"---", "\u00ad\u200b\u200c\u200d\u200e\u200f\u2060\ufeff")


def queue(db: sqlite3.Connection, comp: str, window: Window) -> list[dict]:
    rows = db.execute(
        f"""
        SELECT m.id, m.author_name, m.post_date, t.title, m.markdown, p.author_name AS parent_author,
               substr(p.markdown, 1, {PARENT_CHARS}) AS parent_text
        FROM messages m JOIN topics t ON t.id = m.topic_id LEFT JOIN messages p ON p.id = m.parent_id
        WHERE t.comp = :comp AND NOT m.is_deleted AND m.markdown IS NOT NULL AND NOT m.extracted
          AND {window.new_post("m")}
        ORDER BY m.post_date DESC, m.id DESC
        """,
        {"comp": comp, **vars(window)},
    )
    return [dict(row) for row in rows]


def write_batches(messages: list[dict], folder: Path) -> list[Path]:
    folder.mkdir(parents=True, exist_ok=True)
    now, paths = file_time(utc_now()), []
    for number, batch in enumerate(itertools.batched(messages, BATCH_SIZE), 1):
        path = folder / f"{now}-{number:03d}.json"
        path.write_text(json.dumps(batch, ensure_ascii=False, indent=1), encoding="utf-8")
        paths.append(path)
    return paths


def plain(text: str) -> str:
    text = LINK.sub(r"\1", unicodedata.normalize("NFKC", text).translate(PUNCTUATION))
    return "".join(MARKS.sub("", text).casefold().split())


def states(text: str, score: float) -> bool:
    text = unicodedata.normalize("NFKC", text)
    for version in (text, text.replace(",", "."), text.replace(",", "")):
        for number, percent in NUMBER.findall(version):
            values = (float(number), float(number) / 100) if percent else (float(number),)
            if any(math.isclose(abs(score), value) for value in values):
                return True
    return False


def claim_problem(claim: dict, text: str) -> str:
    for field in ("technique", "summary", "quote"):
        if not isinstance(claim.get(field), str | None):
            return f"{field} is not text: {claim[field]!r}"
        if len(claim.get(field) or "") > MAX_FIELD_CHARS:
            return f"{field} is over the limit of {MAX_FIELD_CHARS} characters"
    quote = claim.get("quote") or ""
    if not (claim.get("summary") or "").strip():
        return "claim without a summary"
    if not plain(quote):
        return "claim without a quote"
    if len(quote.split()) > MAX_QUOTE_WORDS:
        return f"quote of {len(quote.split())} words, over the limit of {MAX_QUOTE_WORDS}"
    if plain(quote) not in plain(text):
        return f"quote is not in the message: {quote!r}"
    for field in ("cv", "lb"):
        if claim.get(field) is None:
            continue
        score = to_number(claim[field])
        if score is None:
            return f"{field} is not a number: {claim[field]!r}"
        if not states(text, score):
            return f"{field} is not in the message: {claim[field]!r}"
    return ""


def is_list_of_objects(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, dict) for item in value)


def add(db: sqlite3.Connection, comp: str, path: Path) -> tuple[int, int]:
    results = json.loads(path.read_text(encoding="utf-8"))
    if not is_list_of_objects(results):
        raise ValueError(f"{path.name} is not a list of message results")
    checked: dict[int, list[dict]] = {}
    for result in results:
        message = db.execute(
            "SELECT m.id, m.markdown FROM messages m JOIN topics t ON t.id = m.topic_id WHERE m.id = ? AND t.comp = ?",
            (str(result.get("message_id")), comp),
        ).fetchone()
        if not message:
            raise ValueError(f"message {result.get('message_id')!r} is not in {comp}")
        name, claims = f"message {message['id']}", result.get("claims")
        if message["id"] in checked:
            raise ValueError(f"{name} is in the file twice")
        if not is_list_of_objects(claims):
            raise ValueError(f"{name}: claims is not a list of objects")
        for claim in claims:
            if problem := claim_problem(claim, message["markdown"] or ""):
                raise ValueError(f"{name}: {problem}")
        checked[message["id"]] = claims
    with db:
        for message_id, claims in checked.items():
            db.execute("DELETE FROM claims WHERE message_id = ?", (message_id,))
            db.execute("UPDATE messages SET extracted = 1 WHERE id = ?", (message_id,))
            for claim in claims:
                technique = (claim.get("technique") or "").strip().lower() or None
                cv, lb = to_number(claim.get("cv")), to_number(claim.get("lb"))
                db.execute(
                    "INSERT INTO claims (comp, message_id, technique, cv, lb, summary) VALUES (?, ?, ?, ?, ?, ?)",
                    (comp, message_id, technique, cv, lb, claim["summary"]),
                )
    return len(checked), sum(map(len, checked.values()))
