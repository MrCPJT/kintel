"""Show which notebooks share code, by the blocks they have in common."""

import logging
import sqlite3
from collections import Counter, defaultdict

log = logging.getLogger(__name__)

MIN_BLOCK_CHARS = 40
LONG_BLOCK_CHARS = 500
MAX_BLOCK_SHARE = 0.2
MIN_COMMON_SOURCES = 20
MIN_PARENT_SHARE = 0.5

READ = "(l.ref IS NOT NULL AND COALESCE(n.last_run_time, '') <= n.source_fetched_at)"


def describe(row: sqlite3.Row) -> str:
    """A notebook's lineage in words, from its `read`, `parent_ref` and `share`. READ selects `read`.

    Only pulled notebooks are compared, so a notebook without a parent can still share code with one not pulled.
    """
    if not row["read"]:
        return "latest code not read"
    if row["parent_ref"] is None:
        return "no parent among the notebooks read"
    return f"shares about {row['share']:.0%} of its code with `{row['parent_ref']}`"


def build_lineage(con: sqlite3.Connection, comp: str) -> None:
    """Find each notebook's closest earlier notebook by shared code, and write one notebook_lineage row for each.

    A notebook's parent is the earlier notebook that shares the most of its latest pulled code, if that is at least
    MIN_PARENT_SHARE by characters. The earliest wins a tie. "Earlier" means a lower kernel id, because Kaggle assigns
    ids in creation order. Identical code always links to the first notebook that has it.

    Short blocks are ignored, and boilerplate such as imports does not help to choose a parent. Boilerplate is a block
    in more than MAX_BLOCK_SHARE of the distinct sources and in more than MIN_COMMON_SOURCES of them. A block of
    LONG_BLOCK_CHARS or more always counts, because unrelated notebooks rarely share one. A notebook that is mostly
    boilerplate is compared on all of its blocks, because a popular starter looks like boilerplate too.

    The stored share is of all the notebook's code, boilerplate included, so it can be lower than MIN_PARENT_SHARE.
    """
    order, source_of = [], {}
    for ref, source in con.execute(
        """
        SELECT n.ref, n.source_hash FROM notebook_comps c JOIN notebooks n ON n.ref = c.ref
        WHERE c.comp = ? AND n.source_hash IS NOT NULL
        ORDER BY n.kernel_id IS NULL, n.kernel_id, n.ref
        """,
        (comp,),
    ):
        order.append(ref)
        source_of[ref] = source
    blocks: dict[str, dict[str, int]] = defaultdict(dict)
    for source, block_hash, n_chars in con.execute(
        """
        SELECT n.source_hash, b.block_hash, b.n_chars
        FROM notebook_comps c JOIN notebooks n ON n.ref = c.ref JOIN notebook_blocks b ON b.ref = n.ref
        WHERE c.comp = ? AND b.n_chars >= ?
        """,
        (comp, MIN_BLOCK_CHARS),
    ):
        blocks[source][block_hash] = n_chars

    frequency = Counter(block_hash for owned in blocks.values() for block_hash in owned)
    most = max(MIN_COMMON_SOURCES, MAX_BLOCK_SHARE * len(blocks))

    position = {ref: i for i, ref in enumerate(order)}
    first_with: dict[str, str] = {}
    postings: dict[str, list[str]] = defaultdict(list)
    rows = []
    for ref in order:
        every = blocks.get(source_of[ref], {})
        own = {h: c for h, c in every.items() if frequency[h] <= most or c >= LONG_BLOCK_CHARS}
        if len(every) > 1 and sum(own.values()) < MIN_PARENT_SHARE * sum(every.values()):
            own = every
        parent = first_with.setdefault(source_of[ref], ref) if every else None
        if parent == ref:
            overlap = Counter()
            for block_hash, n_chars in own.items():
                for earlier in postings[block_hash]:
                    overlap[earlier] += n_chars
            for block_hash in every:
                postings[block_hash].append(ref)
            parent = max(overlap, key=lambda other: (overlap[other], -position[other]), default=None)
            if overlap[parent] < MIN_PARENT_SHARE * sum(own.values()):
                parent = None
        shared = sum(n_chars for block_hash, n_chars in every.items() if parent and block_hash in blocks[source_of[parent]])
        rows.append((comp, ref, parent, round(shared / sum(every.values()), 3) if parent else 0.0))

    con.execute("DELETE FROM notebook_lineage WHERE comp = ?", (comp,))
    con.executemany("INSERT INTO notebook_lineage (comp, ref, parent_ref, share) VALUES (?, ?, ?, ?)", rows)
    con.commit()
    log.info("lineage: %d notebooks compared, %d with a parent", len(rows), sum(r[2] is not None for r in rows))
