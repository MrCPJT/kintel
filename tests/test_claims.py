import json

import pytest

from kintel import claims
from kintel.store import Window, connect

WINDOW = Window("2026-05-04T00:00:00", "2026-05-05T00:00:00")


@pytest.fixture
def con(tmp_path):
    con = connect(tmp_path / "store.db")
    con.execute("INSERT INTO topics (id, comp, title, first_seen) VALUES (1, 'comp', 'CV thread', 't')")
    con.executemany(
        "INSERT INTO messages (id, topic_id, author_name, post_date, markdown, first_seen) VALUES (?, 1, ?, ?, ?, 't')",
        [(10, "Alice", "2026-05-04T10:00:00", "GroupKFold by **harbour**: CV 3.1, LB 3.4 in [my notebook](http://x)"),
         (11, "Bob", "2026-05-04T11:00:00", "Thanks!")],
    )
    return con


def _file(tmp_path, *results):
    path = tmp_path / "results.json"
    path.write_text(json.dumps(results))
    return path


def _claim(**fields):
    return {"kind": "validation", "summary": "Groups folds by harbour", "quote": "GroupKFold by harbour", **fields}


def test_queue_then_add_marks_every_message(con, tmp_path):
    assert [m["id"] for m in claims.queue(con, "comp", WINDOW)] == [11, 10] and claims.waiting(con, "comp", WINDOW) == 2
    path = _file(tmp_path, {"message_id": 10, "claims": [_claim(technique=" GroupKFold ", cv=3.1, lb="3.4")]},
                 {"message_id": 11, "claims": []})
    assert claims.add(con, "comp", path) == (2, 1)
    assert claims.queue(con, "comp", WINDOW) == [] and claims.waiting(con, "comp", WINDOW) == 0
    row = con.execute("SELECT author_name, technique, cv, lb FROM claims").fetchone()
    assert tuple(row) == ("Alice", "groupkfold", 3.1, 3.4)


def test_queue_marks_hosts_and_add_rejects_rulings_from_competitors(con, tmp_path):
    con.execute("UPDATE topics SET is_sticky = 1, author_name = 'Alice'")
    roles = {m["id"]: m["author_role"] for m in claims.queue(con, "comp", WINDOW)}
    assert roles == {10: "host", 11: "competitor"}
    path = _file(tmp_path, {"message_id": 11, "claims": [_claim(kind="host_ruling", quote="Thanks!")]})
    with pytest.raises(ValueError, match="not a host"):
        claims.add(con, "comp", path)


def test_a_host_ruling_from_a_host_is_stored(con, tmp_path):
    con.execute("UPDATE topics SET is_sticky = 1, author_name = 'Alice'")
    path = _file(tmp_path, {"message_id": 10, "claims": [_claim(kind="host_ruling")]})
    assert claims.add(con, "comp", path) == (1, 1)


def test_the_queue_gives_the_newest_first_with_the_message_each_replies_to_and_skips_deleted_ones(con):
    con.execute("INSERT INTO messages (id, topic_id, parent_id, author_name, post_date, markdown, first_seen) "
                "VALUES (12, 1, 10, 'Carol', '2026-05-04T12:00:00', 'Same here', 't')")
    con.execute("INSERT INTO messages (id, topic_id, post_date, markdown, is_deleted, first_seen) VALUES (13, 1, '2026-05-04T13:00:00', 'x', 1, 't')")
    con.execute("UPDATE messages SET markdown = ? WHERE id = 10", ("a" * 500,))
    first = claims.queue(con, "comp", WINDOW)[0]
    assert (first["id"], first["title"], first["parent_author"]) == (12, "CV thread", "Alice")
    assert first["parent_text"] == "a" * claims.PARENT_CHARS
    assert claims.waiting(con, "comp", WINDOW) == 3


def test_a_quote_may_differ_in_case_spacing_links_and_markdown_marks(con, tmp_path):
    path = _file(tmp_path, {"message_id": 10, "claims": [_claim(quote="groupkfold  by harbour: CV 3.1, LB 3.4 in my notebook")]})
    assert claims.add(con, "comp", path) == (1, 1)


@pytest.mark.parametrize("fields, error", [
    ({"kind": "vibes"}, "message 10: unknown kind 'vibes'"),
    ({"summary": ""}, "message 10: claim without a summary"),
    ({"summary": " \n"}, "message 10: claim without a summary"),
    ({"quote": None}, "message 10: claim without a quote"),
    ({"quote": "**"}, "message 10: claim without a quote"),
    ({"quote": "GroupKFold by river"}, "message 10: quote is not in the message"),
    ({"quote": "word " * 21}, "message 10: quote of 21 words, over the limit of 20"),
    ({"lb": "3.4 public"}, "message 10: lb is not a number: '3.4 public'"),
    ({"cv": [3.1]}, "message 10: cv is not a number"),
    ({"cv": float("nan")}, "message 10: cv is not a number"),
    ({"lb": True}, "message 10: lb is not a number: True"),
    ({"lb": 10**400}, "message 10: lb is not a number"),
    ({"lb": 3.41}, "message 10: lb is not in the message: 3.41"),
    ({"cv": 0}, "message 10: cv is not in the message: 0"),
    ({"kind": ["validation"]}, "message 10: kind is not text: ['validation']"),
    ({"technique": ["GroupKFold"]}, "message 10: technique is not text"),
    ({"effect": ["+0.02 LB"]}, "message 10: effect is not text"),
    ({"summary": {"text": "Groups"}}, "message 10: summary is not text"),
    ({"quote": 3.1}, "message 10: quote is not text: 3.1"),
])
def test_a_bad_claim_is_named_and_nothing_in_its_file_is_stored(con, tmp_path, fields, error):
    path = _file(tmp_path, {"message_id": 11, "claims": []}, {"message_id": 10, "claims": [_claim(**fields)]})
    with pytest.raises(ValueError) as caught:
        claims.add(con, "comp", path)
    assert str(caught.value).startswith(error)
    assert claims.waiting(con, "comp", WINDOW) == 2


