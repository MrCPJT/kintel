import json

import pytest

from kintel import claims
from kintel.store import Window

WINDOW = Window("2026-05-04T00:00:00", "2026-05-05T00:00:00")
POST = "GroupKFold by **harbour**: CV 3.1, LB 3.4 in [my notebook](http://x)"


@pytest.fixture
def db(db):
    db.execute("INSERT INTO topics (id, comp, title, first_seen) VALUES (1, 'comp', 'CV thread', 't')")
    post(db, 10, POST, author="Alice", username="alice01")
    post(db, 11, "Thanks!")
    return db


@pytest.fixture
def add(db, tmp_path):
    def add(*results, comp="comp"):
        path = tmp_path / "results.json"
        path.write_text(json.dumps(results))
        return claims.add(db, comp, path)

    return add


def post(db, id, text, author="Bob", username=None, parent=None, deleted=False):
    db.execute(
        "INSERT INTO messages VALUES (?, 1, ?, ?, ?, ?, ?, ?, 't', 0)",
        (id, parent, author, username, f"2026-05-04T{id}:00:00", deleted, text),
    )


def claim(**fields):
    return {"summary": "Groups folds by harbour", "quote": "GroupKFold by harbour", **fields}


def queued(db, window=WINDOW):
    return [message["id"] for message in claims.queue(db, "comp", window)]


def test_adding_claims_takes_their_messages_off_the_queue(db, add):
    assert queued(db) == [11, 10]
    scored = claim(technique=" GroupKFold ", cv=3.1, lb="3.4")
    assert add({"message_id": 10, "claims": [scored]}, {"message_id": 11, "claims": []}) == (2, 1)
    assert queued(db) == []
    row = db.execute("SELECT comp, message_id, technique, cv, lb, summary FROM claims").fetchone()
    assert tuple(row) == ("comp", 10, "groupkfold", 3.1, 3.4, "Groups folds by harbour")


def test_the_queue_holds_its_window_with_what_each_message_replies_to_and_no_username(db):
    post(db, 12, "Same here", parent=10)
    post(db, 13, "Gone", deleted=True)
    db.execute("UPDATE messages SET markdown = ? WHERE id = 10", ("a" * 500,))
    messages = claims.queue(db, "comp", WINDOW)
    assert [message["id"] for message in messages] == [12, 11, 10]
    assert (messages[0]["title"], messages[0]["parent_author"]) == ("CV thread", "Alice")
    assert messages[0]["parent_text"] == "a" * 400
    assert "alice01" not in json.dumps(messages)
    assert queued(db, Window("2026-05-04T10:30:00", "2026-05-04T11:30:00")) == [11]


def test_batches_split_the_queue_into_numbered_files(tmp_path, monkeypatch, set_time):
    set_time("2026-05-05T00:00:00")
    monkeypatch.setattr(claims, "BATCH_SIZE", 2)
    paths = claims.write_batches([{"id": id, "markdown": "caf\u00e9"} for id in range(5)], tmp_path / "extract")
    assert [path.name for path in paths] == [f"20260505T000000Z-00{number}.json" for number in (1, 2, 3)]
    batches = [json.loads(path.read_text(encoding="utf-8")) for path in paths]
    assert [[message["id"] for message in batch] for batch in batches] == [[0, 1], [2, 3], [4]]


@pytest.mark.parametrize(
    "fields",
    [
        {"quote": "groupkfold  by harbour: CV 3.1, LB 3.4 in my notebook"},
        {"quote": "LB 3.4 in [my notebook]"},
        {"technique": None, "cv": None, "lb": None},
        {"kind": "vibes", "effect": ["+0.02 LB"]},
    ],
)
def test_a_quote_may_differ_in_case_spacing_and_markdown_and_other_fields_are_ignored(add, fields):
    assert add({"message_id": "10", "claims": [claim(**fields)]}, {"message_id": 11, "claims": []}) == (2, 1)


