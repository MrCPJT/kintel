import pytest

from kintel.lineage import READ, build_lineage, describe
from kintel.store import connect

IMPORTS = "import numpy as np, pandas as pd, torch, sklearn"


def _block(name, length=50):
    return f"{name:-<{length}}"


def _add(con, ref, kernel_id, texts):
    con.execute("INSERT INTO notebooks (ref, kernel_id, source_hash) VALUES (?, ?, ?)", (ref, kernel_id, "\n\n".join(texts)))
    con.execute("INSERT INTO notebook_comps VALUES ('comp', ?, 't')", (ref,))
    con.executemany("INSERT INTO notebook_blocks VALUES (?, ?, ?)", [(ref, text, len(text)) for text in texts])


def _own(kernel_id, *names):
    return [IMPORTS, f"n = {kernel_id}", *map(_block, names)]


@pytest.fixture
def con(tmp_path):
    con = connect(tmp_path / "store.db")
    _add(con, "a/base", 1, _own(1, "x", "y"))
    _add(con, "b/fork", 2, _own(2, "x", "y", "z"))
    _add(con, "c/fork-of-fork", 3, _own(3, "x", "z", "w"))
    _add(con, "d/own-work", 4, [*_own(4, "y"), _block("u", 52)])
    for i in range(20):
        _add(con, f"f/filler-{i}", 10 + i, _own(10 + i, f"filler-{i}"))
    return con


def _lineage(con):
    return {r["ref"]: r for r in con.execute("SELECT * FROM notebook_lineage WHERE comp = 'comp'")}


def test_each_notebook_links_to_the_earlier_notebook_it_shares_most_code_with(con):
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert (rows["a/base"]["parent_ref"], rows["a/base"]["share"]) == (None, 0)
    assert rows["b/fork"]["parent_ref"] == "a/base"
    assert rows["c/fork-of-fork"]["parent_ref"] == "b/fork"


def test_boilerplate_does_not_help_to_choose_a_parent_and_a_small_overlap_is_none(con):
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert rows["d/own-work"]["parent_ref"] is None
    assert rows["f/filler-0"]["parent_ref"] is None


def test_the_share_is_of_all_the_code_long_enough_to_compare(tmp_path):
    con = connect(tmp_path / "store.db")
    common = _block("common", 490)
    _add(con, "a/base", 1, ["n = 1", _block("shared", 255), _block("rest", 300)])
    _add(con, "b/new", 2, ["n = 2", common, _block("shared", 255), _block("own", 255)])
    _add(con, "c/newer", 3, ["n = 3", common, _block("shared", 255), _block("own", 255), _block("last")])
    for i in range(25):
        _add(con, f"f/filler-{i}", 10 + i, [common, _block(f"filler-{i}", 600)])
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert (rows["b/new"]["parent_ref"], rows["b/new"]["share"]) == ("a/base", 0.255)
    assert (rows["c/newer"]["parent_ref"], rows["c/newer"]["share"]) == ("b/new", round(1000 / 1050, 3))


def test_kernel_ids_decide_which_notebook_came_first_and_one_without_an_id_comes_last(con):
    con.execute("UPDATE notebooks SET kernel_id = 9 WHERE ref = 'a/base'")
    con.execute("UPDATE notebooks SET kernel_id = NULL WHERE ref = 'b/fork'")
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert rows["c/fork-of-fork"]["parent_ref"] is None
    assert rows["a/base"]["parent_ref"] == rows["b/fork"]["parent_ref"] == "c/fork-of-fork"


@pytest.mark.parametrize("notebooks, forks", [(9, 1), (300, 100)])
def test_exact_copies_link_to_the_original_however_large_their_share_of_the_field(tmp_path, notebooks, forks):
    con = connect(tmp_path / "store.db")
    _add(con, "z/original", 1, _own(1, "x", "y"))
    for i in range(forks):
        _add(con, f"a/copy-{i}", 2 + i, _own(1, "x", "y"))
    for i in range(notebooks - forks - 1):
        _add(con, f"f/filler-{i}", 1000 + i, _own(1000 + i, f"filler-{i}", f"other-{i}"))
    build_lineage(con, "comp")
    children = [r for r in _lineage(con).values() if r["parent_ref"]]
    assert len(children) == forks
    assert {(r["parent_ref"], r["share"]) for r in children} == {("z/original", 1.0)}


def test_a_copy_made_of_boilerplate_alone_still_links_to_its_original(con):
    _add(con, "p/plain", 50, [IMPORTS])
    _add(con, "q/plain-copy", 51, [IMPORTS])
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert rows["p/plain"]["parent_ref"] is None
    assert (rows["q/plain-copy"]["parent_ref"], rows["q/plain-copy"]["share"]) == ("p/plain", 1.0)


