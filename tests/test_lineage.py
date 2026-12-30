import json

import pytest

from kintel.lineage import decompose, find_parents, sha1, split_blocks

IMPORTS = "import numpy as np, pandas as pd, torch, sklearn"


def block(name, length=50):
    return f"{name:-<{length}}"


def own(kernel_id, *names):
    return [IMPORTS, f"n = {kernel_id}", *map(block, names)]


@pytest.fixture
def add(db):
    def add(ref, kernel_id, texts):
        source = "\n\n".join(texts)
        db.execute("INSERT INTO notebooks (ref, kernel_id, source_hash) VALUES (?, ?, ?)", (ref, kernel_id, source))
        db.execute("INSERT INTO notebook_comps VALUES ('comp', ?, 't')", (ref,))
        db.executemany("INSERT INTO notebook_blocks VALUES (?, ?, ?)", [(ref, text, len(text)) for text in texts])

    return add


@pytest.fixture
def forks(add):
    add("a/base", 1, own(1, "x", "y"))
    add("b/fork", 2, own(2, "x", "y", "z"))
    add("c/fork-of-fork", 3, own(3, "x", "z", "w"))
    add("d/own-work", 4, [*own(4, "y"), block("u", 52)])
    for i in range(20):
        add(f"f/filler-{i}", 10 + i, own(10 + i, f"filler-{i}"))


def parents(db, comp="comp"):
    return {ref: parent for ref, (parent, share) in find_parents(db, comp).items()}


def test_a_parent_is_the_earlier_notebook_that_shares_most_code_leaving_out_boilerplate(db, forks):
    found = parents(db)
    assert {ref: parent for ref, parent in found.items() if parent} == {"b/fork": "a/base", "c/fork-of-fork": "b/fork"}
    assert len(found) == 24


def test_the_share_is_of_all_the_code_long_enough_to_compare(db, add):
    common, shared, new = block("common", 490), block("shared", 255), block("own", 255)
    add("a/base", 1, ["n = 1", shared, block("rest", 300)])
    add("b/new", 2, ["n = 2", common, shared, new])
    add("c/newer", 3, ["n = 3", common, shared, new, block("last")])
    for i in range(25):
        add(f"f/filler-{i}", 10 + i, [common, block(f"filler-{i}", 600)])
    found = find_parents(db, "comp")
    assert (found["b/new"], found["c/newer"]) == (("a/base", 0.255), ("b/new", 0.952))


def test_kernel_ids_decide_which_notebook_came_first_and_one_without_an_id_comes_last(db, forks):
    db.execute("UPDATE notebooks SET kernel_id = 9 WHERE ref = 'a/base'")
    db.execute("UPDATE notebooks SET kernel_id = NULL WHERE ref = 'b/fork'")
    found = parents(db)
    assert found["c/fork-of-fork"] is None
    assert found["a/base"] == found["b/fork"] == "c/fork-of-fork"


@pytest.mark.parametrize("copies, others", [(1, 7), (100, 199)])
def test_an_exact_copy_links_to_the_original_however_many_copies_there_are(db, add, copies, others):
    add("z/original", 1, own(1, "x", "y"))
    for i in range(copies):
        add(f"a/copy-{i}", 2 + i, own(1, "x", "y"))
    for i in range(others):
        add(f"f/filler-{i}", 1000 + i, own(1000 + i, f"filler-{i}", f"other-{i}"))
    linked = [found for found in find_parents(db, "comp").values() if found[0]]
    assert linked == [("z/original", 1)] * copies


def test_a_copy_made_of_boilerplate_alone_still_links_to_its_original(db, add, forks):
    add("p/plain", 50, [IMPORTS])
    add("q/plain-copy", 51, [IMPORTS])
    found = find_parents(db, "comp")
    assert (found["p/plain"], found["q/plain-copy"]) == ((None, 0), ("p/plain", 1))


def test_a_long_block_counts_however_many_notebooks_hold_it(db, add):
    popular = [IMPORTS, block("model", 600)]
    add("a/first", 1, [*popular, block("rare", 100)])
    for i in range(30):
        add(f"f/filler-{i}", 2 + i, [*popular, block(f"own-{i}", 700)])
    add("z/last", 99, [*popular, block("rare", 100), block("own", 650)])
    found = parents(db)
    assert (found["z/last"], found["f/filler-29"]) == ("a/first", None)