@pytest.mark.parametrize(
    "fields, problem",
    [
        ({"summary": ""}, "claim without a summary"),
        ({"summary": " \n"}, "claim without a summary"),
        ({"quote": None}, "claim without a quote"),
        ({"quote": "**"}, "claim without a quote"),
        ({"quote": "GroupKFold by river"}, "quote is not in the message"),
        ({"quote": "word " * 21}, "quote of 21 words, over the limit of 20"),
        ({"lb": "3.4 public"}, "lb is not a number: '3.4 public'"),
        ({"cv": float("nan")}, "cv is not a number"),
        ({"lb": True}, "lb is not a number: True"),
        ({"lb": 3.41}, "lb is not in the message: 3.41"),
        ({"cv": 0}, "cv is not in the message: 0"),
        ({"technique": ["GroupKFold"]}, "technique is not text"),
        ({"summary": {"text": "Groups"}}, "summary is not text"),
        ({"quote": 3.1}, "quote is not text: 3.1"),
        ({"summary": "a" * 501}, "summary is over the limit of 500 characters"),
    ],
)
def test_a_bad_claim_is_named_and_nothing_in_its_file_is_stored(db, add, fields, problem):
    with pytest.raises(ValueError) as caught:
        add({"message_id": 11, "claims": []}, {"message_id": 10, "claims": [claim(**fields)]})
    assert str(caught.value).startswith(f"message 10: {problem}")
    assert queued(db) == [11, 10]


@pytest.mark.parametrize(
    "result, error",
    [
        ({"message_id": 10, "claims": "none"}, "message 10: claims is not a list of objects"),
        ({"message_id": 10, "claim": [claim()]}, "message 10: claims is not a list of objects"),
        ({"message_id": 10, "claims": claim()}, "message 10: claims is not a list of objects"),
        ({"message_id": 10, "claims": ["GroupKFold"]}, "message 10: claims is not a list of objects"),
        ({"message_id": "11"}, "message 11 is in the file twice"),
        ({"message_id": [10]}, "message [10] is not in comp"),
        ({"message_id": "x\n\x1b"}, "message 'x\\n\\x1b' is not in comp"),
        ({"message_id": True}, "message True is not in comp"),
        ({"message_id": 10**30}, f"message {10**30} is not in comp"),
        ({"claims": []}, "message None is not in comp"),
        ("text", "results.json is not a list of message results"),
    ],
)
def test_a_result_of_the_wrong_shape_is_named_and_nothing_in_its_file_is_stored(db, add, result, error):
    with pytest.raises(ValueError) as caught:
        add({"message_id": 11, "claims": []}, result)
    assert str(caught.value) == error
    assert queued(db) == [11, 10]


def test_a_message_of_another_competition_is_refused(add):
    with pytest.raises(ValueError, match="message 10 is not in sister"):
        add({"message_id": 10}, comp="sister")


def test_adding_a_message_again_replaces_its_claims(db, add):
    add({"message_id": 10, "claims": [claim(), claim()]})
    add({"message_id": 10, "claims": [claim(summary="Second reading")]})
    assert [row["summary"] for row in db.execute("SELECT summary FROM claims")] == ["Second reading"]


@pytest.mark.parametrize(
    "text, score, stated",
    [
        ("LB 0.890", 0.89, True),
        ("LB .89", 0.89, True),
        ("LB 0,891", 0.891, True),
        ("LB 89%", 0.89, True),
        ("LB 89%", 89, True),
        ("LB 89 percent", 0.89, True),
        ("CV -0.45", -0.45, True),
        ("RMSE 1,234.5", 1234.5, True),
        ("loss 1.2e-3", 0.0012, True),
        ("folds 0.5,1", 1, True),
        ("5 folds, LB up", 0.05, False),
        ("LB 0.8912", 0.89, False),
        ("LB 0.11", 0.0001, False),
        ("no number", 0.5, False),
    ],
)
def test_a_score_has_to_be_in_the_message_in_some_usual_form(text, score, stated):
    assert claims.states(text, score) is stated


def test_a_quote_may_leave_out_a_character_that_nobody_can_see(db, add):
    post(db, 12, "My CV\u200b is 0.91")
    assert add({"message_id": 12, "claims": [claim(quote="My CV is 0.91", cv=0.91)]}) == (1, 1)