def test_a_long_block_counts_however_many_notebooks_hold_it(tmp_path):
    con = connect(tmp_path / "store.db")
    _add(con, "a/first", 1, [IMPORTS, _block("model", 600), _block("rare", 100)])
    for i in range(30):
        _add(con, f"f/filler-{i}", 2 + i, [IMPORTS, _block("model", 600), _block(f"own-{i}", 700)])
    _add(con, "z/last", 99, [IMPORTS, _block("model", 600), _block("rare", 100), _block("own", 650)])
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert rows["z/last"]["parent_ref"] == "a/first" and rows["f/filler-29"]["parent_ref"] is None


def test_edited_forks_of_a_popular_starter_link_to_it_and_unrelated_notebooks_do_not(tmp_path):
    con = connect(tmp_path / "store.db")
    starter = [IMPORTS, *(_block(f"starter-{i}", 200) for i in range(10))]
    _add(con, "z/starter", 1, starter)
    for i in range(40):
        _add(con, f"a/fork-{i}", 2 + i, [*starter, _block(f"edit-{i}")])
    for i in range(60):
        _add(con, f"f/filler-{i}", 100 + i, _own(100 + i, f"filler-{i}", f"other-{i}"))
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert {r["parent_ref"] for ref, r in rows.items() if ref.startswith("a/")} == {"z/starter"}
    assert rows["a/fork-0"]["share"] == round(2047 / 2097, 3)
    assert not any(r["parent_ref"] for ref, r in rows.items() if not ref.startswith("a/"))


def test_a_notebook_that_keeps_only_popular_code_links_to_the_large_notebook_it_came_from(tmp_path):
    con = connect(tmp_path / "store.db")
    popular = [_block(f"popular-{i}", 200) for i in range(4)]
    _add(con, "z/large", 1, [*popular, *(_block(f"unique-{i}", 200) for i in range(10))])
    for i in range(30):
        _add(con, f"a/part-{i}", 2 + i, [*popular, _block(f"edit-{i}")])
    build_lineage(con, "comp")
    assert {r["parent_ref"] for ref, r in _lineage(con).items() if ref.startswith("a/")} == {"z/large"}


def test_a_notebook_too_short_to_compare_gets_a_row_without_a_parent(con):
    _add(con, "s/short", 50, ["x = 1"])
    _add(con, "s/short-copy", 51, ["x = 1"])
    build_lineage(con, "comp")
    rows = _lineage(con)
    assert [(rows[ref]["parent_ref"], rows[ref]["share"]) for ref in ("s/short", "s/short-copy")] == [(None, 0), (None, 0)]


def test_the_earliest_notebook_wins_when_several_share_equally_much(tmp_path):
    con = connect(tmp_path / "store.db")
    _add(con, "a/first", 1, _own(1, "x", "y"))
    _add(con, "z/second", 2, _own(2, "x", "y"))
    _add(con, "m/third", 3, _own(3, "x", "y"))
    build_lineage(con, "comp")
    assert _lineage(con)["m/third"]["parent_ref"] == "a/first"


def test_a_notebook_in_two_competitions_has_a_lineage_in_each(con):
    con.execute("INSERT INTO notebook_comps VALUES ('sister', 'b/fork', 't')")
    for comp in ("comp", "sister", "comp"):
        build_lineage(con, comp)
    rows = con.execute("SELECT comp, parent_ref FROM notebook_lineage WHERE ref = 'b/fork' ORDER BY comp")
    assert [tuple(r) for r in rows] == [("comp", "a/base"), ("sister", None)]


def test_a_notebook_is_described_by_its_parent_only_while_its_latest_code_has_been_read(con):
    build_lineage(con, "comp")
    con.execute("UPDATE notebooks SET last_run_time = '2026-05-01', source_fetched_at = '2026-05-02'")
    con.execute("UPDATE notebooks SET last_run_time = '2026-05-03' WHERE ref = 'c/fork-of-fork'")
    con.execute("INSERT INTO notebooks (ref) VALUES ('n/never-pulled')")
    words = {r["ref"]: describe(r) for r in con.execute(
        f"SELECT n.ref, l.parent_ref, l.share, {READ} AS read FROM notebooks n LEFT JOIN notebook_lineage l ON l.ref = n.ref")}
    assert words["b/fork"] == "shares about 75% of its code with `a/base`"
    assert words["d/own-work"] == "no parent among the notebooks read"
    assert words["c/fork-of-fork"] == words["n/never-pulled"] == "latest code not read"