@pytest.mark.parametrize("result, error", [
    ({"message_id": 10, "claims": "none"}, "message 10: claims is not a list of objects"),
    ({"message_id": 10, "claims": {}}, "message 10: claims is not a list of objects"),
    ({"message_id": 10, "claims": _claim()}, "message 10: claims is not a list of objects"),
    ({"message_id": 10, "claims": ["GroupKFold"]}, "message 10: claims is not a list of objects"),
    ({"message_id": [10], "claims": []}, "message_id is not a whole number: [10]"),
    ({"message_id": True, "claims": []}, "message_id is not a whole number: True"),
    ({"claims": []}, "message_id is not a whole number: None"),
    ({"message_id": 10**30, "claims": []}, f"message {10**30} is not in comp"),
])
def test_a_result_of_the_wrong_shape_is_named_and_nothing_in_its_file_is_stored(con, tmp_path, result, error):
    with pytest.raises(ValueError) as caught:
        claims.add(con, "comp", _file(tmp_path, {"message_id": 11, "claims": []}, result))
    assert str(caught.value) == error
    assert claims.waiting(con, "comp", WINDOW) == 2


def test_a_message_id_may_be_a_digit_string_and_null_claims_mean_none(con, tmp_path):
    path = _file(tmp_path, {"message_id": "10", "claims": [_claim()]}, {"message_id": 11, "claims": None})
    assert claims.add(con, "comp", path) == (2, 1)


def test_add_rejects_messages_of_another_competition_and_files_of_the_wrong_shape(con, tmp_path):
    with pytest.raises(ValueError, match="message 10 is not in other"):
        claims.add(con, "other", _file(tmp_path, {"message_id": 10}))
    with pytest.raises(ValueError, match="results.json is not a list"):
        claims.add(con, "comp", _file(tmp_path, "text"))


def test_a_file_that_names_a_message_twice_is_refused(con, tmp_path):
    path = _file(tmp_path, {"message_id": 10, "claims": [_claim()]}, {"message_id": "10", "claims": []})
    with pytest.raises(ValueError, match="message 10 is in the file twice"):
        claims.add(con, "comp", path)
    assert claims.waiting(con, "comp", WINDOW) == 2


def test_adding_a_message_again_replaces_its_claims(con, tmp_path):
    claims.add(con, "comp", _file(tmp_path, {"message_id": 10, "claims": [_claim(), _claim(kind="resource")]}))
    claims.add(con, "comp", _file(tmp_path, {"message_id": 10, "claims": [_claim(summary="Second reading")]}))
    assert [tuple(r) for r in con.execute("SELECT kind, summary FROM claims")] == [("validation", "Second reading")]


@pytest.mark.parametrize("text, score, stated", [
    ("LB 0.890", 0.89, True), ("LB .89", 0.89, True), ("LB 0,891", 0.891, True), ("LB 89%", 0.89, True), ("LB 89%", 89, True),
    ("CV -0.45", -0.45, True), ("RMSE 1,234.5", 1234.5, True), ("loss 1.2e-3", 0.0012, True), ("folds 0.5,1", 1, True),
    ("LB 0.8912", 0.89, False), ("LB 0.11", 0.0001, False), ("no number", 0.5, False)])
def test_a_score_has_to_be_in_the_message_in_some_usual_form(text, score, stated):
    assert claims._states(text, score) is stated


def test_the_queue_covers_only_its_window(con):
    window = Window("2026-05-04T10:30:00", "2026-05-04T12:00:00")
    assert [m["id"] for m in claims.queue(con, "comp", window)] == [11] and claims.waiting(con, "comp", window) == 1


def test_the_queue_holds_no_usernames(con):
    con.execute("UPDATE messages SET author_username = 'alice01' WHERE id = 10")
    assert "alice01" not in json.dumps(claims.queue(con, "comp", WINDOW))


def test_batches_split_the_queue_into_numbered_files(tmp_path):
    messages = [{"id": i, "markdown": "caf\u00e9"} for i in range(5)]
    paths = claims.write_batches(messages, tmp_path / "extract", 2)
    assert [p.name[-9:] for p in paths] == ["-001.json", "-002.json", "-003.json"]
    assert [[m["id"] for m in json.loads(p.read_text(encoding="utf-8"))] for p in paths] == [[0, 1], [2, 3], [4]]
