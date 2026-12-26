from types import SimpleNamespace

from kintel import scores


def _listing(refs):
    return [SimpleNamespace(ref=ref, title=f"Title {ref}") for ref in refs]


class Client:
    def __init__(self, first, by_title):
        self.first, self.by_title, self.asked = first, by_title, []

    def search_notebooks(self, query, pages=1, sort_by=None):
        self.asked.append(query)
        return self.first if query == '"comp"' else self.by_title.get(query, [])

    def lookups(self):
        return [query for query in self.asked if query != '"comp"']


def test_the_order_settles_only_notebooks_between_two_equal_scores():
    found = {"a": 0.9, "d": 0.9, "f": 0.8, "h": None, "j": None}
    assert scores.by_order(list("abcdefghijk"), found) == {"b": 0.9, "c": 0.9, "i": None}


def test_a_lookup_in_the_middle_of_a_gap_settles_the_ties_around_it():
    client = Client([("a", 0.9), ("g", 0.8), ("x/elsewhere", 0.99)],
                    {"Title d": [("D", 0.9)], "Title f": [("f", 0.8)], "Title e": [("e", 0.8)]})
    assert scores.find(client, "comp", _listing("abcdefg"), 7) == {"a": 0.9, "b": 0.9, "c": 0.9, "d": 0.9, "e": 0.8, "f": 0.8, "g": 0.8}
    assert client.lookups() == ["Title d", "Title f", "Title e"]


def test_only_the_top_is_looked_up_but_a_score_below_it_can_settle_it():
    client = Client([("a", 0.9), ("d", 0.9)], {})
    assert scores.find(client, "comp", _listing("abcdef"), 3) == {"a": 0.9, "b": 0.9, "c": 0.9, "d": 0.9}
    assert client.lookups() == []


def test_lookups_stop_at_the_limit_and_a_notebook_never_found_has_no_answer(monkeypatch, caplog):
    caplog.set_level("INFO")
    client = Client([], {})
    assert scores.find(client, "comp", _listing("abc"), 3) == {}
    assert sorted(client.lookups()) == ["Title a", "Title b", "Title c"]
    assert "scores: settled for 0 of the top 3 notebooks" in caplog.text
    monkeypatch.setattr(scores, "LOOKUPS", 2)
    client.asked.clear()
    scores.find(client, "comp", _listing("abc"), 3)
    assert len(client.lookups()) == 2


def test_an_empty_listing_asks_kaggle_nothing():
    client = Client([], {})
    assert scores.find(client, "comp", [], 25) == {} and client.asked == []