def test_edited_forks_of_a_popular_starter_link_to_it_and_unrelated_notebooks_do_not(db, add):
    starter = [IMPORTS, *(block(f"starter-{i}", 200) for i in range(10))]
    add("z/starter", 1, starter)
    for i in range(40):
        add(f"a/fork-{i}", 2 + i, [*starter, block(f"edit-{i}")])
    for i in range(60):
        add(f"f/filler-{i}", 100 + i, own(100 + i, f"filler-{i}", f"other-{i}"))
    linked = {ref: found for ref, found in find_parents(db, "comp").items() if found[0]}
    assert linked == {f"a/fork-{i}": ("z/starter", 0.976) for i in range(40)}


def test_a_notebook_that_keeps_only_popular_code_links_to_the_large_notebook_it_came_from(db, add):
    popular = [block(f"popular-{i}", 200) for i in range(4)]
    add("z/large", 1, [*popular, *(block(f"unique-{i}", 200) for i in range(10))])
    for i in range(30):
        add(f"a/part-{i}", 2 + i, [*popular, block(f"edit-{i}")])
    assert parents(db) == {"z/large": None, **{f"a/part-{i}": "z/large" for i in range(30)}}


def test_half_the_code_is_enough_for_a_parent_and_a_small_field_has_no_boilerplate(db, add):
    add("a/base", 1, [block("shared", 100), block("rest", 100)])
    add("b/half", 2, [block("shared", 100), block("own", 100)])
    add("c/less", 3, [block("shared", 100), block("new", 101)])
    for i in range(5):
        add(f"f/filler-{i}", 10 + i, [block(f"filler-{i}")])
    assert {ref: parent for ref, parent in parents(db).items() if parent} == {"b/half": "a/base"}


def test_a_notebook_too_short_to_compare_has_no_parent(db, add):
    add("s/short", 50, ["x = 1"])
    add("s/short-copy", 51, ["x = 1"])
    assert find_parents(db, "comp") == {"s/short": (None, 0), "s/short-copy": (None, 0)}


def test_the_earliest_notebook_wins_when_several_share_equally_much(db, add):
    for kernel_id, ref in enumerate(("a/first", "z/second", "m/third"), 1):
        add(ref, kernel_id, own(kernel_id, "x", "y"))
    assert parents(db)["m/third"] == "a/first"


def test_parents_come_from_the_same_competition(db, forks):
    db.execute("INSERT INTO notebook_comps VALUES ('sister', 'b/fork', 't')")
    assert parents(db, "sister") == {"b/fork": None}


def test_blocks_are_split_at_blank_lines():
    assert split_blocks("a\nb  \n\n\n  \n    c\n") == ["a\nb", "    c"]
    assert split_blocks("") == []


@pytest.mark.parametrize("suffix", [".ipynb", ".irnb"])
def test_only_the_code_cells_of_a_notebook_are_read(tmp_path, suffix):
    cells = [
        {"cell_type": "markdown", "source": ["# Title\n", "\n", "Intro"]},
        {"cell_type": "code", "source": ["import numpy as np\n", "\n", "print(np.pi)"]},
        {"cell_type": "code", "source": "x = 1"},
    ]
    path = tmp_path / f"demo{suffix}"
    path.write_text(json.dumps({"cells": cells}))
    texts = ("import numpy as np", "print(np.pi)", "x = 1")
    assert decompose(path) == (sha1("\n".join(map(sha1, texts))), {sha1(text): len(text) for text in texts})


def test_a_script_is_one_cell_and_the_spacing_of_its_code_does_not_change_its_version(tmp_path):
    first, second = tmp_path / "first.py", tmp_path / "second.r"
    first.write_text("a = 1\n\nb = 2\n")
    second.write_text("a  =  1\n\n\nb =\n    2")
    assert decompose(first) == (decompose(second)[0], {sha1("a = 1"): 5, sha1("b = 2"): 5})
