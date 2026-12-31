import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from pathlib import Path

MIN_BLOCK_CHARS, LONG_BLOCK_CHARS = 40, 500
COMMON_SHARE, MIN_COMMON_SOURCES = 0.2, 20
MIN_PARENT_SHARE = 0.5
JSON_NOTEBOOKS = {".ipynb", ".irnb", ".ijlnb"}


def cells(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix not in JSON_NOTEBOOKS:
        return [text]
    return ["".join(c.get("source", "")) for c in json.loads(text).get("cells", []) if c.get("cell_type") == "code"]


def split_blocks(source: str) -> list[str]:
    text = "\n".join(line.rstrip() for line in source.splitlines())
    return [block for block in re.split(r"\n{2,}", text.strip("\n")) if block]


def sha1(text: str) -> str:
    return hashlib.sha1(text.encode(errors="replace")).hexdigest()


def decompose(path: Path) -> tuple[str, dict[str, int]]:
    blocks = [(sha1(" ".join(text.split())), len(text)) for cell in cells(path) for text in split_blocks(cell)]
    return sha1("\n".join(block for block, _ in blocks)), dict(blocks)


def find_parents(db: sqlite3.Connection, comp: str) -> dict[str, tuple[str | None, float]]:
    source_of = dict(
        db.execute(
            """
            SELECT ref, n.source_hash FROM notebook_comps c JOIN notebooks n USING (ref)
            WHERE c.comp = ? AND n.source_hash IS NOT NULL ORDER BY n.kernel_id IS NULL, n.kernel_id, ref
            """,
            (comp,),
        ).fetchall()
    )
    blocks: dict[str, dict[str, int]] = defaultdict(dict)
    for source, block, size in db.execute(
        """
        SELECT n.source_hash, b.block_hash, b.n_chars
        FROM notebook_comps c JOIN notebooks n USING (ref) JOIN notebook_blocks b USING (ref)
        WHERE c.comp = ? AND b.n_chars >= ?
        """,
        (comp, MIN_BLOCK_CHARS),
    ):
        blocks[source][block] = size
    copies = Counter(block for code in blocks.values() for block in code)
    most_copies = max(MIN_COMMON_SOURCES, COMMON_SHARE * len(blocks))

    originals: dict[str, str] = {}
    holders: dict[str, list[str]] = defaultdict(list)
    parents = {}
    for ref, source in source_of.items():
        code = blocks.get(source, {})
        telling = {b: size for b, size in code.items() if copies[b] <= most_copies or size >= LONG_BLOCK_CHARS}
        if len(code) > 1 and sum(telling.values()) < MIN_PARENT_SHARE * sum(code.values()):
            telling = code
        parent = originals.setdefault(source, ref) if code else None
        if parent == ref:
            overlap = Counter()
            for block, size in telling.items():
                overlap.update(dict.fromkeys(holders[block], size))
            for block in code:
                holders[block].append(ref)
            parent = max(originals.values(), key=overlap.__getitem__)
            if not overlap[parent] or overlap[parent] < MIN_PARENT_SHARE * sum(telling.values()):
                parent = None
        shared = sum(size for b, size in code.items() if b in blocks[source_of[parent]]) if parent else 0
        parents[ref] = parent, round(shared / sum(code.values()), 3) if parent else 0.0
    return parents
