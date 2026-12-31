from kintel import scores


class Client:
    def __init__(self, listed, by_title=None):
        self.listed, self.by_title, self.lookups = listed, by_title or {}, []

    def search(self, query, **options):
        if query == '"comp"':
            return self.listed
        self.lookups.append(query)
        return dict(self.by_title.get(query, {}))


def find(client, refs, top):
    return scores.find(client, "comp", {ref: f"Title {ref}" for ref in refs}, top)


def test_the_order_settles_only_notebooks_between_two_equal_scores():
    found = {"a": 0.9, "d": 0.9, "f": 0.8, "h": None, "j": None}
    assert scores.by_order(list("abcdefghijk"), found) == {"b": 0.9, "c": 0.9, "i": None}


def test_a_lookup_in_the_middle_of_a_gap_settles_the_ties_around_it():
    by_title = {"Title d": {"D": 0.9}, "Title f": {"f": 0.8}, "Title e": {"e": 0.8}}
    client = Client({"a": 0.9, "g": 0.8, "x/elsewhere": 0.99}, by_title)
    assert find(client, "abcdefg", 7) == {**dict.fromkeys("abcd", 0.9), **dict.fromkeys("efg", 0.8)}
    assert client.lookups == ["Title d", "Title f", "Title e"]


def test_only_the_top_is_looked_up_but_a_score_below_it_can_settle_it():
    client = Client({"a": 0.9, "d": 0.9})
    assert find(client, "abcdef", 3) == dict.fromkeys("abcd", 0.9)
    assert client.lookups == []


def test_lookups_stop_at_the_limit_and_a_notebook_never_found_has_no_answer(monkeypatch):
    client = Client({})
    assert find(client, "abc", 3) == {}
    assert sorted(client.lookups) == ["Title a", "Title b", "Title c"]
    monkeypatch.setattr(scores, "LOOKUPS", 2)
    client.lookups.clear()
    find(client, "abc", 3)
    assert len(client.lookups) == 2


def test_a_search_that_fails_ends_the_lookups_and_keeps_what_was_found(caplog):
    client = Client({"a": 0.9, "g": 0.5}, {"Title d": {"d": 0.7}, "Title c": None})
    assert find(client, "abcdefg", 7) == {"a": 0.9, "d": 0.7, "g": 0.5}
    assert client.lookups == ["Title d", "Title c"]
    assert caplog.text.count("scores: a search failed, so some notebooks may have no score") == 1


def test_a_notebook_without_a_title_is_looked_up_by_its_slug():
    client = Client({})
    scores.find(client, "comp", {"a/slug": None}, 1)
    assert client.lookups == ["slug"]


def test_an_empty_listing_searches_for_nothing():
    assert scores.find(None, "comp", {}, 25) == {}
